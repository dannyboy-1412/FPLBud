"""A lineup changed since the last deadline is the one the site, the solver and chat all use."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import jwt
import psycopg
import pytest
from evals.chat.world.load import load_world
from evals.chat.world.synthetic import ENTRY_ID, FROZEN_NOW, USER_ID
from fastapi import FastAPI
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from api import auth, services
from api.chat.context import build_context
from api.deps import get_settings_dep
from api.limiter import limiter
from api.routers import me, stats, suggestions
from fplcore.agent.queue import RunTakenOver, claim_run, update_progress
from fplcore.chat.prompt import render_context
from fplcore.current_team import CurrentPick
from fplcore.db import set_search_path
from fplcore.db.repos import get_current_team
from fplcore.lineup import LineupRejected, check_picks
from fplcore.models import Element, Entry, EntryHistory, PicksPayload
from fplcore.settings import Settings
from ingest import run as ingest_run

pytestmark = pytest.mark.db

SECRET = "a-test-secret-that-is-long-enough-for-hs256"
HEADERS = {
    "Authorization": "Bearer "
    + jwt.encode({"sub": USER_ID, "aud": "authenticated", "exp": int(time.time()) + 3600}, SECRET, algorithm="HS256")
}


class Fpl:
    """What FPL publishes: picks from the last deadline and nothing newer."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        row = conn.execute("select picks from team_snapshots where created_by = %s", [USER_ID]).fetchone()
        assert row
        rows = conn.execute("select * from players").fetchall()
        self.elements = [
            Element.model_validate(
                {**{key: value or 0 for key, value in player.items()}, "team": player["team_id"],
                 "element_type": player["position_id"], "status": player["status"], "news": ""}
            )
            for player in rows
        ]
        self.positions = {element.id: element.element_type for element in self.elements}
        self.picks = self.legal([int(pick["element"]) for pick in row["picks"]])
        self.event = 8
        self.settings = Settings(supabase_jwt_secret=SECRET, super_user_emails="", llm_api_key="", llm_model="")

    def legal(self, ids: list[int], shape: tuple[int, int, int] = (4, 4, 2)) -> list[dict[str, Any]]:
        by_position = {place: [pid for pid in ids if self.positions[pid] == place] for place in (1, 2, 3, 4)}
        defenders, midfielders, forwards = shape
        starters = (
            by_position[1][:1] + by_position[2][:defenders] + by_position[3][:midfielders] + by_position[4][:forwards]
        )
        bench = by_position[1][1:] + [pid for pid in ids if pid not in starters and self.positions[pid] != 1]
        return [
            {
                "element": pid,
                "position": index,
                "is_captain": index == 11,
                "is_vice_captain": index == 2,
                "multiplier": 2 if index == 11 else int(index < 11),
            }
            for index, pid in enumerate(starters + bench, start=1)
        ]

    async def fetch(self, *_args: Any) -> tuple[dict[str, Any], Any]:
        payload = {
            "entry": {"id": ENTRY_ID, "name": "Synthetic FC", "current_event": self.event},
            "picks": {"picks": self.picks, "active_chip": None, "entry_history": {"bank": 5, "value": 1000}},
            "history": {"current": [], "chips": []},
            "transfers": [],
        }
        bootstrap = SimpleNamespace(
            elements=self.elements, chips=[], teams=[], game_settings=SimpleNamespace(max_extra_free_transfers=4)
        )
        return payload, bootstrap


@pytest.fixture
def pool() -> Iterator[ConnectionPool]:
    url = load_world()
    with psycopg.connect(url) as conn:
        conn.execute("update fpl.gameweeks set deadline_time = deadline_time + (now() - %s)", [FROZEN_NOW])
    with ConnectionPool(
        url, min_size=1, max_size=4, kwargs={"row_factory": dict_row, "prepare_threshold": None},
        configure=set_search_path, open=True,
    ) as opened:
        yield opened


