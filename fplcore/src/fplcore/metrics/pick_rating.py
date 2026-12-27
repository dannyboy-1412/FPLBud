"""How good a pick each player is in each gameweek, from the things a manager weighs up.

A rating puts five things on one scale: the chances a player gets, how solid their club is, who they
play and where, what they have scored all season, and their defensive work. How much each one counts was
fitted to every start by a regular from 2023/24 to 2026/27, and checked on seasons left out of the
fit. A rating orders players. It is not a points forecast, and it is never shown to anybody.

Every figure assumes the player is available. The caller applies the live injury flag, so a status
change does not need this to be recomputed. Price, ownership and transfers are not inputs.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from fplcore.constants import DC_THRESHOLD, GOAL_POINTS
from fplcore.metrics.matches import finished_matches

GKP, DEF, MID, FWD = 1, 2, 3, 4

ASSIST = 3.0
DEFENSIVE_CONTRIBUTION = 2.0

# Per 90 minutes, before a player has shown anything. Rates are pulled toward these.
PRIOR_XG = {GKP: 0.0, DEF: 0.04, MID: 0.13, FWD: 0.33}
PRIOR_XA = {GKP: 0.0, DEF: 0.05, MID: 0.12, FWD: 0.08}
PRIOR_DC_RATE = {GKP: 0.0, DEF: 0.3, MID: 0.15, FWD: 0.02}
# Extra expected goals per 90 a first-choice penalty taker starts from. Their real
# expected goals already include penalties, so this fades as they play.
PENALTY_XG = 0.09
# Points per appearance by an ordinary regular, without defensive points, and what those usually add.
PRIOR_RECORD = {GKP: 3.3, DEF: 2.7, MID: 3.3, FWD: 3.8}
USUAL_DEFENSIVE = {GKP: 0.0, DEF: 0.25, MID: 0.2, FWD: 0.02}
RECORD_PRIOR_APPS = 8.0


@dataclass(frozen=True)
class Tuning:
    """How fast old matches stop counting. scripts/backtest.py checks these."""

    recent_weight: float = 0.5
    xg_prior_minutes: float = 540.0
    xa_prior_minutes: float = 540.0
    dc_prior_starts: float = 5.0
    start_rounds: int = 6
    start_decay: float = 0.6
    start_prior: float = 0.5
    team_prior_matches: float = 3.0
    team_decay: float = 0.94


TUNING = Tuning()


@dataclass(frozen=True)
class Weights:
    """What one unit of each input adds to a start. Club strengths are logs against the league mean."""

    base: float
    # The opponent's attack for goalkeepers and defenders, their defence for everyone else.
    opponent: float
    home: float
    fdr: float
    own_defence: float = 0.0
    threat: float = 0.0
    record: float = 0.0


# scripts/backtest.py replays these. Recent points, saves and bonus were tried and added nothing:
# one big week says little about the next, and a keeper facing a strong attack scores less, not more.
WEIGHTS: Mapping[int, Weights] = {
    GKP: Weights(base=3.269, opponent=-0.678, home=0.017, fdr=-0.167, own_defence=-1.493),
    DEF: Weights(
        base=2.077, opponent=-1.711, home=0.461, fdr=-0.233, own_defence=-2.633, threat=0.804, record=0.021
    ),
    MID: Weights(base=0.961, opponent=1.350, home=0.378, fdr=-0.172, threat=1.013, record=0.333),
    FWD: Weights(base=0.854, opponent=1.350, home=0.378, fdr=-0.172, threat=1.013, record=0.333),
}
# The worst fixture in the league still leaves a starter something.
FLOOR = 0.5
# What coming off the bench is worth on the same scale.
CAMEO = 1.2


@dataclass(frozen=True)
class Haul:
    """Log-odds of a score of ten or more in a start."""

    base: float
    opponent: float
    home: float
    threat: float
    own_defence: float = 0.0


HAUL: Mapping[int, Haul] = {
    DEF: Haul(base=-3.15, opponent=-1.767, home=0.228, threat=0.5, own_defence=-1.581),
    MID: Haul(base=-3.19, opponent=1.612, home=0.376, threat=1.453),
    FWD: Haul(base=-3.538, opponent=1.612, home=0.376, threat=1.453),
}
KEEPER_HAUL = 0.03

# Where the parts of a rating come from, as a manager would group them.
SOURCES = ("chances", "defence", "fixture", "record", "work")


@dataclass(frozen=True)
class PickRating:
    """One player in one gameweek, summed over the club's matches in it."""

    player_id: int
    gw: int
    fixture_count: int
    minutes: float
    total: float
    # The rating split by source. A fixture is measured against an average one.
    sources: Mapping[str, float]
    # Chance of a score of ten or more in at least one of the matches.
    haul: float


