from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from api import services
from api.services import compute_squad_score, ranked_players, squad_book
from fplcore import projections
from fplcore.chat.cache import TurnCache, activate_cache, reset_cache
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.player_case import ModelData, model_data
from fplcore.projections import project_players, to_squad_options
from fplcore.stats.report import score_starting_xi
from fplcore.team_import import TeamSnapshot


class _Cursor:
    def __init__(self, rows: Sequence[dict[str, Any]]) -> None:
        self._rows = list(rows)

    def __iter__(self):
        return iter(self._rows)

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeConn:
    """Minimal psycopg-shaped connection returning synthetic player/metric rows."""

    def __init__(
        self,
        rows: Sequence[dict[str, Any]],
        *,
        season_id: str = "2026/27",
        next_gw: int = 9,
    ) -> None:
        self.rows = list(rows)
        self.season_id = season_id
        self.next_gw = next_gw
        self.projection_queries = 0

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> _Cursor:
        lower = sql.lower()
        if "from seasons" in lower:
            return _Cursor([{"id": self.season_id}])
        if "from gameweeks" in lower:
            return _Cursor(
                [
                    {
                        "id": self.next_gw,
                        "is_next": True,
                        "is_current": False,
                        "finished": False,
                        "deadline_time": None,
                    }
                ]
            )
        if "from players p" in lower and "left join player_metrics m" in lower:
            self.projection_queries += 1
            start_gw, end_gw, _season = params or (self.next_gw, self.next_gw, self.season_id)
            matched: list[dict[str, Any]] = []
            seen_with_metric: set[int] = set()
            players_first: dict[int, dict[str, Any]] = {}
            for row in self.rows:
                pid = int(row["id"])
                players_first.setdefault(pid, row)
                gw = row.get("computed_for_gw")
                if gw is not None and int(start_gw) <= int(gw) <= int(end_gw):
                    matched.append(row)
                    seen_with_metric.add(pid)
            for pid, base in players_first.items():
                if pid not in seen_with_metric:
                    matched.append(
                        {
                            **base,
                            "computed_for_gw": None,
                            "form_score": None,
                            "fixture_score": None,
                            "home_score": None,
                            "xgi_score": None,
                            "minutes_score": None,
                            "fixture_count": None,
                            "expected_points": None,
                            "expected_minutes": None,
                        }
                    )
            return _Cursor(matched)
        raise AssertionError(f"Unexpected SQL in test: {sql}")


def _row(
    player_id: int,
    name: str,
    *,
    gw: int | None = 9,
    position_id: int = 3,
    team_id: int = 1,
    team_short: str = "ARS",
    now_cost: int = 80,
    status: str = "a",
    cop: int | None = 100,
    can_transact: bool = True,
    removed: bool = False,
    fixture_count: int = 1,
    form: float = 0.6,
    fixture: float = 0.7,
    xgi: float = 0.8,
    minutes_score: float = 0.9,
    expected: float = 5.0,
    expected_minutes: float = 81.0,
) -> dict[str, Any]:
    return {
        "id": player_id,
        "web_name": name,
        "first_name": name,
        "second_name": "Test",
        "team_id": team_id,
        "team_short": team_short,
        "position_id": position_id,
        "now_cost": now_cost,
        "selected_by_percent": 15.0,
        "form": 5.5,
        "status": status,
        "news": "",
        "chance_of_playing_next_round": cop,
        "can_transact": can_transact,
        "removed": removed,
        "computed_for_gw": gw,
        "form_score": form,
        "fixture_score": fixture,
        "home_score": 1.0,
        "xgi_score": xgi,
        "minutes_score": minutes_score,
        "fixture_count": fixture_count,
        "expected_points": expected,
        "expected_minutes": expected_minutes,
    }


