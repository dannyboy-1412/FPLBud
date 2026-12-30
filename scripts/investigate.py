"""Find the cause of a reported issue from logs, traces, and what the database recorded.

uv run python scripts/investigate.py                      # everything that failed in the last 24 hours
uv run python scripts/investigate.py --since 3d           # the same, further back
uv run python scripts/investigate.py logs "tool returned an error"   # search the logs
uv run python scripts/investigate.py logs --user <id>     # one account's requests
uv run python scripts/investigate.py trace <trace id>     # one request, from page to database
uv run python scripts/investigate.py turn <turn id>       # one chat answer: question, lookups, answer, logs

Reads production. Add --local for the replica. Nothing here writes. See docs/DEBUGGING.md.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
from dotenv import dotenv_values
from psycopg.rows import dict_row

from fplcore.db import chat_repo

ROOT = Path(__file__).resolve().parents[1]
PROD_API = "https://fplbud.onrender.com"
UNITS = {"m": "minutes", "h": "hours", "d": "days"}
TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
SERVICES = '{service_name=~"fplbud-.*"}'
FAILED = '| detected_level=~"warn|error|fatal|critical"'
FAILED_TURNS = ("error", "fallback", "abandoned", "capped", "blocked")


class NotConnected(RuntimeError):
    """A source has no credentials yet. The rest of the report still runs."""


@dataclass
class Place:
    """Where to look: production or the replica."""

    name: str
    api: str
    database_url: str
    grafana_url: str
    grafana_token: str
    loki: str
    tempo: str

    def grafana(self, uid: str, path: str, params: dict[str, Any]) -> httpx.Response:
        if not self.grafana_url:
            raise NotConnected("set GRAFANA_URL and GRAFANA_TOKEN in .env to read production logs")
        headers = {"Authorization": f"Bearer {self.grafana_token}"} if self.grafana_token else {}
        url = f"{self.grafana_url}/api/datasources/proxy/uid/{uid}/{path}"
        answer = httpx.get(url, params=params, headers=headers, timeout=30)
        if answer.status_code in (401, 403):
            raise NotConnected(f"Grafana refused the token ({answer.status_code})")
        # A trace that does not exist is a 404 too, so a wrong store must not read as "nothing found".
        if answer.status_code == 404 and "unable to find datasource" in answer.text.lower():
            stores = httpx.get(f"{self.grafana_url}/api/datasources", headers=headers, timeout=30)
            found = stores.json() if stores.status_code == 200 else []
            names = ", ".join(store["uid"] for store in found if store["type"] in ("loki", "tempo"))
            raise NotConnected(f"Grafana has no store called {uid}. It has: {names or 'none this token can list'}")
        return answer

    def query(self, statement: str, params: list[Any]) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return list(conn.execute(statement, params))

    def connect(self) -> psycopg.Connection[dict[str, Any]]:
        conn = psycopg.connect(self.database_url, row_factory=dict_row, connect_timeout=15, prepare_threshold=None)
        conn.read_only = True
        conn.execute("set search_path to fpl, public")
        return conn


def find_place(*, local: bool) -> Place:
    if local:
        return Place(
            name="replica",
            api="http://localhost:8000",
            database_url="postgresql://postgres:postgres@127.0.0.1:54322/postgres",
            grafana_url="http://localhost:3001",
            grafana_token="",
            loki="loki",
            tempo="tempo",
        )
    env = {name: value or "" for name, value in dotenv_values(ROOT / ".env", encoding="utf-8-sig").items()}
    return Place(
        name="production",
        api=PROD_API,
        database_url=env.get("PROD_DATABASE_URL") or env.get("DATABASE_URL", ""),
        grafana_url=env.get("GRAFANA_URL", "").rstrip("/"),
        grafana_token=env.get("GRAFANA_TOKEN", ""),
        # The names Grafana Cloud gives every stack's own log and trace stores.
        loki="grafanacloud-logs",
        tempo="grafanacloud-traces",
    )


def parse_since(text: str) -> datetime:
    found = re.fullmatch(r"(\d+)([mhd])", text)
    if not found:
        raise argparse.ArgumentTypeError("use a number and m, h or d, such as 45m, 6h or 3d")
    return datetime.now(UTC) - timedelta(**{UNITS[found[2]]: int(found[1])})


def quoted(text: str) -> str:
    """A LogQL string. JSON's escapes are the ones it uses."""
    return json.dumps(text)


