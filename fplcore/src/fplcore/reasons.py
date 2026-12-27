"""Why one player beats another, in plain sentences with the real figures behind each one.

The weights here order the reasons and decide which are worth saying. They are never shown.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from fplcore.metrics.pick_rating import DEF, GKP
from fplcore.player_case import FixtureCase, PlayerCase

SHOWN_REASONS = 4
SHOWN_WARNINGS = 3
# Enough rating for a difference to be worth saying, for one gameweek and for each one compared.
_NOTABLE_BASE, _NOTABLE_WEEK = 0.1, 0.1
_THIN_MINUTES = 450
_REGULAR = 0.75
# A gap this small, per gameweek, could go either way.
CLOSE_WEEK = 0.35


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
    # How much this matters. Used to put the biggest first.
    weight: float
    versus: Versus | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "title": self.title,
            "detail": self.detail,
            "versus": self.versus.to_dict() if self.versus else None,
        }


Rule = Callable[[PlayerCase, PlayerCase, int], list[Reason]]


def joined(parts: Sequence[str]) -> str:
    if len(parts) < 2:
        return "".join(parts)
    return ", ".join(parts[:-1]) + f" and {parts[-1]}"


def fixture_list(fixtures: Sequence[FixtureCase]) -> str:
    return joined([fixture.label for fixture in fixtures]) or "no match"


def is_close(out: PlayerCase, into: PlayerCase, weeks: int) -> bool:
    """Too close to separate, so either choice is fine."""
    return abs(into.rating(weeks) - out.rating(weeks)) < CLOSE_WEEK * weeks


def reasons_for(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    """The best few reasons to prefer ``into``, biggest first."""
    found = [reason for rule in _FOR for reason in rule(out, into, weeks)]
    found.sort(key=lambda reason: -reason.weight)
    if into.rating(weeks) < out.rating(weeks) and not is_close(out, into, weeks):
        # Whatever is better about ``into``, it is the weaker pick, so that comes first.
        found.insert(0, _overall(out, into, weeks))
    return found[:SHOWN_REASONS] or [_overall(out, into, weeks)]


def warnings_for(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    """What could make ``into`` the wrong choice."""
    found = [reason for rule in _AGAINST for reason in rule(out, into, weeks)]
    found.sort(key=lambda reason: -reason.weight)
    return found[:SHOWN_WARNINGS]


def shortfall(player: PlayerCase, chosen: PlayerCase, weeks: int) -> str:
    """The main thing that puts ``player`` behind ``chosen``, as a short note."""
    if player.chance is not None and player.chance < 100:
        return f"{player.chance}% to play"
    gaps = {
        key: chosen.source(key, weeks) - player.source(key, weeks)
        for key in ("chances", "defence", "fixture", "record", "work")
    }
    if chosen.outlook.start - player.outlook.start >= 0.12:
        gaps["minutes"] = 0.6 * chosen.rating(weeks) * (1.0 - player.outlook.start / chosen.outlook.start)
    # The ratings are pulled in and cover minutes, so only say what the figure on show agrees with.
    theirs, ours = player.record, chosen.record
    agrees = {
        "chances": round(theirs.xgi_per_90, 2) < round(ours.xgi_per_90, 2),
        "defence": player.club.defence > chosen.club.defence,
        "fixture": True,
        "record": round(theirs.points_per_game, 1) < round(ours.points_per_game, 1),
        "work": theirs.defensive_hits * max(ours.starts, 1) < ours.defensive_hits * max(theirs.starts, 1),
        "minutes": player.recent_starts * max(chosen.recent_matches, 1)
        < chosen.recent_starts * max(player.recent_matches, 1),
    }
    gaps = {name: gap for name, gap in gaps.items() if agrees[name]}
    key = max(gaps, key=lambda name: gaps[name])
    if gaps[key] < 0.1 * weeks:
        return "Very close to this pick" if is_close(player, chosen, weeks) else "A little weaker all round"
    return {
        "chances": f"Less goal threat, {player.record.xgi_per_90:.2f} xG and assists per 90",
        "defence": f"{player.club.name} concede more chances",
        "fixture": f"Harder opponents: {fixture_list(player.matches(weeks))}",
        "record": f"Scores less, {player.record.points_per_game:.1f} points a game",
        "work": "Earns fewer defensive points",
        "minutes": f"Started {player.recent_starts} of the last {player.recent_matches} matches",
    }[key]


def _overall(out: PlayerCase, into: PlayerCase, weeks: int) -> Reason:
    if is_close(out, into, weeks):
        detail = f"There is almost nothing between {into.name} and {out.name}. Go with the one you prefer."
        return Reason("overall", "Too close to call", detail, 0.0)
    if into.rating(weeks) < out.rating(weeks):
        detail = f"{out.name} is the stronger pick. This only makes sense with the rest of the plan."
        return Reason("overall", "Not an upgrade alone", detail, 0.0)
    detail = f"{into.name} is a little better on several counts. No single thing decides it."
    return Reason("overall", "Slightly better all round", detail, 0.0)


def _notable(gap: float, weeks: int) -> bool:
    return gap >= _NOTABLE_BASE + _NOTABLE_WEEK * weeks


def _percent(share: float) -> str:
    return f"{round(100 * share)}%"


def _news(player: PlayerCase, fallback: str) -> str:
    news = player.news.rstrip(".")
    return f"{news}." if news else fallback


def _absent(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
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
    # Always worth saying, even for a fringe player who would not have added much.
    weight = max(out.absence(weeks) - into.absence(weeks), 0.0) + 1.0
    return [Reason("availability", title, _news(out, "FPL has not said when."), weight, versus)]


def _match_count(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    found: list[Reason] = []
    for theirs, ours in zip(out.weeks[:weeks], into.weeks[:weeks], strict=False):
        if len(ours.fixtures) <= len(theirs.fixtures):
            continue
        weight = ours.rating - theirs.rating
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


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _fixtures(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    ours, theirs = into.matches(weeks), out.matches(weeks)
    gap = into.source("fixture", weeks) - out.source("fixture", weeks)
    if not ours or not theirs or not _notable(gap, weeks) or _difficulty(ours) > _difficulty(theirs):
        return []
    versus = None
    if into.position > DEF and out.position > DEF:
        after, before = (_mean([f.opponent_defence for f in found]) for found in (ours, theirs))
        if after > before + 0.05:
            versus = Versus(
                "Expected goals the opponent allows a match", before, after, f"{before:.1f}", f"{after:.1f}"
            )
    detail = f"{into.name} has {fixture_list(ours)}. {out.name} has {fixture_list(theirs)}."
    if versus is None and into.position <= DEF and len(ours) == 1 and ours[0].opponent_attack_rank:
        fixture = ours[0]
        detail += f" {fixture.opponent_name} create {fixture.opponent_attack:.1f} expected goals a match."
    return [Reason("fixtures", "Kinder fixtures" if len(ours) > 1 else "Kinder fixture", detail, gap, versus)]


def _minutes(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    if into.outlook.start - out.outlook.start < 0.12 or not into.recent_matches or not out.recent_matches:
        return []
    share_in = into.recent_starts / into.recent_matches
    share_out = out.recent_starts / out.recent_matches
    if share_in <= share_out:
        return []
    versus = Versus(
        f"Starts in the last {into.recent_matches}",
        share_out,
        share_in,
        f"{out.recent_starts} of {out.recent_matches}",
        f"{into.recent_starts} of {into.recent_matches}",
    )
    # Minutes lift every other source too, so this uses the whole rating.
    base = into.rating(weeks) * (1.0 - out.outlook.start / max(into.outlook.start, 0.01))
    detail = (
        f"{into.name} usually plays about {round(into.outlook.minutes)} minutes a match. "
        f"{out.name} plays about {round(out.outlook.minutes)}."
    )
    return [Reason("minutes", "Starts more often", detail, 0.6 * base, versus)]


def _chances(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gap = into.source("chances", weeks) - out.source("chances", weeks)
    after, before = into.record.xgi_per_90, out.record.xgi_per_90
    # A gap that only comes from minutes has its own reason.
    if not _notable(gap, weeks) or after < 1.08 * before:
        return []
    detail = f"{into.name} gets on the end of more chances, or makes more of them."
    if into.takes_penalties and not out.takes_penalties:
        detail += f" {into.name} is first choice for penalties."
    versus = Versus("Expected goals and assists per 90", before, after, f"{before:.2f}", f"{after:.2f}")
    return [Reason("chances", "Bigger goal threat", detail, gap, versus)]


def _defence(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gap = into.source("defence", weeks) - out.source("defence", weeks)
    if into.position > DEF or out.position > DEF or not _notable(gap, weeks):
        return []
    after, before = into.club.defence, out.club.defence
    if after >= before - 0.05:
        return []
    detail = (
        f"{into.club.name} allow {after:.1f} expected goals a match. "
        f"{out.club.name} allow {before:.1f}, so a clean sheet is less likely."
    )
    return [Reason("defence", "Plays in a better defence", detail, gap)]


def _record(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gap = into.source("record", weeks) - out.source("record", weeks)
    after, before = into.record.points_per_game, out.record.points_per_game
    if not _notable(gap, weeks) or after < before + 0.3:
        return []
    latest = ", ".join(str(points) for points in into.record.last_points[:5])
    detail = f"{into.name}'s latest scores: {latest}." if latest else f"{into.name} has scored more all season."
    versus = Versus("Points a game this season", before, after, f"{before:.1f}", f"{after:.1f}")
    return [Reason("record", "Has scored more this season", detail, gap, versus)]


def _work(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gap = into.source("work", weeks) - out.source("work", weeks)
    if not _notable(gap, weeks) or not into.record.starts or not out.record.starts:
        return []
    after = into.record.defensive_hits / into.record.starts
    before = out.record.defensive_hits / out.record.starts
    if after < before + 0.2:
        return []
    versus = Versus(
        "Recent starts with defensive points",
        before,
        after,
        f"{out.record.defensive_hits} of {out.record.starts}",
        f"{into.record.defensive_hits} of {into.record.starts}",
    )
    detail = f"{into.name} makes enough tackles, blocks and clearances more often, which pays even without a clean sheet."
    return [Reason("work", "Earns more defensive points", detail, gap, versus)]


_FOR: tuple[Rule, ...] = (_absent, _match_count, _fixtures, _minutes, _chances, _defence, _record, _work)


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
    if into.record.minutes >= _THIN_MINUTES:
        return []
    detail = f"{into.name} has played {into.record.minutes} minutes this season, so there is less to judge."
    return [Reason("sample", "Not much to go on", detail, 0.8)]


def _one_big_week(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    """Form that is really one match. It says little about the next one."""
    last = into.record.last_points[:6]
    if into.position == GKP or len(last) < 4 or max(last) < 12:
        return []
    others = sorted(last)[:-1]
    if _mean(others) > 3.0:
        return []
    detail = f"{max(last)} points came in one match. The other {len(others)} averaged {_mean(others):.1f}."
    return [Reason("form", f"{into.name}'s form is one big match", detail, 0.9)]


def _harder(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gap = out.source("fixture", weeks) - into.source("fixture", weeks)
    ours, theirs = into.matches(weeks), out.matches(weeks)
    if not ours or not theirs or not _notable(gap, weeks) or _difficulty(ours) <= _difficulty(theirs):
        return []
    title = f"{'Harder fixtures' if len(ours) > 1 else 'Harder fixture'} than {out.name}"
    detail = f"{into.name} has {fixture_list(ours)}. {out.name} has {fixture_list(theirs)}."
    return [Reason("fixtures", title, detail, gap)]


def _later(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    if weeks < 2 or not out.weeks or not into.weeks:
        return []
    gap = out.weeks[0].rating - into.weeks[0].rating
    if gap < 0.3:
        return []
    detail = f"{out.name} is the better pick for GW{out.weeks[0].gw}."
    if into.rating(weeks) - into.rating(1) > out.rating(weeks) - out.rating(1):
        detail += f" {into.name} is better after that."
    return [Reason("timing", f"Not better in GW{out.weeks[0].gw}", detail, gap)]


def _gives_up(out: PlayerCase, into: PlayerCase, weeks: int) -> list[Reason]:
    gaps = {key: out.source(key, weeks) - into.source(key, weeks) for key in ("chances", "defence", "record", "work")}
    if into.position > DEF or out.position > DEF:
        del gaps["defence"]
    key = max(gaps, key=lambda name: gaps[name])
    if not _notable(gaps[key], weeks):
        return []
    theirs, ours = out.record, into.record
    title, detail, real = {
        "chances": (
            "You give up goal threat",
            f"{out.name} has {theirs.xgi_per_90:.2f} expected goals and assists per 90. "
            f"{into.name} has {ours.xgi_per_90:.2f}.",
            theirs.xgi_per_90 > ours.xgi_per_90,
        ),
        "defence": (
            "You give up a better defence",
            f"{out.club.name} allow {out.club.defence:.1f} expected goals a match. "
            f"{into.club.name} allow {into.club.defence:.1f}.",
            out.club.defence < into.club.defence,
        ),
        "record": (
            f"{out.name} has scored more",
            f"{theirs.points_per_game:.1f} points a game this season, against {ours.points_per_game:.1f}.",
            theirs.points_per_game > ours.points_per_game,
        ),
        "work": (
            "You give up defensive points",
            f"{out.name} earned them in {theirs.defensive_hits} of the last {theirs.starts} starts. "
            f"{into.name} did in {ours.defensive_hits} of {ours.starts}.",
            theirs.defensive_hits * max(ours.starts, 1) > ours.defensive_hits * max(theirs.starts, 1),
        ),
    }[key]
    return [Reason(key, title, detail, 0.8 * gaps[key])] if real else []


_AGAINST: tuple[Rule, ...] = (_doubt, _rotation, _thin, _one_big_week, _harder, _later, _gives_up)
