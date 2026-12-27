from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from fastapi import HTTPException
from psycopg import Connection

from api.deps import ShortDb
from fplcore.agent.queue import enqueue_run
from fplcore.agent.runner import try_llm_cap
from fplcore.client import FplClient, FplNotFoundError
from fplcore.constants import (
    DEFAULT_WEIGHTS,
    ENTRY_CACHE_TTL_SECONDS,
    METRIC_DESCRIPTIONS,
    METRIC_LABELS,
    PRICE_PRESSURE_CAVEAT,
)
from fplcore.current_team import CURRENT_TEAM_KEY, CurrentTeam
from fplcore.db import chat_repo, stats_repo
from fplcore.db.repos import (
    current_season_id,
    get_current_team,
    get_entry_cache,
    get_squad_score_reason,
    get_suggested_lineup,
    get_suggested_transfers,
    put_entry_cache,
    save_snapshot,
    save_squad_score_reason,
    save_suggested_lineup,
    save_suggested_transfers,
)
from fplcore.explain.template import TemplateExplainer
from fplcore.forecasts import strip_forecasts
from fplcore.lineup import advise_lineup, lineup_cache_hash
from fplcore.metrics.pick_rating import OUT, mark, tier
from fplcore.models import BootstrapStatic, Entry, EntryHistory, PicksPayload, TransferRow
from fplcore.optimise import PlayerOpt, optimise_horizon, roll_headline, run_solver
from fplcore.player_case import (
    CaseBook,
    ModelData,
    current_model_data,
    rate_options,
    rate_projections,
)
from fplcore.projections import PlayerProjection, as_option, project_players, to_squad_options
from fplcore.settings import Settings
from fplcore.stats.attention import apply_live_flags, fixture_runs, squad_attention
from fplcore.stats.insights import (
    bonus_leaders,
    defensive_leaders,
    differentials,
    in_form,
    set_piece_takers,
)
from fplcore.stats.market import movers_24h, price_movers, price_pressure, top_transfers
from fplcore.stats.report import (
    SquadScore,
    score_starting_xi,
    xi_element_ids,
)
from fplcore.stats.score_reason import request_squad_score_reason, squad_team_hash
from fplcore.stats.season import captain_returns, season_rows, season_summary
from fplcore.stats.squad import (
    captaincy_board,
    ownership_profile,
    squad_differentials,
    template_threats,
)
from fplcore.team_import import (
    TeamSnapshot,
    build_snapshot,
    merged_from_payloads,
    snapshot_lags_published,
)
from fplcore.transfer_advice import (
    PLAN_HORIZON,
    advise_transfers,
    inputs_hash,
    stored_is_current,
    transfer_cache_hash,
)

logger = logging.getLogger("fplbud.squad")


async def load_merged_entry(conn: Connection, client: FplClient, entry_id: int) -> tuple[dict[str, Any], Any]:
    bootstrap = await client.bootstrap_static()
    entry = await client.entry(entry_id)
    cached = get_entry_cache(conn, entry_id, entry.current_event, ENTRY_CACHE_TTL_SECONDS)
    if cached:
        return cached, bootstrap
    payload = await _entry_payload(client, entry)
    put_entry_cache(conn, entry_id, entry.current_event, payload)
    conn.commit()
    return payload, bootstrap


async def fetch_merged_entry(db: ShortDb, client: FplClient, entry_id: int) -> tuple[dict[str, Any], Any]:
    """`load_merged_entry` without holding a connection while FPL answers."""
    bootstrap = await client.bootstrap_static()
    entry = await client.entry(entry_id)
    cached = await db.run(get_entry_cache, entry_id, entry.current_event, ENTRY_CACHE_TTL_SECONDS)
    if cached:
        return cached, bootstrap
    payload = await _entry_payload(client, entry)
    await db.run(_store_entry, entry_id, entry.current_event, payload)
    return payload, bootstrap


async def fetch_entry_or_404(db: ShortDb, settings: Settings, entry_id: int) -> tuple[dict[str, Any], Any]:
    try:
        async with FplClient(settings) as client:
            return await fetch_merged_entry(db, client, entry_id)
    except FplNotFoundError:
        raise HTTPException(status_code=404, detail="team not found") from None


def _store_entry(conn: Connection, entry_id: int, event: int, payload: dict[str, Any]) -> None:
    put_entry_cache(conn, entry_id, event, payload)
    conn.commit()


async def _entry_payload(client: FplClient, entry: Entry) -> dict[str, Any]:
    entry_id = entry.id
    picks = await client.entry_picks(entry_id, entry.current_event)
    history = await client.entry_history(entry_id)
    transfers = await client.entry_transfers(entry_id)
    return {
        "entry": entry.model_dump(mode="json"),
        "picks": picks.model_dump(mode="json"),
        "history": history.model_dump(mode="json"),
        "transfers": [t.model_dump(mode="json") for t in transfers],
    }


