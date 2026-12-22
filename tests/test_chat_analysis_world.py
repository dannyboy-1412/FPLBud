"""The analysis tools on the frozen chat world, with two earlier-season meetings added."""

from typing import Any

import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import ENTRY_ID, FROZEN_NOW, SEASON, USER_ID

from api.chat.tools.analysis import AnalysePlayerArgs, analyse_player
from api.chat.tools.head_to_head import HeadToHeadArgs, get_head_to_head
from api.chat.tools.leaders import LeadersArgs, rank_players
from api.chat.tools.team_stats import MatchupArgs, TeamStatsArgs, analyse_matchup, get_team_stats
from fplcore.archive import PastSeason
from fplcore.chat.registry import strict_schema
from fplcore.chat.types import ToolContext
from fplcore.db.history_repo import loaded_past_seasons, replace_past_season

ISAK, ISAK_CODE, NEW, LIV, SOU = 15, 1015, 115, 112, 999


def _ctx() -> ToolContext:
    return ToolContext(
        user_id=USER_ID,
        entry_id=ENTRY_ID,
        season_id=SEASON,
        weights={},
        snapshot_id=1,
        data_version=1,
        now=FROZEN_NOW,
        has_team=True,
    )


def _past() -> PastSeason:
    def match(fixture_id: int, rnd: int, opponent: int, home: bool, pts: int, goals: int) -> dict[str, Any]:
        return {
            "season_id": "2025/26", "player_code": ISAK_CODE, "fixture_id": fixture_id, "round": rnd,
            "position_id": 4, "team_code": NEW, "opponent_code": opponent, "was_home": home,
            "minutes": 90, "starts": 1, "total_points": pts, "goals_scored": goals, "assists": 0,
            "clean_sheets": 0, "goals_conceded": 1, "bonus": 0, "saves": 0,
            "defensive_contribution": 3, "expected_goals": 0.9, "expected_assists": 0.1, "value": 95,
        }

    return PastSeason(
        season_id="2025/26",
        teams=[
            {"season_id": "2025/26", "team_id": 1, "code": NEW, "name": "Newcastle", "short_name": "NEW"},
            {"season_id": "2025/26", "team_id": 2, "code": LIV, "name": "Liverpool", "short_name": "LIV"},
            {"season_id": "2025/26", "team_id": 3, "code": SOU, "name": "Southampton", "short_name": "SOU"},
        ],
        fixtures=[
            {"season_id": "2025/26", "id": 50, "event": 4, "kickoff_time": "2025-09-13T14:00:00Z",
             "home_code": NEW, "away_code": LIV, "home_score": 3, "away_score": 1,
             "home_difficulty": 4, "away_difficulty": 3},
            {"season_id": "2025/26", "id": 60, "event": 20, "kickoff_time": "2026-01-03T14:00:00Z",
             "home_code": LIV, "away_code": NEW, "home_score": 2, "away_score": 2,
             "home_difficulty": 3, "away_difficulty": 4},
            {"season_id": "2025/26", "id": 70, "event": 22, "kickoff_time": "2026-01-17T14:00:00Z",
             "home_code": SOU, "away_code": NEW, "home_score": 0, "away_score": 1,
             "home_difficulty": 3, "away_difficulty": 2},
        ],
        matches=[match(50, 4, LIV, True, 13, 2), match(60, 20, LIV, False, 6, 1), match(70, 22, SOU, False, 6, 1)],
    )


