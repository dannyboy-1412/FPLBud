"""Unified Player Projection loading, folding, and Squad Option overlay."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from types import MappingProxyType
from typing import Any

from psycopg import Connection

from fplcore.chat.cache import TurnCache, current_cache
from fplcore.constants import METRIC_FORWARD_GWS
from fplcore.db.repos import current_season_id
from fplcore.db.stats_repo import next_gw_id
from fplcore.metrics.combine import (
    appear_odds,
    availability,
    playing_share,
    week_rating,
)
from fplcore.team_import import TeamSnapshot

_EMPTY_SCORES: Mapping[str, float] = MappingProxyType({})
# Evidence shown beside a player. None of these feed the rating.
_SCORES = ("form", "fixture", "home", "xgi", "minutes")


@dataclass(frozen=True)
class GameweekProjection:
    gw: int
    # The pick rating once fitness is allowed for. It orders players and is never shown.
    proj: float
    fixture_count: int
    availability: float
    playing_share: float
    scores: Mapping[str, float]


@dataclass(frozen=True)
class PlayerProjection:
    id: int
    web_name: str
    first_name: str
    second_name: str
    team_id: int
    team_short: str
    position_id: int
    now_cost: int
    selected_by_percent: float
    form: float
    status: str
    news: str
    chance_of_playing_next_round: int | None
    can_transact: bool
    removed: bool
    proj: float
    by_gw: tuple[GameweekProjection, ...]


@dataclass(frozen=True)
class SquadOption:
    id: int
    web_name: str
    team_id: int
    position_id: int
    cost: int
    sell: int
    in_squad: bool
    can_in: bool
    locked: bool
    proj: Sequence[float]
    scores_gw1: Mapping[str, float]
    projection: PlayerProjection | None = None
    # Chance of getting on the pitch each gameweek. Empty means anyone with a rating plays.
    appear: Sequence[float] = ()
    # How good a captain each gameweek. Empty means the best rating gets the armband.
    armband: Sequence[float] = ()


@dataclass(frozen=True)
class _RawMetric:
    fixture_count: int
    expected_points: float
    expected_minutes: float
    scores: Mapping[str, float]
    kickoff: date | None


@dataclass(frozen=True)
class _RawPlayer:
    id: int
    web_name: str
    first_name: str
    second_name: str
    team_id: int
    team_short: str
    position_id: int
    now_cost: int
    selected_by_percent: float
    form: float
    status: str
    news: str
    chance_of_playing_next_round: int | None
    can_transact: bool
    removed: bool
    metrics: Mapping[int, _RawMetric]


@dataclass(frozen=True)
class _RawField:
    next_gw: int
    window: int
    available_gws: frozenset[int]
    players: tuple[_RawPlayer, ...]


def project_players(
    conn: Connection[Any],
    *,
    weights: Mapping[str, float] | None = None,
    horizon: int = 1,
    season_id: str | None = None,
    next_gw: int | None = None,
    position: int | None = None,
    team: int | None = None,
    max_cost: int | None = None,
) -> list[PlayerProjection]:
    """Load and fold player projections over the upcoming horizon.

    Returns an empty list when no ``player_metrics`` rows exist for the
    requested gameweek window. Once metrics exist, players missing rows remain
    in the result with a rating of 0.0 via LEFT JOIN. ``weights`` is accepted
    for callers that still pass a saved blend, and does not change the rating.
    """
    if horizon < 1 or horizon > METRIC_FORWARD_GWS:
        raise ValueError(f"horizon must be between 1 and {METRIC_FORWARD_GWS}")
    if next_gw is not None and next_gw < 1:
        raise ValueError("next_gw must be >= 1")

    cache = current_cache()
    resolved_season, resolved_gw = _resolve_window(conn, season_id, next_gw, cache)

    if cache is not None:
        base = _cached_projections(conn, cache, resolved_season, resolved_gw, horizon)
    else:
        rows = _fetch_rows(conn, resolved_season, resolved_gw, horizon)
        raw = _build_raw_field(rows, next_gw=resolved_gw, window=horizon)
        base = _fold_field(raw, horizon=horizon)

    if not base:
        return []
    if position is None and team is None and max_cost is None:
        return list(base)
    return [
        player
        for player in base
        if _matches_filter(player, position=position, team=team, max_cost=max_cost)
    ]


def as_option(player: PlayerProjection) -> SquadOption:
    """The player as somebody nobody owns yet."""
    return SquadOption(
        id=player.id,
        web_name=player.web_name,
        team_id=player.team_id,
        position_id=player.position_id,
        cost=player.now_cost,
        sell=player.now_cost,
        in_squad=False,
        can_in=player.can_transact and not player.removed and player.status != "u",
        locked=False,
        proj=tuple(gw.proj for gw in player.by_gw),
        scores_gw1=player.by_gw[0].scores if player.by_gw else _EMPTY_SCORES,
        projection=player,
        appear=tuple(appear_odds(gw.playing_share, gw.availability) for gw in player.by_gw),
    )


def to_squad_options(
    projections: Sequence[PlayerProjection],
    snapshot: TeamSnapshot,
    *,
    lock_ids: Iterable[int] | None = None,
    exclude_ids: Iterable[int] | None = None,
) -> list[SquadOption]:
    """Overlay a manager's squad ownership, selling prices, locks, and excludes."""
    if not projections:
        return []

    horizon = len(projections[0].by_gw)
    current = {int(pick["element"]) for pick in snapshot.picks}
    selling = {int(key): int(value) for key, value in snapshot.selling_prices.items()}
    locks = set(lock_ids or ())
    excludes = set(exclude_ids or ())

    options: list[SquadOption] = []
    seen: set[int] = set()
    for player in projections:
        option, in_squad = as_option(player), player.id in current
        options.append(
            replace(
                option,
                sell=selling.get(player.id, player.now_cost),
                in_squad=in_squad,
                can_in=option.can_in and player.id not in excludes,
                locked=in_squad and player.id in locks,
            )
        )
        seen.add(player.id)

    for squad_player in snapshot.squad_players:
        element = int(squad_player["element"])
        if element in seen or element not in current:
            continue
        cost = int(squad_player.get("now_cost") or 0)
        options.append(
            SquadOption(
                id=element,
                web_name=str(squad_player.get("web_name") or ""),
                team_id=int(squad_player["team_id"]),
                position_id=int(squad_player["position_id"]),
                cost=cost,
                sell=selling.get(element, cost),
                in_squad=True,
                can_in=False,
                locked=element in locks,
                proj=(0.0,) * horizon,
                scores_gw1=_EMPTY_SCORES,
                projection=None,
            )
        )
        seen.add(element)

    return options


