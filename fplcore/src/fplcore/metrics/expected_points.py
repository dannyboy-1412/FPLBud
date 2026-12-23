"""Expected FPL points per player and gameweek, built from the scoring rules.

Every figure assumes the player is available. The caller applies the live
injury flag, so a status change does not need this to be recomputed.
Price, ownership and transfers are not inputs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from fplcore.constants import DC_THRESHOLD, GOAL_POINTS
from fplcore.metrics.matches import finished_matches

GKP, DEF, MID, FWD = 1, 2, 3, 4

ASSIST = 3.0
CLEAN_SHEET = {GKP: 4.0, DEF: 4.0, MID: 1.0, FWD: 0.0}
CONCEDES = frozenset({GKP, DEF})
SAVES_PER_POINT = 3
DEFENSIVE_CONTRIBUTION = 2.0

# Per 90 minutes, before a player has shown anything. Rates are pulled toward these.
PRIOR_XG = {GKP: 0.0, DEF: 0.04, MID: 0.13, FWD: 0.33}
PRIOR_XA = {GKP: 0.0, DEF: 0.05, MID: 0.12, FWD: 0.08}
PRIOR_SAVES = 2.8
PRIOR_BONUS = {GKP: 0.2, DEF: 0.2, MID: 0.25, FWD: 0.35}
PRIOR_DC_RATE = {GKP: 0.0, DEF: 0.3, MID: 0.15, FWD: 0.02}
# Cards, own goals and missed penalties, per 90. They are not stored per player.
DISCIPLINE = {GKP: -0.05, DEF: -0.2, MID: -0.2, FWD: -0.17}
# Extra expected goals per 90 a first-choice penalty taker starts from. His real
# expected goals already include penalties, so this fades as he plays.
PENALTY_XG = 0.09


@dataclass(frozen=True)
class Tuning:
    """Free parameters, chosen on gameweeks 6-10 of 2026/27. scripts/backtest.py checks later ones."""

    recent_weight: float = 0.5
    xg_prior_minutes: float = 540.0
    xa_prior_minutes: float = 540.0
    bonus_prior_minutes: float = 1500.0
    save_prior_minutes: float = 360.0
    dc_prior_starts: float = 5.0
    start_rounds: int = 6
    start_decay: float = 0.6
    start_prior: float = 0.5
    team_prior_matches: float = 3.0
    team_decay: float = 0.94
    home_edge: float = 1.12


TUNING = Tuning()


@dataclass(frozen=True)
class ExpectedPoints:
    """One player's expected points in one gameweek, summed over its fixtures."""

    player_id: int
    gw: int
    fixture_count: int
    minutes: float
    appearance: float
    goals: float
    assists: float
    clean_sheet: float
    conceded: float
    saves: float
    defensive: float
    bonus: float
    discipline: float

    @property
    def total(self) -> float:
        return (
            self.appearance
            + self.goals
            + self.assists
            + self.clean_sheet
            + self.conceded
            + self.saves
            + self.defensive
            + self.bonus
            + self.discipline
        )


@dataclass(frozen=True)
class MinutesOutlook:
    start: float
    sixty: float
    appear: float
    minutes: float


@dataclass(frozen=True)
class PlayerRates:
    """Per-90 rates against an average opponent, plus the chance of defensive points in a start."""

    position_id: int
    xg: float
    xa: float
    saves: float
    bonus: float
    defensive: float


@dataclass(frozen=True)
class FixtureOutlook:
    """Goals each side is expected to score, and the same against an average opponent."""

    scored: float
    conceded: float
    usual_scored: float
    usual_conceded: float