@dataclass(frozen=True)
class MinutesOutlook:
    start: float
    sixty: float
    appear: float
    minutes: float


@dataclass(frozen=True)
class PlayerRates:
    """What a player does against an average opponent."""

    position_id: int
    # Per 90 minutes.
    xg: float
    xa: float
    # Chance of reaching the defensive points mark in a start.
    defensive: float
    # Points per appearance without defensive points, pulled toward an ordinary regular.
    record: float

    @property
    def threat(self) -> float:
        """Expected goals and assists per 90, at what the position scores for them."""
        if self.position_id == GKP:
            return 0.0
        return GOAL_POINTS[self.position_id] * self.xg + ASSIST * self.xa


@dataclass(frozen=True)
class MatchView:
    """One match as a club goes into it. Strengths are expected goals per match."""

    at_home: bool
    fdr: int
    attack: float
    defence: float
    opponent_attack: float
    opponent_defence: float
    league: float


def _log(value: float, league: float) -> float:
    return math.log(value / league) if value > 0 and league > 0 else 0.0


def start_sources(rates: PlayerRates, match: MatchView) -> dict[str, float]:
    """What a start in this match is worth, split by source. ``base`` is the same for the position."""
    weights = WEIGHTS[rates.position_id]
    attacking = rates.position_id in (MID, FWD)
    opponent = match.opponent_defence if attacking else match.opponent_attack
    return {
        "base": weights.base + 0.5 * weights.home,
        "chances": weights.threat * rates.threat,
        "defence": weights.own_defence * _log(match.defence, match.league),
        "fixture": (
            weights.opponent * _log(opponent, match.league)
            + weights.home * (0.5 if match.at_home else -0.5)
            + weights.fdr * (match.fdr - 3)
        ),
        "record": weights.record * rates.record,
        "work": DEFENSIVE_CONTRIBUTION * rates.defensive,
    }


def haul_chance(rates: PlayerRates, match: MatchView) -> float:
    """Chance of ten points or more in a start."""
    weights = HAUL.get(rates.position_id)
    if weights is None:
        return KEEPER_HAUL
    attacking = rates.position_id in (MID, FWD)
    opponent = match.opponent_defence if attacking else match.opponent_attack
    odds = (
        weights.base
        + weights.opponent * _log(opponent, match.league)
        + weights.home * match.at_home
        + weights.threat * math.log(max(rates.threat, 0.3))
        + weights.own_defence * _log(match.defence, match.league)
    )
    return 1.0 / (1.0 + math.exp(-odds))


def rate_week(
    player_id: int, gw: int, rates: PlayerRates, outlook: MinutesOutlook, matches: list[MatchView]
) -> PickRating:
    cameo = CAMEO * max(outlook.appear - outlook.start, 0.0)
    total, missed = 0.0, 1.0
    sources = dict.fromkeys(SOURCES, 0.0)
    for match in matches:
        parts = start_sources(rates, match)
        total += outlook.start * max(sum(parts.values()), FLOOR) + cameo
        missed *= 1.0 - outlook.start * haul_chance(rates, match)
        for key in SOURCES:
            sources[key] += outlook.start * parts[key]
    return PickRating(
        player_id=player_id,
        gw=gw,
        fixture_count=len(matches),
        minutes=outlook.minutes * len(matches),
        total=total,
        sources=sources,
        haul=1.0 - missed,
    )


# A rating per gameweek on a scale of 0 to 10. Goalkeepers have their own: the best one is never
# close to the best forward, and nobody compares them.
_MARKS = {
    True: ((2.0, 0.0), (3.05, 4.0), (3.45, 6.0), (3.8, 8.0), (4.2, 10.0)),
    False: ((1.5, 0.0), (3.4, 4.0), (4.2, 6.0), (4.9, 8.0), (6.0, 10.0)),
}
_TIERS = ((8.0, "great"), (6.0, "good"), (4.0, "fair"))
OUT = "out"


def mark(position_id: int, rating: float) -> float:
    """The rating as a mark out of 10."""
    points = _MARKS[position_id == GKP]
    if rating <= points[0][0]:
        return 0.0
    for (low, mark_low), (high, mark_high) in zip(points, points[1:], strict=False):
        if rating <= high:
            return mark_low + (mark_high - mark_low) * (rating - low) / (high - low)
    return points[-1][1]