def _resolve_window(
    conn: Connection[Any],
    season_id: str | None,
    next_gw: int | None,
    cache: TurnCache | None,
) -> tuple[str, int]:
    if season_id is not None:
        resolved_season = season_id
    elif cache is not None and cache.season_id is not None:
        resolved_season = cache.season_id
    else:
        resolved_season = current_season_id(conn)
        if cache is not None:
            cache.season_id = resolved_season

    if next_gw is not None:
        resolved_gw = next_gw
    elif cache is not None and cache.next_gw is not None and cache.season_id == resolved_season:
        resolved_gw = cache.next_gw
    else:
        resolved_gw = next_gw_id(conn, resolved_season)
        if cache is not None and cache.season_id == resolved_season:
            cache.next_gw = resolved_gw

    return resolved_season, resolved_gw


def _cached_projections(
    conn: Connection[Any],
    cache: TurnCache,
    season_id: str,
    next_gw: int,
    horizon: int,
) -> tuple[PlayerProjection, ...]:
    raw_key = (season_id, next_gw, cache.data_version)
    raw = cache.raw_fields.get(raw_key)
    if raw is None:
        rows = _fetch_rows(conn, season_id, next_gw, METRIC_FORWARD_GWS)
        raw = _build_raw_field(rows, next_gw=next_gw, window=METRIC_FORWARD_GWS)
        cache.raw_fields[raw_key] = raw

    if not _window_has_metrics(raw.available_gws, next_gw, horizon):
        return ()

    full = cache.projections.get(raw_key)
    if full is None:
        full = _fold_field(raw, horizon=raw.window)
        cache.projections[raw_key] = full

    if horizon == raw.window:
        return full
    return _slice_horizon(full, horizon)


def _fetch_rows(
    conn: Connection[Any],
    season_id: str,
    next_gw: int,
    window: int,
) -> list[Mapping[str, Any]]:
    return list(
        conn.execute(
            """
            select p.id, p.web_name, p.first_name, p.second_name,
                   p.team_id, t.short_name as team_short,
                   p.position_id, p.now_cost, p.selected_by_percent, p.form,
                   p.status, p.news, p.chance_of_playing_next_round,
                   p.can_transact, p.removed,
                   m.computed_for_gw, m.form_score, m.fixture_score, m.home_score,
                   m.xgi_score, m.minutes_score,
                   m.fixture_count, m.expected_points, m.expected_minutes,
                   (select max(f.kickoff_time) from fixtures f
                     where f.season_id = p.season_id and f.event = m.computed_for_gw
                       and p.team_id in (f.team_h, f.team_a)) as kickoff_time
              from players p
              join teams t on t.season_id = p.season_id and t.id = p.team_id
              left join player_metrics m
                on m.season_id = p.season_id
               and m.player_id = p.id
               and m.horizon = 1
               and m.expected_points is not null
               and m.computed_for_gw between %s and %s
             where p.season_id = %s
            """,
            [next_gw, next_gw + window - 1, season_id],
        )
    )


def _match_day(kickoff: Any) -> date | None:
    return kickoff.date() if isinstance(kickoff, datetime) else None