def poisson_floor_div(rate: float, step: int) -> float:
    """Expected value of floor(X / step) for X ~ Poisson(rate)."""
    if rate <= 0:
        return 0.0
    probability = math.exp(-rate)
    total = 0.0
    for count in range(1, int(rate + 10 * math.sqrt(rate) + 12)):
        probability *= rate / count
        total += (count // step) * probability
    return total


def fixture_points(
    rates: PlayerRates, outlook: MinutesOutlook, fixture: FixtureOutlook
) -> dict[str, float]:
    """Expected points from one fixture, split by scoring rule."""
    pos = rates.position_id
    share = outlook.minutes / 90.0
    attack = fixture.scored / fixture.usual_scored if fixture.usual_scored > 0 else 1.0
    pressure = fixture.conceded / fixture.usual_conceded if fixture.usual_conceded > 0 else 1.0
    clean = math.exp(-fixture.conceded)
    # Bonus follows whatever earns it: returns for attackers, clean sheets at the back.
    bonus_tilt = attack
    if pos in CONCEDES:
        usual_clean = math.exp(-fixture.usual_conceded)
        bonus_tilt = clean / usual_clean if usual_clean > 0 else 1.0
    return {
        "appearance": outlook.appear + outlook.sixty,
        "goals": GOAL_POINTS[pos] * rates.xg * attack * share,
        "assists": ASSIST * rates.xa * attack * share,
        "clean_sheet": CLEAN_SHEET[pos] * outlook.sixty * clean,
        "conceded": -poisson_floor_div(fixture.conceded, 2) * share if pos in CONCEDES else 0.0,
        "saves": (
            poisson_floor_div(rates.saves * pressure, SAVES_PER_POINT) * share if pos == GKP else 0.0
        ),
        "defensive": DEFENSIVE_CONTRIBUTION * rates.defensive * outlook.start,
        "bonus": rates.bonus * bonus_tilt * share,
        "discipline": DISCIPLINE[pos] * share,
    }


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
    bonus = rate("bonus", prior_of(PRIOR_BONUS), tuning.bonus_prior_minutes)
    recent_minutes = extra("minutes")
    saves = (90.0 * extra("saves") + tuning.save_prior_minutes * PRIOR_SAVES) / (
        recent_minutes + tuning.save_prior_minutes
    )
    defensive = (extra("dc_hits") + tuning.dc_prior_starts * prior_of(PRIOR_DC_RATE)) / (
        extra("starts") + tuning.dc_prior_starts
    )
    return {
        int(player_id): PlayerRates(
            position_id=int(pos), xg=float(g), xa=float(a), saves=float(s), bonus=float(b),
            defensive=min(float(d), 1.0),
        )
        for player_id, pos, g, a, s, b, d in zip(
            ids, position, xg, xa, saves, bonus, defensive, strict=True
        )
    }


def _recent_totals(history: pd.DataFrame) -> pd.DataFrame:
    columns = [
        "minutes", "starts", "expected_goals", "expected_assists", "bonus", "saves", "dc_hits",
    ]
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


def fixture_outlook(
    team_id: int, opponent_id: int, at_home: bool, strength: TeamStrength, tuning: Tuning = TUNING
) -> FixtureOutlook:
    league = strength.league
    attack = strength.attack.get(team_id, league)
    defence = strength.defence.get(team_id, league)
    edge = tuning.home_edge if at_home else 1 / tuning.home_edge
    return FixtureOutlook(
        scored=attack * strength.defence.get(opponent_id, league) / league * edge,
        conceded=defence * strength.attack.get(opponent_id, league) / league / edge,
        usual_scored=attack,
        usual_conceded=defence,
    )


@dataclass(frozen=True)
class PointsModel:
    """The fitted pieces behind every projection, kept so that one can be explained."""

    outlooks: dict[int, MinutesOutlook]
    rates: dict[int, PlayerRates]
    # Fixtures ahead by (club, gameweek), in the order they were given.
    ahead: dict[tuple[int, int], list[FixtureOutlook]]
    recent: dict[int, tuple[int, list[tuple[float, float]]]]

    def expected(self, player_id: int, team_id: int, gw: int) -> ExpectedPoints:
        outlook, matches = self.outlooks[player_id], self.ahead.get((team_id, gw), [])
        parts = [fixture_points(self.rates[player_id], outlook, match) for match in matches]
        return ExpectedPoints(
            player_id=player_id,
            gw=gw,
            fixture_count=len(matches),
            minutes=outlook.minutes * len(matches),
            **{key: sum(part[key] for part in parts) for key in _PARTS},
        )


def fit_points_model(
    *,
    players: pd.DataFrame,
    history: pd.DataFrame,
    fixtures: pd.DataFrame,
    next_gw: int,
    weeks: int = 6,
    tuning: Tuning = TUNING,
) -> PointsModel:
    past = history
    if not history.empty:
        past = history[history["round"] < next_gw]
        if "position_id" not in past.columns:
            past = past.assign(
                position_id=past["player_id"].map(players.set_index("id")["position_id"]).fillna(0)
            )
    strength = team_strengths(past, fixtures, players, next_gw, tuning)
    ahead: dict[tuple[int, int], list[FixtureOutlook]] = {}
    wanted = fixtures[fixtures["event"].between(next_gw, next_gw + weeks - 1)]
    for gw, home, away in _event_rows(wanted):
        ahead.setdefault((home, gw), []).append(fixture_outlook(home, away, True, strength, tuning))
        ahead.setdefault((away, gw), []).append(fixture_outlook(away, home, False, strength, tuning))
    return PointsModel(
        outlooks=minutes_outlooks(players, past, fixtures, next_gw, tuning),
        rates=player_rates(players, past, tuning),
        ahead=ahead,
        recent=recent_matches(players, past, fixtures, next_gw, tuning),
    )


def compute_expected_points(
    *,
    players: pd.DataFrame,
    history: pd.DataFrame,
    fixtures: pd.DataFrame,
    next_gw: int,
    weeks: int = 6,
    tuning: Tuning = TUNING,
) -> dict[tuple[int, int], ExpectedPoints]:
    """Expected points keyed by (player id, gameweek). A blank is zero, a double is two fixtures."""
    model = fit_points_model(
        players=players, history=history, fixtures=fixtures, next_gw=next_gw, weeks=weeks, tuning=tuning
    )
    return {
        (player_id, gw): model.expected(player_id, team_id, gw)
        for player_id, team_id in zip(players["id"].astype(int), players["team_id"].astype(int), strict=True)
        for gw in range(next_gw, next_gw + weeks)
    }


_PARTS = (
    "appearance", "goals", "assists", "clean_sheet", "conceded", "saves", "defensive", "bonus", "discipline",
)
