"""The advice explains the search's decision with real figures, and never with a points forecast."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from fplcore.constants import SQUAD_SELECT
from fplcore.lineup import advise_lineup
from fplcore.player_case import SOURCES, CaseBook, ModelData, PlayerCase, model_data, rate_options
from fplcore.projections import GameweekProjection, PlayerProjection, SquadOption
from fplcore.reasons import is_close, reasons_for, shortfall, warnings_for
from fplcore.transfer_advice import (
    advise_transfers,
    inputs_hash,
    stored_is_current,
    transfer_cache_hash,
)

NEXT_GW, WEEKS, CLUBS = 8, 3, 8
STAR, DEAR = 101, 102


def _rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Eight clubs, seven gameweeks played. The first squad player in each position is a regular."""
    layout = [position for position, count in SQUAD_SELECT.items() for _ in range(count)]
    people = [(at + 1, 1 + at % CLUBS, position) for at, position in enumerate(layout)]
    people += [(STAR, 5, 3), (DEAR, 6, 3)]
    players, history = [], []
    for player_id, team_id, position in people:
        goals = 0.7 if player_id in (STAR, DEAR) else 0.1
        players.append(
            {
                "id": player_id, "team_id": team_id, "position_id": position, "minutes": 630, "starts": 7,
                "expected_goals": 7 * goals, "expected_assists": 1.0, "assists": 1,
                "points_per_game": 6.5 if goals > 0.5 else 3.0, "total_points": 45 if goals > 0.5 else 21,
                "penalties_order": 1 if player_id == STAR else None,
            }
        )
        for gw in range(1, NEXT_GW):
            history.append(
                {
                    "player_id": player_id, "round": gw, "opponent_team": _opponent(team_id, gw), "minutes": 90,
                    "starts": 1, "expected_goals": goals, "expected_assists": 0.14,
                    "defensive_contribution": 5, "total_points": 6 if goals > 0.5 else 3,
                }
            )
    fixtures = []
    for gw in range(1, NEXT_GW + WEEKS):
        for home in range(1, CLUBS + 1):
            away = _opponent(home, gw)
            if home > away:
                continue
            fixtures.append(
                {
                    "id": len(fixtures) + 1, "event": gw, "team_h": home, "team_a": away,
                    "team_h_score": 1 if gw < NEXT_GW else None, "team_a_score": 1 if gw < NEXT_GW else None,
                    "finished": gw < NEXT_GW, "team_h_difficulty": 2, "team_a_difficulty": 4,
                    "home_short": f"T{home}", "away_short": f"T{away}",
                }
            )
    return players, history, fixtures


def _opponent(team: int, gw: int) -> int:
    return ((team - 1) ^ (1 + (gw - 1) % (CLUBS - 1))) + 1


@pytest.fixture(scope="module")
def data() -> ModelData:
    players, history, fixtures = _rows()
    return model_data(players, history, fixtures, next_gw=NEXT_GW, weeks=WEEKS)


def _options(data: ModelData, hurt: Sequence[int] = ()) -> list[SquadOption]:
    options = []
    for row in _rows()[0]:
        player_id, team_id = int(row["id"]), int(row["team_id"])
        fit = 0.0 if player_id in hurt else 1.0
        name = {STAR: "Star", DEAR: "Dear"}.get(player_id, f"P{player_id}")
        projection = PlayerProjection(
            id=player_id, web_name=name, first_name="", second_name="", team_id=team_id, team_short=f"T{team_id}",
            position_id=int(row["position_id"]), now_cost=50, selected_by_percent=0.0, form=0.0,
            status="i" if player_id in hurt else "a", news="Knee injury - Unknown return date" if player_id in hurt else "",
            chance_of_playing_next_round=0 if player_id in hurt else None, can_transact=True, removed=False,
            proj=0.0,
            by_gw=tuple(GameweekProjection(gw, 0.0, 1, fit, 1.0, {}) for gw in data.gameweeks),
        )
        options.append(
            SquadOption(
                id=player_id, web_name=name, team_id=team_id, position_id=projection.position_id,
                cost=90 if player_id == DEAR else 55 if player_id == STAR else 50, sell=50,
                in_squad=player_id < STAR, can_in=True, locked=False, proj=(0.0,) * WEEKS, scores_gw1={},
                projection=projection, appear=(0.97 * fit,) * WEEKS,
            )
        )
    return rate_options(data, options)


