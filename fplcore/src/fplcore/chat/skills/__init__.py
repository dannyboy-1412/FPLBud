"""FPL playbooks the chat model loads on demand.

This follows the progressive-disclosure pattern of Agent Skills. The system prompt carries only
each skill's name and one-line description. When a question needs the method, the model calls
load_skill and reads the full playbook. Expert method stays out of every prompt until a question
needs it, and new expertise is a markdown file rather than a longer system prompt.

A skill file starts with a small header:

    ---
    name: captaincy
    description: One line the model uses to decide when to load it.
    ---

The body is the playbook. It holds method and judgement only, never live figures. Every number in
an answer still comes from a data tool.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from fplcore.chat.registry import BoundTool
from fplcore.chat.types import ToolContext, ToolResult, failure

SkillName = Literal[
    "transfers",
    "captaincy",
    "chips",
    "player_scouting",
    "fixtures",
    "squad_review",
    "rank_strategy",
    "team_news",
]


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str


def _parse(name: str, raw: str) -> Skill:
    text = raw.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise ValueError(f"skill {name} has no header")
    header, body = text[4:].split("\n---\n", 1)
    fields: dict[str, str] = {}
    for line in header.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    if fields.get("name") != name:
        raise ValueError(f"skill file {name}.md names itself {fields.get('name')!r}")
    description = fields.get("description", "")
    if not description:
        raise ValueError(f"skill {name} has no description")
    return Skill(name=name, description=description, body=body.strip())


@cache
def all_skills() -> dict[str, Skill]:
    folder = resources.files(__package__)
    found: dict[str, Skill] = {}
    for name in SkillName.__args__:  # type: ignore[attr-defined]
        raw = folder.joinpath(f"{name}.md").read_text(encoding="utf-8")
        found[name] = _parse(name, raw)
    return found


def skill_index() -> str:
    """The lines the system prompt carries: one per skill."""
    return "\n".join(f"- {skill.name}: {skill.description}" for skill in all_skills().values())


class LoadSkillArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: SkillName


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del ctx, conn
    parsed = LoadSkillArgs.model_validate(args.model_dump())
    skill = all_skills().get(parsed.name)
    if skill is None:
        return failure(
            "NOT_FOUND", "No skill with that name.", hint="Skills: " + ", ".join(all_skills())
        )
    return ToolResult(
        ok=True,
        data={"skill": skill.name, "instructions": skill.body},
        notes=["Method only. Every figure in the answer must still come from a data tool."],
    )


load_skill = BoundTool(
    name="load_skill",
    description=(
        "Load an FPL playbook: the method an expert uses for one kind of question, which tools to "
        "call and how to weigh the evidence. Load it in the same round as your first data tools. "
        "One load per skill per conversation is enough."
    ),
    args_model=LoadSkillArgs,
    handler=_run,
    timeout_s=2.0,
    trusted=True,
    needs_conn=False,
    result_token_cap=2500,
)