def read_logs(place: Place, query: str, since: datetime, limit: int) -> list[tuple[datetime, dict[str, str], str]]:
    params = {"query": query, "start": int(since.timestamp() * 1e9), "limit": limit, "direction": "backward"}
    answer = place.grafana(place.loki, "loki/api/v1/query_range", params)
    if answer.status_code != 200:
        raise RuntimeError(f"log query failed: {answer.status_code} {answer.text[:300]}")
    found = [
        (datetime.fromtimestamp(int(value[0]) / 1e9, UTC), stream["stream"], value[1])
        for stream in answer.json()["data"]["result"]
        for value in stream["values"]
    ]
    return sorted(found, key=lambda entry: entry[0])[-limit:]


def show_logs(entries: list[tuple[datetime, dict[str, str], str]], *, stacks: bool = True) -> str:
    lines = []
    for at, labels, body in entries:
        level = labels.get("severity_text") or labels.get("detected_level", "")
        service = labels.get("service_name", "").removeprefix("fplbud-")
        lines.append(f"{at:%m-%d %H:%M:%S} {level:<5} {service:<6} {body}  trace={labels.get('trace_id', '-')}")
        stack = labels.get("exception_stacktrace")
        if stacks and stack:
            lines += [f"    {line}" for line in stack.strip().splitlines()[-14:]]
    return "\n".join(lines) or "none"


def overview(place: Place, since: datetime) -> list[tuple[str, Callable[[], str]]]:
    def health() -> str:
        answer = httpx.get(f"{place.api}/status", timeout=60)
        return f"{answer.status_code} in {answer.elapsed.total_seconds():.1f}s  {answer.text[:300]}"

    def turns() -> str:
        return show_rows(
            place.query(
                """
                select id as turn, status, error_code, started_at, latency_ms, rounds, tool_call_count as tools, user_id
                  from chat_turns where started_at > %s and status = any(%s) order by started_at desc limit 20
                """,
                [since, list(FAILED_TURNS)],
            )
        )

    def tools() -> str:
        return show_rows(
            place.query(
                """
                select name, error_code, count(*) as times, max(created_at) as last, max(turn_id) as last_turn
                  from chat_tool_calls where created_at > %s and not ok group by 1, 2 order by times desc limit 20
                """,
                [since],
            )
        )

    def jobs() -> str:
        rows = place.query(
            """
            select 'ingest ' || job as what, started_at as at, coalesce(detail, 'never finished') as error
              from ingest_runs
             where started_at > %s and (ok is false or (ok is null and started_at < now() - interval '1 hour'))
            union all
            select 'agent run ' || id, created_at, coalesce(error, status)
              from agent_runs
             where created_at > %s and (status = 'failed' or (status in ('queued', 'running')
                   and created_at < now() - interval '30 minutes'))
            order by at desc limit 20
            """,
            [since, since],
        )
        return show_rows(rows)

    def disliked() -> str:
        return show_rows(
            place.query(
                """
                select turn_id as turn, created_at, feedback_reason as reason from chat_messages
                 where feedback = -1 and created_at > %s order by created_at desc limit 10
                """,
                [since],
            )
        )

    def github() -> str:
        gh = shutil.which("gh")
        if gh is None:
            raise NotConnected("the gh command is not installed")
        command = [gh, "run", "list", "--status", "failure", "--limit", "10", "--created", f">={since:%Y-%m-%d}"]
        command += ["--json", "workflowName,headBranch,createdAt,url"]
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
        if done.returncode != 0:
            raise NotConnected(done.stderr.strip()[:200])
        return show_rows(json.loads(done.stdout))

    parts: list[tuple[str, Callable[[], str]]] = [
        ("API status", health),
        ("Warnings and errors in the logs", lambda: show_logs(read_logs(place, f"{SERVICES} {FAILED}", since, 40))),
        ("Chat answers that failed", turns),
        ("Chat lookups that failed", tools),
        ("Answers marked as bad", disliked),
        ("Ingest and agent jobs that failed or hung", jobs),
    ]
    if place.name == "production":
        parts.append(("GitHub Actions runs that failed", github))
    return parts


