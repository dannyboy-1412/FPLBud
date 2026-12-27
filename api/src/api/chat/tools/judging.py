"""How FPLBud judges players, in the words the agent may use: tiers, graded evidence and fixtures.

The ratings underneath are for ordering only. Everything that leaves this module is a tier, a grade from
1 to 5 or a sentence.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from api.services import scouting_book
from fplcore.chat.types import ToolContext
from fplcore.constants import DEFAULT_WEIGHTS
from fplcore.player_case import CaseBook, PlayerCase
from fplcore.projections import SquadOption, as_option, project_players, to_squad_options
from fplcore.team_import import TeamSnapshot

GRADE_NOTE = (
    "tier is great, good, fair, weak or out for that gameweek. grade runs from 1 (poor) to 5 (excellent) and text is "
    "the evidence behind it. Argue from the text. A tier or a grade is never the reason, and it is not a points forecast."
)
# Sentences the model should read whole. Without this the sanitiser clips them.
PROSE_KEYS = frozenset({"text", "detail", "note", "title", "summary", "verdict", "out", "in", "headline", "hit_read"})


@dataclass(frozen=True)
class Judged:
    book: CaseBook

    @property
    def options(self) -> dict[int, SquadOption]:
        """Every player with the ratings the evidence was built from."""
        return dict(self.book.options)

    @property
    def squad(self) -> list[SquadOption]:
        return [option for option in self.options.values() if option.in_squad]

    def case(self, player_id: int) -> PlayerCase:
        return self.book[player_id]


def judge(ctx: ToolContext, conn: Any, snapshot: TeamSnapshot | None, *, weeks: int) -> Judged | None:
    """Every player judged over the next few gameweeks, or None when no player data is loaded."""
    season = (snapshot.season_id if snapshot else ctx.season_id) or None
    projections = project_players(conn, weights=ctx.weights or DEFAULT_WEIGHTS, horizon=weeks, season_id=season)
    options = to_squad_options(projections, snapshot) if snapshot else [as_option(player) for player in projections]
    if not options:
        return None
    return Judged(scouting_book(conn, options, season_id=season))


def evidence(case: PlayerCase, week: int = 0) -> list[dict[str, Any]]:
    """What counts for and against a player in one gameweek, each with its grade."""
    return [{"key": lens.key, "label": lens.label, "grade": lens.grade, "text": lens.text} for lens in case.lenses(week)]


def tiers(case: PlayerCase) -> list[dict[str, Any]]:
    """The tier and opponents in each gameweek of the window."""
    return [
        {"gw": week.gw, "tier": case.tier(index), "opponents": [fixture.label for fixture in week.fixtures]}
        for index, week in enumerate(case.weeks)
    ]


def side_by_side(out: PlayerCase, into: PlayerCase) -> list[dict[str, Any]]:
    """The same evidence on two players, and who it favours."""
    theirs = {lens.key: lens for lens in into.lenses(0)}
    rows = []
    for lens in out.lenses(0):
        other = theirs.get(lens.key)
        if other is None:
            continue
        better = "level" if other.grade == lens.grade else "in" if other.grade > lens.grade else "out"
        rows.append({"label": lens.label, "out": lens.text, "in": other.text, "better": better})
    return rows


def edges(cases: Sequence[PlayerCase]) -> dict[str, str]:
    """Which player each kind of evidence favours, or 'level'."""
    grades: dict[str, list[tuple[int, str]]] = {}
    for case in cases:
        for lens in case.lenses(0):
            grades.setdefault(lens.label, []).append((lens.grade, case.name))
    found = {}
    for label, marks in grades.items():
        top = max(grade for grade, _ in marks)
        leaders = [name for grade, name in marks if grade == top]
        found[label] = leaders[0] if len(leaders) == 1 else "level"
    return found
