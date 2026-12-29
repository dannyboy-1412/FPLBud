"""Asked for "my GW16 team", the chat said it could only see the current squad (28 December 2026)."""

import asyncio
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import ENTRY_ID, FROZEN_NOW, SEASON, USER_ID, squad_ids
from psycopg.rows import dict_row
from psycopg.types.json import Json

from api.chat.tools import fpl_feed, past_squad
from api.chat.tools.past_squad import SquadNow, get_my_past_squad, past_squad_view
from fplcore.chat.evidence import decision_kind
from fplcore.chat.loop import tool_label
from fplcore.chat.types import ToolCall, ToolContext, ToolResult
from fplcore.client import FplNotFoundError
from fplcore.models import PicksPayload

LATEST_GW = 8  # The last deadline to pass in the frozen world.
SQUAD = squad_ids()
SOLD, BOUGHT = 901, SQUAD[14]


def _picks(ids: list[int], *, chip: str | None = None, points: int = 61, **extra: Any) -> PicksPayload:
    return PicksPayload.model_validate(
        {
            "picks": [
                {
                    "element": player_id,
                    "position": place,
                    "multiplier": 2 if place == 10 else 1 if place <= 11 else 0,
                    "is_captain": place == 10,
                    "is_vice_captain": place == 9,
                }
                for place, player_id in enumerate(ids, start=1)
            ],
            "active_chip": chip,
            "entry_history": {"points": points, "event_transfers_cost": 4},
            **extra,
        }
    )


PAST = [*SQUAD[:14], SOLD]
PLAYERS = {pid: {"id": pid, "name": f"P{pid}", "team": "ARS", "position": "MID"} for pid in {*SQUAD, SOLD}}
FINAL = {"id": 6, "finished": True, "average_entry_score": 50}


def _view(past: PicksPayload, now: SquadNow | None = None, **over: Any) -> tuple[dict[str, Any], str]:
    data, notes = past_squad_view(6, past, now or SquadNow(8, SQUAD), PLAYERS, over.get("points", {}), over.get("meta", FINAL))
    return data, " ".join(notes)


def test_the_past_squad_comes_with_what_has_changed_since() -> None:
    data, notes = _view(_picks(PAST), points={SQUAD[0]: 7})
    assert (data["gw"], data["points"], data["transfer_cost"], data["average_points"]) == (6, 61, 4, 50)
    assert [len(data["starters"]), len(data["bench"])] == [11, 4]
    assert data["captain"]["id"] == SQUAD[9] and data["vice"]["id"] == SQUAD[8]
    assert data["starters"][0]["points"] == 7 and "points" not in data["starters"][1]
    assert [row["id"] for row in data["squad_now"]["left_since"]] == [SOLD]
    assert [row["id"] for row in data["squad_now"]["joined_since"]] == [BOUGHT]
    assert data["bench"][-1]["in_squad_now"] is False and data["bench"][0]["in_squad_now"] is True
    assert data["chip"] is None and "Free Hit" not in notes
    assert "suggest them to the squad now" in notes


@pytest.mark.parametrize(
    ("chip", "label"), [("wildcard", "Wildcard"), ("bboost", "Bench Boost"), ("3xc", "Triple Captain"), ("freehit", "Free Hit")]
)
def test_the_chip_is_named_as_managers_know_it(chip: str, label: str) -> None:
    data, notes = _view(_picks(PAST, chip=chip))
    assert data["chip"] == label
    assert ("went back" in notes) is (chip == "freehit")


def test_an_unchanged_squad_says_so() -> None:
    data, notes = _view(_picks(SQUAD))
    assert data["squad_now"] == {"gw": 8, "left_since": [], "joined_since": []}
    assert "same 15 players" in notes