def _fit(rows: list[dict[str, Any]], next_gw: int = 9) -> ModelData:
    """The ratings for these players: club 1 hosts club 2 every gameweek, and a higher id has better chances."""
    ids = sorted({(int(row["id"]), int(row["position_id"])) for row in rows})
    players = [
        {
            "id": player_id, "team_id": 1, "position_id": position, "minutes": 720, "starts": 8,
            "expected_goals": 0.2 * player_id, "expected_assists": 1.0, "assists": 1, "penalties_order": None,
            "points_per_game": 4.0, "total_points": 32,
        }
        for player_id, position in ids
    ]
    history = [
        {
            "player_id": player_id, "round": gw, "opponent_team": 2, "minutes": 90, "starts": 1,
            "expected_goals": 0.1, "expected_assists": 0.1, "defensive_contribution": 0, "total_points": 4,
        }
        for player_id, _ in ids
        for gw in range(1, next_gw)
    ]
    fixtures = [
        {
            "id": gw, "event": gw, "team_h": 1, "team_a": 2, "team_h_difficulty": 2, "team_a_difficulty": 4,
            "team_h_score": 1 if gw < next_gw else None, "team_a_score": 1 if gw < next_gw else None,
            "finished": gw < next_gw, "home_short": "ARS", "away_short": "SUN",
        }
        for gw in range(1, next_gw + 6)
    ]
    return model_data(players, history, fixtures, next_gw=next_gw, weeks=6)


@pytest.fixture
def fitted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rate the fake connection's players without a database."""
    monkeypatch.setattr(
        services, "current_model_data", lambda conn, _season, *, next_gw: _fit(conn.rows, next_gw)
    )


def _snapshot(
    picks: list[dict[str, Any]],
    *,
    selling_prices: dict[str, int] | None = None,
    squad_players: list[dict[str, Any]] | None = None,
) -> TeamSnapshot:
    return TeamSnapshot(
        entry_id=1,
        event=8,
        season_id="2026/27",
        name="Test FC",
        manager="Manager",
        overall_rank=100,
        picks=picks,
        bank=20,
        team_value=1000,
        free_transfers=1,
        selling_prices=selling_prices or {},
        chips_available=[],
        chips_used=[],
        active_chip=None,
        flags=[],
        squad_players=squad_players or [],
    )


def test_live_availability_used_for_every_gameweek_and_decays() -> None:
    rows = [
        _row(1, "Saka", gw=9, status="d", cop=50),
        _row(1, "Saka", gw=10, status="d", cop=50),
        _row(1, "Saka", gw=11, status="d", cop=50),
        _row(2, "Unavailable", gw=9, status="u", cop=100),
        _row(2, "Unavailable", gw=10, status="u", cop=100),
    ]
    conn = _FakeConn(rows, next_gw=9)

    projected = project_players(conn, weights=DEFAULT_WEIGHTS, horizon=3)  # type: ignore[arg-type]
    by_id = {player.id: player for player in projected}

    saka = by_id[1]
    assert [gw.availability for gw in saka.by_gw] == [0.5, 0.75, 0.875]

    assert [gw.proj for gw in saka.by_gw] == [2.5, 3.75, 4.375]
    assert saka.by_gw[0].playing_share == pytest.approx(0.9)
    assert by_id[2].proj == 0.0
    assert all(gw.availability == 0.0 for gw in by_id[2].by_gw)


def test_left_join_keeps_uncomputed_player_at_zero_when_metrics_exist() -> None:
    rows = [
        _row(1, "Haaland", gw=9, position_id=4),
        _row(2, "NewSigning", gw=None, position_id=4, status="d", cop=75),
    ]
    conn = _FakeConn(rows, next_gw=9)

    projected = project_players(conn, weights=DEFAULT_WEIGHTS, horizon=1)  # type: ignore[arg-type]
    by_id = {player.id: player for player in projected}

    assert set(by_id) == {1, 2}
    uncomputed = by_id[2]
    assert uncomputed.proj == 0.0
    assert uncomputed.by_gw[0].fixture_count == 0
    assert uncomputed.by_gw[0].playing_share == 0.0
    assert uncomputed.by_gw[0].availability == 0.75
    assert dict(uncomputed.by_gw[0].scores) == {}


