from types import SimpleNamespace
from typing import Any

import pytest

from api import services
from fplcore.settings import Settings
from fplcore.transfer_advice import TransferSuggestion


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
    seen = {"choose": 0, "cap": 0, "allow": None, "ft": None}

    async def load(db: object, client: object, entry_id: int) -> tuple[dict, SimpleNamespace]:
        assert entry_id == 42
        return {}, SimpleNamespace(teams=[])

    def get(conn: object, user_id: object, entry_id: int, gameweek: int, squad_hash: str) -> dict | None:
        return box.get((user_id, entry_id, gameweek, squad_hash))

    def save(conn: object, *, user_id: object, entry_id: int, gameweek: int, squad_hash: str, advice: dict) -> None:
        box[(user_id, entry_id, gameweek, squad_hash)] = advice

    async def choose(
        players: list,
        *,
        bank: int,
        free_transfers: int,
        squad_notes: list,
        team_names: dict,
        fixtures_by_team: dict,
        settings: Settings,
        allow_llm: bool,
        client: object = None,
    ) -> TransferSuggestion:
        seen["choose"] += 1
        seen["allow"] = allow_llm
        seen["ft"] = free_transfers
        return TransferSuggestion(
            action="roll",
            free_transfers=free_transfers,
            moves=[],
            summary="Roll both free transfers. No move is a clear upgrade.",
            source="policy" if not allow_llm else "llm",
        )

    def cap(conn: object, limit: int) -> bool:
        seen["cap"] += 1
        return True

    monkeypatch.setattr(services, "fetch_merged_entry", load)
    monkeypatch.setattr(services, "snapshot_from_cache", lambda *args, **kwargs: _snapshot(squad))
    monkeypatch.setattr(services, "get_current_team", lambda *_args: None)
    monkeypatch.setattr(services, "current_season_id", lambda conn: "2026/27")
    monkeypatch.setattr(services, "_transfer_opts", lambda conn, snapshot, weights: [object()])
    monkeypatch.setattr(services.stats_repo, "next_gw_id", lambda conn, season_id: 12)
    monkeypatch.setattr(services, "_transfer_fixtures", lambda conn, season_id, next_gw: {})
    monkeypatch.setattr(services, "get_suggested_transfers", get)
    monkeypatch.setattr(services, "save_suggested_transfers", save)
    monkeypatch.setattr(services, "choose_transfers", choose)
    monkeypatch.setattr(services, "try_llm_cap", cap)
    return seen


def _settings(**overrides: object) -> Settings:
    values = {"llm_api_key": "test-key", "llm_model": "test/model", "llm_daily_call_cap": 200}
    values.update(overrides)
    return Settings(**values)


async def test_cached_transfer_plan_skips_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    squad = _squad()
    seen = _wire(monkeypatch, squad)
    conn = _Conn(weights={"form": 0.4})
    first = await services.build_suggested_transfers(_Db(conn), _settings(), "user-1")
    second = await services.build_suggested_transfers(_Db(conn), _settings(), "user-1")

    assert first["action"] == "roll"
    assert second == first
    assert seen["choose"] == 1
    assert seen["cap"] == 1
    assert seen["ft"] == 2
    assert conn.commits == 2


async def test_missing_model_does_not_spend_the_daily_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    squad = _squad()
    seen = _wire(monkeypatch, squad)
    conn = _Conn(weights={"form": 1})
    result = await services.build_suggested_transfers(_Db(conn), _settings(llm_api_key="", llm_model=""), "user-1")
    assert seen["cap"] == 0
    assert seen["allow"] is False
    assert result["source"] == "policy"
    assert result["incomings"] == []
