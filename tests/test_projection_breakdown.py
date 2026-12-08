from datetime import UTC, datetime

from api.chat.tools.compare import _player as compare_player
from api.chat.tools.rules import TopicArgs, explain_topic
from api.chat.tools.shape import chat_gw
from fplcore.chat.knowledge import LAST_VERIFIED
from fplcore.chat.loop import _as_of
from fplcore.chat.prompt import ContextView
from fplcore.chat.types import ToolContext, ToolResult
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.metrics.breakdown import (
    minutes_fields,
    opponent_attack_sample,
    projection_breakdown,
)
from fplcore.metrics.combine import combined_score, projected_points


def _scores(**overrides: float) -> dict[str, float]:
    base = {
        "form": 0.5,
        "fixture": 0.7,
        "home": 1.0,
        "xgi": 0.8,
        "value": 0.4,
        "minutes": 0.6,
        "trend": 0.0,
    }
    base.update(overrides)
    return base


def _ctx() -> ToolContext:
    return ToolContext(
        user_id="user-1",
        entry_id=1,
        season_id="2026/27",
        weights={},
        snapshot_id=1,
        data_version=1,
        now=datetime(2026, 12, 8, tzinfo=UTC),
        has_team=True,
    )


def test_components_sum_to_displayed_projection() -> None:
    scores = _scores()
    share = 0.6
    raw = projected_points(
        score=combined_score(scores, DEFAULT_WEIGHTS),
        fixture_count=1,
        avail=1.0,
        minutes=share,
    )
    breakdown = projection_breakdown(
        scores=scores,
        weights=DEFAULT_WEIGHTS,
        fixture_count=1,
        availability=1.0,
        playing_share=share,
        position_id=3,
    )
    assert breakdown["projected_points"] == round(raw, 2)
    assert sum(breakdown["components"].values()) == breakdown["projected_points"]
    assert "clean_sheet" not in breakdown


def test_minutes_share_is_a_fraction_not_minutes_played() -> None:
    breakdown = projection_breakdown(
        scores=_scores(),
        weights=DEFAULT_WEIGHTS,
        fixture_count=1,
        availability=1.0,
        playing_share=0.6,
        position_id=3,
    )
    assert breakdown["minutes_share"] == 0.6
    assert breakdown["projected_minutes"] == 54.0
    assert minutes_fields(0.6) == {"minutes_share": 0.6, "projected_minutes": 54.0}
    payload = chat_gw(
        {
            "gw": 15,
            "proj": 2.11,
            "fixture_count": 1,
            "playing_share": 0.6,
            "minutes": 0.6,
            "matches": [{"opponent": "LIV"}],
        }
    )
    assert payload["minutes_share"] == 0.6
    assert payload["projected_minutes"] == 54.0
    assert "minutes" not in payload
    compared = compare_player(
        {
            "id": 1,
            "web_name": "Palmer",
            "team_short": "CHE",
            "position_id": 3,
            "now_cost": 105,
            "selected_by_percent": 40.0,
            "status": "a",
            "proj": 2.11,
            "team_id": 1,
            "scores": _scores(),
            "by_gw": [{"gw": 15, "proj": 2.11, "playing_share": 0.6, "minutes": 0.6}],
        },
        {},
        1,
    )
    assert compared["minutes_share"] == 0.6
    assert compared["projected_minutes"] == 54.0
    assert "minutes" not in compared
    assert "minutes" not in compared["by_gw"][0]


def test_short_opponent_sample_and_defender_clean_sheet() -> None:
    mean, count = opponent_attack_sample(
        [
            {"xg_for": 2.1, "goals": 3},
            {"xg_for": 0.0, "goals": 1},
            {"xg_for": 1.4, "goals": 2},
        ]
    )
    assert count == 3
    assert mean == (2.1 + 1.0 + 1.4) / 3
    breakdown = projection_breakdown(
        scores=_scores(),
        weights=DEFAULT_WEIGHTS,
        fixture_count=1,
        availability=1.0,
        playing_share=0.9,
        position_id=2,
        opponent_xg=mean,
        opponent_matches=count,
    )
    sheet = breakdown["clean_sheet"]
    assert sheet["match_count"] == 3
    assert "last 3 finished matches" in sheet["window"]
    assert "fewer than 6" in sheet["window"]
    assert "3-match league prior" in sheet["window"]
    assert sheet["fixture_points"] == breakdown["components"]["fixture"]
    assert sheet["probability"] is not None
    assert 0.0 < sheet["probability"] < 1.0
    assert sum(breakdown["components"].values()) == breakdown["projected_points"]


def test_rules_card_does_not_supply_the_footer_clock() -> None:
    result = explain_topic.handler(_ctx(), TopicArgs(topic="projections"), None)
    assert result.ok
    assert result.data is not None
    assert result.data["last_verified"] == LAST_VERIFIED
    assert "rules text was checked" in result.data["text"]
    assert result.as_of != LAST_VERIFIED
    context = ContextView(data_as_of="2026-12-08T10:00:00Z")
    stamped = ToolResult(ok=True, data=result.data, as_of=LAST_VERIFIED)
    assert _as_of([stamped], context) == "2026-12-08T10:00:00Z"
    live = ToolResult(ok=True, data={}, as_of="2026-12-08T09:00:00Z")
    assert _as_of([stamped, live], context) == "2026-12-08T09:00:00Z"
