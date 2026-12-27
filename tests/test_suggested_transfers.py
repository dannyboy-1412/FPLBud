from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from api import services
from fplcore.settings import Settings


class _Result:
    def __init__(self, row: dict | None) -> None:
        self._row = row

    def fetchone(self) -> dict | None:
        return self._row


class _Conn:
    def __init__(self, *, weights: dict | None) -> None:
        self.statements: list[tuple[str, list | None]] = []
        self.weights = weights
        self.commits = 0

    def execute(self, sql: str, params: list | None = None) -> _Result:
        self.statements.append((" ".join(sql.split()), list(params) if params is not None else None))
        return _Result({"fpl_entry_id": 42, "weights": self.weights})

    def commit(self) -> None:
        self.commits += 1


class _Db:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    async def run(self, work: Any, *args: Any, **kwargs: Any) -> Any:
        return work(self.conn, *args, **kwargs)


def _squad() -> list[dict]:
    squad: list[dict] = []
    player_id = 1
    for position, count in [(1, 2), (2, 5), (3, 5), (4, 3)]:
        for _ in range(count):
            squad.append(
                {
                    "element": player_id,
                    "team_id": (player_id % 5) + 1,
                    "position_id": position,
                    "web_name": f"P{player_id}",
                    "now_cost": 50,
                    "status": "a",
                    "news": "",
                    "minutes": 90,
                }
            )
            player_id += 1
    return squad


def _snapshot(squad: list[dict], *, free_transfers: int = 2) -> SimpleNamespace:
    return SimpleNamespace(
        season_id="2026/27",
        squad_players=squad,
        free_transfers=free_transfers,
        bank=15,
        selling_prices={str(player["element"]): 50 for player in squad},
    )


def _wire(monkeypatch: pytest.MonkeyPatch, squad: list[dict]) -> dict:
    box: dict[tuple, dict] = {}
    seen: dict[str, Any] = {"worked_out": 0, "inputs": "today", "ft": None}

    async def load(db: object, client: object, entry_id: int) -> tuple[dict, SimpleNamespace]:
        assert entry_id == 42
        return {}, SimpleNamespace(teams=[])

    def get(conn: object, user_id: object, entry_id: int, gameweek: int, squad_hash: str) -> dict | None:
        return box.get((user_id, entry_id, gameweek, squad_hash))

    def save(conn: object, *, user_id: object, entry_id: int, gameweek: int, squad_hash: str, advice: dict) -> None:
        box[(user_id, entry_id, gameweek, squad_hash)] = advice

    def advise(players: list, *, bank: int, free_transfers: int, book: object) -> dict[str, Any]:
        seen["worked_out"] += 1
        seen["ft"] = free_transfers
        return {"action": "roll", "summary": f"Answer {seen['worked_out']}"}

    monkeypatch.setattr(services, "fetch_merged_entry", load)
    monkeypatch.setattr(services, "snapshot_from_cache", lambda *args, **kwargs: _snapshot(squad))
    monkeypatch.setattr(services, "get_current_team", lambda *_args: None)
    monkeypatch.setattr(services, "current_season_id", lambda conn: "2026/27")
    monkeypatch.setattr(services, "_transfer_opts", lambda conn, snapshot, weights: [SimpleNamespace(id=1)])
    monkeypatch.setattr(services.stats_repo, "next_gw_id", lambda conn, season_id: 12)
    monkeypatch.setattr(services, "next_ratings", lambda *_args: None)
    monkeypatch.setattr(services, "rate_options", lambda _data, options: options)
    monkeypatch.setattr(services, "inputs_hash", lambda *args: seen["inputs"])
    monkeypatch.setattr(services, "get_suggested_transfers", get)
    monkeypatch.setattr(services, "save_suggested_transfers", save)
    monkeypatch.setattr(services, "advise_transfers", advise)
    return seen


async def test_stored_advice_is_returned_until_something_behind_it_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _wire(monkeypatch, _squad())
    conn = _Conn(weights={"form": 0.4})
    first = await services.build_suggested_transfers(_Db(conn), Settings(), "user-1")
    second = await services.build_suggested_transfers(_Db(conn), Settings(), "user-1")
    assert first == second == {"action": "roll", "summary": "Answer 1", "inputs": "today"}
    assert (seen["worked_out"], seen["ft"], conn.commits) == (1, 2, 1)

    seen["inputs"] = "after an injury"
    third = await services.build_suggested_transfers(_Db(conn), Settings(), "user-1")
    assert third["summary"] == "Answer 2"


async def test_missing_metrics_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(monkeypatch, _squad())
    monkeypatch.setattr(services, "_transfer_opts", lambda conn, snapshot, weights: [])
    with pytest.raises(HTTPException) as failure:
        await services.build_suggested_transfers(_Db(_Conn(weights=None)), Settings(), "user-1")
    assert failure.value.status_code == 503
