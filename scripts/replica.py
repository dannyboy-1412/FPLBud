"""Run FPLBud on this machine the way production runs it, on a masked copy of production's data.

uv run python scripts/replica.py up             # database, sign-in, API image, logs and traces
uv run python scripts/replica.py sync           # replace the local rows with production's, masked
uv run python scripts/replica.py web            # production build of the site on localhost:3000 (--dev for next dev)
uv run python scripts/replica.py users          # the copied accounts, for `login`
uv run python scripts/replica.py login <id>     # sign the local site in as one of them
uv run python scripts/replica.py run -- <cmd>   # run a command against the replica, such as an ingest job
uv run python scripts/replica.py down

See docs/DEBUGGING.md.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fplcore.settings import Settings  # noqa: E402
from replica_copy import MASKED_DOMAIN, REPLICA_PASSWORD, copy_production  # noqa: E402

SUPABASE_CLI = "supabase@3.8.0"
# Its containers publish ports on this machine only. By default Supabase's listen on the whole network,
# with a password everyone knows, and this database holds real chats.
NETWORK = "fplbud-replica-local"
LOGIN_PORT = 3002
LOGIN_SECONDS = 300
COMPOSE = ROOT / "replica" / "compose.yaml"
STATE = ROOT / "replica" / ".state.json"
API_URL = "http://localhost:8000"
SITE_URL = "http://localhost:3000"
GRAFANA_URL = "http://localhost:3001"
COLLECTOR_URL = "http://localhost:4318"
INTERNAL_SECRET = "replica-internal-secret"


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"{name} is not installed or not on PATH")
    return found


def _supabase(*args: str, capture: bool = False) -> str:
    done = subprocess.run(
        [_tool("npx"), "-y", SUPABASE_CLI, *args], cwd=ROOT, check=False, text=True, encoding="utf-8",
        stdout=subprocess.PIPE if capture else None, stderr=subprocess.PIPE if capture else None,
    )
    if done.returncode != 0:
        raise SystemExit(f"supabase {args[0]} failed\n{(done.stderr or '')[-800:]}")
    return done.stdout or ""


def _local_keys() -> dict[str, str]:
    pairs = [line.split("=", 1) for line in _supabase("status", "-o", "env", capture=True).splitlines() if "=" in line]
    return {name.strip(): value.strip().strip('"') for name, value in pairs}


def _state() -> dict[str, list[str]]:
    return json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"super_emails": []}


def _env(keys: dict[str, str], *, in_container: bool = False) -> dict[str, str]:
    """The replica's settings. Process variables win over .env, so nothing here reaches production."""
    settings = Settings()
    host = "host.docker.internal" if in_container else "127.0.0.1"
    return {
        **os.environ,
        "APP_ENV": "replica",
        "DATABASE_URL": f"postgresql://postgres:postgres@{host}:54322/postgres?sslmode=disable",
        "NEXT_PUBLIC_SUPABASE_URL": f"http://{host}:54321",
        "NEXT_PUBLIC_SUPABASE_ANON_KEY": keys["ANON_KEY"],
        "SUPABASE_SERVICE_ROLE_KEY": keys["SERVICE_ROLE_KEY"],
        "SUPABASE_JWT_SECRET": keys["JWT_SECRET"],
        "NEXT_PUBLIC_SITE_URL": SITE_URL,
        "NEXT_PUBLIC_API_URL": API_URL,
        "INTERNAL_API_SECRET": INTERNAL_SECRET,
        "SUPER_USER_EMAILS": ",".join(_state()["super_emails"]),
        "SENTRY_DSN": "",
        "LLM_API_KEY": settings.llm_api_key,
        "LLM_MODEL": settings.llm_model,
        "LLM_BASE_URL": settings.llm_base_url,
        "OTEL_EXPORTER_OTLP_ENDPOINT": COLLECTOR_URL,
        "OTEL_EXPORTER_OTLP_HEADERS": "",
    }


def _compose(keys: dict[str, str], *args: str) -> None:
    command = [_tool("docker"), "compose", "-f", str(COMPOSE), *args]
    if subprocess.run(command, cwd=ROOT, env=_env(keys, in_container=True), check=False).returncode != 0:
        raise SystemExit(f"docker compose {args[0]} failed")


def _wait_for(url: str, seconds: float = 90) -> None:
    give_up = time.monotonic() + seconds
    while time.monotonic() < give_up:
        try:
            if httpx.get(url, timeout=3).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise SystemExit(f"{url} did not answer within {seconds:.0f}s")


def _local_network() -> None:
    docker = _tool("docker")
    if subprocess.run([docker, "network", "inspect", NETWORK], capture_output=True, check=False).returncode == 0:
        return
    binding = "com.docker.network.bridge.host_binding_ipv4=127.0.0.1"
    subprocess.run([docker, "network", "create", "-o", binding, NETWORK], check=True, stdout=subprocess.DEVNULL)


def up() -> None:
    _local_network()
    _supabase("start", "--network-id", NETWORK)
    keys = _local_keys()
    with psycopg.connect(keys["DB_URL"]) as conn:
        empty = conn.execute("select to_regclass('fpl.players') is null").fetchone()
    if empty and empty[0]:
        sync(restart=False)
    _compose(keys, "up", "-d", "--build")
    _wait_for(f"{API_URL}/health")
    print(f"API {API_URL}   logs and traces {GRAFANA_URL}   next: scripts/replica.py web")