@pytest.mark.db
def test_analysis_tools_read_this_season_and_the_archive() -> None:
    url = load_world()
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        replace_past_season(conn, _past())
        replace_past_season(conn, _past())
        assert loaded_past_seasons(conn) == {"2025/26"}
        ctx = _ctx()
        report = analyse_player.handler(ctx, AnalysePlayerArgs(player_id=ISAK), conn)
        h2h = get_head_to_head.handler(ctx, HeadToHeadArgs(opponent="Liverpool", player_id=ISAK), conn)
        relegated = get_head_to_head.handler(ctx, HeadToHeadArgs(opponent="Southampton", player_id=ISAK), conn)
        clubs = get_head_to_head.handler(ctx, HeadToHeadArgs(opponent="LIV", team="Toon"), conn)
        table = get_team_stats.handler(ctx, TeamStatsArgs(sort="defence"), conn)
        preview = analyse_matchup.handler(ctx, MatchupArgs(team="Newcastle"), conn)
        leaders = rank_players.handler(ctx, LeadersArgs(stat="total_points", position="FWD", limit=3), conn)
        recent = rank_players.handler(ctx, LeadersArgs(stat="xgi", last_n_gws=4), conn)
        bad = rank_players.handler(ctx, LeadersArgs(stat="ownership", last_n_gws=3), conn)

    assert report.ok, report.error
    assert report.data["name"] == "Isak"
    assert report.data["season"]["points"] == 40
    assert report.data["past_seasons"][0]["season"] == "2025/26"
    assert report.data["past_seasons"][0]["points"] == 25
    assert len(report.data["fixtures"]) == 5
    assert report.data["position_ranks"]["pool"] >= 1

    assert h2h.ok, h2h.error
    assert h2h.data["versus"]["apps"] == 2
    assert h2h.data["versus"]["points"] == 19
    assert [match["score"] for match in h2h.data["matches"]] == ["2-2", "3-1"]
    assert relegated.ok and relegated.data["opponent"] == "Southampton"
    assert relegated.data["matches"][0]["score"] == "1-0"

    assert clubs.ok, clubs.error
    assert [match["season"] for match in clubs.data["matches"]] == [SEASON, "2025/26", "2025/26"]
    assert clubs.data["matches"][0]["score"] == "0-3"
    assert clubs.data["summary"]["record"] == "1-1-1"
    assert clubs.data["home_record"] == "1-0-0"

    assert table.ok and len(table.data["teams"]) == 20
    against = [row["goals_against_pg"] for row in table.data["teams"] if row["played"]]
    assert against == sorted(against)

    assert preview.ok, preview.error
    assert preview.data["sides"][0]["short"] == "NEW"
    assert preview.data["fixture"]["gw"] is not None
    assert preview.data["head_to_head"]["from_side_of"] == "NEW"

    assert leaders.ok and leaders.data["players"]
    assert {row["pos"] for row in leaders.data["players"]} == {"FWD"}
    assert recent.ok and "from_gw" in recent.data
    assert bad.ok is False and bad.error is not None and bad.error.code == "INVALID_ARGUMENT"


def test_head_to_head_needs_exactly_one_subject() -> None:
    with pytest.raises(ValueError):
        HeadToHeadArgs(opponent="LIV")
    with pytest.raises(ValueError):
        HeadToHeadArgs(opponent="LIV", player_id=1, team="NEW")
    schema = strict_schema(LeadersArgs)
    assert "xgi_per90" in schema["properties"]["stat"]["enum"]
    assert set(schema["required"]) == set(schema["properties"])


