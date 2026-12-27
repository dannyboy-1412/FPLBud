"""Everything known about a player's next few gameweeks, in the terms a manager would use.

A rating is one number that orders players, and nobody sees it. A case is what sits behind it: the
minutes, the chances, the club, the opponent, the scores so far and the news. The page and the chat
agent show these, each with a grade out of 5 and the real figures the grade came from.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Any

import pandas as pd
from psycopg import Connection

from fplcore.constants import DC_THRESHOLD, LAST_GAMEWEEK, METRIC_FORWARD_GWS
from fplcore.metrics.pick_rating import (
    DEF,
    FWD,
    GKP,
    MID,
    OUT,
    SOURCES,
    MatchView,
    MinutesOutlook,
    PickModel,
    PlayerRates,
    TeamStrength,
    fit_pick_model,
    mark,
    start_sources,
    tier,
)
from fplcore.projections import PlayerProjection, SquadOption

_NO_MINUTES = MinutesOutlook(0.0, 0.0, 0.0, 0.0)
_POSITION = {GKP: "goalkeeper", DEF: "defender", MID: "midfielder", FWD: "forward"}
# Enough minutes for a rate to be compared with other players'.
_REGULAR_MINUTES = 450
_THIN_MINUTES = 270
_HAUL = 10
_RECENT_SCORES = 6
# Armband score for a chance of a haul, on top of the rating. Replaying random strong squads over
# four seasons, this beat the top rating alone, and it rarely picks a defender.
_HAUL_WEIGHT = 6.0
# A defender only gets the armband when no attacker can play, and a goalkeeper after that.
_ARMBAND_OFFSET = {GKP: -30.0, DEF: -15.0, MID: 0.0, FWD: 0.0}

_START_CUTS = (0.3, 0.55, 0.75, 0.9)
_CHANCE_CUTS = (0.2, 0.4, 0.7, 0.9)
_RETURN_CUTS = (2.5, 3.5, 4.5, 5.5)
_HAUL_CUTS = (0.03, 0.06, 0.1, 0.14)
_WORK_CUTS = (0.1, 0.2, 0.4, 0.55)
_DEFENCE_CUTS = {GKP: (-0.35, -0.12, 0.12, 0.35), DEF: (-0.6, -0.2, 0.2, 0.6)}
# Wide enough that an ordinary opponent away from home is still a 3.
_FIXTURE_CUTS = {
    GKP: (-0.25, -0.08, 0.08, 0.25),
    DEF: (-0.65, -0.28, 0.28, 0.65),
    MID: (-0.55, -0.27, 0.27, 0.55),
    FWD: (-0.55, -0.27, 0.27, 0.55),
}
# A midfielder or forward reaching the defensive mark this often gets something from it.
_WORKER = 0.3


@dataclass(frozen=True)
class Lens:
    """One thing a player is judged on, graded 1 to 5, with the figures behind the grade."""

    key: str
    label: str
    grade: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "grade": self.grade, "text": self.text}


@dataclass(frozen=True)
class FixtureCase:
    opponent: str
    opponent_name: str
    is_home: bool
    fdr: int
    # Expected goals per match the opponent creates and allows, and where that ranks. 1 is the most.
    opponent_attack: float
    opponent_defence: float
    opponent_attack_rank: int
    opponent_defence_rank: int

    @property
    def label(self) -> str:
        return f"{self.opponent} ({'H' if self.is_home else 'A'})"

    def to_dict(self) -> dict[str, Any]:
        return {"opponent": self.opponent, "is_home": self.is_home, "fdr": self.fdr}


@dataclass(frozen=True)
class WeekCase:
    gw: int
    # What the player is worth this week. It orders players and is never shown.
    rating: float
    # Chance of being fit.
    fit: float
    fixtures: tuple[FixtureCase, ...]
    # The rating by source, once fitness is allowed for.
    sources: Mapping[str, float]
    # Rating lost to the chance of missing out.
    absence: float
    # Chance of ten points or more.
    haul: float


@dataclass(frozen=True)
class Record:
    """What a player has actually done this season."""

    points_per_game: float = 0.0
    minutes: int = 0
    xgi_per_90: float = 0.0
    takes_penalties: bool = False
    # Newest first, matches played only.
    last_points: tuple[int, ...] = ()
    hauls: int = 0
    # Recent starts, and how many of them reached the defensive points mark.
    starts: int = 0
    defensive_hits: int = 0


@dataclass(frozen=True)
class ClubRecord:
    name: str = ""
    short: str = ""
    # Expected goals per match, recent matches first. Rank 1 is the most.
    attack: float = 0.0
    defence: float = 0.0
    attack_rank: int = 0
    defence_rank: int = 0


@dataclass(frozen=True)
class PlayerCase:
    option: SquadOption
    club: ClubRecord
    weeks: tuple[WeekCase, ...]
    outlook: MinutesOutlook
    rates: PlayerRates | None
    record: Record
    # Share of players in the position with fewer chances per 90.
    chance_rank: float
    # Starts in the club's last few matches, and how many matches that is.
    recent_starts: int
    recent_matches: int
    # Expected goals per club and match across the league.
    league: float = 1.4

    @property
    def id(self) -> int:
        return self.option.id

    @property
    def name(self) -> str:
        return self.option.web_name

    @property
    def position(self) -> int:
        return self.option.position_id

    @property
    def status(self) -> str:
        return self.option.projection.status if self.option.projection else "a"

    @property
    def chance(self) -> int | None:
        return self.option.projection.chance_of_playing_next_round if self.option.projection else None

    @property
    def news(self) -> str:
        return " ".join((self.option.projection.news if self.option.projection else "").split())

    @property
    def takes_penalties(self) -> bool:
        return self.record.takes_penalties

    def rating(self, weeks: int) -> float:
        return sum(week.rating for week in self.weeks[:weeks])

    def source(self, key: str, weeks: int) -> float:
        return sum(week.sources.get(key, 0.0) for week in self.weeks[:weeks])

    def absence(self, weeks: int) -> float:
        return sum(week.absence for week in self.weeks[:weeks])

    def matches(self, weeks: int) -> list[FixtureCase]:
        return [fixture for week in self.weeks[:weeks] for fixture in week.fixtures]

    def playable(self, week_index: int = 0) -> bool:
        week = self.weeks[week_index]
        return bool(week.fixtures) and week.fit > 0

    def mark(self, week_index: int = 0) -> float:
        """This gameweek out of 10. Eleven of these average to the squad score."""
        return mark(self.position, self.weeks[week_index].rating) if self.weeks else 0.0

    def tier(self, week_index: int = 0) -> str:
        if not self.weeks or not self.playable(week_index):
            return OUT
        return tier(self.mark(week_index))

    def tier_over(self, weeks: int) -> str:
        """The tier for a run of gameweeks, from the average week in it."""
        run = min(weeks, len(self.weeks))
        if not any(self.playable(at) for at in range(run)):
            return OUT
        return tier(mark(self.position, self.rating(run) / run))

    @property
    def ceiling(self) -> float:
        """Chance of ten points or more this gameweek."""
        return self.weeks[0].haul if self.weeks else 0.0

    @property
    def ceiling_grade(self) -> int:
        return _grade(self.ceiling, _HAUL_CUTS)

    def lenses(self, week_index: int = 0) -> list[Lens]:
        """How the player stacks up on each thing that matters for the position."""
        if not self.weeks:
            return []
        week = self.weeks[week_index]
        found = [self._minutes(week)]
        if self.position != GKP:
            found.append(self._chances())
        if self.position in (GKP, DEF) or (self.rates and self.rates.defensive >= _WORKER):
            found.append(self._defence())
        found += [self._fixture(week), self._returns()]
        if self.position != GKP:
            found.append(self._ceiling(week))
        return found

    def _minutes(self, week: WeekCase) -> Lens:
        grade = _grade(self.outlook.start * week.fit, _START_CUTS)
        starts = (
            f"Started {self.recent_starts} of the last {_matches(self.recent_matches)}."
            if self.recent_matches
            else "No matches to go on yet."
        )
        if self.status != "a" or (self.chance is not None and self.chance < 100):
            news = self.news.rstrip(".") or "FPL has flagged a doubt"
            starts = f"{news}. {starts}"
        return Lens("minutes", "Minutes", grade, starts)

    def _chances(self) -> Lens:
        noun = _POSITION[self.position]
        grade = _grade(self.chance_rank, _CHANCE_CUTS)
        place = {
            5: f"among the best {noun}s",
            4: f"well above average for a {noun}",
            3: f"about average for a {noun}",
            2: f"below average for a {noun}",
            1: f"among the lowest for a {noun}",
        }[grade]
        text = f"{self.record.xgi_per_90:.2f} expected goals and assists per 90, {place}."
        if self.record.minutes <= 0:
            text = "Has not played this season."
        elif self.record.minutes < _THIN_MINUTES:
            text = f"{self.record.xgi_per_90:.2f} expected goals and assists per 90, from only {self.record.minutes} minutes."
        if self.takes_penalties:
            text += " First choice for penalties."
        return Lens("chances", "Goal threat", grade, text)

    def _defence(self) -> Lens:
        share = self.rates.defensive if self.rates else 0.0
        hits = (
            f"Earned defensive points in {self.record.defensive_hits} of the last {self.record.starts} starts."
            if self.record.starts
            else ""
        )
        if self.position not in _DEFENCE_CUTS:
            return Lens("defence", "Defensive work", _grade(share, _WORK_CUTS), hits)
        text = (
            f"{self.club.name} allow {self.club.defence:.1f} expected goals a match, "
            f"{_ranked(self.club.defence_rank)}."
            if self.club.defence_rank
            else f"No matches to judge {self.club.name} on yet."
        )
        solid = self._own("defence")
        if self.position == DEF:
            solid += self._own("work") - 0.6
            text = f"{text} {hits}".strip()
        return Lens("defence", "Defence", _grade(solid, _DEFENCE_CUTS[self.position]), text)

    def _own(self, key: str) -> float:
        """What a source that does not depend on the opponent adds to one start."""
        if self.rates is None:
            return 0.0
        league = self.league
        average = MatchView(True, 3, league, self.club.defence or league, league, league, league)
        return start_sources(self.rates, average)[key]

    def _fixture(self, week: WeekCase) -> Lens:
        if not week.fixtures:
            return Lens("fixture", "Opponent", 1, f"No match in GW{week.gw}.")
        effects = [fixture_effect(self.position, fixture, self.league) for fixture in week.fixtures]
        grade = _grade(sum(effects) / len(effects), _FIXTURE_CUTS[self.position])
        if len(week.fixtures) > 1:
            names = " and ".join(f"{f.opponent_name} {'at home' if f.is_home else 'away'}" for f in week.fixtures)
            return Lens("fixture", "Opponent", max(4, min(5, grade + 1)), f"Plays more than once: {names}.")
        fixture = week.fixtures[0]
        where = "at home" if fixture.is_home else "away"
        if self.position in (GKP, DEF):
            verb, goals, rank = "create", fixture.opponent_attack, fixture.opponent_attack_rank
        else:
            verb, goals, rank = "allow", fixture.opponent_defence, fixture.opponent_defence_rank
        text = f"{fixture.opponent_name} {where}, difficulty {fixture.fdr} of 5."
        if rank:
            text += f" They {verb} {goals:.1f} expected goals a match, {_ranked(rank)}."
        return Lens("fixture", "Opponent", grade, text)

    def _returns(self) -> Lens:
        per_game, last = self.record.points_per_game, self.record.last_points
        if not last and per_game <= 0:
            return Lens("returns", "Scores so far", 1, "No points to go on yet.")
        text = f"{per_game:.1f} points a game this season."
        if last:
            text += f" Latest first: {', '.join(str(points) for points in last[:_RECENT_SCORES])}."
        # A couple of matches say little, so the grade leans on the pulled-in figure.
        shrunk = self.rates.record + 2.0 * self.rates.defensive if self.rates else per_game
        return Lens("returns", "Scores so far", _grade(min(per_game, shrunk + 0.7), _RETURN_CUTS), text)

    def _ceiling(self, week: WeekCase) -> Lens:
        played = len(self.record.last_points)
        text = "No recent matches to go on."
        if played:
            text = f"Scored {_HAUL} or more in {self.record.hauls} of the last {_matches(played)} played."
        return Lens("ceiling", "Big-score potential", _grade(week.haul, _HAUL_CUTS), text)

    def card(self) -> dict[str, Any]:
        """The player as the page shows them. Matches the shape of a squad player on the pitch."""
        first = self.weeks[0].fixtures if self.weeks else ()
        return {
            "element": self.id,
            "web_name": self.name,
            "team_id": self.option.team_id,
            "team_short": self.club.short,
            "position_id": self.position,
            "now_cost": self.option.cost,
            "status": self.status,
            "chance_of_playing_next_round": self.chance,
            "news": self.news,
            "is_captain": False,
            "is_vice_captain": False,
            "squad_position": 0,
            "fixtures": [fixture.to_dict() for fixture in first],
            **self.verdict(),
            "weeks": [
                {
                    "gw": week.gw,
                    "tier": self.tier(at),
                    "fixtures": [fixture.to_dict() for fixture in week.fixtures],
                }
                for at, week in enumerate(self.weeks)
            ],
            "last_points": list(self.record.last_points[:_RECENT_SCORES]),
            "start_pct": round(100 * self.outlook.start),
            "recent_starts": self.recent_starts,
            "recent_matches": self.recent_matches,
            "takes_penalties": self.takes_penalties,
        }

    def verdict(self) -> dict[str, Any]:
        """The tier, the mark and the lenses for the next gameweek."""
        return {
            "tier": self.tier(),
            "mark": round(self.mark(), 1),
            "lenses": [lens.to_dict() for lens in self.lenses()],
        }


def _grade(value: float, cuts: Sequence[float]) -> int:
    return 1 + sum(value >= cut for cut in cuts)


def _matches(count: int) -> str:
    return f"{count} match" if count == 1 else f"{count} matches"


def _ordinal(number: int) -> str:
    if 10 <= number % 100 <= 20:
        return f"{number}th"
    return f"{number}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th') }"


def _ranked(rank: int, clubs: int = 20) -> str:
    """Where a figure sits in the league. Rank 1 is the most."""
    from_bottom = clubs + 1 - rank
    if rank == 1:
        return "the most in the league"
    if from_bottom == 1:
        return "the fewest in the league"
    if rank <= 6:
        return f"the {_ordinal(rank)} most"
    if from_bottom <= 6:
        return f"the {_ordinal(from_bottom)} fewest"
    return "about average"


def fixture_effect(position: int, fixture: FixtureCase, league: float) -> float:
    """What this opponent adds to a rating or takes away, for one start."""
    view = MatchView(
        at_home=fixture.is_home, fdr=fixture.fdr, attack=league, defence=league,
        opponent_attack=fixture.opponent_attack, opponent_defence=fixture.opponent_defence, league=league,
    )
    return start_sources(PlayerRates(position, 0.0, 0.0, 0.0, 0.0), view)["fixture"]


@dataclass(frozen=True)
class ModelData:
    """What the ratings were fitted on, kept to describe a player."""

    model: PickModel
    gameweeks: tuple[int, ...]
    # Matches ahead by (club, gameweek), in the same order as the model holds them.
    fixtures: Mapping[tuple[int, int], tuple[tuple[int, bool, int], ...]]
    clubs: Mapping[int, ClubRecord]
    records: Mapping[int, Record]
    # Share of regulars in the position with a lower goal threat.
    chance_ranks: Mapping[int, float]


@dataclass
class CaseBook:
    """Cases for the players in a decision, built when they are asked for."""

    data: ModelData
    options: Mapping[int, SquadOption]
    _built: dict[int, PlayerCase] = field(default_factory=dict)

    @classmethod
    def of(cls, data: ModelData, options: Sequence[SquadOption]) -> CaseBook:
        return cls(data, {option.id: option for option in options})

    @classmethod
    def empty(cls) -> CaseBook:
        """For a season with no player data yet."""
        model = PickModel({}, {}, {}, {}, TeamStrength({}, {}, 0.0))
        return cls(ModelData(model, (), {}, {}, {}, {}), {})

    def __getitem__(self, player_id: int) -> PlayerCase:
        if player_id not in self._built:
            self._built[player_id] = _build_case(self.data, self.options[player_id])
        return self._built[player_id]

    def __contains__(self, player_id: object) -> bool:
        return player_id in self.options


def _build_case(data: ModelData, option: SquadOption) -> PlayerCase:
    model = data.model
    rates = model.rates.get(option.id)
    _, recent = model.recent.get(option.id, (0, []))
    projected = option.projection.by_gw if option.projection else ()
    weeks: list[WeekCase] = []
    for at, gw in enumerate(data.gameweeks[: len(option.proj)]):
        rating = float(option.proj[at])
        fit = projected[at].availability if at < len(projected) else (1.0 if rating > 0 else 0.0)
        rated = model.rate(option.id, option.team_id, gw) if rates else None
        weeks.append(
            WeekCase(
                gw=gw,
                rating=rating,
                fit=fit,
                fixtures=tuple(
                    _fixture_case(data, *fixture) for fixture in data.fixtures.get((option.team_id, gw), ())
                ),
                sources={key: fit * rated.sources[key] if rated else 0.0 for key in SOURCES},
                absence=(rated.total if rated else 0.0) * (1.0 - fit),
                haul=rated.haul * fit if rated else 0.0,
            )
        )
    return PlayerCase(
        option=option,
        club=data.clubs.get(option.team_id, ClubRecord()),
        weeks=tuple(weeks),
        outlook=model.outlooks.get(option.id, _NO_MINUTES),
        rates=rates,
        record=data.records.get(option.id, Record()),
        chance_rank=data.chance_ranks.get(option.id, 0.0),
        recent_starts=sum(started > 0 for started, _ in recent),
        recent_matches=len(recent),
        league=model.strength.league,
    )


def _fixture_case(data: ModelData, opponent_id: int, is_home: bool, fdr: int) -> FixtureCase:
    club = data.clubs[opponent_id]
    return FixtureCase(
        opponent=club.short,
        opponent_name=club.name,
        is_home=is_home,
        fdr=fdr,
        opponent_attack=club.attack,
        opponent_defence=club.defence,
        opponent_attack_rank=club.attack_rank,
        opponent_defence_rank=club.defence_rank,
    )


def rate_projections(data: ModelData, players: Sequence[PlayerProjection]) -> list[PlayerProjection]:
    """The players with ratings from this model, best first.

    The stored figures may come from an earlier run. Everything a page says about a player has to come
    from one model, so the ratings are worked out again here.
    """
    rated = [_rated(data, player) for player in players]
    return sorted(rated, key=lambda player: (-player.proj, player.id))


def _rated(data: ModelData, player: PlayerProjection) -> PlayerProjection:
    known = player.id in data.model.rates
    weeks = []
    for week in player.by_gw:
        if week.gw > max(LAST_GAMEWEEK, data.gameweeks[0]):
            continue
        if not known or week.gw not in data.gameweeks:
            weeks.append(week)
            continue
        rating = data.model.rate(player.id, player.team_id, week.gw)
        weeks.append(replace(week, proj=rating.total * week.availability, fixture_count=rating.fixture_count))
    return replace(player, by_gw=tuple(weeks), proj=sum(week.proj for week in weeks))


def rate_options(data: ModelData, options: Sequence[SquadOption]) -> list[SquadOption]:
    """`rate_projections` for squad options, with how good a captain each one is every week.

    The armband doubles a score, so the chance of a big one counts on top of the rating.
    """
    found = []
    for option in options:
        offset = _ARMBAND_OFFSET[option.position_id]
        if option.projection is None or option.id not in data.model.rates:
            found.append(replace(option, armband=tuple(rating + offset for rating in option.proj)))
            continue
        player = _rated(data, option.projection)
        weeks = player.by_gw[: len(option.proj)]
        hauls = [
            week.availability * data.model.rate(option.id, option.team_id, week.gw).haul for week in weeks
        ]
        found.append(
            replace(
                option,
                projection=player,
                proj=tuple(week.proj for week in weeks),
                armband=tuple(
                    week.proj + _HAUL_WEIGHT * haul + offset for week, haul in zip(weeks, hauls, strict=True)
                ),
            )
        )
    return found


def model_data(
    players: Sequence[Mapping[str, Any]],
    history: Sequence[Mapping[str, Any]],
    fixtures: Sequence[Mapping[str, Any]],
    *,
    next_gw: int,
    weeks: int,
) -> ModelData:
    """Fit the ratings to raw rows. Fixture rows carry both clubs' names and the difficulty."""
    columns = [
        "player_id", "round", "opponent_team", "minutes", "starts", "expected_goals", "expected_assists",
        "defensive_contribution", "total_points",
    ]
    model = fit_pick_model(
        players=pd.DataFrame(players),
        history=pd.DataFrame(history) if history else pd.DataFrame(columns=columns),
        fixtures=pd.DataFrame(fixtures),
        next_gw=next_gw,
        weeks=weeks,
    )
    # A run that ends with the season is judged on the gameweeks that exist.
    gameweeks = tuple(range(next_gw, max(next_gw + 1, min(next_gw + weeks, LAST_GAMEWEEK + 1))))
    ahead: dict[tuple[int, int], list[tuple[int, bool, int]]] = {}
    names: dict[int, tuple[str, str]] = {}
    for row in fixtures:
        home, away = int(row["team_h"]), int(row["team_a"])
        names[home] = (str(row.get("home_name") or row["home_short"]), str(row["home_short"]))
        names[away] = (str(row.get("away_name") or row["away_short"]), str(row["away_short"]))
        if row["event"] is None or int(row["event"]) not in gameweeks:
            continue
        gw = int(row["event"])
        ahead.setdefault((home, gw), []).append((away, True, int(row["team_h_difficulty"] or 3)))
        ahead.setdefault((away, gw), []).append((home, False, int(row["team_a_difficulty"] or 3)))
    return ModelData(
        model=model,
        gameweeks=gameweeks,
        fixtures={key: tuple(found) for key, found in ahead.items()},
        clubs=_clubs(model, names),
        records=_records(players, history),
        chance_ranks=_chance_ranks(model, players),
    )


