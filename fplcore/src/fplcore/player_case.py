"""Everything known about a player's next few gameweeks, in the terms a manager would use.

A projection is one number. A case is what sits behind it: where the points come from, the fixtures,
the recent starts and the news. The figures come from the same fitted model as the projection and are
scaled to it, so the parts always add up to the points on show.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import exp
from typing import Any

import pandas as pd
from psycopg import Connection

from fplcore.metrics.expected_points import (
    ExpectedPoints,
    FixtureOutlook,
    MinutesOutlook,
    PlayerRates,
    PointsModel,
    fit_points_model,
    fixture_points,
)
from fplcore.projections import SquadOption

# How the scoring rules are grouped on the page.
SOURCES: dict[str, tuple[str, ...]] = {
    "goals": ("goals",),
    "assists": ("assists",),
    "clean_sheets": ("clean_sheet", "conceded"),
    "saves": ("saves",),
    "defensive": ("defensive",),
    "bonus": ("bonus",),
    "minutes": ("appearance", "discipline"),
}
_NO_MINUTES = MinutesOutlook(0.0, 0.0, 0.0, 0.0)


@dataclass(frozen=True)
class FixtureCase:
    opponent: str
    is_home: bool
    fdr: int
    # Goals the player's club should score and concede.
    scored: float
    conceded: float

    @property
    def label(self) -> str:
        return f"{self.opponent} ({'H' if self.is_home else 'A'})"


@dataclass(frozen=True)
class WeekCase:
    gw: int
    points: float
    # Chance of being fit.
    fit: float
    fixtures: tuple[FixtureCase, ...]
    sources: Mapping[str, float]
    # Points these opponents add or take away, against the same number of average matches.
    fixture_effect: float
    # Points lost to the chance of missing out.
    absence: float


@dataclass(frozen=True)
class PlayerCase:
    option: SquadOption
    team: str
    weeks: tuple[WeekCase, ...]
    outlook: MinutesOutlook
    rates: PlayerRates | None
    # Starts in the club's last few matches, and how many matches that is.
    recent_starts: int
    recent_matches: int
    season_minutes: int
    takes_penalties: bool

    @property
    def id(self) -> int:
        return self.option.id

    @property
    def name(self) -> str:
        return self.option.web_name

    @property
    def status(self) -> str:
        return self.option.projection.status if self.option.projection else "a"

    @property
    def chance(self) -> int | None:
        return self.option.projection.chance_of_playing_next_round if self.option.projection else None

    @property
    def news(self) -> str:
        return self.option.projection.news if self.option.projection else ""

    def points(self, weeks: int) -> float:
        return sum(week.points for week in self.weeks[:weeks])

    def source(self, key: str, weeks: int) -> float:
        return sum(week.sources.get(key, 0.0) for week in self.weeks[:weeks])

    def fixture_effect(self, weeks: int) -> float:
        return sum(week.fixture_effect for week in self.weeks[:weeks])

    def absence(self, weeks: int) -> float:
        return sum(week.absence for week in self.weeks[:weeks])

    def matches(self, weeks: int) -> list[FixtureCase]:
        return [fixture for week in self.weeks[:weeks] for fixture in week.fixtures]

    def card(self) -> dict[str, Any]:
        """The player as the page shows them. Matches the shape of a squad player on the pitch."""
        first = self.weeks[0].fixtures if self.weeks else ()
        return {
            "element": self.id,
            "web_name": self.name,
            "team_id": self.option.team_id,
            "team_short": self.team,
            "position_id": self.option.position_id,
            "now_cost": self.option.cost,
            "status": self.status,
            "chance_of_playing_next_round": self.chance,
            "news": self.news,
            "is_captain": False,
            "is_vice_captain": False,
            "squad_position": 0,
            "fixtures": [_fixture_dict(fixture) for fixture in first],
            "proj": round(self.weeks[0].points, 2) if self.weeks else 0.0,
            "weeks": [
                {
                    "gw": week.gw,
                    "points": round(week.points, 2),
                    "fit": round(week.fit, 2),
                    "fixtures": [_fixture_dict(fixture) for fixture in week.fixtures],
                }
                for week in self.weeks
            ],
            "sources": {key: round(self.source(key, len(self.weeks)), 2) for key in SOURCES},
            "start_pct": round(100 * self.outlook.start),
            "recent_starts": self.recent_starts,
            "recent_matches": self.recent_matches,
            "takes_penalties": self.takes_penalties,
        }


def _fixture_dict(fixture: FixtureCase) -> dict[str, Any]:
    return {"opponent": fixture.opponent, "is_home": fixture.is_home, "fdr": fixture.fdr}


@dataclass(frozen=True)
class ModelData:
    """What the points model was fitted on, kept to describe a player."""

    model: PointsModel
    gameweeks: tuple[int, ...]
    # Fixtures ahead by (club, gameweek), in the same order as the model holds them.
    fixtures: Mapping[tuple[int, int], tuple[tuple[str, bool, int], ...]]
    teams: Mapping[int, str]
    season_minutes: Mapping[int, int]
    penalty_takers: frozenset[int]


@dataclass
class CaseBook:
    """Cases for the players in a decision, built when they are asked for."""

    data: ModelData
    options: Mapping[int, SquadOption]
    _built: dict[int, PlayerCase] = field(default_factory=dict)

    @classmethod
    def of(cls, data: ModelData, options: Sequence[SquadOption]) -> CaseBook:
        return cls(data, {option.id: option for option in options})

    def __getitem__(self, player_id: int) -> PlayerCase:
        if player_id not in self._built:
            self._built[player_id] = _build_case(self.data, self.options[player_id])
        return self._built[player_id]


def _build_case(data: ModelData, option: SquadOption) -> PlayerCase:
    model = data.model
    rates = model.rates.get(option.id)
    outlook = model.outlooks.get(option.id, _NO_MINUTES)
    _, recent = model.recent.get(option.id, (0, []))
    projected = option.projection.by_gw if option.projection else ()
    weeks: list[WeekCase] = []
    for at, gw in enumerate(data.gameweeks):
        if at >= len(option.proj):
            break
        key = (option.team_id, gw)
        views = model.ahead.get(key, [])
        fixtures = tuple(
            FixtureCase(opponent, is_home, fdr, view.scored, view.conceded)
            for (opponent, is_home, fdr), view in zip(data.fixtures.get(key, ()), views, strict=True)
        )
        points = float(option.proj[at])
        fit = projected[at].availability if at < len(projected) else (1.0 if points > 0 else 0.0)
        parts = model.expected(option.id, option.team_id, gw) if rates else None
        full = parts.total if parts else 0.0
        weeks.append(
            WeekCase(
                gw=gw,
                points=points,
                fit=fit,
                fixtures=fixtures,
                sources=_scaled(parts, points),
                fixture_effect=(full - _average_match(rates, outlook, views)) * fit if rates else 0.0,
                absence=max(full, 0.0) * (1.0 - fit),
            )
        )
    return PlayerCase(
        option=option,
        team=data.teams.get(option.team_id, ""),
        weeks=tuple(weeks),
        outlook=outlook,
        rates=rates,
        recent_starts=sum(started > 0 for started, _ in recent),
        recent_matches=len(recent),
        season_minutes=data.season_minutes.get(option.id, 0),
        takes_penalties=option.id in data.penalty_takers,
    )


def _scaled(parts: ExpectedPoints | None, points: float) -> dict[str, float]:
    """Split the projected points the way the model does, so the split adds up to them."""
    if parts is None or parts.total <= 0.05 or points <= 0:
        return dict.fromkeys(SOURCES, 0.0)
    scale = points / parts.total
    return {key: scale * sum(getattr(parts, name) for name in names) for key, names in SOURCES.items()}


def _average_match(rates: PlayerRates, outlook: MinutesOutlook, views: Sequence[FixtureOutlook]) -> float:
    return sum(
        sum(
            fixture_points(
                rates,
                outlook,
                FixtureOutlook(view.usual_scored, view.usual_conceded, view.usual_scored, view.usual_conceded),
            ).values()
        )
        for view in views
    )


def clean_sheet_chance(fixtures: Sequence[FixtureCase]) -> float:
    """Average chance of a clean sheet across these matches."""
    return sum(exp(-fixture.conceded) for fixture in fixtures) / len(fixtures) if fixtures else 0.0


def goals_per_match(fixtures: Sequence[FixtureCase]) -> float:
    return sum(fixture.scored for fixture in fixtures) / len(fixtures) if fixtures else 0.0


def model_data(
    players: Sequence[Mapping[str, Any]],
    history: Sequence[Mapping[str, Any]],
    fixtures: Sequence[Mapping[str, Any]],
    *,
    next_gw: int,
    weeks: int,
) -> ModelData:
    """Fit the points model to raw rows. Fixture rows carry both clubs' short names and difficulty."""
    columns = [
        "player_id", "round", "opponent_team", "minutes", "starts", "expected_goals", "expected_assists",
        "bonus", "saves", "defensive_contribution",
    ]
    model = fit_points_model(
        players=pd.DataFrame(players),
        history=pd.DataFrame(history) if history else pd.DataFrame(columns=columns),
        fixtures=pd.DataFrame(fixtures),
        next_gw=next_gw,
        weeks=weeks,
    )
    gameweeks = tuple(range(next_gw, next_gw + weeks))
    ahead: dict[tuple[int, int], list[tuple[str, bool, int]]] = {}
    teams: dict[int, str] = {}
    for row in fixtures:
        teams[int(row["team_h"])], teams[int(row["team_a"])] = str(row["home_short"]), str(row["away_short"])
        if row["event"] is None or int(row["event"]) not in gameweeks:
            continue
        gw = int(row["event"])
        home = (str(row["away_short"]), True, int(row["team_h_difficulty"]))
        away = (str(row["home_short"]), False, int(row["team_a_difficulty"]))
        ahead.setdefault((int(row["team_h"]), gw), []).append(home)
        ahead.setdefault((int(row["team_a"]), gw), []).append(away)
    return ModelData(
        model=model,
        gameweeks=gameweeks,
        fixtures={key: tuple(found) for key, found in ahead.items()},
        teams=teams,
        season_minutes={int(row["id"]): int(row["minutes"] or 0) for row in players},
        penalty_takers=frozenset(int(row["id"]) for row in players if row.get("penalties_order") == 1),
    )