async def test_a_tool_can_carry_a_larger_result_cap() -> None:
    from datetime import UTC, datetime

    from pydantic import BaseModel, ConfigDict

    from fplcore.chat.registry import BoundTool, ToolRegistry, null_connection
    from fplcore.chat.types import ToolCall, ToolResult, TurnCounters

    class _Args(BaseModel):
        model_config = ConfigDict(extra="forbid")

    def big(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
        return ToolResult(ok=True, data={"rows": [{"n": index, "pad": "x" * 40} for index in range(60)]})

    tools = [
        BoundTool(name="small", description="d", args_model=_Args, handler=big),
        BoundTool(name="large", description="d", args_model=_Args, handler=big, result_token_cap=2500),
    ]
    registry = ToolRegistry(tools, open_conn=null_connection, result_soft_cap=500, result_hard_cap=1000)
    ctx = ToolContext(
        user_id="u", entry_id=None, season_id=SEASON, weights={}, snapshot_id=None,
        data_version=1, now=datetime(2026, 10, 25, tzinfo=UTC), has_team=False,
    )
    small = await registry.execute(ToolCall(id="1", name="small", arguments={}), ctx, {}, TurnCounters())
    large = await registry.execute(ToolCall(id="2", name="large", arguments={}), ctx, {}, TurnCounters())
    assert small.truncated
    assert not large.truncated and len(large.data["rows"]) == 60


@pytest.mark.db
def test_a_stale_plan_is_resolved_with_the_live_free_transfer_count(monkeypatch: pytest.MonkeyPatch) -> None:
    from api.chat.tools import plan as plan_module
    from api.chat.tools.plan import PlanArgs, get_plan_suggestions

    solved: list[tuple[int, int]] = []

    def fake_plan(conn: Any, snapshot: Any, *, weights: Any, horizon: int, max_hits: Any) -> dict[str, Any]:
        solved.append((horizon, snapshot.free_transfers))
        move = {"out": 13, "in": 15, "out_name": "Haaland", "in_name": "Isak", "cost_delta": -10}
        return {
            "headline": "Sell Haaland, buy Isak", "transfers": [move], "hits": 0, "gain_vs_roll": 1.2,
            "roll_alternative": {"hits": 0, "gain_vs_roll": 0, "transfers": []},
            "projected_points_by_gw": {}, "bank_after": 0, "explanation": "x",
        }

    monkeypatch.setattr(plan_module, "build_horizon_plan", fake_plan)

    url = load_world(variant="stale_data")
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        conn.execute("update team_snapshots set free_transfers = 5")
        snapshot_id = conn.execute("select id from team_snapshots order by fetched_at desc limit 1").fetchone()["id"]
        ctx = ToolContext(
            user_id=USER_ID, entry_id=ENTRY_ID, season_id=SEASON, weights={}, snapshot_id=int(snapshot_id),
            data_version=999, now=FROZEN_NOW, has_team=True,
        )
        result = get_plan_suggestions.handler(ctx, PlanArgs(), conn)
    assert result.ok, result.error
    assert result.data["source"] == "fresh"
    assert result.data["transfer_rules"]["lost_if_rolled"] is True
    assert result.data["transfer_rules"]["next_week_if_rolled"] == 5
    assert [plan["horizon"] for plan in result.data["plans"]] == [1, 3]
    assert solved == [(1, 5), (3, 5)]
    assert result.data["plans"][0]["transfers"][0]["in_name"] == "Isak"
    assert any("lost" in note for note in result.notes)


def test_roll_headline_names_the_count_and_the_cap() -> None:
    from fplcore.optimise import roll_headline

    assert roll_headline(1) == "Roll the free transfer"
    assert roll_headline(3) == "Roll 3 free transfers"
    assert "loses one" in roll_headline(5)


@pytest.mark.db
def test_scouting_tools_read_the_squad_and_the_market(monkeypatch: pytest.MonkeyPatch) -> None:
    from api.chat.tools.captain import get_captain_options
    from api.chat.tools.common import NoArgs
    from api.chat.tools.plan import EvaluateTransfersArgs, evaluate_transfers
    from api.chat.tools.scout import TargetArgs, scout_my_squad, scout_targets

    # The world is frozen in October and has projections for that gameweek only.
    monkeypatch.setattr("fplcore.projections.next_gw_id", lambda *_a, **_k: 9)
    url = load_world()
    import psycopg
    from psycopg.rows import dict_row

    # The synthetic world has only three forwards and the squad owns them all, so shop for a midfielder.
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        ctx = _ctx()
        squad = scout_my_squad.handler(ctx, NoArgs(), conn)
        assert squad.ok, squad.error
        seller = next(card for card in squad.data["players"] if card["pos"] == "MID")
        targets = scout_targets.handler(ctx, TargetArgs(position="MID"), conn)
        named = scout_targets.handler(ctx, TargetArgs(position="MID", player_ids=[seller["id"]]), conn)
        captain = get_captain_options.handler(ctx, NoArgs(), conn)
        assert targets.ok, targets.error
        quote = evaluate_transfers.handler(
            ctx,
            EvaluateTransfersArgs(
                moves=[{"out_player_id": seller["id"], "in_player_id": targets.data["players"][0]["id"]}], horizon=3
            ),
            conn,
        )

    assert len(squad.data["players"]) == 15
    assert sum(card["slot"] == "XI" for card in squad.data["players"]) == 11
    assert all(len(card["fixtures"]) == 4 and "proj" not in card for card in squad.data["players"])
    assert squad.data["planning"]["new_chip_set_from_gw"] == 20
    owned = {card["id"] for card in squad.data["players"]}
    assert targets.data["players"] and not owned & {card["id"] for card in targets.data["players"]}
    assert [card["id"] for card in named.data["players"]] == [seller["id"]]
    assert captain.ok and any(card["in_squad"] for card in captain.data["candidates"])
    assert quote.ok, quote.error
    if quote.data["package_legal"]:
        assert "xi_gain" in quote.data and "total_delta" not in quote.data