def _clubs(model: PickModel, names: Mapping[int, tuple[str, str]]) -> dict[int, ClubRecord]:
    strength = model.strength

    def ranks(table: Mapping[int, float]) -> dict[int, int]:
        ordered = sorted(names, key=lambda team: (-table.get(team, strength.league), team))
        return {team: at + 1 for at, team in enumerate(ordered)}

    attack, defence = ranks(strength.attack), ranks(strength.defence)
    return {
        team: ClubRecord(
            name=name,
            short=short,
            attack=strength.attack.get(team, strength.league),
            defence=strength.defence.get(team, strength.league),
            attack_rank=attack[team] if strength.attack else 0,
            defence_rank=defence[team] if strength.defence else 0,
        )
        for team, (name, short) in names.items()
    }


def _records(
    players: Sequence[Mapping[str, Any]], history: Sequence[Mapping[str, Any]]
) -> dict[int, Record]:
    position = {int(row["id"]): int(row["position_id"]) for row in players}
    played: dict[int, list[Mapping[str, Any]]] = {}
    for row in sorted(history, key=lambda row: -int(row["round"])):
        if int(row["minutes"] or 0) > 0:
            played.setdefault(int(row["player_id"]), []).append(row)
    found: dict[int, Record] = {}
    for row in players:
        player_id, minutes = int(row["id"]), int(row["minutes"] or 0)
        recent = played.get(player_id, [])
        starts = [match for match in recent if int(match.get("starts") or 0) > 0]
        needed = DC_THRESHOLD.get(position[player_id])
        expected = float(row.get("expected_goals") or 0.0) + float(row.get("expected_assists") or 0.0)
        points = tuple(int(match.get("total_points") or 0) for match in recent)
        found[player_id] = Record(
            points_per_game=float(row.get("points_per_game") or 0.0),
            minutes=minutes,
            xgi_per_90=90.0 * expected / minutes if minutes else 0.0,
            takes_penalties=row.get("penalties_order") == 1,
            last_points=points,
            hauls=sum(score >= _HAUL for score in points),
            starts=len(starts),
            defensive_hits=sum(
                needed is not None and float(match.get("defensive_contribution") or 0) >= needed
                for match in starts
            ),
        )
    return found


