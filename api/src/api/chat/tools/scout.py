"""Scouting evidence for a whole squad, and for the players who could come in.

These are the first reads for advice. They return what a manager weighs (minutes, chances, opponents,
set pieces, planning window) and no rating or forecast.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from api.chat.context import pounds
from api.chat.tools.common import NoArgs, ok
from api.chat.tools.reading import lookup_as_of, no_team, user_snapshot
from fplcore.chat.cache import current_cache
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.constants import (
    MATCH_STATS_RETENTION_ROUNDS,
    MAX_FREE_TRANSFERS,
    POSITION_IDS,
    SECOND_HALF_START,
)
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import (
    current_player_rows,
    finished_fixtures,
    fixtures_for,
    next_gw_id,
    player_window_totals,
    recent_match_rows,
    recent_rounds,
    season_hauls,
    team_xg_by_fixture,
)
from fplcore.stats.analysis import HAUL_POINTS
from fplcore.stats.scouting import (
    RECENT_ROUNDS,
    ClubStrength,
    blanks_running,
    club_strengths,
    evidence_card,
    fixture_lines,
    minutes_line,
    plays_regularly,
    price_standing,
    shortlist,
)
from fplcore.stats.teams import form_line, team_matches, xg_lines
from fplcore.team_import import TeamSnapshot

FIXTURE_WINDOW = 4
SHORTLIST_SIZE = 6
SAME_CLUB_SIZE = 3
CLUB_LIMIT = 3
# A replacement has to be likely to play the next match.
FIT_ENOUGH = 75
CARD_NOTE = (
    "last_mins and last_pts are newest first. xgi90 is the season rate, xgi90_recent the last "
    f"{RECENT_ROUNDS} gameweeks. hauls_season counts matches with 10 or more points. fixtures.read rates the opponent for that position from its recent xG, not the FDR. "
    f"club_xga_pg is expected goals allowed per match in the last {MATCH_STATS_RETENTION_ROUNDS} gameweeks only. "
    "club_conceded_pg and club_clean_sheet_pct are goals let in and clean sheets over the whole season."
)


@dataclass
class ScoutBoard:
    """The league-wide reads every card shares, loaded once per question. Treat it as read-only."""

    season: str
    gws: list[int]
    players: dict[int, dict[str, Any]]
    fixtures: list[dict[str, Any]]
    clubs: dict[int, ClubStrength]
    rounds: list[int]
    club_rounds: dict[int, set[int]]

    def fixture_lines(self, player: dict[str, Any]) -> list[dict[str, Any]]:
        return fixture_lines(
            int(player["position_id"]), int(player["team_id"]), self.fixtures, self.gws, self.clubs
        )


def load_board(conn: Any, season: str) -> ScoutBoard:
    cache = current_cache()
    if cache is None:
        return _read_board(conn, season)
    board: ScoutBoard = cache.board(season, lambda: _read_board(conn, season))
    return board


def _read_board(conn: Any, season: str) -> ScoutBoard:
    start = next_gw_id(conn, season)
    gws = [gw for gw in range(start, start + FIXTURE_WINDOW) if gw <= 38]
    players = {int(row["id"]): row for row in current_player_rows(conn)}
    finished = finished_fixtures(conn, season)
    club_rounds: dict[int, set[int]] = {}
    for row in finished:
        if row.get("event") is None:
            continue
        for team in (int(row["team_h"]), int(row["team_a"])):
            club_rounds.setdefault(team, set()).add(int(row["event"]))
    season_form = {team: form_line(team_matches(finished, team)) for team in club_rounds}
    return ScoutBoard(
        season=season,
        gws=gws,
        players=players,
        fixtures=[row for row in fixtures_for(conn, season, gws) if row.get("event") is not None],
        clubs=club_strengths(
            xg_lines(team_xg_by_fixture(conn, season)),
            {team: form["clean_sheet_pct"] for team, form in season_form.items()},
            {team: form["goals_against_pg"] for team, form in season_form.items()},
        ),
        rounds=recent_rounds(conn, season, RECENT_ROUNDS),
        club_rounds=club_rounds,
    )


def cards_for(conn: Any, board: ScoutBoard, player_ids: list[int]) -> dict[int, dict[str, Any]]:
    known = [player_id for player_id in player_ids if player_id in board.players]
    rows = recent_match_rows(conn, board.season, known, board.rounds)
    hauls = season_hauls(conn, board.season, known, HAUL_POINTS)
    cards: dict[int, dict[str, Any]] = {}
    for player_id in known:
        player = board.players[player_id]
        recent = rows.get(player_id, [])
        team_id = int(player["team_id"])
        cards[player_id] = evidence_card(
            player,
            recent,
            minutes=minutes_line(recent, board.rounds, board.club_rounds.get(team_id, set())),
            fixtures=board.fixture_lines(player),
            club=board.clubs.get(team_id),
            season_hauls=hauls.get(player_id, 0),
        )
        # Past saves did not help to pick a goalkeeper, so the agent is not handed them as if they did.
        cards[player_id].pop("saves_per_app", None)
    return cards


def planning_window(snapshot: TeamSnapshot, next_gw: int) -> dict[str, Any]:
    """What the transfer count and the chip calendar mean for how long a move must last."""
    free = int(snapshot.free_transfers)
    window: dict[str, Any] = {
        "next_gw": next_gw,
        "bank_m": pounds(snapshot.bank),
        "free_transfers": free,
        "free_transfers_next_week_if_none_used": min(MAX_FREE_TRANSFERS, free + 1),
        "free_transfers_next_week_if_one_used": min(MAX_FREE_TRANSFERS, max(0, free - 1) + 1),
        "transfers_wasted_by_rolling": 1 if free >= MAX_FREE_TRANSFERS else 0,
    }
    if next_gw < SECOND_HALF_START:
        window["new_chip_set_from_gw"] = SECOND_HALF_START
        window["gameweeks_before_new_chips"] = SECOND_HALF_START - next_gw
        window["read"] = (
            f"A new Wildcard is available from GW {SECOND_HALF_START}, so a move now has to pay off by then "
            "unless he is a long-term hold."
        )
    return window


def _season(ctx: ToolContext, conn: Any) -> str | None:
    try:
        return ctx.season_id or current_season_id(conn)
    except RuntimeError:
        return None


def _squad_run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del args
    snapshot = user_snapshot(ctx, conn)
    if snapshot is None:
        return no_team()
    season = _season(ctx, conn)
    if season is None:
        return failure("NO_DATA", "No season is loaded.")
    board = load_board(conn, season)
    picks = sorted(snapshot.picks, key=lambda pick: int(pick.get("position") or 99))
    cards = cards_for(conn, board, [int(pick["element"]) for pick in picks])
    selling = {int(key): int(value) for key, value in snapshot.selling_prices.items()}
    players = []
    for pick in picks:
        player_id = int(pick["element"])
        card = cards.get(player_id)
        if card is None:
            continue
        slot = int(pick.get("position") or 99)
        card["slot"] = "XI" if slot <= 11 else f"bench_{slot - 11}"
        card["sell_m"] = pounds(selling.get(player_id, int(board.players[player_id]["now_cost"])))
        players.append(card)
    return ok(
        {"planning": planning_window(snapshot, board.gws[0]), "players": players},
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[CARD_NOTE, "A bench player only scores when a starter does not play, so upgrading one gains little."],
    )


class TargetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    position: Literal["GKP", "DEF", "MID", "FWD"]
    max_price_m: float | None = Field(default=None, ge=3.5, le=20)
    max_ownership: float | None = Field(default=None, ge=0, le=100)
    player_ids: list[int] | None = Field(default=None, max_length=6)
    replacing_id: int | None = None


@dataclass
class Sale:
    """The player going out, and what selling him leaves to spend."""

    player: dict[str, Any]
    sell: int
    budget: int


def _sale(board: ScoutBoard, snapshot: TeamSnapshot | None, player_id: int) -> Sale | None:
    player = board.players.get(player_id)
    if player is None:
        return None
    sell, bank = int(player["now_cost"]), 0
    if snapshot is not None:
        bank = int(snapshot.bank)
        prices = {int(key): int(value) for key, value in snapshot.selling_prices.items()}
        sell = prices.get(player_id, sell)
    return Sale(player, sell, sell + bank)


def _targets_run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = TargetArgs.model_validate(args.model_dump())
    season = _season(ctx, conn)
    if season is None:
        return failure("NO_DATA", "No season is loaded.")
    board = load_board(conn, season)
    snapshot = user_snapshot(ctx, conn)
    owned = {int(pick["element"]) for pick in snapshot.picks} if snapshot is not None else set()
    if parsed.replacing_id is not None:
        sale = _sale(board, snapshot, parsed.replacing_id)
        if sale is None:
            return failure("NOT_FOUND", "replacing_id is not a player.", hint="Use resolve_players.")
        return _replacements(ctx, conn, board, parsed, owned, sale)
    position = POSITION_IDS[parsed.position]
    leads: dict[int, list[str]] = {}
    if parsed.player_ids:
        chosen = [player_id for player_id in parsed.player_ids if player_id in board.players]
        if not chosen:
            return failure("NOT_FOUND", "None of those ids is a player.", hint="Use resolve_players.")
    else:
        pool = [
            row
            for row in board.players.values()
            if int(row["position_id"]) == position
            and int(row["id"]) not in owned
            and row.get("status") in {"a", "d"}
            and (parsed.max_price_m is None or int(row["now_cost"]) <= round(parsed.max_price_m * 10))
            and (parsed.max_ownership is None or float(row["selected_by_percent"] or 0) <= parsed.max_ownership)
        ]
        ranked = shortlist(
            pool,
            player_window_totals(conn, season, RECENT_ROUNDS),
            board.clubs,
            {int(row["id"]): board.fixture_lines(row) for row in pool},
            limit=SHORTLIST_SIZE,
        )
        leads = {int(item.player["id"]): item.leads_on for item in ranked}
        chosen = list(leads)
    cards = cards_for(conn, board, chosen)
    clubs = _club_counts(board, owned)
    players = []
    for player_id in chosen:
        card = cards[player_id]
        if player_id in leads:
            card["leads_on"] = leads[player_id]
        if clubs.get(int(board.players[player_id]["team_id"]), 0) >= CLUB_LIMIT:
            card["club_limit"] = "You already own three from this club."
        players.append(card)
    return ok(
        {"position": parsed.position, "players": players},
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            CARD_NOTE,
            "Ordered by average rank across points per game, form, minutes, fixtures and chances. "
            "leads_on names where he is top five in the filter.",
        ],
    )


def _club_counts(board: ScoutBoard, owned: set[int]) -> dict[int, int]:
    clubs: dict[int, int] = {}
    for player_id in owned & set(board.players):
        team = int(board.players[player_id]["team_id"])
        clubs[team] = clubs.get(team, 0) + 1
    return clubs


def _replacements(
    ctx: ToolContext, conn: Any, board: ScoutBoard, parsed: TargetArgs, owned: set[int], sale: Sale
) -> ToolResult:
    """Who could take one player's place: regulars from any club, and the best of his own club.

    Everyone listed can be bought once he is sold. His place at his club is free, so a team-mate fits.
    """
    out_id, position, team = (int(sale.player[key]) for key in ("id", "position_id", "team_id"))
    budget = sale.budget
    if parsed.max_price_m is not None:
        budget = min(budget, round(parsed.max_price_m * 10))
    clubs = _club_counts(board, owned - {out_id})

    def fit(row: dict[str, Any]) -> bool:
        chance = row.get("chance_of_playing_next_round")
        return row.get("status") in {"a", "d"} and (chance is None or int(chance) >= FIT_ENOUGH)

    pool = [
        row
        for row in board.players.values()
        if int(row["position_id"]) == position
        and int(row["id"]) not in owned | {out_id}
        and int(row["now_cost"]) <= budget
        and (parsed.max_ownership is None or float(row["selected_by_percent"] or 0) <= parsed.max_ownership)
        and clubs.get(int(row["team_id"]), 0) < CLUB_LIMIT
        and fit(row)
    ]
    matches = recent_match_rows(conn, board.season, [out_id, *(int(row["id"]) for row in pool)], board.rounds)
    minutes = {
        int(row["id"]): minutes_line(
            matches.get(int(row["id"]), []), board.rounds, board.club_rounds.get(int(row["team_id"]), set())
        )
        for row in pool
    }
    regulars = [row for row in pool if plays_regularly(minutes[int(row["id"])])]
    # Early in a season, or on a tight budget, there may be none. The best of the rest beats an empty list.
    ranked = shortlist(
        regulars or pool,
        player_window_totals(conn, board.season, RECENT_ROUNDS),
        board.clubs,
        {int(row["id"]): board.fixture_lines(row) for row in pool},
        limit=SHORTLIST_SIZE,
    )
    leads = {int(item.player["id"]): item.leads_on for item in ranked}
    mates = sorted(
        (row for row in pool if int(row["team_id"]) == team and any(minutes[int(row["id"])])),
        key=lambda row: (
            not plays_regularly(minutes[int(row["id"])]),
            -sum(minutes[int(row["id"])]),
            int(row["id"]),
        ),
    )[:SAME_CLUB_SIZE]
    mate_ids = [int(row["id"]) for row in mates]
    cards = cards_for(conn, board, [out_id, *dict.fromkeys([*leads, *mate_ids])])

    def option(player_id: int) -> dict[str, Any]:
        row = board.players[player_id]
        card = cards[player_id]
        card["frees_m"] = pounds(sale.sell - int(row["now_cost"]))
        card["plays_regularly"] = plays_regularly(minutes[player_id])
        if player_id in leads:
            card["leads_on"] = leads[player_id]
        return card

    outgoing = cards[out_id]
    outgoing.update(price_standing(sale.player, list(board.players.values())))
    outgoing["sell_m"] = pounds(sale.sell)
    outgoing["blanks_running"] = blanks_running(matches.get(out_id, []))
    return ok(
        {
            "position": outgoing["pos"],
            "replacing": outgoing,
            "budget_m": pounds(budget),
            # A team-mate good enough for the shortlist is listed once, with his club.
            "same_club": [option(player_id) for player_id in mate_ids],
            "players": [option(player_id) for player_id in leads if player_id not in mate_ids],
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            CARD_NOTE,
            "Every option fits the budget and the three-per-club limit once he is sold. frees_m is the money left over from the sale.",
            "players has the best average rank first, and only regulars when there are any. same_club is his own team-mates. "
            f"plays_regularly means he lasted an hour in at least two thirds of the last {RECENT_ROUNDS} gameweeks. "
            "When it is false he is a rotation risk, so say so.",
            "blanks_running counts his latest matches in a row with 3 points or fewer.",
        ],
    )


scout_my_squad = BoundTool(
    name="scout_my_squad",
    description=(
        "Scouting evidence on all 15 squad players in one call: recent minutes and points, xGI rate for the "
        "season and lately, finishing against xG, set pieces, clean-sheet record, defensive contribution, "
        "the next 4 opponents rated by their real xG, news flags and warning signals, plus the planning "
        "window (free transfers, bank, when new chips arrive). The first read for any transfer, captain, "
        "bench, chip or squad question."
    ),
    args_model=NoArgs,
    handler=_squad_run,
    timeout_s=15.0,
    result_token_cap=7500,
)

scout_targets = BoundTool(
    name="scout_targets",
    description=(
        "Players to bring in at one position, with the same evidence as scout_my_squad. Ranked across several "
        "measures, and leads_on says where each stands out. Set max_price_m to the selling "
        "price plus the bank. max_ownership finds differentials. Pass player_ids to get the evidence for named "
        "players instead of a shortlist. Pass replacing_id when the user asks who could replace one player: it works out the budget, "
        "and returns his own evidence, team-mates who could take his place, and regular starters from other clubs."
    ),
    args_model=TargetArgs,
    handler=_targets_run,
    timeout_s=15.0,
    result_token_cap=6000,
)