def sync(*, restart: bool = True) -> None:
    settings = Settings()
    prod_url = os.environ.get("PROD_DATABASE_URL") or settings.database_url
    supers = [email.strip() for email in settings.super_user_emails.split(",") if email.strip()]
    keys = _local_keys()
    # supabase_admin owns what the postgres role may not touch, such as the auth tables.
    admin_url = keys["DB_URL"].replace("//postgres:", "//supabase_admin:")
    counts, masked = copy_production(prod_url, admin_url, super_emails=supers)
    STATE.write_text(json.dumps({"super_emails": masked}), encoding="utf-8")
    print(f"copied {sum(counts.values())} rows from {len(counts)} tables")
    if restart:
        # Its connections and cached data belong to the rows that were just replaced.
        _compose(keys, "up", "-d", "--force-recreate", "api")
        _wait_for(f"{API_URL}/health")


def web(*, dev: bool) -> None:
    env = _env(_local_keys())
    pnpm = [_tool("pnpm"), "--dir", str(ROOT / "web")]
    if dev:
        raise SystemExit(subprocess.run([*pnpm, "dev", "--hostname", "localhost"], env=env, check=False).returncode)
    if subprocess.run([*pnpm, "build"], env=env, check=False).returncode != 0:
        raise SystemExit("the web build failed")
    raise SystemExit(subprocess.run([*pnpm, "start", "--hostname", "localhost"], env=env, check=False).returncode)


def users() -> None:
    with psycopg.connect(_local_keys()["DB_URL"]) as conn:
        rows = conn.execute(
            """
            select p.id, p.fpl_team_name, p.last_active_at::date,
                   (select count(*) from fpl.chat_turns t where t.user_id = p.id)
              from public.profiles p order by p.last_active_at desc
            """
        ).fetchall()
    for user_id, team, active, turns in rows:
        print(f"{user_id}  active {active}  chat turns {turns}  {team or 'no team saved'}")


def session(user_id: str) -> dict[str, object]:
    """Sign in as a copied account. The password only exists in the replica."""
    keys = _local_keys()
    with psycopg.connect(keys["DB_URL"]) as conn:
        row = conn.execute("select email from auth.users where id::text like %s", [f"{user_id}%"]).fetchone()
    if row is None or not str(row[0]).endswith(MASKED_DOMAIN):
        raise SystemExit("No copied account has that id. List them with: scripts/replica.py users")
    answer = httpx.post(
        f"{keys['API_URL']}/auth/v1/token?grant_type=password",
        headers={"apikey": keys["ANON_KEY"]},
        json={"email": row[0], "password": REPLICA_PASSWORD},
        timeout=15,
    )
    answer.raise_for_status()
    return answer.json()


def login(user_id: str, *, token_only: bool) -> None:
    signed_in = session(user_id)
    if token_only:
        print(signed_in["access_token"])
        return
    print(f"Open http://localhost:{LOGIN_PORT} within five minutes to be signed in.", flush=True)
    _serve_once(session_cookies(signed_in))


def session_cookies(signed_in: dict[str, object]) -> list[str]:
    """The session as @supabase/ssr stores it, split into the chunks it expects."""
    raw = json.dumps(signed_in, separators=(",", ":")).encode()
    value = "base64-" + base64.urlsafe_b64encode(raw).decode().rstrip("=")
    # The library names it after the first label of the Supabase host, 127.0.0.1.
    name, size = "sb-127-auth-token", 3180
    chunks = [value[at : at + size] for at in range(0, len(value), size)]
    named = [(name, value)] if len(chunks) == 1 else [(f"{name}.{n}", chunk) for n, chunk in enumerate(chunks)]
    return [f"{key}={part}; Path=/; Max-Age=86400; SameSite=Lax" for key, part in named]


def _serve_once(cookies: list[str]) -> None:
    """Browsers share cookies between ports of one host, so this can sign the site in."""

    class SignIn(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/":
                self.send_error(404)
                return
            self.send_response(302)
            for cookie in cookies:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Location", f"{SITE_URL}/chat")
            self.end_headers()
            done.append(True)

    done: list[bool] = []
    give_up = time.monotonic() + LOGIN_SECONDS
    with HTTPServer(("127.0.0.1", LOGIN_PORT), SignIn) as server:
        server.timeout = 1
        while not done and time.monotonic() < give_up:
            server.handle_request()
    if not done:
        raise SystemExit("Nobody opened the link in time.")


def run(command: list[str]) -> None:
    if not command:
        raise SystemExit("Nothing to run. Example: scripts/replica.py run -- uv run python -m ingest.run metrics")
    raise SystemExit(subprocess.run([_tool(command[0]), *command[1:]], env=_env(_local_keys()), check=False).returncode)


def down() -> None:
    _compose(_local_keys(), "down")
    _supabase("stop")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("up", "sync", "users", "down"):
        actions.add_parser(name)
    actions.add_parser("web").add_argument("--dev", action="store_true")
    signing = actions.add_parser("login")
    signing.add_argument("user_id", help="an id from `users`, or its first few characters")
    signing.add_argument("--token", action="store_true", help="print only the access token, for curl")
    actions.add_parser("run").add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == "web":
        web(dev=args.dev)
    elif args.action == "login":
        login(args.user_id, token_only=args.token)
    elif args.action == "run":
        run([part for part in args.command if part != "--"])
    else:
        {"up": up, "sync": sync, "users": users, "down": down}[args.action]()


if __name__ == "__main__":
    main()