_MIDDLE_RANK = 0.5


def _chance_ranks(model: PickModel, players: Sequence[Mapping[str, Any]]) -> dict[int, float]:
    frame = pd.DataFrame(
        {
            "id": [int(row["id"]) for row in players],
            "position": [int(row["position_id"]) for row in players],
            "regular": [int(row["minutes"] or 0) >= _REGULAR_MINUTES for row in players],
            "played": [int(row["minutes"] or 0) > 0 for row in players],
        }
    )
    frame["threat"] = [model.rates[player_id].threat for player_id in frame["id"]]
    found: dict[int, float] = {}
    for _, group in frame.groupby("position"):
        # Nobody is a regular in the first weeks, so everyone who has played is the field.
        field_of = group[group["regular"] if group["regular"].any() else group["played"]]["threat"]
        field_of = field_of.sort_values().to_numpy()
        if not len(field_of):
            found.update(dict.fromkeys(group["id"].tolist(), _MIDDLE_RANK))
            continue
        below = field_of.searchsorted(group["threat"].to_numpy(), side="left") / len(field_of)
        found.update(zip(group["id"].tolist(), below.tolist(), strict=True))
    return found


def load_model_data(conn: Connection[Any], season_id: str, *, next_gw: int, weeks: int) -> ModelData:
    players = conn.execute(
        """
        select id, team_id, position_id, minutes, starts, expected_goals, expected_assists,
               assists, penalties_order, points_per_game, total_points
          from players where season_id = %s
        """,
        [season_id],
    ).fetchall()
    history = conn.execute(
        """
        select player_id, round, opponent_team, minutes, starts, expected_goals, expected_assists,
               defensive_contribution, total_points
          from player_gameweek_stats where season_id = %s and round < %s
        """,
        [season_id, next_gw],
    ).fetchall()
    fixtures = conn.execute(
        """
        select f.id, f.event, f.team_h, f.team_a, f.team_h_score, f.team_a_score, f.finished,
               f.team_h_difficulty, f.team_a_difficulty,
               th.short_name as home_short, ta.short_name as away_short,
               th.name as home_name, ta.name as away_name
          from fixtures f
          join teams th on th.season_id = f.season_id and th.id = f.team_h
          join teams ta on ta.season_id = f.season_id and ta.id = f.team_a
         where f.season_id = %s
         order by f.event nulls last, f.kickoff_time nulls last, f.id
        """,
        [season_id],
    ).fetchall()
    return model_data(players, history, fixtures, next_gw=next_gw, weeks=weeks)


