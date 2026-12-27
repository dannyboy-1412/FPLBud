"""The squad score out of 10, and what lifts it or holds it back."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fplcore.metrics.pick_rating import DEF, GKP
from fplcore.player_case import CaseBook, Lens, PlayerCase
from fplcore.reasons import joined
from fplcore.stats.insights import in_form

XI_SIZE = 11
REPORT_TOP_N = 5
# The mark a player needs to be called a great pick.
_STRONG_MARK = 8.0
_UNLIKELY_AVAILABILITY = 0.5
_NAMED = 2
# Which lens to mention first when two are graded the same.
_LIFT_ORDER = ("chances", "fixture", "returns", "defence")
_DRAG_ORDER = ("fixture", "minutes", "returns", "defence", "chances")


def xi_element_ids(squad_players: list[dict[str, Any]]) -> list[int]:
    starters: list[tuple[int, int]] = []
    for player in squad_players:
        pos = int(player.get("squad_position") or player.get("position") or 0)
        if pos < 1 or pos > XI_SIZE:
            continue
        element = int(player.get("element") or player.get("id") or 0)
        if element:
            starters.append((pos, element))
    starters.sort(key=lambda item: item[0])
    return [element for _, element in starters[:XI_SIZE]]


@dataclass(frozen=True)
class StarterOutlook:
    """Facts about one starter that the squad-score reason is allowed to cite."""

    name: str
    # This player's part of the score, 0 to 10.
    mark: float
    blank: bool = False
    unlikely: bool = False
    not_starting: bool = False
    # What makes the player a good pick, best first, and the main thing against them.
    strengths: tuple[str, ...] = ()
    weakness: str = ""


@dataclass(frozen=True)
class SquadScoreNotes:
    """The two lists under the score: the strong picks, and why it is not a 10."""

    added: tuple[str, ...] = ()
    short_of_10: tuple[str, ...] = ()

    def payload(self) -> dict[str, list[str]]:
        return {"added": list(self.added), "short_of_10": list(self.short_of_10)}


@dataclass(frozen=True)
class SquadScore:
    """A squad score out of 10, the facts behind it, and a sentence if no model is called."""

    value: float
    reason: str
    starters: tuple[StarterOutlook, ...] = ()
    notes: SquadScoreNotes = SquadScoreNotes()


def squad_score(marks: Sequence[float]) -> float:
    """The average mark of the starting 11. An empty place counts as 0."""
    return round(sum(marks[:XI_SIZE]) / XI_SIZE, 1)


def score_starting_xi(xi_ids: Sequence[int], book: CaseBook) -> SquadScore:
    """Score the XI for the next gameweek, with a reason."""
    return explain_squad_score(
        [
            _outlook(book[player_id]) if player_id in book else StarterOutlook(name="", mark=0.0, unlikely=True)
            for player_id in xi_ids[:XI_SIZE]
        ]
    )


def explain_squad_score(starters: Sequence[StarterOutlook]) -> SquadScore:
    """Score a starting 11 out of 10 and say who is strong, who holds it back, and why."""
    starters = starters[:XI_SIZE]
    value = squad_score([starter.mark for starter in starters])
    notes = SquadScoreNotes(
        added=_strong_lines(starters), short_of_10=_short_lines(starters) if value < 10 else ()
    )
    lines = [*notes.added, *notes.short_of_10]
    return SquadScore(
        value=value,
        reason=" ".join(lines) or "How strong your starting 11 looks this week.",
        starters=tuple(starters),
        notes=notes,
    )


def _outlook(player: PlayerCase) -> StarterOutlook:
    if not player.weeks:
        return StarterOutlook(name=player.name, mark=0.0, unlikely=True)
    week = player.weeks[0]
    blank = not week.fixtures
    unlikely = not blank and week.fit <= _UNLIKELY_AVAILABILITY
    lenses = {lens.key: lens for lens in player.lenses()}
    good = [lenses[key] for key in _LIFT_ORDER if key in lenses and lenses[key].grade >= 4]
    bad = [lenses[key] for key in _DRAG_ORDER if key in lenses and lenses[key].grade <= 2]
    good.sort(key=lambda lens: -lens.grade)
    bad.sort(key=lambda lens: lens.grade)
    return StarterOutlook(
        name=player.name,
        mark=player.mark(),
        blank=blank,
        unlikely=unlikely,
        not_starting=not blank and not unlikely and player.outlook.start <= 0,
        strengths=tuple(_strength(player, lens) for lens in good[:2]),
        weakness=f"{round(100 * week.fit)}% to play" if week.fit < 1 else _weakness(player, bad[0]) if bad else "",
    )


def _opponent(player: PlayerCase) -> str:
    fixtures = player.matches(1)
    if len(fixtures) != 1:
        return joined([fixture.label for fixture in fixtures])
    return f"{fixtures[0].opponent_name} {'at home' if fixtures[0].is_home else 'away'}"


def _strength(player: PlayerCase, lens: Lens) -> str:
    return {
        "chances": f"{player.record.xgi_per_90:.2f} expected goals and assists per 90",
        "fixture": f"a good match-up with {_opponent(player)}",
        "returns": f"{player.record.points_per_game:.1f} points a game this season",
        "defence": "a solid defence" if player.position in (GKP, DEF) else "regular defensive points",
    }[lens.key]


def _weakness(player: PlayerCase, lens: Lens) -> str:
    return {
        "fixture": f"a hard match-up with {_opponent(player)}",
        "minutes": "not a sure starter",
        "returns": f"{player.record.points_per_game:.1f} points a game",
        "defence": "a defence that allows plenty",
        "chances": "little goal threat",
    }[lens.key]


def _playing(starter: StarterOutlook) -> bool:
    return not starter.blank and not starter.unlikely and not starter.not_starting


def _strong_lines(starters: Sequence[StarterOutlook]) -> tuple[str, ...]:
    strong = sorted(
        (s for s in starters if s.name and s.mark >= _STRONG_MARK), key=lambda starter: -starter.mark
    )
    lines = []
    for starter in strong[:_NAMED]:
        why = f", with {joined(starter.strengths)}" if starter.strengths else ""
        lines.append(f"{starter.name} is a great pick{why}.")
    rest = [starter.name for starter in strong[_NAMED:]]
    if len(rest) == 1:
        lines.append(f"{rest[0]} is a great pick too.")
    elif rest:
        lines.append(f"{joined(rest)} are great picks too.")
    return tuple(lines)


def _short_lines(starters: Sequence[StarterOutlook]) -> tuple[str, ...]:
    lines = []
    if len(starters) < XI_SIZE:
        lines.append(_places_line(len(starters)))
    blanks = [s for s in starters if s.blank]
    places = "that place adds" if len(blanks) == 1 else "those places add"
    lines.append(_group(blanks, f"no game this week, so {places} nothing"))
    lines.append(_group([s for s in starters if s.unlikely], "a real chance of missing out"))
    lines.append(_group([s for s in starters if s.not_starting], "not been starting"))
    short = sorted(
        (s for s in starters if s.name and _playing(s) and s.mark < _STRONG_MARK),
        key=lambda starter: starter.mark,
    )
    if short:
        named = [f"{s.name} ({s.weakness})" if s.weakness else s.name for s in short[:_NAMED]]
        verb = "holds" if len(named) == 1 else "hold"
        lines.append(f"{joined(named)} {verb} the score back most.")
        rest = [starter.name for starter in short[_NAMED:]]
        if rest:
            lines.append(f"{joined(rest)} {'is' if len(rest) == 1 else 'are'} short of a great pick too.")
    return tuple(line for line in lines if line)


def _group(starters: Sequence[StarterOutlook], have: str) -> str:
    if not starters:
        return ""
    names = [starter.name for starter in starters if starter.name]
    if len(names) < len(starters):
        count = len(starters)
        return f"{'One starter has' if count == 1 else f'{count} starters have'} {have}."
    return f"{joined(names)} {'has' if len(names) == 1 else 'have'} {have}."


def _places_line(count: int) -> str:
    if count == 0:
        return "None of the 11 places are filled."
    if count == 1:
        return "Only 1 of the 11 places is filled."
    return f"Only {count} of the 11 places are filled."


def performing_players(recent: list[dict[str, Any]], squad_ids: set[int]) -> list[dict[str, Any]]:
    scoped = [row for row in recent if int(row["id"]) in squad_ids]
    return in_form(scoped, n=REPORT_TOP_N)
