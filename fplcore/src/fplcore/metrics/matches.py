"""One row per club and finished match, with xG for and against."""

from __future__ import annotations

import pandas as pd


def _history_matches(history: pd.DataFrame, players: pd.DataFrame) -> pd.DataFrame:
    needed = {"player_id", "round", "opponent_team", "expected_goals"}
    if history.empty or not needed <= set(history.columns):
        return pd.DataFrame(columns=["team_id", "round", "opponent_team", "xg_for", "xg_against"])
    sides = history
    if "team_id" not in sides.columns:
        if players.empty or not {"id", "team_id"} <= set(players.columns):
            return pd.DataFrame(columns=["team_id", "round", "opponent_team", "xg_for", "xg_against"])
        sides = history.merge(players[["id", "team_id"]], left_on="player_id", right_on="id", how="inner")
    sides = sides.dropna(subset=["team_id", "round", "opponent_team"])
    if sides.empty:
        return pd.DataFrame(columns=["team_id", "round", "opponent_team", "xg_for", "xg_against"])
    sides = sides.copy()
    sides["team_id"] = sides["team_id"].astype(int)
    sides["round"] = sides["round"].astype(int)
    sides["opponent_team"] = sides["opponent_team"].astype(int)
    sides["expected_goals"] = pd.to_numeric(sides["expected_goals"], errors="coerce").fillna(0.0)
    grouped = (
        sides.groupby(["team_id", "round", "opponent_team"], as_index=False)["expected_goals"]
        .sum()
        .rename(columns={"expected_goals": "xg_for"})
    )
    flipped = grouped.rename(
        columns={"team_id": "opponent_team", "opponent_team": "team_id", "xg_for": "xg_against"}
    )
    return grouped.merge(flipped, on=["team_id", "round", "opponent_team"], how="inner")


def _score_matches(fixtures: pd.DataFrame) -> pd.DataFrame:
    needed = {"event", "team_h", "team_a", "team_h_score", "team_a_score"}
    columns = ["team_id", "round", "opponent_team", "xg_for", "xg_against"]
    if fixtures.empty or not needed <= set(fixtures.columns):
        return pd.DataFrame(columns=columns)
    played = fixtures.dropna(subset=["event", "team_h_score", "team_a_score"])
    if "finished" in played.columns:
        played = played[played["finished"].fillna(False).astype(bool)]
    rows: list[dict[str, float | int]] = []
    for fixture in played.itertuples(index=False):
        event = int(fixture.event)
        home = int(fixture.team_h)
        away = int(fixture.team_a)
        home_goals = float(fixture.team_h_score)
        away_goals = float(fixture.team_a_score)
        rows.append(
            {
                "team_id": home,
                "round": event,
                "opponent_team": away,
                "xg_for": home_goals,
                "xg_against": away_goals,
            }
        )
        rows.append(
            {
                "team_id": away,
                "round": event,
                "opponent_team": home,
                "xg_for": away_goals,
                "xg_against": home_goals,
            }
        )
    return pd.DataFrame(rows, columns=columns)


def finished_matches(history: pd.DataFrame, fixtures: pd.DataFrame, players: pd.DataFrame) -> pd.DataFrame:
    from_history = _history_matches(history, players)
    from_scores = _score_matches(fixtures)
    if from_history.empty:
        return from_scores
    if from_scores.empty:
        return from_history
    usable = from_history[(from_history["xg_for"] > 0) | (from_history["xg_against"] > 0)].copy()
    usable["key"] = list(
        zip(
            usable["team_id"].astype(int),
            usable["round"].astype(int),
            usable["opponent_team"].astype(int),
            strict=True,
        )
    )
    covered = set(usable["key"])
    scores = from_scores.copy()
    scores["key"] = list(
        zip(
            scores["team_id"].astype(int),
            scores["round"].astype(int),
            scores["opponent_team"].astype(int),
            strict=True,
        )
    )
    scores = scores[~scores["key"].isin(covered)]
    return pd.concat(
        [usable.drop(columns="key"), scores.drop(columns="key")],
        ignore_index=True,
    )