# The last few fits, by what went into them. Everybody asks about the same gameweek.
_FITTED: dict[tuple[Any, ...], ModelData] = {}
_FITTED_LOCK = Lock()
_FITS_KEPT = 2


def current_model_data(conn: Connection[Any], season_id: str, *, next_gw: int) -> ModelData:
    """The ratings for every gameweek ahead, fitted once and kept until the data changes."""
    stamp = conn.execute(
        """
        select (select coalesce(max(id), 0) from data_versions) as version,
               (select concat_ws(':', count(*), sum(minutes), sum(starts), sum(total_points),
                                 sum(expected_goals), sum(expected_assists), sum(id * team_id),
                                 sum(id * coalesce(penalties_order, 0)))
                  from players where season_id = %(season)s) as players,
               (select concat_ws(':', count(*), sum(minutes), sum(total_points), sum(expected_goals))
                  from player_gameweek_stats where season_id = %(season)s) as history,
               (select md5(string_agg(concat_ws(':', id, event, finished, team_h_score, team_a_score,
                                                team_h_difficulty, team_a_difficulty), ',' order by id))
                  from fixtures where season_id = %(season)s) as fixtures
        """,
        {"season": season_id},
    ).fetchone()
    key = (season_id, next_gw, *(stamp or {}).values())
    with _FITTED_LOCK:
        if key in _FITTED:
            return _FITTED[key]
        data = load_model_data(conn, season_id, next_gw=next_gw, weeks=METRIC_FORWARD_GWS)
        while len(_FITTED) >= _FITS_KEPT:
            _FITTED.pop(next(iter(_FITTED)))
        _FITTED[key] = data
        return data