@pytest.fixture
def fpl(pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fpl]:
    with pool.connection() as conn:
        fake = Fpl(conn)

    async def kickoff(_settings: Settings) -> None:
        return None

    for module in (me, stats, suggestions):
        monkeypatch.setattr(module, "fetch_entry_or_404", fake.fetch)
    monkeypatch.setattr(services, "fetch_entry_or_404", fake.fetch)
    monkeypatch.setattr(me, "kickoff", kickoff)
    monkeypatch.setattr(auth, "_jwks", lambda settings: None)
    limiter.reset()
    yield fake
    limiter.reset()


@pytest.fixture
async def client(pool: ConnectionPool, fpl: Fpl) -> Any:
    app = FastAPI()
    app.state.db_pool = pool
    app.state.limiter = limiter
    for module in (me, stats, suggestions):
        app.include_router(module.router)
    app.dependency_overrides[get_settings_dep] = lambda: fpl.settings
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS
    ) as opened:
        yield opened


def body(picks: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"entry_id": ENTRY_ID, "source": "fpl", "picks": picks, **extra}


def ids(picks: list[dict[str, Any]]) -> list[int]:
    return [pick["element"] for pick in picks]


def lineup(team: dict[str, Any]) -> list[int]:
    return [p["element"] for p in sorted(team["squad_players"], key=lambda p: p["squad_position"])]


async def test_new_formation_reaches_the_site_and_the_chat_agent(
    client: httpx.AsyncClient, pool: ConnectionPool, fpl: Fpl
) -> None:
    before = (await client.get("/me/team")).json()
    assert lineup(before) == ids(fpl.picks)
    assert before["lineup_source"] == "published"

    changed = fpl.legal(ids(fpl.picks), (4, 3, 3))
    assert ids(changed)[:11] != ids(fpl.picks)[:11]
    saved = await client.put("/me/team/current", json=body(changed, bank=12, free_transfers=0))
    assert saved.status_code == 200, saved.text
    assert saved.json()["for_event"] == 9

    after = (await client.get("/me/team")).json()
    assert lineup(after) == ids(changed)
    assert (after["lineup_source"], after["bank"], after["free_transfers"]) == ("fpl", 12, 0)
    assert (await client.get("/me")).json()["current_team_saved_at"]
    with pool.connection() as conn:
        view = build_context(conn, USER_ID)
        assert [row.player_id for row in view.starters] == ids(changed)[:11]
        assert [row.player_id for row in view.bench] == ids(changed)[11:]
        text = render_context(view)
        assert "current GW 9 lineup, sent from their FPL page" in text
        assert "published" not in text.split("SQUAD")[1].split("\n")[0]
        run = conn.execute("select * from agent_runs where id = %s", [saved.json()["run_id"]]).fetchone()
        assert run and run["snapshot_id"] == view.snapshot_id
    for reply in (await client.get("/me/stats/squad"), await client.post("/me/suggested-xi")):
        assert reply.status_code == 200, reply.text


async def test_a_transfer_already_made_is_used_for_transfer_advice(client: httpx.AsyncClient, fpl: Fpl) -> None:
    owned = ids(fpl.picks)
    leaving = next(pid for pid in owned if fpl.positions[pid] == 3)
    arriving = next(e.id for e in fpl.elements if e.element_type == 3 and e.id not in owned)
    squad = [arriving if pid == leaving else pid for pid in owned]
    reply = await client.put("/me/team/current", json=body(fpl.legal(squad), bank=0, free_transfers=0))
    assert reply.status_code == 200, reply.text
    assert arriving in lineup((await client.get("/me/team")).json())
    advice = await client.post("/me/suggested-transfers")
    assert advice.status_code == 200, advice.text
    assert advice.json()["free_transfers"] == 0
    assert leaving not in [move["out_id"] for option in advice.json()["options"] for move in option["moves"]]
    plan = await client.post("/suggestions", json={"entry_id": ENTRY_ID})
    assert plan.status_code == 200, plan.text
    used = {row["id"] for row in plan.json()["xi"] + plan.json()["bench"]}
    assert leaving not in used or any(move["in"] == leaving for move in plan.json()["transfers"])


async def test_published_picks_take_over_after_the_deadline(client: httpx.AsyncClient, fpl: Fpl) -> None:
    changed = fpl.legal(ids(fpl.picks), (4, 3, 3))
    await client.put("/me/team/current", json=body(changed))
    fpl.event = 9
    fpl.picks = fpl.legal(ids(fpl.picks), (3, 5, 2))
    team = (await client.get("/me/team")).json()
    assert lineup(team) == ids(fpl.picks)
    assert team["lineup_source"] == "published"


