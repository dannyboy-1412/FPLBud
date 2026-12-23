"""Why one player beats another, in plain sentences with the two figures behind each one."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from math import erf, sqrt

from fplcore.player_case import FixtureCase, PlayerCase, clean_sheet_chance, goals_per_match

GKP, DEF = 1, 2
SHOWN_REASONS = 4
SHOWN_WARNINGS = 3
# Enough points for a difference to be worth saying, per gameweek compared, and for the first one.
_NOTABLE_BASE, _NOTABLE_WEEK = 0.1, 0.1
_THIN_MINUTES = 450
_REGULAR = 0.75


@dataclass(frozen=True)
class Versus:
    """The same measure for both players, for a small side-by-side bar."""

    label: str
    out_value: float
    in_value: float
    out_text: str
    in_text: str

    def to_dict(self) -> dict[str, object]:
        return {
            "label": self.label,
            "out_value": round(self.out_value, 3),
            "in_value": round(self.in_value, 3),
            "out_text": self.out_text,
            "in_text": self.in_text,
        }


@dataclass(frozen=True)
class Reason:
    kind: str
    title: str
    detail: str
    # Projected points this is worth. Used to put the biggest first.
    weight: float
    versus: Versus | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "title": self.title,
            "detail": self.detail,
            "versus": self.versus.to_dict() if self.versus else None,
        }


def joined(parts: Sequence[str]) -> str:
    if len(parts) < 2:
        return "".join(parts)
    return ", ".join(parts[:-1]) + f" and {parts[-1]}"


def fixture_list(fixtures: Sequence[FixtureCase]) -> str:
    return joined([fixture.label for fixture in fixtures]) or "no match"


def points_text(points: float) -> str:
    """'1 point', '0.4 points'."""
    shown = f"{abs(points):.1f}"
    return "1 point" if shown == "1.0" else f"{shown} points"


def more_points(points: float) -> str:
    """'1 more point', '0.4 more points'."""
    shown = f"{abs(points):.1f}"
    return "1 more point" if shown == "1.0" else f"{shown} more points"


def payoff_odds(ins: Sequence[PlayerCase], outs: Sequence[PlayerCase], weeks: int) -> float:
    """Chance that the players bought outscore the players sold.

    The slope and spread were fitted to every pair of regulars over gameweeks 6-16 of 2026/27: moves
    given 72% paid off 70 to 73% of the time, and moves given 82% paid off 80 to 83%.
    """
    bought, sold = sum(p.points(weeks) for p in ins), sum(p.points(weeks) for p in outs)
    spread = sqrt(4.6 * max(bought + sold, 1.0))
    return 0.5 * (1.0 + erf(0.8 * (bought - sold) / spread / sqrt(2.0)))


def reasons_for(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    """The best few reasons to prefer ``into``, biggest first."""
    found = [reason for rule in _FOR for reason in rule(out, into, weeks)]
    found.sort(key=lambda reason: -reason.weight)
    if not found:
        found = [_overall(out, into, weeks)]
    return found[:SHOWN_REASONS]


def _overall(out: PlayerCase, into: PlayerCase, weeks: int) -> Reason:
    gap = into.points(weeks) - out.points(weeks)
    if gap <= -0.15:
        title = "Weaker on points alone"
        detail = (
            f"{into.name} projects {points_text(gap).replace(' point', ' fewer point')} than {out.name}. "
            "This move only makes sense with the rest of the plan."
        )
    elif gap < 0.05:
        title = "Level on points"
        detail = f"There is almost nothing between {into.name} and {out.name}."
    else:
        title = "Slightly better all round"
        detail = f"{into.name} projects {more_points(gap)}. No single thing makes the difference."
    return Reason("overall", title, detail, 0.0)


def warnings_for(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    """What could make ``into`` the wrong choice."""
    found = [reason for rule in _AGAINST for reason in rule(out, into, weeks)]
    found.sort(key=lambda reason: -reason.weight)
    return found[:SHOWN_WARNINGS]


def _notable(gap: float, weeks: int) -> bool:
    return gap >= _NOTABLE_BASE + _NOTABLE_WEEK * weeks


def _percent(share: float) -> str:
    return f"{round(100 * share)}%"


def _news(player: PlayerCase, fallback: str) -> str:
    news = " ".join(player.news.split()).rstrip(".")
    return f"{news}." if news else fallback


def _absent(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    lost = out.absence(weeks) - into.absence(weeks)
    chance = 100 if out.chance is None and out.status == "a" else (out.chance or 0)
    if out.status == "a" and chance >= 100:
        return []
    if out.status == "u":
        title = f"{out.name} is no longer available"
    elif chance == 0:
        title = f"{out.name} is suspended" if out.status == "s" else f"{out.name} is out"
    else:
        title = f"{out.name} is {chance}% to play"
    versus = None
    if out.weeks and into.weeks and into.weeks[0].fit > out.weeks[0].fit:
        fit_out, fit_in = out.weeks[0].fit, into.weeks[0].fit
        versus = Versus(
            f"Chance of being fit in GW{out.weeks[0].gw}", fit_out, fit_in, _percent(fit_out), _percent(fit_in)
        )
    # Always worth saying, even for a fringe player who would not have scored much.
    return [Reason("availability", title, _news(out, "FPL has not said when."), max(lost, 0.0) + 1.0, versus)]


def _match_count(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    found: list[Reason] = []
    for theirs, ours in zip(out.weeks[:weeks], into.weeks[:weeks], strict=False):
        if len(ours.fixtures) <= len(theirs.fixtures):
            continue
        weight = ours.points - theirs.points
        if len(ours.fixtures) > 1:
            times = "twice" if len(ours.fixtures) == 2 else "three times"
            title = f"{into.name} plays {times} in GW{ours.gw}"
            detail = f"{into.name} has {fixture_list(ours.fixtures)}. {out.name} has {fixture_list(theirs.fixtures)}."
        else:
            title = f"{out.name} has no match in GW{ours.gw}"
            detail = f"{into.name} plays {fixture_list(ours.fixtures)} that week."
        found.append(Reason("matches", title, detail, max(weight, 0.0)))
    return found


def _difficulty(fixtures: Sequence[FixtureCase]) -> float:
    return sum(fixture.fdr for fixture in fixtures) / len(fixtures)


def _fixtures(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    ours, theirs = into.matches(weeks), out.matches(weeks)
    gap = into.fixture_effect(weeks) - out.fixture_effect(weeks)
    if not ours or not theirs or not _notable(gap, weeks):
        return []
    versus = None
    if into.option.position_id > DEF and out.option.position_id > DEF:
        scored, before = goals_per_match(ours), goals_per_match(theirs)
        if scored >= before + 0.2:
            versus = Versus(
                "Goals the team should score per match", before, scored, f"{before:.1f}", f"{scored:.1f}"
            )
    detail = f"{into.name} has {fixture_list(ours)}. {out.name} has {fixture_list(theirs)}."
    # The gap also reflects how good the player's own club is. Only call the fixtures kinder
    # when the difficulty ratings on the page say so too.
    if _difficulty(ours) < _difficulty(theirs):
        return [Reason("fixtures", "Kinder fixtures" if len(ours) > 1 else "Kinder fixture", detail, gap, versus)]
    if versus:
        return [Reason("fixtures", f"{into.team} should score more", detail, gap, versus)]
    return []


def _rate(
    key: str, title: str, label: str, what: str, value: Callable[[PlayerCase], float], extra: bool = False
) -> Callable[[PlayerCase, PlayerCase, int], list[Reason]]:
    """A reason built on one scoring source and the per-90 rate behind it."""

    def rule(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
        gap = into.source(key, weeks) - out.source(key, weeks)
        after, before = value(into), value(out)
        # A gap that comes from minutes or fixtures has its own reason.
        if not _notable(gap, weeks) or after < 1.08 * before:
            return []
        detail = f"Worth {more_points(gap)} from {what}."
        if extra and into.takes_penalties and not out.takes_penalties:
            detail += f" {into.name} is first choice for penalties."
        return [
            Reason(key, title, detail, gap, Versus(label, before, after, f"{before:.2f}", f"{after:.2f}"))
        ]

    return rule


def _clean_sheets(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gap = into.source("clean_sheets", weeks) - out.source("clean_sheets", weeks)
    if into.option.position_id > DEF or not _notable(gap, weeks):
        return []
    after, before = clean_sheet_chance(into.matches(weeks)), clean_sheet_chance(out.matches(weeks))
    versus = None
    if out.option.position_id <= DEF:
        if after < before + 0.02:
            return []
        versus = Versus("Chance of a clean sheet per match", before, after, _percent(before), _percent(after))
    detail = f"{into.team} should concede less. Worth {more_points(gap)} from clean sheets."
    if versus is None:
        detail = f"{into.team} keep a clean sheet {_percent(after)} of the time in these fixtures."
    return [Reason("clean_sheets", "Better clean sheet odds", detail, gap, versus)]


def _defensive(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gap = into.source("defensive", weeks) - out.source("defensive", weeks)
    if not _notable(gap, weeks) or into.rates is None or out.rates is None:
        return []
    after, before = into.rates.defensive, out.rates.defensive
    if after <= before:
        return []
    return [
        Reason(
            "defensive",
            "More defensive points",
            f"Tackles, blocks and clearances are worth {more_points(gap)}.",
            gap,
            Versus("Reaches the 2-point mark in a start", before, after, _percent(before), _percent(after)),
        )
    ]


def _minutes(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    if into.outlook.start - out.outlook.start < 0.12 or not into.recent_matches or not out.recent_matches:
        return []
    share_in = into.recent_starts / into.recent_matches
    share_out = out.recent_starts / out.recent_matches
    versus = None
    if share_in > share_out:
        versus = Versus(
            f"Starts in the last {into.recent_matches}",
            share_out,
            share_in,
            f"{out.recent_starts} of {out.recent_matches}",
            f"{into.recent_starts} of {into.recent_matches}",
        )
    # Minutes lift every other source too, so this uses the whole projection and not just the appearance points.
    base = into.points(weeks) * (1.0 - out.outlook.start / max(into.outlook.start, 0.01))
    detail = (
        f"{into.name} should play about {round(into.outlook.minutes)} minutes a match. "
        f"{out.name} should play about {round(out.outlook.minutes)}."
    )
    return [Reason("minutes", "Starts more often", detail, 0.6 * base, versus)]


def _per90(name: str) -> Callable[[PlayerCase], float]:
    return lambda player: float(getattr(player.rates, name)) if player.rates else 0.0


_FOR = (
    _absent,
    _match_count,
    _fixtures,
    _minutes,
    _rate("goals", "Bigger goal threat", "Expected goals per 90", "goals", _per90("xg"), extra=True),
    _rate("assists", "Creates more", "Expected assists per 90", "assists", _per90("xa")),
    _clean_sheets,
    _rate("saves", "Makes more saves", "Saves per 90", "saves", _per90("saves")),
    _defensive,
    _rate("bonus", "Earns more bonus", "Bonus points per 90", "bonus", _per90("bonus")),
)


def _doubt(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    if into.chance is None or into.chance >= 100:
        return []
    fallback = "FPL has flagged a doubt."
    return [Reason("availability", f"{into.name} is {into.chance}% to play", _news(into, fallback), 10.0)]


def _rotation(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    if into.outlook.start >= _REGULAR or not into.recent_matches:
        return []
    return [
        Reason(
            "minutes",
            f"{into.name} is not a sure starter",
            f"Started {into.recent_starts} of the last {into.recent_matches} matches.",
            2.0 * (1.0 - into.outlook.start),
        )
    ]


def _thin(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    if into.season_minutes >= _THIN_MINUTES:
        return []
    detail = f"{into.name} has played {into.season_minutes} minutes this season, so the projection is less certain."
    return [Reason("sample", "Not much to go on", detail, 0.8)]


def _harder(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gap = out.fixture_effect(weeks) - into.fixture_effect(weeks)
    ours, theirs = into.matches(weeks), out.matches(weeks)
    if not ours or not theirs or not _notable(gap, weeks) or _difficulty(ours) <= _difficulty(theirs):
        return []
    many = len(ours) > 1
    return [
        Reason(
            "fixtures",
            f"{'Harder fixtures' if many else 'Harder fixture'} than {out.name}",
            f"{into.name} has {fixture_list(ours)}. The projection already allows for it.",
            gap,
        )
    ]


def _later(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    if weeks < 2 or not out.weeks or not into.weeks:
        return []
    gap = out.weeks[0].points - into.weeks[0].points
    if gap < 0.3:
        return []
    return [
        Reason(
            "timing",
            f"Costs you points in GW{out.weeks[0].gw}",
            f"{out.name} projects {points_text(gap)} higher this week. The gain comes after that.",
            gap,
        )
    ]


def _gives_up(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    names = {
        "goals": "goals", "assists": "assists", "clean_sheets": "clean sheets", "saves": "saves",
        "defensive": "defensive points", "bonus": "bonus",
    }
    gaps = {key: out.source(key, weeks) - into.source(key, weeks) for key in names}
    key = max(gaps, key=lambda name: gaps[name])
    if not _notable(gaps[key], weeks):
        return []
    detail = f"{out.name} projects {more_points(gaps[key])} from {names[key]}."
    return [Reason(key, f"You give up {names[key]}", detail, 0.8 * gaps[key])]


_AGAINST = (_doubt, _rotation, _thin, _harder, _later, _gives_up)
