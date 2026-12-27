"""Charts drawn under an answer, like the inline visuals in ChatGPT and Claude.

The model chooses what to show. Every figure is read here from the database, so a chart cannot hold an
invented number, and the same figures go back to the model so it can talk about what the user sees.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from api.chat.tools.clubs import one_club, season_clubs
from api.chat.tools.reading import LAST_GAMEWEEK, lookup_as_of, matches_by_team
from fplcore.chat.events import Chart, ChartMatch, ChartRow, ChartSeries
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import fixtures_for, next_gw_id, round_values

Metric = Literal["points", "minutes", "xg", "xa", "xgi"]
ChartKind = Literal["points", "minutes", "xg", "xa", "xgi", "fixtures"]

MAX_LINES = 4
MAX_ROWS = 8
FIXTURE_WEEKS = 6
_NAMES: dict[Metric, str] = {
    "points": "FPL points",
    "minutes": "Minutes",
    "xg": "Expected goals (xG)",
    "xa": "Expected assists (xA)",
    "xgi": "Expected goal involvements (xGI)",
}


class ChartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: ChartKind
    player_ids: list[int] | None = Field(default=None, max_length=MAX_ROWS)
    teams: list[str] | None = Field(default=None, max_length=MAX_ROWS)
    gameweeks: int | None = Field(default=None, ge=2, le=LAST_GAMEWEEK)


def _players(conn: Any, season: str, ids: list[int]) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        select p.id, p.web_name, p.team_id, t.short_name as team_short
          from players p
          join teams t on t.season_id = p.season_id and t.id = p.team_id
         where p.season_id = %s and p.id = any(%s)
        """,
        [season, ids],
    ).fetchall()
    found = {int(row["id"]): dict(row) for row in rows}
    return [found[player_id] for player_id in dict.fromkeys(ids) if player_id in found]


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    parsed = ChartArgs.model_validate(args.model_dump())
    if not ctx.draws_charts:
        return failure(
            "UNAVAILABLE",
            "This user's app cannot show charts.",
            hint="Look the figures up with get_player_record or get_fixtures and give them in words.",
        )
    try:
        season = ctx.season_id or current_season_id(conn)
    except RuntimeError:
        return failure("NO_DATA", "No season is loaded.")
    players = _players(conn, season, parsed.player_ids or [])
    if parsed.kind == "fixtures":
        return _fixture_chart(ctx, conn, season, players, parsed)
    return _line_chart(ctx, conn, season, players, parsed.kind, parsed.gameweeks)


def _line_chart(
    ctx: ToolContext, conn: Any, season: str, players: list[dict[str, Any]], metric: Metric, last_n: int | None
) -> ToolResult:
    if not players:
        return failure("INVALID_ARGUMENT", "Name one to four players.", hint="Use resolve_players for the ids.")
    if len(players) > MAX_LINES:
        return failure("INVALID_ARGUMENT", f"A line chart holds at most {MAX_LINES} players.")
    ids = [int(player["id"]) for player in players]
    values = round_values(conn, season, ids, metric)
    unplayed = [str(player["web_name"]) for player in players if not values.get(int(player["id"]))]
    players = [player for player in players if values.get(int(player["id"]))]
    rounds = sorted({gw for by_gw in values.values() for gw in by_gw})
    if last_n is not None:
        rounds = rounds[-last_n:]
    if len(rounds) < 2:
        return failure("NO_DATA", "There are not enough finished gameweeks to draw.", hint="Answer in words.")
    rounds = list(range(rounds[0], rounds[-1] + 1))
    chart = Chart(
        kind="line",
        title=f"{_NAMES[metric]} by gameweek",
        unit=metric,
        labels=[f"GW {gw}" for gw in rounds],
        series=[
            ChartSeries(
                name=str(player["web_name"]),
                team=str(player["team_short"]),
                values=[values.get(int(player["id"]), {}).get(gw) for gw in rounds],
            )
            for player in players
        ],
    )
    summary = []
    for player, line in zip(players, chart.series, strict=True):
        played = [value for value in line.values if value is not None]
        row: dict[str, Any] = {
            "id": int(player["id"]),
            "name": line.name,
            "gameweeks_with_a_match": len(played),
            "total": round(sum(played), 2),
            "average": round(sum(played) / len(played), 2) if played else None,
            "best": max(played) if played else None,
        }
        if metric == "points":
            # Counted here because the model miscounts a long row of figures.
            row["gws_with_2_or_fewer"] = sum(1 for value in played if value <= 2)
            row["gws_with_6_or_more"] = sum(1 for value in played if value >= 6)
            row["gws_with_10_or_more"] = sum(1 for value in played if value >= 10)
        summary.append(row)
    result = _shown(ctx, conn, chart, rounds, {"players": summary})
    if unplayed:
        result.notes.append(f"Not on the chart, because there are no matches on record: {', '.join(unplayed)}. Say so.")
    return result


