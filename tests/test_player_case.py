"""The evidence on a player has to hold at both ends of a season, and agree with the figures beside it."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from api.services import _ranked_dict
from fplcore.player_case import (
    CaseBook,
    ModelData,
    PlayerCase,
    model_data,
    rate_options,
    rate_projections,
)
from fplcore.projections import GameweekProjection, PlayerProjection, as_option
from fplcore.reasons import shortfall, warnings_for
from fplcore.stats.report import StarterOutlook, explain_squad_score
from fplcore.transfer_advice import advise_transfers

FWD = 4


def _data(next_gw: int, *, weeks: int = 3) -> ModelData:
    """Two clubs that meet every gameweek, each with three forwards of rising quality."""
    played = next_gw - 1
    people = [(at, 1 + at % 2) for at in range(1, 7)]
    players = [
        {
            "id": player_id, "team_id": team, "position_id": FWD, "minutes": 90 * played, "starts": played,
            "expected_goals": 0.15 * player_id * played, "expected_assists": 0.0, "assists": 0,
            "penalties_order": None, "points_per_game": 1.0 + player_id if played else 0.0,
            "total_points": (1 + player_id) * played,
        }
        for player_id, team in people
    ]
    history = [
        {
            "player_id": player_id, "round": gw, "opponent_team": 3 - team, "minutes": 90, "starts": 1,
            "expected_goals": 0.15 * player_id, "expected_assists": 0.0, "defensive_contribution": 0,
            "total_points": 1 + player_id,
        }
        for player_id, team in people
        for gw in range(max(1, next_gw - 8), next_gw)
    ]
    fixtures = [
        {
            "id": gw, "event": gw, "team_h": 1, "team_a": 2, "team_h_difficulty": 3, "team_a_difficulty": 3,
            "team_h_score": 1 if gw < next_gw else None, "team_a_score": 1 if gw < next_gw else None,
            "finished": gw < next_gw, "home_short": "ONE", "away_short": "TWO",
        }
        for gw in range(1, 39)
    ]
    return model_data(players, history, fixtures, next_gw=next_gw, weeks=weeks)


def _projections(next_gw: int, weeks: int = 3) -> list[PlayerProjection]:
    return [
        PlayerProjection(
            id=player_id, web_name=f"P{player_id}", first_name="", second_name="", team_id=1 + player_id % 2,
            team_short="", position_id=FWD, now_cost=60, selected_by_percent=1.0, form=0.0, status="a", news="",
            chance_of_playing_next_round=None, can_transact=True, removed=False, proj=0.0,
            by_gw=tuple(GameweekProjection(next_gw + at, 0.0, 1, 1.0, 1.0, {}) for at in range(weeks)),
        )
        for player_id in range(1, 7)
    ]


def _book(next_gw: int) -> CaseBook:
    data = _data(next_gw)
    return CaseBook.of(data, rate_options(data, [as_option(player) for player in _projections(next_gw)]))


@pytest.mark.parametrize("next_gw", [37, 38])
def test_the_end_of_the_season_does_not_make_everyone_weak(next_gw: int) -> None:
    data = _data(next_gw)
    left = 39 - next_gw
    assert data.gameweeks == tuple(range(next_gw, 39))
    best = rate_projections(data, _projections(next_gw))[0]
    assert len(best.by_gw) == left
    row: dict[str, Any] = _ranked_dict(best, data, rank=1)
    case = _book(next_gw)[best.id]
    assert row["tier"] == case.tier() == case.tier_over(3) == "great"
    assert [week.gw for week in case.weeks] == list(data.gameweeks)


def test_the_best_forward_is_not_called_the_worst_before_anyone_is_a_regular() -> None:
    book = _book(4)
    grades = {player_id: {lens.key: lens for lens in book[player_id].lenses()}["chances"].grade for player_id in range(1, 7)}
    assert grades[6] >= 4 and grades[1] == 1


def test_nothing_is_said_about_a_club_before_it_has_played() -> None:
    lenses = {lens.key: lens for lens in _book(1)[6].lenses()}
    assert lenses["fixture"].text.endswith("difficulty 3 of 5.")
    assert lenses["chances"].text == "Has not played this season."
    assert "league" not in " ".join(lens.text for lens in lenses.values())


def _record(case: PlayerCase, **changes: Any) -> PlayerCase:
    return replace(case, record=replace(case.record, **changes))


def test_a_rival_is_never_said_to_lack_what_the_figure_shows_they_have() -> None:
    book = _book(10)
    chosen, rival = book[6], book[2]  # Clubmates, so the fixture is the same.
    assert shortfall(rival, chosen, 1).startswith("Less goal threat")
    flattered = _record(rival, xgi_per_90=1.4, points_per_game=9.0)
    assert shortfall(flattered, chosen, 1) == "A little weaker all round"


def test_better_later_is_only_said_when_it_is_true() -> None:
    book = _book(10)

    def rated(case: PlayerCase, ratings: list[float]) -> PlayerCase:
        return replace(case, weeks=tuple(replace(w, rating=r) for w, r in zip(case.weeks, ratings, strict=True)))

    def later(into: list[float]) -> str:
        found = warnings_for(rated(book[1], [6.0, 4.0, 4.0]), rated(book[2], into), 3)
        return next(warning.detail for warning in found if warning.kind == "timing")

    assert later([4.0, 5.0, 5.0]).endswith("P2 is better after that.")
    assert later([4.0, 4.0, 4.0]) == "P1 is the better pick for GW10."


def test_two_blanks_read_as_two() -> None:
    starters = [StarterOutlook(name="A", mark=0.0, blank=True), StarterOutlook(name="B", mark=0.0, blank=True)]
    notes = explain_squad_score([*starters, *[StarterOutlook(name=f"P{i}", mark=9.0) for i in range(9)]]).notes
    assert notes.short_of_10[0] == "A and B have no game this week, so those places add nothing."


def test_the_last_transfer_advice_of_the_season_does_not_talk_about_next_week(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests import test_transfer_advice as world

    monkeypatch.setattr(world, "NEXT_GW", 38)
    data = model_data(*world._rows(), next_gw=38, weeks=3)
    options = world._options(data)
    advice = advise_transfers(options, bank=5, free_transfers=1, book=CaseBook.of(data, options))
    assert advice["gameweeks"] == [38]
    assert "GW39" not in str(advice)
    assert "next week" not in advice["summary"] or "no next week" in advice["summary"]