def test_empty_metrics_window_returns_empty_list() -> None:
    rows = [_row(1, "Haaland", gw=None, position_id=4)]
    conn = _FakeConn(rows, next_gw=9)

    projected = project_players(conn, weights=DEFAULT_WEIGHTS, horizon=1)  # type: ignore[arg-type]
    assert projected == []
    assert to_squad_options(projected, _snapshot([{"element": 1, "position": 1}])) == []


def test_turn_cache_queries_once_and_a_saved_blend_does_not_move_ratings(fitted: None) -> None:
    rows = [
        _row(1, "Forward", gw=9, position_id=4, expected=6.0),
        _row(1, "Forward", gw=10, position_id=4, expected=6.0),
        _row(1, "Forward", gw=11, position_id=4, expected=6.0),
        _row(2, "Mid", gw=9, position_id=3, expected=4.0),
        _row(2, "Mid", gw=10, position_id=3, expected=4.0),
        _row(2, "Mid", gw=11, position_id=3, expected=4.0),
    ]
    conn = _FakeConn(rows, next_gw=9)
    token = activate_cache(TurnCache(data_version=7))
    try:
        gw1_default = project_players(conn, weights=DEFAULT_WEIGHTS, horizon=1)  # type: ignore[arg-type]
        gw3_form = project_players(conn, weights={"form": 1.0, "xgi": 0.0}, horizon=3)  # type: ignore[arg-type]
        mids_only = ranked_players(conn, weights={"form": 0.0, "xgi": 1.0}, position=3, horizon=1)  # type: ignore[arg-type]
        snap = _snapshot([{"element": 1, "position": 1}, {"element": 2, "position": 2}])
        score = compute_squad_score(conn, snap)  # type: ignore[arg-type]
    finally:
        reset_cache(token)

    assert conn.projection_queries == 1
    assert len(gw1_default[0].by_gw) == 1
    assert [player.by_gw[0].proj for player in gw3_form] == [6.0, 4.0]
    assert len(gw3_form[0].by_gw) == 3
    assert gw3_form[0].id == 1
    assert [row["id"] for row in mids_only] == [2]
    assert score.value >= 0.0


def test_turn_cache_empty_gw1_returns_empty_even_when_gw2_has_metrics() -> None:
    rows = [_row(1, "Haaland", gw=10, position_id=4)]
    conn = _FakeConn(rows, next_gw=9)
    token = activate_cache(TurnCache(data_version=7))
    try:
        assert project_players(conn, weights=DEFAULT_WEIGHTS, horizon=1) == []  # type: ignore[arg-type]
        gw2 = project_players(conn, weights=DEFAULT_WEIGHTS, horizon=2)  # type: ignore[arg-type]
    finally:
        reset_cache(token)

    assert conn.projection_queries == 1
    assert len(gw2) == 1
    assert gw2[0].by_gw[0].proj == 0.0
    assert gw2[0].by_gw[1].proj > 0.0


def test_to_squad_options_overlays_prices_locks_excludes_and_missing_squad_players() -> None:
    rows = [
        _row(1, "Owned", gw=9, now_cost=100),
        _row(2, "Target", gw=9, now_cost=75),
        _row(3, "Blocked", gw=9, now_cost=60, can_transact=False),
        _row(4, "Removed", gw=9, now_cost=55, removed=True),
    ]
    conn = _FakeConn(rows, next_gw=9)
    projected = project_players(conn, weights=DEFAULT_WEIGHTS, horizon=1)  # type: ignore[arg-type]
    snap = _snapshot(
        [{"element": 1, "position": 1}, {"element": 99, "position": 2}],
        selling_prices={"1": 98, "99": 45},
        squad_players=[
            {"element": 1, "web_name": "Owned", "team_id": 1, "position_id": 3, "now_cost": 100},
            {"element": 99, "web_name": "LiveOnly", "team_id": 2, "position_id": 2, "now_cost": 45},
            {"element": 100, "web_name": "OverriddenOut", "team_id": 2, "position_id": 2, "now_cost": 45},
        ],
    )

    options = to_squad_options(projected, snap, lock_ids=[1, 2], exclude_ids=[2])
    by_id = {opt.id: opt for opt in options}

    assert by_id[1].in_squad is True
    assert by_id[1].sell == 98
    assert by_id[1].locked is True
    assert by_id[1].projection is not None
    assert by_id[2].in_squad is False
    assert by_id[2].locked is False
    assert by_id[2].can_in is False
    assert by_id[3].can_in is False
    assert by_id[4].can_in is False
    assert by_id[99].in_squad is True
    assert by_id[99].can_in is False
    assert by_id[99].sell == 45
    assert by_id[99].proj == (0.0,)
    assert by_id[99].projection is None
    assert 100 not in by_id


