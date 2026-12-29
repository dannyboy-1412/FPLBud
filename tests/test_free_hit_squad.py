"""A Free Hit team lasts one gameweek. The next deadline starts from the squad before it."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import FROZEN_NOW, USER_ID
from psycopg.rows import dict_row
from psycopg.types.json import Json

from api import services
from api.chat.context import build_context
from api.services import _entry_payload, snapshot_from_cache
from fplcore.chat.prompt import render_context
from fplcore.current_team import CurrentPick, CurrentTeam
from fplcore.db import set_search_path
from fplcore.models import Entry, EntryHistory, PicksPayload, TransferRow
from fplcore.settings import Settings
from fplcore.team_import import TeamSnapshot

SEASON = "2026/27"
OWN = list(range(1, 16))
FREE_HIT = [*range(1, 11), *range(21, 26)]


def _picks(ids: list[int], *, chip: str | None = None, bank: int = 0, value: int = 1000) -> PicksPayload:
    return PicksPayload.model_validate(
        {
            "picks": [
                {"element": pid, "position": place, "multiplier": int(place <= 11), "is_captain": place == 11}
                for place, pid in enumerate(ids, start=1)
            ],
            "active_chip": chip,
            "entry_history": {"bank": bank, "value": value},
        }
    )


class Fpl:
    """FPL's public pages for a manager whose latest published gameweek is 8."""

    def __init__(self, squads: dict[int, PicksPayload], transfers: list[TransferRow] | None = None) -> None:
        self.squads = squads
        self.transfers = transfers or []
        self.asked: list[int] = []

    async def entry_picks(self, _entry_id: int, event: int) -> PicksPayload:
        self.asked.append(event)
        return self.squads[event]

    async def entry_history(self, _entry_id: int) -> EntryHistory:
        return EntryHistory.model_validate(
            {
                "current": [{"event": event} for event in self.squads],
                "chips": [
                    {"name": squad.active_chip, "event": event}
                    for event, squad in self.squads.items()
                    if squad.active_chip
                ],
            }
        )

    async def entry_transfers(self, _entry_id: int) -> list[TransferRow]:
        return self.transfers


async def _snapshot(fpl: Fpl, current: CurrentTeam | None = None) -> TeamSnapshot:
    # last_deadline_bank is the Free Hit team's own money in a Free Hit week.
    entry = Entry(id=7, name="Test FC", current_event=8, last_deadline_bank=99, last_deadline_value=1111)
    payload = await _entry_payload(fpl, entry)  # type: ignore[arg-type]
    bootstrap: Any = SimpleNamespace(
        elements=[
            SimpleNamespace(
                id=pid, web_name=f"P{pid}", team=1, element_type=3, now_cost=60, cost_change_start=10, status="a",
                chance_of_playing_next_round=None, news="", minutes=0, starts=0,
            )
            for pid in range(1, 31)
        ],
        chips=[],
        game_settings=SimpleNamespace(max_extra_free_transfers=4),
    )
    return snapshot_from_cache(payload, bootstrap, SEASON, None, current)


def _ids(snapshot: TeamSnapshot) -> list[int]:
    return [int(pick["element"]) for pick in snapshot.picks]


def _move(player_in: int, player_out: int, event: int, cost: int) -> TransferRow:
    return TransferRow(
        element_in=player_in, element_in_cost=cost, element_out=player_out, element_out_cost=50, event=event,
        time=datetime(2026, 10, event, tzinfo=UTC),
    )


def _sent(ids: list[int], **extra: Any) -> CurrentTeam:
    return CurrentTeam(
        season_id=SEASON, entry_id=7, for_event=9, source="fpl", saved_at=datetime.now(UTC),
        picks=[CurrentPick(element=pid, position=place, is_captain=place == 1) for place, pid in enumerate(ids, 1)],
        **extra,
    )


async def test_after_a_free_hit_the_squad_is_the_one_before_it() -> None:
    fpl = Fpl({6: _picks(FREE_HIT), 7: _picks(OWN, bank=0, value=1003), 8: _picks(FREE_HIT, chip="freehit", bank=42)})
    snapshot = await _snapshot(fpl)
    assert _ids(snapshot) == OWN
    assert [row["element"] for row in snapshot.squad_players] == OWN
    assert set(snapshot.selling_prices) == {str(pid) for pid in OWN}
    # An empty bank is a real figure, not a missing one.
    assert (snapshot.bank, snapshot.team_value) == (0, 1003)
    assert snapshot.event == 8
    assert snapshot.active_chip is None
    assert snapshot.chips_used == [{"name": "freehit", "event": 8}]
    assert not snapshot.unlimited_transfers
    assert snapshot.after_free_hit