def show_rows(rows: list[dict[str, Any]]) -> str:
    def cell(value: Any) -> str:
        return f"{value:%m-%d %H:%M:%S}" if isinstance(value, datetime) else str(value)

    return "\n".join("  ".join(f"{name}={cell(value)}" for name, value in row.items()) for row in rows) or "none"


def report(parts: list[tuple[str, Callable[[], str]]]) -> int:
    """Run every part at once and print them in order. Returns how many could not be read."""

    def attempt(work: Callable[[], str]) -> tuple[bool, str]:
        try:
            return True, work()
        except NotConnected as exc:
            return False, f"NOT CONNECTED: {exc}"
        except (httpx.HTTPError, psycopg.Error, RuntimeError) as exc:
            return False, f"COULD NOT READ: {type(exc).__name__}: {str(exc)[:300]}"

    with ThreadPoolExecutor(len(parts)) as pool:
        results = list(pool.map(attempt, [work for _, work in parts]))
    for (title, _), (_, text) in zip(parts, results, strict=True):
        print(f"\n== {title}\n{text}")
    return sum(not ok for ok, _ in results)


def trace_parts(place: Place, trace_id: str, since: datetime) -> list[tuple[str, Callable[[], str]]]:
    if not TRACE_ID.match(trace_id):
        raise SystemExit("A trace id is 32 characters, 0-9 and a-f.")
    query = f'{SERVICES} | trace_id="{trace_id}"'
    return [
        ("Logs", lambda: show_logs(read_logs(place, query, since, 200))),
        ("Spans", lambda: show_spans(place.grafana(place.tempo, f"api/traces/{trace_id}", {}))),
    ]


def show_spans(answer: httpx.Response) -> str:
    if answer.status_code == 404:
        return "none"
    if answer.status_code != 200:
        raise RuntimeError(f"trace query failed: {answer.status_code} {answer.text[:300]}")
    spans = []
    for batch in answer.json().get("batches", []):
        resource = _attributes(batch.get("resource", {}))
        for scope in batch.get("scopeSpans", []):
            spans += [{**span, "service": resource.get("service.name", "")} for span in scope["spans"]]
    return "\n".join(span_tree(spans)) or "none"


def _attributes(holder: dict[str, Any]) -> dict[str, Any]:
    return {item["key"]: next(iter(item["value"].values()), "") for item in holder.get("attributes", [])}


def span_tree(spans: list[dict[str, Any]]) -> list[str]:
    """Each span under its parent, with when it began, how long it took, and what failed."""
    ids = {span["spanId"] for span in spans}
    children: dict[str, list[dict[str, Any]]] = {}
    for span in sorted(spans, key=lambda item: int(item["startTimeUnixNano"])):
        parent = span.get("parentSpanId", "")
        children.setdefault(parent if parent in ids else "", []).append(span)
    if not spans:
        return []
    origin = min(int(span["startTimeUnixNano"]) for span in spans)
    lines: list[str] = []

    def walk(parent: str, depth: int) -> None:
        for span in children.get(parent, []):
            start, end = int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"])
            facts = _attributes(span)
            wanted = ("http.status_code", "http.response.status_code", "http.url", "url.full", "db.statement", "db.query.text")
            detail = " ".join(" ".join(str(facts[name]).split())[:110] for name in wanted if name in facts)
            failed = span.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR")
            problem = f"  FAILED {span['status'].get('message', '')[:200]}" if failed else ""
            service = span["service"].removeprefix("fplbud-")
            lines.append(
                f"{(start - origin) / 1e6:>8.0f}ms +{(end - start) / 1e6:<7.0f} {'  ' * depth}{service}: "
                f"{span['name']}  {detail}{problem}"
            )
            walk(span["spanId"], depth + 1)

    walk("", 0)
    return lines