def test_the_list_the_squad_and_the_score_all_use_the_same_ratings(fitted: None) -> None:
    rows = [_row(i, f"P{i}", expected=0.0) for i in range(1, 25)]
    conn = _FakeConn(rows)
    snap = _snapshot([{"element": i, "position": i} for i in range(1, 16)])

    ranked = ranked_players(conn, weights={"form": 1.0}, horizon=1)  # type: ignore[arg-type]
    # The stored figures are all zero, so this order can only come from the ratings.
    assert [row["id"] for row in ranked] == list(range(24, 0, -1))
    assert [row["rank"] for row in ranked] == list(range(1, 25))
    assert ranked[0]["fixture"] == "SUN (H)"

    marks = {row["id"]: row["mark"] for row in ranked}
    book = squad_book(conn, snap)  # type: ignore[arg-type]
    assert {i: round(book[i].mark(), 1) for i in range(1, 16)} == {i: marks[i] for i in range(1, 16)}
    scored = compute_squad_score(conn, snap)  # type: ignore[arg-type]
    assert scored == score_starting_xi(list(range(1, 12)), book)
    assert scored.value == pytest.approx(sum(marks[i] for i in range(1, 12)) / 11, abs=0.1)


def test_nothing_the_players_list_returns_is_a_points_forecast(fitted: None) -> None:
    conn = _FakeConn([_row(1, "Saka"), _row(2, "Hurt", status="i", cop=0)])
    healthy, hurt = ranked_players(conn, weights=DEFAULT_WEIGHTS, horizon=3)  # type: ignore[arg-type]
    assert not {"proj", "expected_points", "projected_points"} & {*healthy, *healthy["by_gw"][0]}
    assert healthy["tier"] in {"great", "good", "fair", "weak"}
    assert hurt["tier"] in {"weak", "out"}


@pytest.mark.db
def test_project_players_against_frozen_world_reflects_live_status_and_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg
    from evals.chat.world.load import load_world
    from evals.chat.world.synthetic import NEXT_GW, SEASON
    from psycopg.rows import dict_row

    # The frozen deadlines pass in real life, so the gameweek is fixed here.
    monkeypatch.setattr(projections, "next_gw_id", lambda *_args: NEXT_GW)
    monkeypatch.setattr(services.stats_repo, "next_gw_id", lambda *_args: NEXT_GW)
    url = load_world()
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        before = project_players(
            conn,
            weights=DEFAULT_WEIGHTS,
            horizon=3,
            season_id=SEASON,
            next_gw=NEXT_GW,
        )
        assert before
        lead = before[0]
        assert lead.by_gw[0].proj > 0

        conn.execute(
            "update players set status = 'u', chance_of_playing_next_round = 0 where season_id = %s and id = %s",
            [SEASON, lead.id],
        )
        try:
            after = project_players(
                conn,
                weights=DEFAULT_WEIGHTS,
                horizon=3,
                season_id=SEASON,
                next_gw=NEXT_GW,
            )
            updated = next(player for player in after if player.id == lead.id)
            assert updated.proj == 0.0
            assert all(gw.availability == 0.0 for gw in updated.by_gw)

            ranked = {
                row["id"]: row
                for row in ranked_players(
                    conn,
                    weights=DEFAULT_WEIGHTS,
                    horizon=1,
                    season_id=SEASON,
                )
            }
            assert (ranked[lead.id]["tier"], ranked[lead.id]["mark"]) == ("out", 0.0)
        finally:
            conn.rollback()