def published_squad_event(conn: Connection) -> int | None:
    """Latest gameweek whose deadline has passed. Its picks are the public squad."""
    try:
        season_id = current_season_id(conn)
    except RuntimeError:
        return None
    started = stats_repo.started_gameweek(conn, season_id)
    if not started:
        return None
    return int(started["id"])


async def refresh_published_squad(conn: Connection, settings: Settings, user_id: str) -> int | None:
    """Store the published squad when the saved snapshot is from an earlier gameweek.

    Chat and the agent read team_snapshots, which are otherwise written only on
    import. A wildcard played after onboarding would stay invisible.
    """
    profile = conn.execute(
        "select fpl_entry_id, weights from public.profiles where id = %s",
        [user_id],
    ).fetchone()
    if profile is None or not profile["fpl_entry_id"]:
        return None
    latest = chat_repo.latest_snapshot(conn, user_id)
    stored_event = int(latest["event"]) if latest else None
    if not snapshot_lags_published(stored_event, published_squad_event(conn)):
        return None
    entry_id = int(profile["fpl_entry_id"])
    try:
        async with FplClient(settings) as client:
            payload, bootstrap = await load_merged_entry(conn, client, entry_id)
    except FplNotFoundError:
        logger.warning("published squad missing for saved entry")
        return None
    overrides = latest.get("overrides") if latest and isinstance(latest.get("overrides"), dict) else None
    snapshot = my_snapshot(conn, user_id, entry_id, payload, bootstrap, overrides)
    stored = save_snapshot(conn, snapshot, user_id)
    new_id = int(stored["id"])
    previous_id = int(latest["id"]) if latest else None
    if previous_id == new_id:
        return None
    version = conn.execute("select id from data_versions order by id desc limit 1").fetchone()
    enqueue_run(
        conn,
        user_id=user_id,
        entry_id=entry_id,
        snapshot_id=new_id,
        trigger="data_refresh",
        weights=profile["weights"] or DEFAULT_WEIGHTS,
        data_version=int(version["id"]) if version else None,
    )
    logger.info("published squad snapshot %s replaced %s", new_id, previous_id)
    return new_id


def snapshot_from_cache(
    payload: dict[str, Any],
    bootstrap: BootstrapStatic,
    season_id: str,
    overrides: dict[str, Any] | None = None,
    current: CurrentTeam | None = None,
) -> TeamSnapshot:
    players = {el.id: el for el in bootstrap.elements}
    merged = merged_from_payloads(
        Entry.model_validate(payload["entry"]),
        PicksPayload.model_validate(payload["picks"]),
        EntryHistory.model_validate(payload["history"]),
        [TransferRow.model_validate(t) for t in payload.get("transfers") or []],
    )
    return build_snapshot(
        merged=merged,
        players=players,
        chip_windows=bootstrap.chips,
        season_id=season_id,
        max_extra_free_transfers=bootstrap.game_settings.max_extra_free_transfers,
        overrides=overrides,
        current=current,
    )


def my_snapshot(
    conn: Connection,
    user_id: Any,
    entry_id: int,
    payload: dict[str, Any],
    bootstrap: BootstrapStatic,
    overrides: dict[str, Any] | None = None,
) -> TeamSnapshot:
    """The user's own team: the current lineup they saved, or the published one without it."""
    plain = {key: value for key, value in (overrides or {}).items() if key != CURRENT_TEAM_KEY}
    current = get_current_team(conn, user_id, entry_id)
    return snapshot_from_cache(payload, bootstrap, current_season_id(conn), plain or None, current)