def test_automatic_subs_and_a_passed_armband_are_named() -> None:
    past = _picks(PAST, automatic_subs=[{"element_in": SQUAD[2], "element_out": SQUAD[12]}])
    past.picks[9].multiplier, past.picks[8].multiplier = 0, 2
    data, notes = _view(past)
    assert data["automatic_subs"][0]["on"]["id"] == SQUAD[2] and data["automatic_subs"][0]["off"]["id"] == SQUAD[12]
    assert data["armband_went_to_vice"] is True and "after automatic_subs" in notes


def test_points_of_a_gameweek_still_on_are_not_called_final() -> None:
    data, _ = _view(_picks(PAST), meta={"id": 6, "finished": False, "average_entry_score": 0})
    assert data["status"] == "points_can_still_change" and data["average_points"] is None


def test_only_a_published_squad_can_hide_transfers() -> None:
    assert "hides transfers" in _view(_picks(PAST))[1]
    assert "hides transfers" not in _view(_picks(PAST), SquadNow(9, SQUAD, published=False))[1]


def _ran() -> list[tuple[ToolCall, ToolResult]]:
    call = ToolCall(id="c", name="get_my_past_squad", arguments={"gameweek": 16}, raw_arguments="{}")
    return [(call, ToolResult(ok=True, data={}))]


@pytest.mark.parametrize("asked", ["get my GW16 team instead and suggest changes", "suggest changes to my gameweek 16 squad"])
def test_changes_to_an_earlier_team_are_advice(asked: str) -> None:
    assert decision_kind(_ran(), asked) == "squad"


@pytest.mark.parametrize("asked", ["what was my GW16 team?", "show me my GW 16 squad", "who did I captain in GW12?"])
def test_looking_at_an_earlier_team_is_a_lookup(asked: str) -> None:
    assert decision_kind(_ran(), asked) is None


def test_the_tool_has_its_own_label() -> None:
    assert tool_label(get_my_past_squad.name, None) == "Reading your earlier squad"


# ---------- against the frozen world, with a fake FPL ----------


@contextmanager
def _open() -> Iterator[Any]:
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], row_factory=dict_row) as conn:
        conn.execute("set search_path to fpl, public")
        yield conn


class FakeFpl:
    def __init__(self, squads: dict[int, PicksPayload] | None = None, fault: Exception | None = None) -> None:
        self.squads = squads or {}
        self.fault = fault
        self.asked: list[tuple[int, int]] = []

    async def __aenter__(self) -> "FakeFpl":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def entry_picks(self, entry_id: int, event: int) -> PicksPayload:
        self.asked.append((entry_id, event))
        if self.fault:
            raise self.fault
        if event not in self.squads:
            raise FplNotFoundError("picks")
        return self.squads[event]


@pytest.fixture(scope="module")
def world() -> None:
    load_world(os.environ["TEST_DATABASE_URL"])


@pytest.fixture
def save_squad(world: None) -> Iterator[Callable[..., None]]:
    """Changes the saved squad for one test."""

    def save(
        *,
        active_chip: str | None = None,
        overrides: dict[str, Any] | None = None,
        chips_used: list[dict[str, Any]] | None = None,
    ) -> None:
        with _open() as conn:
            conn.execute(
                "update team_snapshots set active_chip = %s, overrides = %s, chips_used = %s where created_by = %s",
                [active_chip, Json(overrides) if overrides else None, Json(chips_used or []), USER_ID],
            )

    yield save
    save()


def _ask(monkeypatch: pytest.MonkeyPatch, fake: FakeFpl, gameweek: int, *, has_team: bool = True) -> ToolResult:
    monkeypatch.setattr(fpl_feed, "client_factory", lambda settings: fake)
    ctx = ToolContext(
        user_id=USER_ID, entry_id=None, season_id=SEASON, weights={}, snapshot_id=1, data_version=1,
        now=FROZEN_NOW, has_team=has_team, open_conn=_open,
    )
    return get_my_past_squad.handler(ctx, get_my_past_squad.args_model(gameweek=gameweek), None)


def _code(result: ToolResult) -> str | None:
    return result.error.code if result.error else None


