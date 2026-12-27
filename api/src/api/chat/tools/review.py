"""One-call squad review. Lists stay short so the answer does not need more tools."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from api.chat.tools.common import NoArgs, ok
from api.chat.tools.judging import GRADE_NOTE, PROSE_KEYS, Judged, evidence, judge
from api.chat.tools.lineup import lineup_payload
from api.chat.tools.reading import lookup_as_of, matches_by_team, no_team, user_snapshot
from api.services import compute_squad_score, squad_stats_payload
from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import fixtures_for, next_gw_id
from fplcore.projections import SquadOption
from fplcore.team_import import TeamSnapshot

# A grade this low is something wrong with the player this week.
POOR_GRADE = 2
SHOWN_WEAK = 3


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del args
    snapshot = user_snapshot(ctx, conn)
    if snapshot is None:
        return no_team()
    score = compute_squad_score(conn, snapshot)
    stats = squad_stats_payload(conn, {"picks": snapshot.picks}, ctx.weights or DEFAULT_WEIGHTS)
    judged = judge(ctx, conn, snapshot, weeks=3)
    lineup = lineup_payload(ctx, conn)
    return ok(
        {
            "squad_score": score.value,
            "flags": list(snapshot.flags)[:3],
            "exposure": _exposure(conn, snapshot, judged.options) if judged else [],
            "weakest_starters": _weakest(snapshot, judged) if judged else [],
            "bench_changes": lineup["changes"][:3] if isinstance(lineup, dict) else [],
            "popular_players_missing": _threats(stats.get("template_threats")),
        },
        as_of=lookup_as_of(conn),
        data_version=ctx.data_version,
        notes=[
            "Squad score uses the same 0-10 scale as the dashboard.",
            "weakest_starters lists what counts against each one. Check the bench and scout_targets before selling.",
            GRADE_NOTE,
        ],
    )


def _weakest(snapshot: TeamSnapshot, judged: Judged) -> list[dict[str, Any]]:
    """The starters with the most against them, and what it is. Each is marked against his own position."""
    starters = [
        judged.case(int(pick["element"]))
        for pick in snapshot.picks
        if int(pick.get("position") or 99) <= 11 and int(pick["element"]) in judged.options
    ]
    starters.sort(key=lambda case: sum(case.mark(week) for week in range(len(case.weeks))))
    found = []
    for case in starters:
        against = [item for item in evidence(case) if item["grade"] <= POOR_GRADE]
        if against:
            found.append(
                {
                    "id": case.id,
                    "name": case.name,
                    "tiers_next3": [case.tier(week) for week in range(len(case.weeks))],
                    "against_him": against,
                }
            )
    return found[:SHOWN_WEAK]


def _exposure(conn: Any, snapshot: TeamSnapshot, by_id: dict[int, SquadOption]) -> list[dict[str, Any]]:
    try:
        season = snapshot.season_id or current_season_id(conn)
        start = next_gw_id(conn, season)
    except RuntimeError:
        return []
    window = [start, start + 1, start + 2]
    fixtures = matches_by_team(fixtures_for(conn, season, window))
    starter_teams = [
        by_id[int(pick["element"])].team_id
        for pick in snapshot.picks
        if int(pick.get("position") or 99) <= 11 and int(pick["element"]) in by_id
    ]
    counts: list[dict[str, Any]] = []
    for gw in window:
        blanking = 0
        doubling = 0
        for team_id in starter_teams:
            played = len(fixtures.get(team_id, {}).get(gw, []))
            if played == 0:
                blanking += 1
            elif played > 1:
                doubling += 1
        counts.append({"gw": gw, "blanking": blanking, "doubling": doubling})
    return counts


def _threats(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    threats: list[dict[str, Any]] = []
    for item in raw[:3]:
        if not isinstance(item, dict):
            continue
        threats.append(
            {
                "id": item.get("id"),
                "name": item.get("web_name"),
                "own": item.get("selected_by_percent"),
            }
        )
    return threats


review_my_squad = BoundTool(
    name="review_my_squad",
    description=(
        "Squad score, flags, blank and double exposure, the weakest starters with what counts against them, bench "
        "changes and popular players missing."
    ),
    args_model=NoArgs,
    handler=_run,
    timeout_s=15.0,
    long_text_keys=PROSE_KEYS,
    result_token_cap=3500,
)