async def test_going_back_to_an_earlier_lineup_makes_it_current_again(
    client: httpx.AsyncClient, pool: ConnectionPool, fpl: Fpl
) -> None:
    first, second = fpl.legal(ids(fpl.picks), (4, 3, 3)), fpl.legal(ids(fpl.picks), (3, 5, 2))
    for picks in (first, second, first):
        assert (await client.put("/me/team/current", json=body(picks))).status_code == 200
    with pool.connection() as conn:
        assert [row.player_id for row in build_context(conn, USER_ID).starters] == ids(first)[:11]
    assert (await client.delete("/me/team/current")).status_code == 200
    assert (await client.get("/me")).json()["current_team_saved_at"] is None
    with pool.connection() as conn:
        view = build_context(conn, USER_ID)
        assert view.lineup_source == "published"
        assert [row.player_id for row in view.starters] == ids(fpl.picks)[:11]


async def test_editing_here_keeps_the_money_synced_from_fpl(client: httpx.AsyncClient, fpl: Fpl) -> None:
    await client.put("/me/team/current", json=body(fpl.picks, bank=33, free_transfers=2, active_chip="bboost"))
    edited = fpl.legal(ids(fpl.picks), (4, 3, 3))
    reply = await client.put("/me/team/current", json=body(edited, source="manual", bank=900))
    assert reply.status_code == 200, reply.text
    team = (await client.get("/me/team")).json()
    assert lineup(team) == ids(edited)
    assert (team["bank"], team["free_transfers"], team["active_chip"]) == (33, 2, "bboost")


async def test_bad_lineups_are_refused(client: httpx.AsyncClient, pool: ConnectionPool, fpl: Fpl) -> None:
    other = {**body(fpl.picks), "entry_id": ENTRY_ID + 1}
    assert (await client.put("/me/team/current", json=other)).status_code == 409
    outsider = next(e.id for e in fpl.elements if e.element_type == 3 and e.id not in ids(fpl.picks))
    swapped = [dict(pick) for pick in fpl.picks]
    next(pick for pick in swapped if fpl.positions[pick["element"]] == 3)["element"] = outsider
    assert (await client.put("/me/team/current", json=body(swapped, source="manual"))).status_code == 409
    assert (await client.put("/me/team/current", json=body(fpl.legal(ids(fpl.picks), (2, 5, 3))))).status_code == 422
    assert (await client.put("/me/team/current", json=body(fpl.picks), headers={"Authorization": ""})).status_code == 401
    with pool.connection() as conn:
        assert get_current_team(conn, USER_ID, ENTRY_ID) is None
    no_captain = [CurrentPick(element=p["element"], position=p["position"]) for p in fpl.picks]
    with pytest.raises(LineupRejected):
        check_picks(no_captain, {element.id: element for element in fpl.elements})


async def test_import_overrides_leave_the_saved_lineup_alone(
    client: httpx.AsyncClient, pool: ConnectionPool, fpl: Fpl
) -> None:
    changed = fpl.legal(ids(fpl.picks), (4, 3, 3))
    await client.put("/me/team/current", json=body(changed))
    reply = await client.post("/me/team/import", json={"overrides": {"bank": 7, "current_team": {"picks": []}}})
    assert reply.status_code == 202, reply.text
    assert [pick["element"] for pick in reply.json()["snapshot"]["picks"]] == ids(changed)
    with pool.connection() as conn:
        kept = get_current_team(conn, USER_ID, ENTRY_ID)
        assert kept and [pick.element for pick in kept.picks] == ids(changed)


