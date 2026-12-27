"""Check the pick rating against the simple things a manager could sort by instead.

Replays finished gameweeks of the current season from FPL's public API. Each
gameweek only sees matches from earlier ones. Nothing touches the database.

    uv run python scripts/backtest.py [cache_dir]

Injury flags are not archived, so every player is treated as available. Penalty
order is only known as of today, so the rating runs without it. One season is a
small sample and football is noisy, so read small gaps as a tie.
"""

from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fplcore" / "src"))

from fplcore.constants import MATCH_STATS_RETENTION_ROUNDS  # noqa: E402
from fplcore.metrics.pick_rating import compute_pick_ratings  # noqa: E402

API = "https://fantasy.premierleague.com/api/"
FIRST_GW = 6
POSITIONS = {1: "goalkeepers", 2: "defenders", 3: "midfielders", 4: "forwards"}
MODELS = ("rating", "form", "points_per_game", "fixture")
STATS = (
    "minutes", "starts", "total_points", "goals_scored", "assists", "bonus", "saves",
    "defensive_contribution", "expected_goals", "expected_assists", "expected_goals_conceded",
)


def load(cache: Path) -> dict[str, Any]:
    """Bootstrap, fixtures and one live payload per finished gameweek, cached on disk."""
    cache.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    with httpx.Client(base_url=API, timeout=20, follow_redirects=True) as client:

        def get(name: str, path: str) -> Any:
            file = cache / f"{name}.json"
            if not file.exists():
                response = client.get(path)
                response.raise_for_status()
                file.write_text(response.text, encoding="utf-8")
                time.sleep(0.35)
            return json.loads(file.read_text(encoding="utf-8"))

        data["bootstrap"] = get("bootstrap", "bootstrap-static/")
        data["fixtures"] = get("fixtures", "fixtures/")
        done = [e["id"] for e in data["bootstrap"]["events"] if e["finished"] and e["data_checked"]]
        data["live"] = {gw: get(f"live_{gw}", f"event/{gw}/live/") for gw in done}
    return data


def frames(data: dict[str, Any]) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Players, fixtures, and one history row per player and gameweek."""
    players = pd.DataFrame(data["bootstrap"]["elements"]).rename(
        columns={"team": "team_id", "element_type": "position_id"}
    )
    fixtures = pd.DataFrame(data["fixtures"])
    fixtures["kickoff_time"] = pd.to_datetime(fixtures["kickoff_time"])
    by_id = fixtures.set_index("id")
    position = dict(zip(players["id"], players["position_id"], strict=True))
    rows = []
    for gw, live in data["live"].items():
        for element in live["elements"]:
            ids = [item["fixture"] for item in element["explain"]]
            if not ids or element["id"] not in position:
                continue
            if len(ids) > 1:
                raise SystemExit("live payloads merge a double gameweek; split it before replaying")
            fixture = by_id.loc[ids[0]]
            rows.append(
                {
                    "player_id": element["id"],
                    "position_id": position[element["id"]],
                    "round": gw,
                    "fixture_id": ids[0],
                    "home_id": int(fixture["team_h"]),
                    "away_id": int(fixture["team_a"]),
                    "kickoff_time": fixture["kickoff_time"],
                    **{key: float(element["stats"][key]) for key in STATS},
                }
            )
    history = pd.DataFrame(rows).merge(
        players[["id", "team_id"]], left_on="player_id", right_on="id"
    ).drop(columns="id")
    home = history["home_id"] == history["team_id"]
    away = history["away_id"] == history["team_id"]
    history = history[home | away].copy()  # drops the few matches for a former club
    history["was_home"] = home
    history["opponent_team"] = np.where(history["was_home"], history["away_id"], history["home_id"])
    return players, fixtures, history


def as_of(
    players: pd.DataFrame, fixtures: pd.DataFrame, history: pd.DataFrame, gw: int, deadline: pd.Timestamp
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """The tables as they stood before gameweek ``gw``, with the live row retention applied."""
    before = history[history["round"] < gw]
    totals = before.groupby("player_id")[list(STATS)].sum()
    apps = before[before["minutes"] > 0].groupby("player_id").size()
    month = before[(before["kickoff_time"] >= deadline - pd.Timedelta(days=30)) & (before["minutes"] > 0)]
    form = month.groupby("player_id")["total_points"].mean()

    frame = players[["id", "team_id", "position_id", "web_name"]].copy()
    ids = frame["id"]
    for key in STATS:
        frame[key] = ids.map(totals[key]).fillna(0.0)
    played = frame["minutes"].clip(lower=1)
    for key in ("expected_goals", "expected_assists", "expected_goals_conceded"):
        frame[f"{key}_per_90"] = frame[key] * 90 / played
    frame["form"] = ids.map(form).fillna(0.0).round(1)
    frame["points_per_game"] = (frame["total_points"] / ids.map(apps)).fillna(0.0).round(1)
    # The opening price is the only one certain to have been known beforehand.
    frame["now_cost"] = players["now_cost"] - players["cost_change_start"]
    frame["status"] = "a"
    frame["chance_of_playing_next_round"] = None
    frame["transfers_in_event"] = frame["transfers_out_event"] = 0

    known = fixtures.copy()
    future = ~(known["event"] < gw)
    known.loc[future, ["team_h_score", "team_a_score"]] = np.nan
    known.loc[future, "finished"] = False
    return frame, known, before[before["round"] >= gw - MATCH_STATS_RETENTION_ROUNDS]


def pick_ratings(frame: pd.DataFrame, fixtures: pd.DataFrame, history: pd.DataFrame, gw: int) -> dict[int, float]:
    found = compute_pick_ratings(players=frame, history=history, fixtures=fixtures, next_gw=gw, weeks=1)
    return {player_id: item.total for (player_id, _gw), item in found.items()}


def easiest_fixtures(fixtures: pd.DataFrame, gw: int) -> dict[int, float]:
    """Each club's opponent difficulty, turned round so that higher is better."""
    week = fixtures[fixtures["event"] == gw]
    home = dict(zip(week["team_h"], 6.0 - week["team_h_difficulty"], strict=True))
    away = dict(zip(week["team_a"], 6.0 - week["team_a_difficulty"], strict=True))
    return {**home, **away}