def turn_parts(place: Place, turn_id: int, since: datetime) -> list[tuple[str, Callable[[], str]]]:
    def saved() -> str:
        with place.connect() as conn:
            found = chat_repo.load_turn_trace(conn, turn_id)
        if found is None:
            return "No such turn. Chats are deleted after 90 days."
        turn = {key: value for key, value in found["turn"].items() if value is not None}
        lines = [show_rows([turn])]
        lines += [f"\n[{row['role']}] {str(row['content'])[:1500]}" for row in found.get("messages") or []]
        lines.append("\nLookups:")
        for row in found.get("tool_calls") or []:
            outcome = "ok" if row["ok"] else f"FAILED {row['error_code']}"
            lines.append(f"  round {row['round']} {row['name']} {outcome} {row['duration_ms']}ms {str(row['args'])[:200]}")
        return "\n".join(lines)

    def logged() -> str:
        # Its lines name the turn. The rest of the request shares their trace id.
        named = read_logs(place, f'{SERVICES} |~ "turn={turn_id}\\\\b"', since, 50)
        traces = {labels["trace_id"] for _, labels, _ in named if "trace_id" in labels}
        if not traces:
            return show_logs(named)
        return show_logs(read_logs(place, f'{SERVICES} | trace_id=~"{"|".join(sorted(traces))}"', since, 200))

    return [("What was saved", saved), ("Logs", logged)]


def log_query(text: str | None, user: str | None, *, errors: bool) -> str:
    query = SERVICES
    if text:
        query += f" |~ {quoted('(?i)' + re.escape(text))}"
    if errors:
        query += f" {FAILED}"
    if user:
        query += f" | user_id={quoted(user)}"
    return query


def main() -> None:
    # Windows consoles default to a code page that cannot print player names.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    # Suppressed, so a subcommand does not reset a flag given before it.
    shared = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    shared.add_argument("--local", action="store_true", help="look at the replica instead of production")
    shared.add_argument("--since", type=parse_since, help="how far back: 45m, 6h, 3d")
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, parents=[shared]
    )
    actions = parser.add_subparsers(dest="action")
    searching = actions.add_parser("logs", parents=[shared])
    searching.add_argument("text", nargs="?", default=None)
    searching.add_argument("--user", default=None, help="an account id")
    searching.add_argument("--errors", action="store_true", default=False)
    searching.add_argument("--limit", type=int, default=100)
    actions.add_parser("trace", parents=[shared]).add_argument("trace_id")
    actions.add_parser("turn", parents=[shared]).add_argument("turn_id", type=int)
    args = parser.parse_args()
    place = find_place(local=getattr(args, "local", False))
    since = getattr(args, "since", None) or parse_since("7d" if args.action in ("trace", "turn") else "24h")
    print(f"{place.name}, since {since:%Y-%m-%d %H:%M} UTC")
    if args.action == "logs":
        query = log_query(args.text, args.user, errors=args.errors)
        parts = [("Logs", lambda: show_logs(read_logs(place, query, since, args.limit)))]
    elif args.action == "trace":
        parts = trace_parts(place, args.trace_id, since)
    elif args.action == "turn":
        parts = turn_parts(place, args.turn_id, since)
    else:
        parts = overview(place, since)
    raise SystemExit(1 if report(parts) else 0)


if __name__ == "__main__":
    main()