@pytest.mark.db
def test_it_reads_the_signed_in_users_own_squad(world: None, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFpl({6: _picks(PAST)})
    result = _ask(monkeypatch, fake, 6)
    assert result.ok and result.data is not None
    assert fake.asked == [(ENTRY_ID, 6)]
    assert str(ENTRY_ID) not in result.to_model_text()
    assert all(row["name"] and row["team"] for row in result.data["starters"])
    assert [row["id"] for row in result.data["squad_now"]["joined_since"]] == [BOUGHT]


@pytest.mark.db
def test_a_gameweek_without_a_public_squad_is_explained(world: None, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFpl()
    ahead = _ask(monkeypatch, fake, LATEST_GW + 1)
    assert _code(ahead) == "NO_DATA" and "has not passed" in ahead.error.message
    assert f"GW {LATEST_GW}" in (ahead.error.hint or "") and fake.asked == []
    not_yet = _ask(monkeypatch, fake, LATEST_GW)
    assert _code(not_yet) == "NO_DATA" and "not published" in not_yet.error.message
    before_the_team = _ask(monkeypatch, fake, 2)
    assert _code(before_the_team) == "NOT_FOUND" and "created after" in (before_the_team.error.hint or "")


@pytest.mark.db
def test_no_saved_team_asks_for_one(world: None, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFpl({6: _picks(PAST)})
    assert _code(_ask(monkeypatch, fake, 6, has_team=False)) == "NO_TEAM_SAVED"
    assert fake.asked == []


@pytest.mark.db
def test_a_dead_or_slow_fpl_is_a_plain_failure(world: None, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _code(_ask(monkeypatch, FakeFpl(fault=httpx.ConnectError("down")), 6)) == "UNAVAILABLE"

    class Slow(FakeFpl):
        async def entry_picks(self, entry_id: int, event: int) -> PicksPayload:
            await asyncio.sleep(30)
            raise AssertionError

    monkeypatch.setattr(past_squad, "PICKS_LIMIT_S", 0.3)
    began = time.monotonic()
    assert _code(_ask(monkeypatch, Slow(), 6)) == "UNAVAILABLE"
    assert time.monotonic() - began < 3


FREE_HIT_TEAM = [*SQUAD[:12], 902, 903, 904]


@pytest.mark.db
@pytest.mark.parametrize("gameweek", [6, LATEST_GW - 1, LATEST_GW])
def test_after_a_free_hit_the_squad_now_is_the_one_fpl_put_back(
    save_squad: Callable[..., None], monkeypatch: pytest.MonkeyPatch, gameweek: int
) -> None:
    save_squad(chips_used=[{"name": "freehit", "event": LATEST_GW}])
    squads = {6: _picks(PAST), 7: _picks(SQUAD), 8: _picks(FREE_HIT_TEAM, chip="freehit")}
    fake = FakeFpl(squads)
    result = _ask(monkeypatch, fake, gameweek)
    assert result.data is not None
    assert fake.asked == [(ENTRY_ID, gameweek)]
    now = result.data["squad_now"]
    assert now["gw"] == LATEST_GW
    joined = {6: [BOUGHT], 7: [], 8: SQUAD[12:]}[gameweek]
    assert [row["id"] for row in now["joined_since"]] == joined
    notes = " ".join(result.notes)
    assert f"put back after the GW {LATEST_GW} Free Hit" in notes
    assert ("are not transfers" in notes) is (gameweek == LATEST_GW)


@pytest.mark.db
def test_a_lineup_the_manager_sent_is_the_squad_now(
    save_squad: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Free Hit planned for the next deadline has not gone back."""
    save_squad(active_chip="freehit", overrides={"current_team": {"for_event": 9, "source": "fpl"}})
    fake = FakeFpl({6: _picks(PAST)})
    result = _ask(monkeypatch, fake, 6)
    assert result.data is not None and result.data["squad_now"]["gw"] == 9
    assert fake.asked == [(ENTRY_ID, 6)] and "put back" not in " ".join(result.notes)