def tier(marked: float) -> str:
    """The mark in a word. A player who cannot play is ``OUT``, which is for the caller to say."""
    return next((name for least, name in _TIERS if marked >= least), "weak")


def _number(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame.columns:
        return pd.Series(0.0, index=frame.index)
    return pd.to_numeric(frame[column], errors="coerce").fillna(0.0).astype(float)


def _event_rows(fixtures: pd.DataFrame) -> list[tuple[int, int, int]]:
    """(gameweek, home club, away club) for each fixture."""
    columns = [fixtures[name].astype(int).tolist() for name in ("event", "team_h", "team_a")]
    return list(zip(*columns, strict=True))


def minutes_outlooks(
    players: pd.DataFrame,
    history: pd.DataFrame,
    fixtures: pd.DataFrame,
    next_gw: int,
    tuning: Tuning = TUNING,
) -> dict[int, MinutesOutlook]:
    """Chance of starting and minutes, from each club's recent matches."""
    recent = recent_matches(players, history, fixtures, next_gw, tuning)
    found: dict[int, MinutesOutlook] = {}
    for player_id, season, starts in zip(
        players["id"], _number(players, "minutes"), _number(players, "starts"), strict=True
    ):
        played, matches = recent[int(player_id)]
        if season <= 0:
            found[int(player_id)] = MinutesOutlook(0.0, 0.0, 0.0, 0.0)
            continue
        found[int(player_id)] = _outlook_from_matches(
            matches, season_share=min(starts / max(played, 1), 1.0), tuning=tuning
        )
    return found


def recent_matches(
    players: pd.DataFrame,
    history: pd.DataFrame,
    fixtures: pd.DataFrame,
    next_gw: int,
    tuning: Tuning = TUNING,
) -> dict[int, tuple[int, list[tuple[float, float]]]]:
    """Matches the club has played, and (started, minutes) for the player in the last few, newest last.

    A finished match with no row for the player counts as not playing. Match
    rows are only refetched when a player's minutes change, so a long absence
    shows up as missing rows and not as zeros.
    """
    played: dict[int, list[tuple[int, int]]] = {}
    done = fixtures[fixtures["event"].notna() & (fixtures["event"] < next_gw)]
    if "finished" in done.columns:
        done = done[done["finished"].fillna(False).astype(bool)]
    for event, home, away in _event_rows(done.sort_values("event")):
        played.setdefault(home, []).append((event, away))
        played.setdefault(away, []).append((event, home))

    rows: dict[int, dict[int, list[tuple[float, float]]]] = {}
    if not history.empty:
        for player_id, event, started, minutes in zip(
            history["player_id"], history["round"], _number(history, "starts"),
            _number(history, "minutes"), strict=True,
        ):
            rows.setdefault(int(player_id), {}).setdefault(int(event), []).append((started, minutes))

    found: dict[int, tuple[int, list[tuple[float, float]]]] = {}
    for player_id, team_id in zip(players["id"], players["team_id"], strict=True):
        club = played.get(int(team_id), [])
        found[int(player_id)] = (len(club), _recent_matches(club, rows.get(int(player_id), {}), tuning))
    return found


def _recent_matches(
    team_matches: list[tuple[int, int]],
    by_round: dict[int, list[tuple[float, float]]],
    tuning: Tuning,
) -> list[tuple[float, float]]:
    """Newest last: (started, minutes) for each of the club's last matches."""
    remaining = {event: list(rows) for event, rows in by_round.items()}
    matches: list[tuple[float, float]] = []
    for event, _opponent in team_matches[-tuning.start_rounds :]:
        rows = remaining.get(event)
        matches.append(rows.pop(0) if rows else (0.0, 0.0))
    return matches


def _outlook_from_matches(
    matches: list[tuple[float, float]], *, season_share: float, tuning: Tuning
) -> MinutesOutlook:
    weight = started = start_minutes = sixty = benched = came_on = sub_minutes = 0.0
    for age, (start, minutes) in enumerate(reversed(matches)):
        w = tuning.start_decay**age
        weight += w
        if start > 0:
            started += w
            start_minutes += w * min(minutes, 90.0)
            sixty += w * (minutes >= 60)
        else:
            benched += w
            came_on += w * (minutes > 0)
            sub_minutes += w * min(minutes, 90.0)
    if weight <= 0 or started + came_on + season_share <= 0:
        return MinutesOutlook(0.0, 0.0, 0.0, 0.0)
    # The season's start share keeps one benching or one start from deciding it.
    prior = tuning.start_prior
    start = (started + prior * season_share) / (weight + prior)
    sub = (came_on + 0.4) / (benched + 1.0)
    minutes_started = (start_minutes + 80.0) / (started + 1.0)
    sixty_started = (sixty + 0.88) / (started + 1.0)
    minutes_sub = (sub_minutes + 20.0) / (came_on + 1.0)
    return MinutesOutlook(
        start=start,
        sixty=start * sixty_started,
        appear=start + (1 - start) * sub,
        minutes=start * minutes_started + (1 - start) * sub * minutes_sub,
    )


def player_rates(
    players: pd.DataFrame, history: pd.DataFrame, tuning: Tuning = TUNING
) -> dict[int, PlayerRates]:
    """Season totals plus an extra helping of the stored recent matches, pulled toward the position."""
    recent = _recent_totals(history)
    ids = players["id"].astype(int)
    position = players["position_id"].astype(int)

    def extra(column: str) -> np.ndarray:
        return ids.map(recent[column]).fillna(0.0).to_numpy(dtype=float)

    def season(column: str) -> np.ndarray:
        return _number(players, column).to_numpy()

    lift = tuning.recent_weight
    minutes = season("minutes") + lift * extra("minutes")

    def rate(column: str, prior: np.ndarray, prior_minutes: float) -> np.ndarray:
        total = season(column) + lift * extra(column)
        return (90.0 * total + prior_minutes * prior) / (minutes + prior_minutes)

    def prior_of(table: dict[int, float]) -> np.ndarray:
        return position.map(table).to_numpy(dtype=float)

    # FPL gives assists that expected assists do not see, such as won penalties.
    xa_total = float(season("expected_assists").sum())
    assist_lift = (float(season("assists").sum()) + 30.0) / (xa_total + 25.0)
    takes_penalties = _number(players, "penalties_order").to_numpy() == 1
    xg_prior = prior_of(PRIOR_XG) + PENALTY_XG * takes_penalties
    xg = rate("expected_goals", xg_prior, tuning.xg_prior_minutes)
    xa = assist_lift * rate("expected_assists", prior_of(PRIOR_XA), tuning.xa_prior_minutes)
    defensive = (extra("dc_hits") + tuning.dc_prior_starts * prior_of(PRIOR_DC_RATE)) / (
        extra("starts") + tuning.dc_prior_starts
    )
    usual = prior_of(USUAL_DEFENSIVE)
    per_game = season("points_per_game")
    apps = np.round(np.divide(season("total_points"), per_game, out=np.zeros(len(ids)), where=per_game > 0))
    record = (per_game * apps + RECORD_PRIOR_APPS * (prior_of(PRIOR_RECORD) + usual)) / (
        apps + RECORD_PRIOR_APPS
    ) - usual
    return {
        int(player_id): PlayerRates(
            position_id=int(pos), xg=float(g), xa=float(a), defensive=min(float(d), 1.0), record=float(r)
        )
        for player_id, pos, g, a, d, r in zip(ids, position, xg, xa, defensive, record, strict=True)
    }


def _recent_totals(history: pd.DataFrame) -> pd.DataFrame:
    columns = ["minutes", "starts", "expected_goals", "expected_assists", "dc_hits"]
    if history.empty:
        return pd.DataFrame(columns=columns, dtype=float)
    frame = pd.DataFrame({name: _number(history, name) for name in columns if name != "dc_hits"})
    frame["player_id"] = history["player_id"].astype(int)
    position = (
        history["position_id"].astype(int)
        if "position_id" in history.columns
        else pd.Series(0, index=history.index)
    )
    threshold = position.map(DC_THRESHOLD).fillna(math.inf)
    frame["dc_hits"] = (_number(history, "defensive_contribution") >= threshold).astype(float)
    return frame.groupby("player_id")[columns].sum()


@dataclass(frozen=True)
class TeamStrength:
    """Goals a club creates and concedes per match, and the league mean."""

    attack: dict[int, float]
    defence: dict[int, float]
    league: float


def team_strengths(
    history: pd.DataFrame, fixtures: pd.DataFrame, players: pd.DataFrame, next_gw: int,
    tuning: Tuning = TUNING,
) -> TeamStrength:
    """Decayed xG for and against. Matches older than the stored rows use the score."""
    past = fixtures[fixtures["event"].notna() & (fixtures["event"] < next_gw)]
    matches = finished_matches(history, past, players)
    if matches.empty:
        return TeamStrength({}, {}, 1.4)
    weights = tuning.team_decay ** (next_gw - 1 - matches["round"].astype(float))
    frame = pd.DataFrame(
        {
            "team_id": matches["team_id"].astype(int),
            "w": weights,
            "f": weights * matches["xg_for"].astype(float),
            "a": weights * matches["xg_against"].astype(float),
        }
    )
    league = float(frame["f"].sum() / frame["w"].sum())
    if league <= 0:
        return TeamStrength({}, {}, 1.4)
    totals = frame.groupby("team_id").sum()
    prior = tuning.team_prior_matches
    attack = (totals["f"] + prior * league) / (totals["w"] + prior)
    defence = (totals["a"] + prior * league) / (totals["w"] + prior)
    return TeamStrength(
        {int(str(team)): float(value) for team, value in attack.items()},
        {int(str(team)): float(value) for team, value in defence.items()},
        league,
    )


@dataclass(frozen=True)
class PickModel:
    """The fitted pieces behind every rating, kept so that one can be explained."""

    outlooks: dict[int, MinutesOutlook]
    rates: dict[int, PlayerRates]
    # Matches ahead by (club, gameweek), in the order they were given.
    ahead: dict[tuple[int, int], list[MatchView]]
    recent: dict[int, tuple[int, list[tuple[float, float]]]]
    strength: TeamStrength

    def rate(self, player_id: int, team_id: int, gw: int) -> PickRating:
        matches = self.ahead.get((team_id, gw), [])
        return rate_week(player_id, gw, self.rates[player_id], self.outlooks[player_id], matches)


def _match_view(
    team_id: int, opponent_id: int, at_home: bool, fdr: int, strength: TeamStrength
) -> MatchView:
    league = strength.league
    return MatchView(
        at_home=at_home,
        fdr=fdr,
        attack=strength.attack.get(team_id, league),
        defence=strength.defence.get(team_id, league),
        opponent_attack=strength.attack.get(opponent_id, league),
        opponent_defence=strength.defence.get(opponent_id, league),
        league=league,
    )


def _difficulties(fixtures: pd.DataFrame, column: str) -> list[int]:
    if column not in fixtures.columns:
        return [3] * len(fixtures)
    return pd.to_numeric(fixtures[column], errors="coerce").fillna(3).astype(int).tolist()


def fit_pick_model(
    *,
    players: pd.DataFrame,
    history: pd.DataFrame,
    fixtures: pd.DataFrame,
    next_gw: int,
    weeks: int = 6,
    tuning: Tuning = TUNING,
) -> PickModel:
    past = history
    if not history.empty:
        past = history[history["round"] < next_gw]
        if "position_id" not in past.columns:
            past = past.assign(
                position_id=past["player_id"].map(players.set_index("id")["position_id"]).fillna(0)
            )
    strength = team_strengths(past, fixtures, players, next_gw, tuning)
    ahead: dict[tuple[int, int], list[MatchView]] = {}
    wanted = fixtures[fixtures["event"].between(next_gw, next_gw + weeks - 1)]
    for (gw, home, away), fdr_home, fdr_away in zip(
        _event_rows(wanted),
        _difficulties(wanted, "team_h_difficulty"),
        _difficulties(wanted, "team_a_difficulty"),
        strict=True,
    ):
        ahead.setdefault((home, gw), []).append(_match_view(home, away, True, fdr_home, strength))
        ahead.setdefault((away, gw), []).append(_match_view(away, home, False, fdr_away, strength))
    return PickModel(
        outlooks=minutes_outlooks(players, past, fixtures, next_gw, tuning),
        rates=player_rates(players, past, tuning),
        ahead=ahead,
        recent=recent_matches(players, past, fixtures, next_gw, tuning),
        strength=strength,
    )


def compute_pick_ratings(
    *,
    players: pd.DataFrame,
    history: pd.DataFrame,
    fixtures: pd.DataFrame,
    next_gw: int,
    weeks: int = 6,
    tuning: Tuning = TUNING,
) -> dict[tuple[int, int], PickRating]:
    """Ratings keyed by (player id, gameweek). A blank is zero, a double is both matches."""
    model = fit_pick_model(
        players=players, history=history, fixtures=fixtures, next_gw=next_gw, weeks=weeks, tuning=tuning
    )
    return {
        (player_id, gw): model.rate(player_id, team_id, gw)
        for player_id, team_id in zip(players["id"].astype(int), players["team_id"].astype(int), strict=True)
        for gw in range(next_gw, next_gw + weeks)
    }