async def test_free_hit_buys_do_not_set_a_selling_price() -> None:
    """Player 1 was bought for 5.0, and bought again at 5.8 for one week. Only the first price lasts."""
    fpl = Fpl(
        {7: _picks(OWN), 8: _picks(FREE_HIT, chip="freehit")},
        [_move(1, 30, 5, 50), _move(1, 29, 8, 58)],
    )
    assert (await _snapshot(fpl)).selling_prices["1"] == 55


async def test_a_normal_week_keeps_its_published_squad() -> None:
    fpl = Fpl({6: _picks(FREE_HIT, chip="freehit"), 7: _picks(FREE_HIT), 8: _picks(OWN, bank=5)})
    snapshot = await _snapshot(fpl)
    assert _ids(snapshot) == OWN
    assert snapshot.bank == 5
    assert fpl.asked == [8]
    assert not snapshot.after_free_hit


@pytest.mark.parametrize("chip", ["wildcard", "3xc"])
async def test_another_chip_keeps_its_squad_and_is_spent(chip: str) -> None:
    snapshot = await _snapshot(Fpl({7: _picks(FREE_HIT), 8: _picks(OWN, chip=chip)}))
    assert _ids(snapshot) == OWN
    assert not snapshot.unlimited_transfers


async def test_a_planned_free_hit_is_the_squad_for_the_next_deadline() -> None:
    fpl = Fpl({7: _picks(FREE_HIT), 8: _picks(OWN, bank=5)})
    snapshot = await _snapshot(fpl, _sent(FREE_HIT, active_chip="freehit", bank=1))
    assert _ids(snapshot) == FREE_HIT
    assert snapshot.bank == 1
    assert snapshot.active_chip == "freehit"
    assert snapshot.unlimited_transfers
    assert not snapshot.after_free_hit


async def test_a_sent_lineup_wins_after_a_free_hit() -> None:
    fpl = Fpl({7: _picks(OWN, bank=3), 8: _picks(FREE_HIT, chip="freehit", bank=42)})
    sent = [*OWN[:14], 30]
    snapshot = await _snapshot(fpl, _sent(sent))
    assert _ids(snapshot) == sent
    # The manager did not send a bank, so it is the one that went with their own squad.
    assert snapshot.bank == 3
    assert not snapshot.after_free_hit


class Client:
    """Stands in for FplClient, with the pages of the manager in the test world."""

    pages: Fpl

    def __init__(self, _settings: Settings) -> None: ...

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(self, *_exc: object) -> None: ...

    async def bootstrap_static(self) -> Any:
        return SimpleNamespace(elements=[], chips=[], game_settings=SimpleNamespace(max_extra_free_transfers=4))

    async def entry(self, entry_id: int) -> Entry:
        return Entry(id=entry_id, name="Synthetic FC", current_event=8)

    async def entry_picks(self, entry_id: int, event: int) -> PicksPayload:
        return await self.pages.entry_picks(entry_id, event)

    async def entry_history(self, entry_id: int) -> EntryHistory:
        return await self.pages.entry_history(entry_id)

    async def entry_transfers(self, entry_id: int) -> list[TransferRow]:
        return await self.pages.entry_transfers(entry_id)


@pytest.mark.db
async def test_chat_replaces_a_saved_free_hit_team(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Free Hit team was saved for the same gameweek, so no later deadline would replace it."""
    monkeypatch.setattr(services, "FplClient", Client)
    with psycopg.connect(load_world(), row_factory=dict_row) as conn:
        set_search_path(conn)
        saved = conn.execute("select picks from team_snapshots where created_by = %s", [USER_ID]).fetchone()
        assert saved
        own = [int(pick["element"]) for pick in saved["picks"]]
        others = conn.execute("select id from players where id <> all(%s) order by id limit 5", [own]).fetchall()
        free_hit = [*own[:10], *(int(row["id"]) for row in others)]
        conn.execute("update gameweeks set deadline_time = deadline_time + (now() - %s)", [FROZEN_NOW])
        conn.execute(
            "update team_snapshots set active_chip = 'freehit', picks = %s where created_by = %s",
            [Json([pick.model_dump() for pick in _picks(free_hit).picks]), USER_ID],
        )
        conn.commit()
        Client.pages = Fpl({7: _picks(own, bank=3), 8: _picks(free_hit, chip="freehit", bank=42)})
        assert await services.refresh_published_squad(conn, Settings(), USER_ID)
        view = build_context(conn, USER_ID)
        assert [row.player_id for row in [*view.starters, *view.bench]] == own
        assert view.bank_m == 0.3
        assert "the squad FPL put back after the GW 8 Free Hit" in render_context(view)
        conn.commit()
        # The squad that replaced it is right, so the next question does not ask FPL again.
        Client.pages.asked.clear()
        assert await services.refresh_published_squad(conn, Settings(), USER_ID) is None
