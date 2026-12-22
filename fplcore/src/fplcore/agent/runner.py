from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from psycopg import Connection
from psycopg.types.json import Json

from fplcore.agent.chips import advise_chips
from fplcore.agent.queue import RunTakenOver, finish_run, update_progress
from fplcore.db.stats_repo import next_gw_id
from fplcore.explain.factory import get_explainer
from fplcore.explain.llm import LLMExplainer
from fplcore.explain.protocol import HorizonResult
from fplcore.optimise import PlayerOpt, SolvedPlan, optimise_horizon, roll_headline
from fplcore.projections import project_players, to_squad_options
from fplcore.settings import Settings, get_settings
from fplcore.team_import import apply_overrides, snapshot_from_row

log = logging.getLogger(__name__)


def _plan_hash(plan: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, default=str).encode()).hexdigest()


def _player_brief(conn: Connection, player_id: int | None, season_id: str) -> dict[str, Any]:
    if player_id is None:
        return {}
    row = conn.execute(
        "select id, web_name, team_id, position_id, now_cost from players where season_id = %s and id = %s",
        [season_id, player_id],
    ).fetchone()
    return dict(row) if row else {"id": player_id}


def _horizon_result(
    conn: Connection,
    *,
    snapshot: dict[str, Any],
    players: list[PlayerOpt],
    solved: dict[str, Any],
    horizon: int,
    next_gw: int,
    chip_tips: list[dict[str, Any]],
) -> HorizonResult:
    best: SolvedPlan = solved["best"]
    roll: SolvedPlan | None = solved["roll"]
    fewer: SolvedPlan | None = solved["fewer"]
    by_id = {p.id: p for p in players}
    season_id = snapshot["season_id"]
    gain = round(best.objective - (roll.objective if roll else 0.0), 2)
    transfers = []
    for move in best.moves:
        transfers.append(
            {
                "out": move.out_id,
                "in": move.in_id,
                "out_name": move.out_name,
                "in_name": move.in_name,
                "cost_delta": move.cost_delta,
                "metric_deltas": move.metric_deltas,
            }
        )
    reason_codes: list[str] = []
    flagged_ids = {int(f["element"]) for f in snapshot.get("flags") or []}
    if any(m.out_id in flagged_ids for m in best.moves):
        reason_codes.append("FLAG_INJURED_OUT")
    if any((m.metric_deltas.get("fixture") or 0) > 0.1 for m in best.moves):
        reason_codes.append("FIXTURE_SWING")
    if any((m.metric_deltas.get("xgi") or 0) > 0.05 for m in best.moves):
        reason_codes.append("XGI_UPGRADE")
    if not best.moves:
        reason_codes.append("ROLL_PREFERRED")
    if best.hits == 0 and any(p.transfers_in > best.transfers_in for p in (solved["all"] or {}).values()):
        reason_codes.append("HIT_NOT_WORTH")
    reason_codes.append("CAPTAIN_MARGIN")

    def pack_player(pid: int | None) -> dict[str, Any]:
        brief = _player_brief(conn, pid, season_id)
        if pid in by_id:
            brief["proj"] = round(by_id[pid].proj[0], 2)
        return brief

    def pack_plan(plan: SolvedPlan) -> dict[str, Any]:
        return {
            "transfers": [
                {"out": m.out_id, "in" : m.in_id, "out_name": m.out_name, "in_name": m.in_name, "cost_delta": m.cost_delta}
                for m in plan.moves
            ],
            "hits": plan.hits,
            "gain_vs_roll": round(plan.objective - (roll.objective if roll else 0), 2),
            "projected_points_by_gw": plan.projected_points_by_gw,
        }

    result: HorizonResult = HorizonResult(
        {
            "horizon": horizon,
            "transfers": transfers,
            "hits": best.hits,
            "gain_vs_roll": gain,
            "roll_alternative": pack_plan(roll) if roll and roll is not best else None,
            "fewer_alternative": pack_plan(fewer) if fewer else None,
            "xi": [pack_player(pid) for pid in best.xi_ids],
            "bench": [pack_player(pid) for pid in best.bench_ids],
            "captain": pack_player(best.captain_id),
            "vice": pack_player(best.vice_id),
            "chips": chip_tips,
            "flags": snapshot.get("flags") or [],
            "reason_codes": reason_codes,
            "projected_points_by_gw": best.projected_points_by_gw,
            "bank_after": best.bank_after,
            "headline": (
                roll_headline(int(snapshot.get("free_transfers") or 1))
                if not transfers
                else ", ".join(f"Sell {t['out_name']}, buy {t['in_name']}" for t in transfers)
            ),
        }
    )
    return result


async def _explanations(
    results: dict[str, HorizonResult],
    settings: Settings,
    *,
    allow_llm: bool,
) -> tuple[dict[str, str], str]:
    explainer = get_explainer(settings)
    if allow_llm and isinstance(explainer, LLMExplainer):
        return await explainer.explain_run_async(results)
    texts = explainer.explain_run(results)
    if not allow_llm:
        return texts, "template"
    return texts, getattr(explainer, "source", "template")