def replay_week(args: tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, int, pd.Timestamp]) -> pd.DataFrame:
    players, fixtures, history, gw, deadline = args
    frame, known, before = as_of(players, fixtures, history, gw, deadline)
    now = history[history["round"] == gw].set_index("player_id")
    result = frame[["id", "web_name", "position_id", "form", "points_per_game"]].copy()
    result["gw"] = gw
    result["rating"] = result["id"].map(pick_ratings(frame, known, before, gw))
    result["fixture"] = frame["team_id"].map(easiest_fixtures(fixtures, gw))
    result["actual"] = result["id"].map(now["total_points"]).fillna(0.0)
    recent = before[before["round"] >= gw - 5].groupby("player_id")["starts"].sum()
    # The players a manager would be choosing between: regulars who then started.
    regular = result["id"].map(recent).fillna(0) >= min(3, gw - 1)
    result["choice"] = regular & (result["id"].map(now["starts"]).fillna(0) > 0)
    return result


def score(rows: pd.DataFrame, column: str) -> dict[str, float]:
    weeks = [week.dropna(subset=[column]) for _, week in rows.groupby("gw")]
    return {
        "rank_corr": float(np.nanmean([week[column].rank().corr(week["actual"].rank()) for week in weeks])),
        "top5_points": float(np.mean([week.nlargest(5, column)["actual"].mean() for week in weeks])),
    }


def report(rows: pd.DataFrame) -> pd.DataFrame:
    rows = rows[rows["choice"]]
    groups = {"everyone": rows, **{name: rows[rows["position_id"] == key] for key, name in POSITIONS.items()}}
    return pd.DataFrame(
        [
            {"players": name, "sorted_by": model, "starts": len(group), **score(group, model)}
            for name, group in groups.items()
            for model in MODELS
        ]
    )


def main() -> None:
    cache = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "backups" / "backtest"
    data = load(cache)
    players, fixtures, history = frames(data)
    deadlines = {e["id"]: pd.Timestamp(e["deadline_time"]) for e in data["bootstrap"]["events"]}
    weeks = [gw for gw in data["live"] if gw >= FIRST_GW]
    with ProcessPoolExecutor(max_workers=4) as pool:
        rows = pd.concat(
            pool.map(replay_week, [(players, fixtures, history, gw, deadlines[gw]) for gw in weeks])
        )
    rows.to_csv(cache / "ratings.csv", index=False)
    print(f"gameweeks {weeks[0]}-{weeks[-1]}, regulars who started")
    print(report(rows).round(3).to_string(index=False))


if __name__ == "__main__":
    main()
