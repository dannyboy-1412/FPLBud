import json
import os
import re
import subprocess
import sys
from typing import Mapping

GIT_ENV = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",
    "GCM_INTERACTIVE": "Never",
}


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        allow()
        return

    command = str(payload.get("command") or "")
    cwd = payload.get("cwd") or None
    if not isinstance(cwd, str):
        cwd = None

    points = branch_start_points(command)
    if not points:
        allow()
        return

    fetch = git(cwd, "fetch", "--quiet", "origin", "main")
    if fetch.returncode != 0:
        deny(f"`git fetch origin main` failed: {clean(fetch.stderr)}")
        return

    note = fast_forward_main(cwd)
    for start in points:
        revision = start or "HEAD"
        if not contains_origin_main(cwd, revision):
            deny(behind_message(cwd, revision, note))
            return
    allow()


def branch_start_points(command: str) -> list[str | None]:
    points: list[str | None] = []
    for segment in re.split(r"\s*(?:;|&&|\|\|)\s*", command):
        if segment.strip():
            points.extend(start_points(segment))
    return points


def start_points(segment: str) -> list[str | None]:
    parts = [unquote(token) for token in re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\S+', segment)]
    points: list[str | None] = []
    index = 0
    while index < len(parts):
        if not is_git(parts[index]):
            index += 1
            continue
        index += 1
        if index < len(parts) and parts[index] == "-C":
            index += 2
        if index >= len(parts):
            break
        subcommand = parts[index].lower()
        if subcommand == "checkout" and flag_at(parts, index + 1) in {"-b", "-B"} and index + 2 < len(parts):
            points.append(optional_start(parts, index + 3))
        elif subcommand == "switch" and flag_at(parts, index + 1) in {"-c", "-C"} and index + 2 < len(parts):
            points.append(optional_start(parts, index + 3))
        elif subcommand == "branch" and index + 1 < len(parts) and not parts[index + 1].startswith("-"):
            points.append(optional_start(parts, index + 2))
        index += 1
    return points


def is_git(token: str) -> bool:
    name = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in {"git", "git.exe"}


def flag_at(parts: list[str], index: int) -> str:
    if index >= len(parts):
        return ""
    return parts[index]


def optional_start(parts: list[str], index: int) -> str | None:
    if index >= len(parts) or parts[index].startswith("-"):
        return None
    return parts[index]


def unquote(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
        return token[1:-1]
    return token


def fast_forward_main(cwd: str | None) -> str:
    listed = git(cwd, "worktree", "list", "--porcelain")
    main_checked_out = any(line == "branch refs/heads/main" for line in listed.stdout.splitlines())
    if not main_checked_out:
        updated = git(cwd, "fetch", "--quiet", "origin", "main:main")
        if updated.returncode == 0:
            return "Local main now matches origin/main."
        return f"Local main was not moved: {clean(updated.stderr)}"

    head = git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    dirty = bool(git(cwd, "status", "--porcelain").stdout.strip())
    if head.stdout.strip() == "main" and not dirty:
        merged = git(cwd, "merge", "--ff-only", "--quiet", "origin/main")
        if merged.returncode == 0:
            return "Checked-out main was fast-forwarded to origin/main."
        return f"Checked-out main was not fast-forwarded: {clean(merged.stderr)}"
    if dirty and head.stdout.strip() == "main":
        return "main is checked out with uncommitted changes, so it was left unchanged."
    return "main is checked out in another worktree, so the local main ref was left unchanged."


def contains_origin_main(cwd: str | None, revision: str) -> bool:
    resolved = git(cwd, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}")
    if resolved.returncode != 0:
        return False
    ancestor = git(cwd, "merge-base", "--is-ancestor", "origin/main", resolved.stdout.strip())
    return ancestor.returncode == 0


def behind_message(cwd: str | None, revision: str, note: str) -> str:
    current = git(cwd, "rev-parse", "--short", revision)
    remote = git(cwd, "rev-parse", "--short", "origin/main")
    shown = current.stdout.strip() or revision
    remote_shown = remote.stdout.strip() or "origin/main"
    return (
        f"{note} origin/main is {remote_shown}. `{revision}` is {shown} and does not contain it. "
        "Fast-forward main, then create the branch with `git switch -c <name> origin/main`."
    )


def git(cwd: str | None, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env=GIT_ENV,
    )


def clean(text: str) -> str:
    return " ".join(text.split())


def allow() -> None:
    respond({"permission": "allow"})


def deny(agent_message: str) -> None:
    respond(
        {
            "permission": "deny",
            "user_message": "Update main before creating a branch.",
            "agent_message": agent_message,
        }
    )


def respond(payload: Mapping[str, str]) -> None:
    print(json.dumps(payload))


if __name__ == "__main__":
    main()
