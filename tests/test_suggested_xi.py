from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from api import services
from fplcore.db.repos import get_suggested_lineup
from fplcore.lineup import lineup_cache_hash
from fplcore.optimise import PlayerOpt
from fplcore.settings import Settings


class _Result:
    def __init__(self, row: dict | None) -> None:
        self._row = row

    def fetchone(self) -> dict | None:
        return self._row


class _Conn:
    def __init__(self, row: dict | None = None, *, weights: dict | None = None) -> None:
        self.statements: list[tuple[str, list | None]] = []
        self.row = row
        self.weights = weights
        self.commits = 0

    def execute(self, sql: str, params: list | None = None) -> _Result:
        self.statements.append((" ".join(sql.split()), list(params) if params is not None else None))
        if self.weights is not None or "profiles" in sql:
            return _Result({"fpl_entry_id": 42, "weights": self.weights})
        return _Result(self.row)

    def commit(self) -> None:
        self.commits += 1


class _Db:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    async def run(self, work: Any, *args: Any, **kwargs: Any) -> Any:
        return work(self.conn, *args, **kwargs)


def _squad() -> tuple[list[PlayerOpt], list[dict]]:
    players: list[PlayerOpt] = []
    squad: list[dict] = []
    player_id = 1
    for position, count in [(1, 2), (2, 5), (3, 5), (4, 3)]:
        for _ in range(count):
            players.append(
                PlayerOpt(
                    id=player_id,
                    web_name=f"P{player_id}",
                    team_id=(player_id % 5) + 1,
                    position_id=position,
                    cost=50,
                    sell=50,
                    in_squad=True,
                    can_in=False,
                    locked=True,
                    proj=[float(player_id), 1.0],
                    scores_gw1={"form": 0.5},
                )
            )
            squad.append(
                {
                    "element": player_id,
                    "team_id": (player_id % 5) + 1,
                    "position_id": position,
                    "squad_position": player_id,
                    "web_name": f"P{player_id}",
                    "now_cost": 50,
                    "status": "a",
                    "news": "",
                }
            )
            player_id += 1
    return players, squad


def _snapshot(squad: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(season_id="2026/27", squad_players=squad)


def _wire(monkeypatch: pytest.MonkeyPatch, players: list[PlayerOpt], squad: list[dict]) -> dict:
    box: dict[tuple, dict] = {}
    seen: dict[str, Any] = {"worked_out": 0, "get": None}

    async def load(db: object, client: object, entry_id: int) -> tuple[dict, SimpleNamespace]:
        assert entry_id == 42
        return {}, SimpleNamespace(teams=[])

    def get(conn: object, user_id: object, entry_id: int, gameweek: int, squad_hash: str) -> dict | None:
        seen["get"] = (user_id, entry_id, gameweek, squad_hash)
        return box.get((user_id, entry_id, gameweek, squad_hash))

    def save(conn: object, *, user_id: object, entry_id: int, gameweek: int, squad_hash: str, lineup: dict) -> None:
        box[(user_id, entry_id, gameweek, squad_hash)] = lineup

    def advise(players_in: list[PlayerOpt], squad_players: list[dict], book: object) -> dict[str, Any]:
        seen["worked_out"] += 1
        return {"summary": f"Answer {seen['worked_out']}"}

    monkeypatch.setattr(services, "fetch_merged_entry", load)
    monkeypatch.setattr(services, "snapshot_from_cache", lambda *args, **kwargs: _snapshot(squad))
    monkeypatch.setattr(services, "get_current_team", lambda *_args: None)
    monkeypatch.setattr(services, "current_season_id", lambda conn: "2026/27")
    monkeypatch.setattr(services, "_squad_opts", lambda conn, snapshot, weights: players)
    monkeypatch.setattr(services, "next_ratings", lambda *_args: None)
    monkeypatch.setattr(services, "rate_options", lambda _data, options: options)
    monkeypatch.setattr(services.stats_repo, "next_gw_id", lambda conn, season_id: 12)
    monkeypatch.setattr(services, "get_suggested_lineup", get)
    monkeypatch.setattr(services, "save_suggested_lineup", save)
    monkeypatch.setattr(services, "advise_lineup", advise)
    return seen


async def test_stored_lineup_is_returned_until_something_behind_it_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    players, squad = _squad()
    seen = _wire(monkeypatch, players, squad)
    weights = {"form": 0.4, "fixture": 0.6}
    conn = _Conn(weights=weights)
    first = await services.build_suggested_xi(_Db(conn), Settings(), "user-1")
    second = await services.build_suggested_xi(_Db(conn), Settings(), "user-1")
    assert first == second
    assert (first["summary"], seen["worked_out"], conn.commits) == ("Answer 1", 1, 1)
    user_id, entry_id, gameweek, squad_hash = seen["get"]
    assert (user_id, entry_id, gameweek) == ("user-1", 42, 12)
    assert squad_hash == lineup_cache_hash([player["element"] for player in squad], weights)

    # The manager moves the armband, so the comparison with their lineup has to be redone.
    squad[0]["is_captain"] = True
    third = await services.build_suggested_xi(_Db(conn), Settings(), "user-1")
    # A rating moves.
    players[0] = replace(players[0], proj=[9.0, 1.0])
    fourth = await services.build_suggested_xi(_Db(conn), Settings(), "user-1")
    assert [third["summary"], fourth["summary"]] == ["Answer 2", "Answer 3"]


def test_non_object_lineup_is_a_miss() -> None:
    conn = _Conn(row={"lineup": "[1, 2]"})
    assert get_suggested_lineup(conn, "user-1", 42, 12, "abc") is None