def _squad_players(options: Sequence[SquadOption]) -> list[dict[str, Any]]:
    """A legal but poor lineup: 4-4-2 with the second goalkeeper on the bench."""
    order = [1, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14, 2, 7, 12, 15]
    return [
        {"element": i, "squad_position": at + 1, "is_captain": i == 1, "is_vice_captain": i == 3}
        for at, i in enumerate(order)
    ]


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return {str(key) for key in value} | {found for item in value.values() for found in _keys(item)}
    if isinstance(value, list | tuple):
        return {found for item in value for found in _keys(item)}
    return set()


FORECASTS = {"proj", "points", "gain", "edge", "odds", "roll", "current_points", "expected_points", "sources"}


def test_a_case_holds_the_week_ahead_and_the_real_record(data: ModelData) -> None:
    options = _options(data)
    book = CaseBook.of(data, options)
    for option in options:
        case = book[option.id]
        assert case.rating(WEEKS) == pytest.approx(sum(option.proj))
        assert set(case.weeks[0].sources) == set(SOURCES)
        assert [week.gw for week in case.weeks] == [8, 9, 10]
        assert all(len(week.fixtures) == 1 for week in case.weeks)
    star = book[STAR]
    assert star.record.last_points == (6,) * 7
    assert star.record.points_per_game == 6.5
    assert star.record.xgi_per_90 == pytest.approx(90 * 5.9 / 630)
    assert star.takes_penalties


def test_every_lens_has_a_grade_and_says_what_it_is_based_on(data: ModelData) -> None:
    book = CaseBook.of(data, _options(data))
    star = {lens.key: lens for lens in book[STAR].lenses()}
    assert list(star) == ["minutes", "chances", "fixture", "returns", "ceiling"]
    assert all(1 <= lens.grade <= 5 and lens.text.endswith(".") for lens in star.values())
    assert star["minutes"].text == "Started 6 of the last 6 matches."
    assert star["chances"].text.startswith("0.84 expected goals and assists per 90")
    assert star["chances"].text.endswith("First choice for penalties.")
    assert star["returns"].text == "6.5 points a game this season. Latest first: 6, 6, 6, 6, 6, 6."
    assert star["returns"].grade > {lens.key: lens for lens in book[9].lenses()}["returns"].grade
    keeper = [lens.key for lens in book[1].lenses()]
    assert keeper == ["minutes", "defence", "fixture", "returns"]


def test_a_clear_upgrade_comes_with_its_reasons(data: ModelData) -> None:
    options = _options(data)
    advice = advise_transfers(options, bank=5, free_transfers=1, book=CaseBook.of(data, options))
    assert advice["action"] == "transfer"
    assert advice["gameweeks"] == [8, 9, 10]
    chosen = advice["options"][0]
    assert chosen["chosen"] and [option["chosen"] for option in advice["options"]].count(True) == 1
    assert chosen["verdict"] == advice["verdict"] and advice["verdict"] in {"strong", "good", "close"}
    (move,) = chosen["moves"]
    assert (move["in_name"], move["strength"], move["close"]) == ("Star", "clear", False)
    chances = next(reason for reason in move["reasons"] if reason["kind"] == "chances")
    assert chances["versus"]["in_value"] > chances["versus"]["out_value"]
    assert "first choice for penalties" in chances["detail"]
    assert set(advice["players"]) >= {str(move["out_id"]), str(move["in_id"])}
    assert len(chosen["starters"]) == 11 and STAR in chosen["starters"]
    assert [week["gw"] for week in chosen["weeks"]] == [8, 9, 10]
    assert {week["change"] for week in chosen["weeks"]} == {"up"}
    roll = next(option for option in advice["options"] if option["action"] == "roll")
    assert roll["verdict"] == "hold" and {week["change"] for week in roll["weeks"]} == {"same"}