def _build_raw_field(
    rows: Sequence[Mapping[str, Any]],
    *,
    next_gw: int,
    window: int,
) -> _RawField:
    players_by_id: dict[int, tuple[Mapping[str, Any], dict[int, _RawMetric]]] = {}
    available_gws: set[int] = set()

    for row in rows:
        player_id = int(row["id"])
        entry = players_by_id.get(player_id)
        if entry is None:
            entry = (row, {})
            players_by_id[player_id] = entry

        computed_gw = row.get("computed_for_gw")
        if computed_gw is None:
            continue
        gw = int(computed_gw)
        available_gws.add(gw)
        scores = MappingProxyType(
            {key: float(row.get(f"{key}_score") or 0.0) for key in _SCORES}
        )
        entry[1][gw] = _RawMetric(
            fixture_count=int(row.get("fixture_count") or 0),
            expected_points=float(row.get("expected_points") or 0.0),
            expected_minutes=float(row.get("expected_minutes") or 0.0),
            scores=scores,
            kickoff=_match_day(row.get("kickoff_time")),
        )

    raw_players: list[_RawPlayer] = []
    for player_id, (row, metrics) in players_by_id.items():
        raw_cop = row.get("chance_of_playing_next_round")
        raw_players.append(
            _RawPlayer(
                id=player_id,
                web_name=str(row["web_name"]),
                first_name=str(row.get("first_name") or ""),
                second_name=str(row.get("second_name") or ""),
                team_id=int(row["team_id"]),
                team_short=str(row.get("team_short") or ""),
                position_id=int(row["position_id"]),
                now_cost=int(row["now_cost"]),
                selected_by_percent=float(row.get("selected_by_percent") or 0.0),
                form=float(row.get("form") or 0.0),
                status=str(row.get("status") or "a").strip() or "a",
                news=str(row.get("news") or ""),
                chance_of_playing_next_round=int(raw_cop) if raw_cop is not None else None,
                can_transact=bool(row.get("can_transact", True)),
                removed=bool(row.get("removed", False)),
                metrics=MappingProxyType(metrics),
            )
        )

    return _RawField(
        next_gw=next_gw,
        window=window,
        available_gws=frozenset(available_gws),
        players=tuple(raw_players),
    )


def _window_has_metrics(available_gws: frozenset[int], next_gw: int, horizon: int) -> bool:
    return any((next_gw + offset) in available_gws for offset in range(horizon))


def _fold_field(
    raw: _RawField,
    *,
    horizon: int,
) -> tuple[PlayerProjection, ...]:
    if not _window_has_metrics(raw.available_gws, raw.next_gw, horizon):
        return ()

    projected: list[PlayerProjection] = []

    for player in raw.players:
        by_gw: list[GameweekProjection] = []
        for offset in range(horizon):
            gw = raw.next_gw + offset
            metric = player.metrics.get(gw)
            avail = availability(
                chance_of_playing_next_round=player.chance_of_playing_next_round,
                status=player.status,
                k=offset + 1,
                news=player.news,
                kickoff=metric.kickoff if metric is not None else None,
            )
            if metric is None:
                by_gw.append(
                    GameweekProjection(
                        gw=gw,
                        proj=0.0,
                        fixture_count=0,
                        availability=avail,
                        playing_share=0.0,
                        scores=_EMPTY_SCORES,
                    )
                )
                continue

            by_gw.append(
                GameweekProjection(
                    gw=gw,
                    proj=week_rating(rating=metric.expected_points, avail=avail),
                    fixture_count=metric.fixture_count,
                    availability=avail,
                    playing_share=playing_share(metric.expected_minutes, metric.fixture_count),
                    scores=metric.scores,
                )
            )

        gw_tuple = tuple(by_gw)
        projected.append(
            PlayerProjection(
                id=player.id,
                web_name=player.web_name,
                first_name=player.first_name,
                second_name=player.second_name,
                team_id=player.team_id,
                team_short=player.team_short,
                position_id=player.position_id,
                now_cost=player.now_cost,
                selected_by_percent=player.selected_by_percent,
                form=player.form,
                status=player.status,
                news=player.news,
                chance_of_playing_next_round=player.chance_of_playing_next_round,
                can_transact=player.can_transact,
                removed=player.removed,
                proj=sum(item.proj for item in gw_tuple),
                by_gw=gw_tuple,
            )
        )

    projected.sort(key=lambda item: (-item.proj, item.id))
    return tuple(projected)


def _slice_horizon(
    players: tuple[PlayerProjection, ...],
    horizon: int,
) -> tuple[PlayerProjection, ...]:
    sliced = [
        replace(
            player,
            by_gw=player.by_gw[:horizon],
            proj=sum(item.proj for item in player.by_gw[:horizon]),
        )
        for player in players
    ]
    sliced.sort(key=lambda item: (-item.proj, item.id))
    return tuple(sliced)


def _matches_filter(
    player: PlayerProjection,
    *,
    position: int | None,
    team: int | None,
    max_cost: int | None,
) -> bool:
    if position is not None and player.position_id != position:
        return False
    if team is not None and player.team_id != team:
        return False
    if max_cost is not None and player.now_cost > max_cost:
        return False
    return True