async def test_every_change_gets_a_plan_of_its_own(
    client: httpx.AsyncClient, pool: ConnectionPool, fpl: Fpl
) -> None:
    first, second = fpl.legal(ids(fpl.picks), (4, 3, 3)), fpl.legal(ids(fpl.picks), (3, 5, 2))
    await client.put("/me/team/current", json=body(first))
    with pool.connection() as conn:
        running = claim_run(conn, "worker")
        assert running
    replaced = (await client.put("/me/team/current", json=body(second))).json()["run_id"]
    assert replaced != running["id"]
    with pool.connection() as conn:
        with pytest.raises(RunTakenOver):
            update_progress(conn, running, stage="horizon_1", progress=10)
        conn.rollback()
        conn.execute("update agent_runs set status = 'succeeded', finished_at = now() where id = %s", [replaced])
    # Back to a lineup that already has a finished plan: the newest plan has to be for it.
    await client.put("/me/team/current", json=body(first))
    undone = (await client.delete("/me/team/current")).json()["run_id"]
    with pool.connection() as conn:
        active = conn.execute("select id, snapshot_id from agent_runs where status = 'queued'").fetchall()
        assert [(row["id"], row["snapshot_id"]) for row in active] == [(undone, build_context(conn, USER_ID).snapshot_id)]


async def test_scheduled_plans_drop_a_sent_lineup_once_fpl_publishes(
    client: httpx.AsyncClient, pool: ConnectionPool, fpl: Fpl, monkeypatch: pytest.MonkeyPatch
) -> None:
    await client.put("/me/team/current", json=body(fpl.legal(ids(fpl.picks), (4, 3, 3)), active_chip="wildcard"))
    published = fpl.legal(ids(fpl.picks), (3, 5, 2))

    class Client:
        def __init__(self, _settings: Settings) -> None: ...

        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *_exc: object) -> None: ...

        async def entry(self, _entry_id: int) -> Entry:
            return Entry(id=ENTRY_ID, name="Synthetic FC", current_event=fpl.event)

        async def bootstrap_static(self) -> Any:
            return (await fpl.fetch())[1]

        async def entry_picks(self, _entry_id: int, _event: int) -> PicksPayload:
            return PicksPayload.model_validate({"picks": published, "entry_history": {"bank": 5, "value": 1000}})

        async def entry_history(self, _entry_id: int) -> EntryHistory:
            return EntryHistory(current=[], chips=[])

        async def entry_transfers(self, _entry_id: int) -> list[Any]:
            return []

    @contextmanager
    def connect(*_args: Any) -> Iterator[Any]:
        with pool.connection() as conn:
            yield conn

    async def no_drain() -> int:
        return 0

    monkeypatch.setattr(ingest_run, "FplClient", Client)
    monkeypatch.setattr(ingest_run, "connect", connect)
    monkeypatch.setattr(ingest_run, "drain_queue", no_drain)
    monkeypatch.setattr(ingest_run, "_prune", lambda: None)
    with pool.connection() as conn:
        conn.execute("delete from agent_runs")
        conn.execute("update public.profiles set last_active_at = now()")
        conn.execute("update gameweeks set deadline_time = now() - interval '1 hour' where id = 9")
    # FPL takes a while to publish after the deadline. Until then there is nothing better to plan from.
    assert await ingest_run.job_agent_rerun() == 0
    fpl.event = 9
    assert await ingest_run.job_agent_rerun() == 1
    with pool.connection() as conn:
        row = conn.execute(
            "select s.* from agent_runs r join team_snapshots s on s.id = r.snapshot_id"
        ).fetchone()
        assert row and [pick["element"] for pick in row["picks"]] == ids(published)
        assert (row["event"], row["active_chip"]) == (9, None)


async def test_a_sent_lineup_never_writes_the_shared_score_sentence(
    client: httpx.AsyncClient, fpl: Fpl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Everyone who views a squad shares its sentence, and it is never rewritten."""
    asked: list[int] = []

    async def write(*_args: Any, **_kwargs: Any) -> None:
        asked.append(1)

    monkeypatch.setattr(services, "try_llm_cap", lambda *_args: True)
    monkeypatch.setattr(services, "request_squad_score_reason", write)
    fpl.settings.llm_api_key = fpl.settings.llm_model = "test"
    assert (await client.get("/me/team")).status_code == 200
    assert asked == [1]
    await client.put("/me/team/current", json=body(fpl.legal(ids(fpl.picks), (4, 3, 3))))
    assert (await client.get("/me/team")).status_code == 200
    assert asked == [1]