def test_no_advice_carries_a_points_forecast(data: ModelData) -> None:
    options = _options(data)
    book = CaseBook.of(data, options)
    transfers = advise_transfers(options, bank=5, free_transfers=1, book=book)
    owned = [option for option in options if option.in_squad]
    lineup = advise_lineup(owned, _squad_players(owned), book)
    for answer in (transfers, lineup):
        assert not _keys(answer) & FORECASTS
        assert "xP" not in str(answer) and "project" not in str(answer)


def test_a_better_player_out_of_reach_is_shown_with_the_reason(data: ModelData) -> None:
    options = _options(data)
    options = [
        replace(option, proj=tuple(1.5 * rating for rating in option.proj)) if option.id == DEAR else option
        for option in options
    ]
    advice = advise_transfers(options, bank=5, free_transfers=1, book=CaseBook.of(data, options))
    rivals = advice["options"][0]["moves"][0]["rivals"]
    assert ("Dear", "too_expensive", "£3.5m too expensive") in [(r["name"], r["kind"], r["note"]) for r in rivals]


def test_an_injury_is_a_reason_with_the_news(data: ModelData) -> None:
    options = _options(data, hurt=[8])
    book = CaseBook.of(data, options)
    first = reasons_for(book[8], book[STAR], WEEKS)
    injury = next(reason for reason in first if reason.kind == "availability")
    assert injury.title == "P8 is out"
    assert injury.detail == "Knee injury - Unknown return date."
    assert injury.versus is not None and (injury.versus.out_text, injury.versus.in_text) == ("0%", "100%")
    against = warnings_for(book[STAR], book[8], WEEKS)
    assert against[0].title == "P8 is 0% to play"


def test_no_free_transfer_and_no_better_player(data: ModelData) -> None:
    options = _options(data)
    none = advise_transfers(options, bank=5, free_transfers=0, book=CaseBook.of(data, options))
    assert none["action"] == "roll"
    assert none["headline"] == "No free transfer this week"
    assert none["summary"] == "You start GW9 with 1 free transfer."
    owned = [option for option in options if option.in_squad]
    hold = advise_transfers(owned, bank=5, free_transfers=2, book=CaseBook.of(data, owned))
    assert (hold["action"], hold["verdict"], len(hold["options"])) == ("roll", "hold", 1)


def test_a_close_pair_is_called_close_and_a_rival_says_what_it_lacks(data: ModelData) -> None:
    book = CaseBook.of(data, _options(data))
    assert is_close(book[8], book[8], WEEKS)
    assert not is_close(book[8], book[STAR], WEEKS)
    assert shortfall(book[8], book[STAR], WEEKS).startswith("Less goal threat, 0.24 xG")


def test_form_built_on_one_match_is_a_warning(data: ModelData) -> None:
    book = CaseBook.of(data, _options(data))
    lucky = replace(book[STAR], record=replace(book[STAR].record, last_points=(2, 20, 1, 2, 2, 2, 11)))
    steady = replace(book[STAR], record=replace(book[STAR].record, last_points=(9, 13, 8, 6, 5, 7)))

    def kinds(player: PlayerCase) -> list[str]:
        return [warning.kind for warning in warnings_for(book[8], player, 1)]

    assert "form" in kinds(lucky) and "form" not in kinds(steady)