def try_llm_cap(conn: Connection, cap: int) -> bool:
    """Reserve one daily model call. A full day leaves the counter unchanged."""
    row = conn.execute(
        """
        insert into llm_usage (day, calls) values (current_date, 1)
        on conflict (day) do update
          set calls = llm_usage.calls + 1
          where llm_usage.calls < %s
        returning calls
        """,
        [cap],
    ).fetchone()
    return row is not None


async def run_claimed(
    conn: Connection,
    run: dict[str, Any],
    *,
    settings: Settings | None = None,
    worker_id: str = "worker",
) -> None:
    cfg = settings or get_settings()
    run_id = int(run["id"])
    try:
        update_progress(conn, run, stage="context", progress=5)
        conn.commit()
        snapshot_row = conn.execute(
            "select * from team_snapshots where id = %s", [run["snapshot_id"]]
        ).fetchone()
        if snapshot_row is None:
            raise RuntimeError("snapshot missing")
        snapshot = {
            "id": snapshot_row["id"],
            "entry_id": snapshot_row["entry_id"],
            "event": snapshot_row["event"],
            "season_id": snapshot_row["season_id"],
            "picks": snapshot_row["picks"],
            "bank": snapshot_row["bank"],
            "team_value": snapshot_row["team_value"],
            "free_transfers": snapshot_row["free_transfers"],
            "selling_prices": snapshot_row["selling_prices"],
            "chips_available": snapshot_row["chips_available"],
            "chips_used": snapshot_row["chips_used"],
            "active_chip": snapshot_row["active_chip"],
            "flags": snapshot_row["flags"],
            "overrides": snapshot_row["overrides"],
        }
        team_snapshot = apply_overrides(snapshot_from_row(snapshot_row), snapshot_row.get("overrides"))
        next_gw = next_gw_id(conn, team_snapshot.season_id)
        weights = dict(run["weights"] or {})
        unlimited = (team_snapshot.active_chip or "") in {"wildcard", "freehit"}
        results: dict[str, HorizonResult] = {}
        stages = [("horizon_1", 1, 25), ("horizon_3", 3, 50), ("horizon_5", 5, 75)]
        projections_h5 = project_players(
            conn,
            weights=weights,
            horizon=5,
            season_id=team_snapshot.season_id,
            next_gw=next_gw,
        )
        players_h5 = to_squad_options(projections_h5, team_snapshot)
        if not players_h5:
            raise RuntimeError("metrics not ready")
        for stage, horizon, progress in stages:
            update_progress(conn, run, stage=stage, progress=progress)
            conn.commit()
            solved = optimise_horizon(
                players_h5,
                bank=int(snapshot["bank"]),
                free_transfers=int(snapshot["free_transfers"]),
                horizon=horizon,
                unlimited_transfers=unlimited,
            )
            update_progress(conn, run, stage="chips", progress=progress + 5)
            conn.commit()
            chips = advise_chips(
                snapshot=snapshot,
                best=solved["best"],
                players=players_h5,
                bank=int(snapshot["bank"]),
                next_gw=next_gw,
                horizon=horizon,
            )
            results[str(horizon)] = _horizon_result(
                conn,
                snapshot=snapshot,
                players=players_h5,
                solved=solved,
                horizon=horizon,
                next_gw=next_gw,
                chip_tips=chips,
            )

        update_progress(conn, run, stage="explain", progress=90)
        conn.commit()
        allow_llm = bool(cfg.llm_api_key and cfg.llm_model) and run.get("trigger") in {"import", "user_rerun"}
        if allow_llm and not try_llm_cap(conn, cfg.llm_daily_call_cap):
            allow_llm = False
        # The counter is one row shared by everyone. Held over the model call, it blocks all of them.
        conn.commit()
        texts, source = await _explanations(results, cfg, allow_llm=allow_llm)
        # First, because it locks the row: nobody can take the run over while its results are written.
        finish_run(conn, run, ok=True)
        conn.execute("delete from agent_suggestions where run_id = %s", [run_id])
        for horizon, result in results.items():
            result["explanation"] = texts.get(str(horizon), "")
            result["explanation_source"] = source
            alternatives = []
            if result.get("roll_alternative"):
                alternatives.append(result["roll_alternative"])
            if result.get("fewer_alternative"):
                alternatives.append(result["fewer_alternative"])
            conn.execute(
                """
                insert into agent_suggestions
                    (run_id, horizon, plan, alternatives, chip_advice, reason_codes, gain_vs_roll, hits, plan_hash, explanation, explanation_source)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    run_id,
                    int(horizon),
                    Json(result),
                    Json(alternatives),
                    Json(result.get("chips") or []),
                    result.get("reason_codes") or [],
                    result.get("gain_vs_roll"),
                    result.get("hits") or 0,
                    _plan_hash(result),
                    result.get("explanation"),
                    source,
                ],
            )
        conn.commit()
    except RunTakenOver:
        conn.rollback()
        log.warning("agent run %s was taken over by another worker", run_id)
    except Exception as exc:
        conn.rollback()
        try:
            finish_run(conn, run, ok=False, error=str(exc))
        except RunTakenOver:
            log.warning("agent run %s was taken over by another worker", run_id)
        conn.commit()
        raise
