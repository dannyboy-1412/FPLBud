from datetime import UTC, datetime

from api.chat.tools import tool_set
from api.chat.tools.team_results import get_team_results
from fplcore.chat.clubs import ClubRecord, resolve_club
from fplcore.chat.registry import ToolRegistry, null_connection
from fplcore.chat.types import ToolCall, ToolContext, TurnCounters
from fplcore.stats.team_results import summarise_results


def test_club_aliases_are_exact() -> None:
    clubs = [
        ClubRecord(15, "Newcastle", "NEW"),
        ClubRecord(16, "Nott'm Forest", "NFO"),
        ClubRecord(18, "Spurs", "TOT"),
    ]
    assert [club.team_id for club in resolve_club("Toon", clubs)] == [15]
    assert [club.team_id for club in resolve_club("NEW", clubs)] == [15]
    assert [club.team_id for club in resolve_club("newcastle united", clubs)] == [15]
    assert [club.team_id for club in resolve_club("Forest", clubs)] == [16]
    assert resolve_club("Newc", clubs) == []
    assert len(resolve_club("NEW", [ClubRecord(15, "Newcastle", "NEW"), ClubRecord(21, "Newport", "NEW")])) == 2
    assert resolve_club("United", clubs) == []


def test_last_three_away_orders_a_double_by_kickoff() -> None:
    rows = [
        _row(805, datetime(2026, 9, 20, 14, tzinfo=UTC), "BUR", "Burnley", "away", 4, 0, 0, 4),
        _row(803, datetime(2026, 10, 4, 14, tzinfo=UTC), "LIV", "Liverpool", "away", 0, 3, 3, 0),
        _row(802, datetime(2026, 10, 4, 16, 30, tzinfo=UTC), "ARS", "Arsenal", "away", 1, 1, 1, 1),
        _row(801, datetime(2026, 10, 18, 16, 30, tzinfo=UTC), "CHE", "Chelsea", "away", 2, 0, 0, 2),
    ]
    record = summarise_results(
        rows, team_id=15, name="Newcastle", short_name="NEW", venue="away", last_n=3
    )
    assert [match["name"] for match in record["matches"]] == ["Chelsea", "Arsenal", "Liverpool"]
    assert [match["gw"] for match in record["matches"]] == [8, 7, 7]
    assert [match["score"] for match in record["matches"]] == ["2-0", "1-1", "0-3"]
    assert record["summary"] == {
        "played": 3,
        "wins": 1,
        "draws": 1,
        "losses": 1,
        "goals_for": 3,
        "goals_against": 4,
        "clean_sheets": 1,
        "record": "1-1-1",
    }
    assert record["available"] == 4
    assert record["returned"] == 3
    assert "id" not in record["matches"][0]


def test_a_short_list_reports_how_many_exist() -> None:
    record = summarise_results(
        [_row(807, datetime(2026, 9, 27, tzinfo=UTC), "BHA", "Brighton", "away", 0, 2, 2, 0)],
        team_id=11,
        name="Leeds",
        short_name="LEE",
        venue="away",
        last_n=3,
    )
    assert record["available"] == 1
    assert record["returned"] == 1
    assert record["summary"]["record"] == "0-0-1"


async def test_a_bad_venue_is_rejected_before_a_query() -> None:
    registry = ToolRegistry([get_team_results], open_conn=null_connection)
    result = await registry.execute(
        ToolCall(
            id="c1",
            name="get_team_results",
            arguments={"team": "Newcastle", "venue": "neutral", "last_n": 3},
            raw_arguments="{}",
        ),
        ToolContext(
            user_id="user",
            entry_id=None,
            season_id="2026/27",
            weights={},
            snapshot_id=None,
            data_version=1,
            now=datetime(2026, 10, 25, tzinfo=UTC),
        ),
        {},
        TurnCounters(),
    )
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "INVALID_ARGUMENT"
    assert get_team_results in tool_set()


def _row(
    fixture_id: int,
    kickoff: datetime,
    opponent: str,
    opponent_name: str,
    venue: str,
    goals_for: int,
    goals_against: int,
    home_score: int,
    away_score: int,
) -> dict[str, object]:
    event = {801: 8, 802: 7, 803: 7, 805: 5, 807: 6}[fixture_id]
    return {
        "fixture_id": fixture_id,
        "gw": event,
        "kickoff_time": kickoff,
        "opponent": opponent,
        "opponent_name": opponent_name,
        "venue": venue,
        "goals_for": goals_for,
        "goals_against": goals_against,
        "home_score": home_score,
        "away_score": away_score,
    }