def test_the_suggested_xi_explains_every_change(data: ModelData) -> None:
    options = [option for option in _options(data, hurt=[3]) if option.in_squad]
    squad = _squad_players(options)
    advice = advise_lineup(options, squad, CaseBook.of(data, options))
    assert advice["verdict"] == "clear" and not advice["matches_current"]
    assert advice["score"] > advice["current_score"]
    ins = {change["in_id"] for change in advice["changes"]}
    assert ins == set(advice["starters"]) - {player["element"] for player in squad[:11]}
    hurt = next(change for change in advice["changes"] if change["out_id"] == 3)
    assert hurt["reasons"][0]["title"] == "P3 is out"
    assert advice["captain"][0]["id"] == advice["captain_id"]
    # The armband goes to somebody who can score big, not to the goalkeeper who has it now.
    assert advice["players"][str(advice["captain_id"])]["position_id"] > 2
    assert len(advice["bench_notes"]) == 4
    assert [note["id"] for note in advice["bench_notes"]] == advice["bench"]

    placed = {i: at + 1 for at, i in enumerate([*advice["starters"], *advice["bench"]])}
    same = [
        {
            "element": i, "squad_position": at, "is_captain": i == advice["captain_id"],
            "is_vice_captain": i == advice["vice_id"],
        }
        for i, at in placed.items()
    ]
    again = advise_lineup(options, same, CaseBook.of(data, options))
    assert again["matches_current"] and again["changes"] == []
    assert again["verdict"] == "settled" and again["score"] == again["current_score"]
    assert again["summary"].startswith("Your 11 and captain are already the best")


def test_stored_advice_is_dropped_when_news_or_prices_change(data: ModelData) -> None:
    options = _options(data)
    inputs = inputs_hash(options, NEXT_GW)
    assert stored_is_current({"inputs": inputs}, inputs)
    assert not stored_is_current(None, inputs)
    assert not stored_is_current({"inputs": inputs}, inputs_hash(_options(data, hurt=[8]), NEXT_GW))
    assert not stored_is_current({"inputs": inputs}, inputs_hash([replace(options[0], cost=51), *options[1:]], NEXT_GW))
    assert inputs == inputs_hash(list(reversed(options)), NEXT_GW)


def test_cache_hash_changes_with_bank_transfers_and_selling_price() -> None:
    base = transfer_cache_hash([1, 2], {"form": 1}, 1, 10, {"1": 50})
    assert base == transfer_cache_hash([2, 1], {"form": 1}, 1, 10, {1: 50})
    assert base != transfer_cache_hash([1, 2], {"form": 1}, 2, 10, {"1": 50})
    assert base != transfer_cache_hash([1, 2], {"form": 1}, 1, 11, {"1": 50})
    assert base != transfer_cache_hash([1, 2], {"form": 1}, 1, 10, {"1": 51})


def _against(case: PlayerCase, fdr: int, source: float) -> PlayerCase:
    weeks = tuple(
        replace(
            week,
            sources={**week.sources, "fixture": source / len(case.weeks)},
            fixtures=tuple(replace(f, fdr=fdr) for f in week.fixtures),
        )
        for week in case.weeks
    )
    return replace(case, weeks=weeks)


def test_fixtures_are_only_called_kinder_when_the_difficulty_agrees(data: ModelData) -> None:
    book = CaseBook.of(data, _options(data))
    out, star = _against(book[13], 3, 0.0), book[STAR]

    def titles(fdr: int, source: float) -> list[str]:
        into = _against(star, fdr, source)
        found = [*reasons_for(out, into, WEEKS), *warnings_for(out, into, WEEKS)]
        return [reason.title for reason in found if reason.kind == "fixtures"]

    assert titles(2, 0.6) == ["Kinder fixtures"]
    assert "Kinder fixtures" not in titles(4, 0.6)
    assert titles(4, -0.6) == [f"Harder fixtures than {out.name}"]
    assert titles(2, -0.6) == []


def test_a_weaker_player_is_not_sold_as_level(data: ModelData) -> None:
    book = CaseBook.of(data, _options(data))
    (reason, *_rest) = reasons_for(book[STAR], book[9], WEEKS)
    assert reason.title == "Not an upgrade alone"
    assert "Star is the stronger pick" in reason.detail