def _fixture_chart(
    ctx: ToolContext, conn: Any, season: str, players: list[dict[str, Any]], parsed: ChartArgs
) -> ToolResult:
    clubs = season_clubs(conn, season)
    owners: dict[int, list[str]] = {}
    for player in players:
        owners.setdefault(int(player["team_id"]), []).append(str(player["web_name"]))
    for name in parsed.teams or []:
        club = one_club(name, clubs)
        if isinstance(club, ToolResult):
            return club
        owners.setdefault(club.team_id, [])
    if not owners:
        return failure("INVALID_ARGUMENT", "Name at least one player or club.")
    if len(owners) > MAX_ROWS:
        return failure("INVALID_ARGUMENT", f"A fixture chart holds at most {MAX_ROWS} clubs.")
    try:
        start = next_gw_id(conn, season)
    except RuntimeError:
        return failure("NO_DATA", "No season is loaded.")
    weeks = [start + offset for offset in range(parsed.gameweeks or FIXTURE_WEEKS)]
    weeks = [gw for gw in weeks if gw <= LAST_GAMEWEEK][:10]
    by_team = matches_by_team(fixtures_for(conn, season, weeks))
    short = {club.team_id: club.short_name for club in clubs}
    rows = [
        ChartRow(
            name=f"{short[team_id]} ({', '.join(names)})" if names else short[team_id],
            cells=[
                [
                    ChartMatch(opponent=str(match["opponent"]), home=bool(match["home"]), fdr=int(match["fdr"]))
                    for match in by_team.get(team_id, {}).get(gw, [])
                ]
                for gw in weeks
            ],
        )
        for team_id, names in owners.items()
    ]
    chart = Chart(
        kind="fixtures", title="Fixture difficulty", unit="fdr", labels=[f"GW {gw}" for gw in weeks], rows=rows
    )
    return _shown(ctx, conn, chart, weeks, {})


def _shown(ctx: ToolContext, conn: Any, chart: Chart, weeks: list[int], extra: dict[str, Any]) -> ToolResult:
    return ToolResult(
        ok=True,
        data={"chart": chart.model_dump(mode="json"), "gameweeks": [{"gw": gw} for gw in weeks], **extra},
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            "The user sees this chart below your text, so never call it 'above'. Say what it shows in a sentence. Do not list its values "
            "or draw your own table, and take counts and averages from this result instead of counting them yourself.",
        ],
    )


show_chart = BoundTool(
    name="show_chart",
    description=(
        "Draw a chart under your answer. kind points, minutes, xg, xa or xgi draws a line per player by finished "
        "gameweek, for one to four player_ids. kind fixtures draws a difficulty grid of the coming gameweeks for "
        "the clubs in teams and the clubs of player_ids. gameweeks sets how many, or null for all. Use it when a "
        "trend or a run is easier to see than to read, or when the user asks for a chart."
    ),
    args_model=ChartArgs,
    handler=_run,
    max_per_turn=2,
    result_token_cap=4500,
    long_text_keys=frozenset({"title", "name"}),
)