def load_model_data(conn: Connection[Any], season_id: str, *, next_gw: int, weeks: int) -> ModelData:
    players = conn.execute(
        """
        select id, team_id, position_id, minutes, starts, expected_goals, expected_assists,
               assists, bonus, penalties_order
          from players where season_id = %s
        """,
        [season_id],
    ).fetchall()
    history = conn.execute(
        """
        select player_id, round, opponent_team, minutes, starts, expected_goals, expected_assists,
               bonus, saves, defensive_contribution
          from player_gameweek_stats where season_id = %s and round < %s
        """,
        [season_id, next_gw],
    ).fetchall()
    fixtures = conn.execute(
        """
        select f.id, f.event, f.team_h, f.team_a, f.team_h_score, f.team_a_score, f.finished,
               f.team_h_difficulty, f.team_a_difficulty,
               th.short_name as home_short, ta.short_name as away_short
          from fixtures f
          join teams th on th.season_id = f.season_id and th.id = f.team_h
          join teams ta on ta.season_id = f.season_id and ta.id = f.team_a
         where f.season_id = %s
         order by f.event nulls last, f.kickoff_time nulls last, f.id
        """,
        [season_id],
    ).fetchall()
    return model_data(players, history, fixtures, next_gw=next_gw, weeks=weeks)