def public_team_view(
    snapshot: TeamSnapshot,
    *,
    squad_score: float = 0.0,
    squad_score_reason: str = "",
    squad_score_notes: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    return {
        "entry_id": snapshot.entry_id,
        "name": snapshot.name,
        "manager": snapshot.manager,
        "overall_rank": snapshot.overall_rank,
        "event": snapshot.event,
        "picks": snapshot.picks,
        "squad_players": snapshot.squad_players,
        "bank": snapshot.bank,
        "team_value": snapshot.team_value,
        "free_transfers": snapshot.free_transfers,
        "selling_prices": snapshot.selling_prices,
        "chips_available": snapshot.chips_available,
        "chips_used": snapshot.chips_used,
        "active_chip": snapshot.active_chip,
        "flags": snapshot.flags,
        "estimated": True,
        "caveat": "Transfers already made for the next gameweek are hidden until the deadline.",
        "lineup_source": lineup_source(snapshot),
        "squad_score": squad_score,
        "squad_score_reason": squad_score_reason,
        "squad_score_notes": squad_score_notes or {"added": [], "short_of_10": []},
    }


def lineup_source(snapshot: TeamSnapshot) -> str:
    """`published` at the last deadline, `fpl` sent from the manager's FPL page, or `manual`."""
    marker = (snapshot.overrides or {}).get(CURRENT_TEAM_KEY)
    return str(marker["source"]) if marker else "published"


def next_ratings(conn: Connection, season_id: str | None = None) -> ModelData:
    """The ratings for the gameweeks ahead."""
    season = season_id or current_season_id(conn)
    return current_model_data(conn, season, next_gw=stats_repo.next_gw_id(conn, season))


def scouting_book(
    conn: Connection, options: Sequence[PlayerOpt], *, season_id: str | None = None
) -> CaseBook:
    """Every player as a manager would judge them. `book.options` carries the ratings behind it."""
    if not options:
        return CaseBook.empty()
    data = next_ratings(conn, season_id)
    return CaseBook.of(data, rate_options(data, options))


def squad_book(conn: Connection, snapshot: TeamSnapshot) -> CaseBook:
    projections = project_players(conn, horizon=1, season_id=snapshot.season_id or None)
    options = [option for option in to_squad_options(projections, snapshot) if option.in_squad]
    return scouting_book(conn, options, season_id=snapshot.season_id or None)


def compute_squad_score(conn: Connection, snapshot: TeamSnapshot, book: CaseBook | None = None) -> SquadScore:
    xi_ids = xi_element_ids(snapshot.squad_players or snapshot.picks)
    return score_starting_xi(xi_ids, squad_book(conn, snapshot) if book is None else book)


def team_short_names(conn: Connection) -> dict[int, str]:
    season = current_season_id(conn)
    rows = conn.execute("select id, short_name from teams where season_id = %s", [season])
    return {int(row["id"]): str(row["short_name"]) for row in rows}


def with_pitch_details(
    players: list[dict[str, Any]],
    team_names: dict[int, str],
    fixtures_by_team: dict[int, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    detailed: list[dict[str, Any]] = []
    for player in players:
        team_id = int(player["team_id"])
        detailed.append(
            {
                **player,
                "team_short": team_names.get(team_id, ""),
                "fixtures": fixtures_by_team.get(team_id, []),
            }
        )
    return detailed


def _finish_public_team(
    conn: Connection,
    snapshot: TeamSnapshot,
    scored: SquadScore,
    team_names: dict[int, str] | None,
    book: CaseBook,
) -> dict[str, Any]:
    view = public_team_view(
        snapshot,
        squad_score=scored.value,
        squad_score_reason=scored.reason,
        squad_score_notes=scored.notes.payload(),
    )
    names = team_names if team_names is not None else team_short_names(conn)
    view["squad_players"] = [
        {**player, **(book[int(player["element"])].verdict() if int(player["element"]) in book else {})}
        for player in with_pitch_details(view["squad_players"], names, stats_repo.next_event_fixtures(conn))
    ]
    squad_ids = {int(player["element"]) for player in snapshot.squad_players}
    rows = apply_live_flags(stats_repo.current_player_rows(conn), view["squad_players"])
    recent = {int(row["id"]): row for row in stats_repo.recent_aggregates(conn)}
    gameweeks, fixtures = stats_repo.upcoming_fixtures_by_team(conn)
    attention = squad_attention(
        rows, squad_ids, recent=recent, gameweeks=gameweeks, fixtures_by_team=fixtures
    )
    view["sort_out"] = attention["sort_out"]
    view["leave_alone"] = attention["leave_alone"]
    return view


def public_team_payload(
    conn: Connection,
    snapshot: TeamSnapshot,
    *,
    team_names: dict[int, str] | None = None,
) -> dict[str, Any]:
    book = squad_book(conn, snapshot)
    return _finish_public_team(conn, snapshot, compute_squad_score(conn, snapshot, book), team_names, book)


@dataclass(frozen=True)
class _PublicTeam:
    snapshot: TeamSnapshot
    book: CaseBook
    scored: SquadScore
    ask_model: bool


def _score_public_team(
    conn: Connection,
    payload: dict[str, Any],
    bootstrap: BootstrapStatic,
    settings: Settings,
    user_id: Any = None,
) -> _PublicTeam:
    """Score the squad, reusing its stored OpenRouter sentence. A new squad asks again."""
    if user_id is None:
        snapshot = snapshot_from_cache(payload, bootstrap, current_season_id(conn))
    else:
        snapshot = my_snapshot(conn, user_id, int(payload["entry"]["id"]), payload, bootstrap)
    book = squad_book(conn, snapshot)
    scored = compute_squad_score(conn, snapshot, book)
    if lineup_source(snapshot) != "published":
        # Stored sentences are shared with everyone who views this squad, and a manager can send any lineup.
        return _PublicTeam(snapshot, book, scored, ask_model=False)
    stored = get_squad_score_reason(conn, squad_team_hash(snapshot.squad_players))
    if stored:
        return _PublicTeam(snapshot, book, replace(scored, reason=stored), ask_model=False)
    allowed = bool(settings.llm_api_key and settings.llm_model) and try_llm_cap(
        conn, settings.llm_daily_call_cap
    )
    conn.commit()
    return _PublicTeam(snapshot, book, scored, ask_model=allowed)


def _store_score_reason(conn: Connection, team_hash: str, reason: str) -> None:
    save_squad_score_reason(conn, team_hash, reason)
    conn.commit()


async def public_team_with_reason(
    db: ShortDb,
    payload: dict[str, Any],
    bootstrap: BootstrapStatic,
    settings: Settings,
    user_id: Any = None,
) -> dict[str, Any]:
    """The team report. With `user_id`, that user's own team, including a lineup FPL has not published."""
    team = await db.run(_score_public_team, payload, bootstrap, settings, user_id)
    scored = team.scored
    if team.ask_model:
        written = await request_squad_score_reason(scored, settings=settings)
        if written:
            await db.run(_store_score_reason, squad_team_hash(team.snapshot.squad_players), written)
            scored = replace(scored, reason=written)
    team_names = {club.id: club.short_name for club in bootstrap.teams}
    return await db.run(_finish_public_team, team.snapshot, scored, team_names, team.book)


def build_horizon_plan(
    conn: Connection,
    snapshot: TeamSnapshot,
    *,
    weights: dict[str, float],
    horizon: int,
    max_hits: int | None = None,
    lock_ids: list[int] | None = None,
    exclude_ids: list[int] | None = None,
) -> dict[str, Any] | None:
    players = horizon_options(
        conn, snapshot, weights=weights, horizon=horizon, lock_ids=lock_ids, exclude_ids=exclude_ids
    )
    return solve_horizon_plan(
        players, snapshot, horizon=horizon, max_hits=max_hits, lock_ids=lock_ids, exclude_ids=exclude_ids
    )


def horizon_options(
    conn: Connection,
    snapshot: TeamSnapshot,
    *,
    weights: dict[str, float],
    horizon: int,
    lock_ids: list[int] | None = None,
    exclude_ids: list[int] | None = None,
) -> list[PlayerOpt]:
    projections = project_players(
        conn,
        weights=weights,
        horizon=horizon,
        season_id=snapshot.season_id or None,
    )
    return to_squad_options(
        projections,
        snapshot,
        lock_ids=lock_ids,
        exclude_ids=exclude_ids,
    )


def solve_horizon_plan(
    players: list[PlayerOpt],
    snapshot: TeamSnapshot,
    *,
    horizon: int,
    max_hits: int | None = None,
    lock_ids: list[int] | None = None,
    exclude_ids: list[int] | None = None,
) -> dict[str, Any] | None:
    if not players:
        return None
    unlimited = (snapshot.active_chip or "") in {"wildcard", "freehit"}
    solved = optimise_horizon(
        players,
        bank=snapshot.bank,
        free_transfers=snapshot.free_transfers,
        horizon=horizon,
        max_hits=max_hits,
        lock_ids=lock_ids or [],
        exclude_ids=exclude_ids or [],
        unlimited_transfers=unlimited,
    )
    plan = suggestion_from_opt(solved, snapshot)
    plan["explanation"] = TemplateExplainer().explain(plan)
    plan["explanation_source"] = "template"
    return plan


async def suggest_plan(
    db: ShortDb,
    payload: dict[str, Any],
    bootstrap: BootstrapStatic,
    overrides: dict[str, Any] | None,
    *,
    weights: dict[str, float],
    horizon: int,
    max_hits: int | None,
    lock_ids: list[int],
    exclude_ids: list[int],
    user_id: Any = None,
) -> dict[str, Any] | None:
    """`build_horizon_plan` for a route: no connection held for the solve, and the solve off the loop."""

    def load(conn: Connection) -> tuple[TeamSnapshot, list[PlayerOpt]]:
        if user_id is None:
            snapshot = snapshot_from_cache(payload, bootstrap, current_season_id(conn), overrides)
        else:
            entry_id = int(payload["entry"]["id"])
            snapshot = my_snapshot(conn, user_id, entry_id, payload, bootstrap, overrides)
        options = horizon_options(
            conn, snapshot, weights=weights, horizon=horizon, lock_ids=lock_ids, exclude_ids=exclude_ids
        )
        return snapshot, options

    snapshot, players = await db.run(load)
    return await run_solver(
        solve_horizon_plan,
        players,
        snapshot,
        horizon=horizon,
        max_hits=max_hits,
        lock_ids=lock_ids,
        exclude_ids=exclude_ids,
    )


def meta_payload(conn: Connection) -> dict[str, Any]:
    season = conn.execute("select id from seasons where is_current = true").fetchone()
    season_id = str(season["id"]) if season else None
    current = stats_repo.started_gameweek(conn, season_id) if season_id else None
    nxt = stats_repo.upcoming_gameweek(conn, season_id) if season_id else None
    version = conn.execute("select id from data_versions order by id desc limit 1").fetchone()
    settings_row = conn.execute(
        "select squad_select, squad_min_play, squad_max_play, short_name from positions order by id"
    ).fetchall()
    ingest = conn.execute(
        "select job, finished_at, ok from ingest_runs where ok = true order by finished_at desc limit 1"
    ).fetchone()
    return {
        "season_id": season["id"] if season else None,
        "current_event": current,
        "next_event": nxt,
        "data_version": version["id"] if version else None,
        "default_weights": DEFAULT_WEIGHTS,
        "metric_labels": METRIC_LABELS,
        "metric_descriptions": METRIC_DESCRIPTIONS,
        "positions": [dict(r) for r in settings_row],
        "last_ingest": dict(ingest) if ingest else None,
    }


def _next_fixture(data: ModelData, team_id: int) -> str:
    """The next gameweek's match, such as "SUN (H)"."""
    matches = data.fixtures.get((team_id, data.gameweeks[0]), ())
    return " + ".join(f"{data.clubs[club].short} ({'H' if at_home else 'A'})" for club, at_home, _ in matches)


def _ranked_dict(player: PlayerProjection, data: ModelData, *, rank: int) -> dict[str, Any]:
    marked = mark(player.position_id, player.proj / max(len(player.by_gw), 1))
    can_play = any(week.fixture_count and week.availability > 0 for week in player.by_gw)
    return {
        "id": player.id,
        "web_name": player.web_name,
        "team_id": player.team_id,
        "team_short": player.team_short,
        "position_id": player.position_id,
        "now_cost": player.now_cost,
        "selected_by_percent": player.selected_by_percent,
        "status": player.status,
        "news": player.news,
        "chance_of_playing_next_round": player.chance_of_playing_next_round,
        "first_name": player.first_name,
        "second_name": player.second_name,
        "form": player.form,
        "scores": dict(player.by_gw[0].scores) if player.by_gw else {},
        "by_gw": [
            {
                "gw": gw.gw,
                "fixture_count": gw.fixture_count,
                "form": round(gw.scores.get("form", 0.0), 3),
                "fixture": round(gw.scores.get("fixture", 0.0), 3),
                "xgi": round(gw.scores.get("xgi", 0.0), 3),
                "minutes": round(gw.scores.get("minutes", 0.0), 3),
            }
            for gw in player.by_gw
        ],
        "tier": tier(marked) if can_play else OUT,
        "mark": round(marked, 1),
        "fixture": _next_fixture(data, player.team_id),
        "rank": rank,
    }


def ranked_players(
    conn: Connection,
    *,
    weights: dict[str, float],
    position: int | None = None,
    team: int | None = None,
    max_cost: int | None = None,
    horizon: int = 1,
    season_id: str | None = None,
) -> list[dict[str, Any]]:
    """Players best first over the horizon, with a tier and a mark for the average week in it."""
    projections = project_players(
        conn,
        weights=weights,
        position=position,
        team=team,
        max_cost=max_cost,
        horizon=horizon,
        season_id=season_id,
    )
    if not projections:
        return []
    data = next_ratings(conn, season_id)
    rated = rate_projections(data, projections)
    return [_ranked_dict(player, data, rank=i) for i, player in enumerate(rated, start=1)]


def player_detail(conn: Connection, player_id: int) -> dict[str, Any] | None:
    season = current_season_id(conn)
    player = conn.execute(
        """
        select p.*, t.short_name as team_short, t.name as team_name
          from players p join teams t on t.season_id = p.season_id and t.id = p.team_id
         where p.season_id = %s and p.id = %s
        """,
        [season, player_id],
    ).fetchone()
    if player is None:
        return None
    metrics = list(
        conn.execute(
            """
            select * from player_metrics
             where season_id = %s and player_id = %s and horizon = 1
             order by computed_for_gw
            """,
            [season, player_id],
        )
    )
    history = list(
        conn.execute(
            """
            select round, minutes, total_points, expected_goals, expected_assists, was_home, opponent_team
              from player_gameweek_stats
             where season_id = %s and player_id = %s
             order by round desc limit 8
            """,
            [season, player_id],
        )
    )
    return {
        "player": strip_forecasts(dict(player)),
        "metrics": [strip_forecasts(dict(row)) for row in metrics],
        "history": [dict(row) for row in history],
    }


def suggestion_from_opt(solved: dict[str, Any], snapshot: TeamSnapshot) -> dict[str, Any]:
    best = solved["best"]
    roll = solved["roll"]
    transfers = [
        {
            "out": m.out_id,
            "in": m.in_id,
            "out_name": m.out_name,
            "in_name": m.in_name,
            "cost_delta": m.cost_delta,
            "metric_deltas": m.metric_deltas,
        }
        for m in best.moves
    ]
    return {
        "horizon": solved["settings"].n,
        "transfers": transfers,
        "hits": best.hits,
        "gain_vs_roll": round(best.objective - (roll.objective if roll else 0), 2),
        "roll_alternative": {
            "hits": roll.hits,
            "gain_vs_roll": 0,
            "transfers": [],
        } if roll else None,
        "xi": [{"id": pid} for pid in best.xi_ids],
        "bench": [{"id": pid} for pid in best.bench_ids],
        "captain": {"id": best.captain_id},
        "vice": {"id": best.vice_id},
        "chips": [],
        "flags": snapshot.flags,
        "reason_codes": ["ROLL_PREFERRED"] if not transfers else ["CAPTAIN_MARGIN"],
        "bank_after": best.bank_after,
        "headline": roll_headline(snapshot.free_transfers) if not transfers else ", ".join(
            f"Sell {t['out_name']}, buy {t['in_name']}" for t in transfers
        ),
        "explanation": None,
        "explanation_source": "template",
    }


def market_payload(conn: Connection, live: Mapping[int, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Transfers and price pressure. `live` holds newer prices and transfer counts by player id."""
    players = stats_repo.current_player_rows(conn)
    for player in players:
        player.update((live or {}).get(int(player["id"]), {}))
    _today, yesterday = stats_repo.snapshot_transfer_rows(conn)
    for player in players:
        prev = yesterday.get(int(player["id"]))
        if prev:
            player["daily_change"] = int(player["now_cost"]) - int(prev["now_cost"])
    transfers = top_transfers(players)
    movers = price_movers(players)
    managers = stats_repo.total_players(conn)
    pressure = price_pressure(players, managers) if managers else {"likely_to_rise": [], "likely_to_fall": []}
    return {
        **transfers,
        **movers,
        "movers_24h": movers_24h(players, yesterday),
        **pressure,
        "total_players": managers,
        "caveat": PRICE_PRESSURE_CAVEAT,
    }


def insights_payload(
    conn: Connection, *, weights: dict[str, float], position: int | None = None
) -> dict[str, Any]:
    players = stats_repo.current_player_rows(conn, position=position)
    recent_rows = stats_repo.recent_aggregates(conn, position=position)
    recent = {int(row["id"]): row for row in recent_rows}
    ranked = ranked_players(conn, weights=weights, position=position, horizon=3)
    gameweeks, fixtures = stats_repo.upcoming_fixtures_by_team(conn)
    runs = fixture_runs(players, recent=recent, gameweeks=gameweeks, fixtures_by_team=fixtures)
    return {
        "in_form": in_form(recent_rows),
        "easy_runs": runs["easy"],
        "hard_runs": runs["hard"],
        "differentials": differentials(ranked),
        "defensive": defensive_leaders(recent_rows),
        "bonus": bonus_leaders(players),
        "set_pieces": set_piece_takers(players) if position is None else [],
    }


def squad_stats_payload(conn: Connection, snapshot: dict[str, Any], weights: dict[str, float]) -> dict[str, Any]:
    picks = list(snapshot.get("picks") or [])
    squad_ids = {int(p["element"]) for p in picks}
    starter_ids = {int(p["element"]) for p in picks if int(p.get("position") or 0) <= 11}
    ranked_h3 = ranked_players(conn, weights=weights, horizon=3)
    projected_squad = [player for player in project_players(conn, horizon=1) if player.id in squad_ids]
    by_id = {player.id: player for player in projected_squad}
    book = scouting_book(conn, [as_option(player) for player in projected_squad])
    fallback_players = (
        {}
        if ranked_h3
        else {int(player["id"]): player for player in stats_repo.current_player_rows(conn)}
    )
    fixtures = stats_repo.next_event_fixtures(conn)
    starters: list[dict[str, Any]] = []
    squad_rows: list[dict[str, Any]] = []
    for pick in picks:
        pid = int(pick["element"])
        projected = by_id.get(pid)
        if projected is not None:
            rec = {
                "id": pid,
                "web_name": projected.web_name,
                "team_short": projected.team_short,
                "team_id": projected.team_id,
                "position_id": projected.position_id,
                "now_cost": projected.now_cost,
                "selected_by_percent": projected.selected_by_percent,
                "status": projected.status,
                "chance_of_playing_next_round": projected.chance_of_playing_next_round,
                "tier": book[pid].tier(),
                "mark": round(book[pid].mark(), 1),
                "armband": book.options[pid].armband[0],
                "is_captain": bool(pick.get("is_captain")),
                "is_vice_captain": bool(pick.get("is_vice_captain")),
                "fixtures": fixtures.get(projected.team_id, []),
            }
        else:
            player = fallback_players.get(pid)
            if player is None:
                continue
            rec = {
                "id": pid,
                "web_name": player["web_name"],
                "team_short": player["team_short"],
                "team_id": int(player["team_id"]),
                "position_id": int(player["position_id"]),
                "now_cost": int(player["now_cost"]),
                "selected_by_percent": float(player["selected_by_percent"]),
                "status": player["status"],
                "chance_of_playing_next_round": player["chance_of_playing_next_round"],
                "tier": OUT,
                "mark": 0.0,
                "armband": 0.0,
                "is_captain": bool(pick.get("is_captain")),
                "is_vice_captain": bool(pick.get("is_vice_captain")),
                "fixtures": fixtures.get(int(player["team_id"]), []),
            }
        squad_rows.append(rec)
        if pid in starter_ids:
            starters.append(rec)
    crowd = stats_repo.latest_crowd_captain(conn)
    crowd_view = None
    if crowd:
        crowd_view = {
            "event": int(crowd["event"]),
            "id": int(crowd["most_captained"]),
            "web_name": crowd["web_name"],
            "team_short": crowd["team_short"],
            "event_points": int(crowd["event_points"] or 0),
        }
    return {
        "captaincy": captaincy_board(starters, crowd_view),
        "template_threats": template_threats(ranked_h3, squad_ids),
        "differentials": squad_differentials(ranked_h3, squad_ids),
        "ownership": ownership_profile(squad_rows, starter_ids),
    }


def season_stats_payload(
    history: EntryHistory,
    gameweeks: list[dict[str, Any]],
    picks_by_event: dict[int, dict[str, Any]],
    points: dict[tuple[int, int], int],
    names: dict[int, str],
) -> dict[str, Any]:
    gw_map = {int(g["id"]): g for g in gameweeks}
    most_captained = {int(g["id"]): (int(g["most_captained"]) if g.get("most_captained") else None) for g in gameweeks}
    rows = season_rows(history.current, gw_map, history.chips)
    returns = captain_returns(history.current, picks_by_event, points, names, most_captained)
    return {"rows": rows, "summary": season_summary(rows), "captain_returns": returns}


def _squad_opts(conn: Connection, snapshot: TeamSnapshot, weights: dict[str, float]) -> list[PlayerOpt]:
    projections = project_players(
        conn,
        weights=weights,
        horizon=1,
        season_id=snapshot.season_id or None,
    )
    loaded = {player.id: player for player in to_squad_options(projections, snapshot)}
    opts: list[PlayerOpt] = []
    for player in snapshot.squad_players:
        element = int(player["element"])
        existing = loaded.get(element)
        if existing is not None:
            opts.append(replace(existing, in_squad=True, can_in=False, locked=True))
            continue
        opts.append(
            PlayerOpt(
                id=element,
                web_name=str(player.get("web_name") or ""),
                team_id=int(player["team_id"]),
                position_id=int(player["position_id"]),
                cost=int(player.get("now_cost") or 0),
                sell=int(player.get("now_cost") or 0),
                in_squad=True,
                can_in=False,
                locked=True,
                proj=(0.0,),
                scores_gw1={},
            )
        )
    return opts


def _saved_team(conn: Connection, user_id: Any) -> tuple[int, dict[str, float]]:
    profile = conn.execute(
        "select fpl_entry_id, weights from public.profiles where id = %s",
        [user_id],
    ).fetchone()
    if not profile or not profile["fpl_entry_id"]:
        raise HTTPException(status_code=400, detail="no team saved")
    return int(profile["fpl_entry_id"]), profile["weights"] or DEFAULT_WEIGHTS


@dataclass(frozen=True)
class _SquadJob:
    """What a suggestion is worked out from, read in one go so no connection is held for the work."""

    snapshot: TeamSnapshot
    opts: list[PlayerOpt]
    data: ModelData
    gameweek: int
    squad_hash: str
    inputs: str


def _prepare_lineup(
    conn: Connection,
    user_id: Any,
    entry_id: int,
    weights: dict[str, float],
    payload: dict[str, Any],
    bootstrap: BootstrapStatic,
) -> dict[str, Any] | _SquadJob:
    """The stored lineup when nothing behind it has changed, or what is needed to pick one."""
    snapshot = my_snapshot(conn, user_id, entry_id, payload, bootstrap)
    opts = _squad_opts(conn, snapshot, weights)
    if len(opts) != 15:
        raise HTTPException(status_code=422, detail="squad is incomplete")
    data = next_ratings(conn, snapshot.season_id)
    opts = rate_options(data, opts)
    squad_hash = lineup_cache_hash([player.id for player in opts], weights)
    gameweek = stats_repo.next_gw_id(conn, snapshot.season_id)
    placed = [
        [player["element"], player.get("squad_position"), player.get("is_captain"), player.get("is_vice_captain")]
        for player in snapshot.squad_players
    ]
    inputs = inputs_hash(opts, gameweek, placed)
    stored = get_suggested_lineup(conn, user_id, entry_id, gameweek, squad_hash)
    if stored is not None and stored_is_current(stored, inputs):
        return stored
    return _SquadJob(snapshot, opts, data, gameweek, squad_hash, inputs)


async def build_suggested_xi(db: ShortDb, settings: Settings, user_id: Any) -> dict[str, Any]:
    """Line up the signed-in squad for the next gameweek, and explain it.

    The ratings decide. A stored row is returned until a rating, an injury flag or the
    manager's own lineup changes.
    """
    entry_id, weights = await db.run(_saved_team, user_id)
    payload, bootstrap = await fetch_entry_or_404(db, settings, entry_id)
    job = await db.run(_prepare_lineup, user_id, entry_id, weights, payload, bootstrap)
    if isinstance(job, dict):
        return job
    try:
        lineup = await run_solver(
            advise_lineup, job.opts, job.snapshot.squad_players, CaseBook.of(job.data, job.opts)
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="could not build a lineup") from exc
    stored = {**lineup, "inputs": job.inputs}

    def save(conn: Connection) -> None:
        save_suggested_lineup(
            conn,
            user_id=user_id,
            entry_id=entry_id,
            gameweek=job.gameweek,
            squad_hash=job.squad_hash,
            lineup=stored,
        )
        conn.commit()

    await db.run(save)
    return stored


def _transfer_opts(conn: Connection, snapshot: TeamSnapshot, weights: dict[str, float]) -> list[PlayerOpt]:
    projections = project_players(
        conn,
        weights=weights,
        horizon=PLAN_HORIZON,
        season_id=snapshot.season_id or None,
    )
    return to_squad_options(projections, snapshot)


def _prepare_transfers(
    conn: Connection,
    user_id: Any,
    entry_id: int,
    weights: dict[str, float],
    payload: dict[str, Any],
    bootstrap: BootstrapStatic,
) -> dict[str, Any] | _SquadJob:
    """The stored advice when nothing behind it has changed, or what is needed to work it out."""
    snapshot = my_snapshot(conn, user_id, entry_id, payload, bootstrap)
    if len(snapshot.squad_players) != 15:
        raise HTTPException(status_code=422, detail="squad is incomplete")
    opts = _transfer_opts(conn, snapshot, weights)
    if not opts:
        raise HTTPException(status_code=503, detail="metrics not ready")
    data = next_ratings(conn, snapshot.season_id)
    opts = rate_options(data, opts)
    squad_hash = transfer_cache_hash(
        [int(player["element"]) for player in snapshot.squad_players],
        weights,
        int(snapshot.free_transfers),
        int(snapshot.bank),
        snapshot.selling_prices,
    )
    gameweek = stats_repo.next_gw_id(conn, snapshot.season_id)
    inputs = inputs_hash(opts, gameweek)
    stored = get_suggested_transfers(conn, user_id, entry_id, gameweek, squad_hash)
    if stored is not None and stored_is_current(stored, inputs):
        return stored
    return _SquadJob(snapshot, opts, data, gameweek, squad_hash, inputs)


async def build_suggested_transfers(db: ShortDb, settings: Settings, user_id: Any) -> dict[str, Any]:
    """Suggest a roll or free transfers for the signed-in squad, and explain each option.

    A stored row is returned until a rating, a price or an injury flag changes.
    """
    entry_id, weights = await db.run(_saved_team, user_id)
    payload, bootstrap = await fetch_entry_or_404(db, settings, entry_id)
    job = await db.run(_prepare_transfers, user_id, entry_id, weights, payload, bootstrap)
    if isinstance(job, dict):
        return job
    try:
        advice = await run_solver(
            advise_transfers,
            job.opts,
            bank=int(job.snapshot.bank),
            free_transfers=int(job.snapshot.free_transfers),
            book=CaseBook.of(job.data, job.opts),
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="could not build a transfer") from exc
    stored = {**advice, "inputs": job.inputs}

    def save(conn: Connection) -> None:
        save_suggested_transfers(
            conn,
            user_id=user_id,
            entry_id=entry_id,
            gameweek=job.gameweek,
            squad_hash=job.squad_hash,
            advice=stored,
        )
        conn.commit()

    await db.run(save)
    return stored
