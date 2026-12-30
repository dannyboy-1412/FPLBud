"""Copy production's schema and rows into the local replica, with accounts masked.

Masking happens inside the SELECT that production runs, so a real email or name never reaches this
machine. Account ids are kept, so an id in a production log finds the same account here.
"""

from __future__ import annotations

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg import sql

DB_CONTAINER = "supabase_db_fplbud"
SCHEMAS = ("fpl", "public")
# Short-lived rows about the servers that were running, which would only confuse this one.
SKIP_ROWS = {("fpl", "chat_slots"), ("fpl", "entry_cache")}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
MASKED_DOMAIN = "replica.test"
REPLICA_PASSWORD = "replica-only-password"

_MASKED_EMAIL = f"'user-' || left(id::text, 8) || '@{MASKED_DOMAIN}'"
_EMAIL_PATTERN = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"

# Column expressions that replace what production would have returned.
MASKS: dict[tuple[str, str], dict[str, str]] = {
    ("public", "profiles"): {
        "display_name": "'Manager ' || left(id::text, 8)",
        "avatar_url": "null::text",
    },
    ("fpl", "chat_messages"): {
        "content": f"regexp_replace(content, '{_EMAIL_PATTERN}', '[email]', 'g')",
    },
}


class NotLocal(RuntimeError):
    pass


def assert_local(url: str) -> None:
    host = urlsplit(url).hostname
    if host not in LOCAL_HOSTS:
        raise NotLocal(f"refusing to overwrite {host}: the replica must be on this machine")


def assert_remote(url: str) -> None:
    host = urlsplit(url).hostname
    if not host or host in LOCAL_HOSTS:
        raise NotLocal("DATABASE_URL in .env is not production, so there is nothing to copy from")


def copy_production(prod_url: str, local_url: str, *, super_emails: list[str]) -> tuple[dict[str, int], list[str]]:
    """Return the rows copied per table, and the masked emails of the super users."""
    assert_remote(prod_url)
    assert_local(local_url)
    with ThreadPoolExecutor(2) as pool:
        tables, indexes = pool.map(lambda section: _dump_schema(prod_url, section), ("pre-data", "post-data"))
    counts: dict[str, int] = {}
    with psycopg.connect(prod_url) as prod, psycopg.connect(local_url) as local:
        prod.read_only = True
        prod.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        triggers = _auth_triggers(prod)
        local.execute("drop schema if exists fpl cascade")
        local.execute("drop schema if exists public cascade")
        local.execute("delete from auth.users")
        local.commit()
        _psql(tables)
        # The sign-up trigger went with the public schema, so this does not create profiles twice.
        counts["auth.users"] = _copy_users(prod, local)
        for schema, table in _tables(prod):
            if (schema, table) not in SKIP_ROWS:
                counts[f"{schema}.{table}"] = _copy_rows(prod, local, schema, table)
        _copy_sequences(prod, local)
        local.commit()
        _psql(indexes)
        for trigger in triggers:
            local.execute(trigger)
        local.execute("analyze")
        supers = [
            row[0]
            for row in prod.execute(
                sql.SQL("select {} from auth.users where lower(email) = any(%s)").format(sql.SQL(_MASKED_EMAIL)),
                [[email.lower() for email in super_emails]],
            )
        ]
    return counts, supers


def _dump_schema(prod_url: str, section: str) -> bytes:
    """pg_dump from the local database's container, which has production's major version."""
    parts = urlsplit(prod_url)
    env = {
        **os.environ,
        "PGHOST": parts.hostname or "",
        "PGPORT": str(parts.port or 5432),
        "PGUSER": unquote(parts.username or ""),
        "PGPASSWORD": unquote(parts.password or ""),
        "PGDATABASE": parts.path.lstrip("/") or "postgres",
        "PGSSLMODE": "require",
    }
    names = ["PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE", "PGSSLMODE"]
    command = ["docker", "exec", *(part for name in names for part in ("-e", name)), DB_CONTAINER]
    command += ["pg_dump", "--schema-only", f"--section={section}", *(f"--schema={name}" for name in SCHEMAS)]
    done = subprocess.run(command, env=env, capture_output=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"pg_dump failed: {done.stderr.decode(errors='replace')[-800:]}")
    return done.stdout


def _psql(script: bytes) -> None:
    command = ["docker", "exec", "-i", DB_CONTAINER, "psql", "-q", "-U", "supabase_admin", "-d", "postgres"]
    done = subprocess.run([*command, "-v", "ON_ERROR_STOP=1"], input=script, capture_output=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"psql failed: {done.stderr.decode(errors='replace')[-800:]}")


def _auth_triggers(prod: psycopg.Connection) -> list[str]:
    rows = prod.execute(
        "select pg_get_triggerdef(oid) from pg_trigger where tgrelid = 'auth.users'::regclass and not tgisinternal"
    )
    return [row[0] for row in rows]


def _tables(prod: psycopg.Connection) -> list[tuple[str, str]]:
    rows = prod.execute(
        "select schemaname, tablename from pg_tables where schemaname = any(%s) order by 1, 2", [list(SCHEMAS)]
    )
    return [(row[0], row[1]) for row in rows]


def select_list(schema: str, table: str, columns: list[str]) -> sql.Composed:
    masks = MASKS.get((schema, table), {})
    unknown = set(masks) - set(columns)
    if unknown:
        # A renamed column would otherwise be copied unmasked.
        raise RuntimeError(f"{schema}.{table} no longer has {sorted(unknown)}; update MASKS")
    return sql.SQL(", ").join(sql.SQL(masks[name]) if name in masks else sql.Identifier(name) for name in columns)


def _copy_rows(prod: psycopg.Connection, local: psycopg.Connection, schema: str, table: str) -> int:
    columns = [
        row[0]
        for row in prod.execute(
            """
            select column_name from information_schema.columns
             where table_schema = %s and table_name = %s and is_generated = 'NEVER'
             order by ordinal_position
            """,
            [schema, table],
        )
    ]
    source = sql.SQL("copy (select {} from {}) to stdout").format(
        select_list(schema, table, columns), sql.Identifier(schema, table)
    )
    target = sql.SQL("copy {} ({}) from stdin").format(
        sql.Identifier(schema, table), sql.SQL(", ").join(map(sql.Identifier, columns))
    )
    return _pipe(prod, local, source, target)


def _copy_users(prod: psycopg.Connection, local: psycopg.Connection) -> int:
    """Accounts with a made-up email and the replica's password. Nothing else about them is copied."""
    source = sql.SQL("copy (select id, {}, created_at, last_sign_in_at from auth.users) to stdout").format(
        sql.SQL(_MASKED_EMAIL)
    )
    local.execute(
        "create temp table copied_users (id uuid, email text, created_at timestamptz, last_sign_in_at timestamptz)"
    )
    count = _pipe(prod, local, source, sql.SQL("copy copied_users from stdin"))
    # Supabase Auth cannot read an account whose token columns are null.
    local.execute(
        """
        insert into auth.users (
          instance_id, id, aud, role, email, encrypted_password, email_confirmed_at, created_at, updated_at,
          last_sign_in_at, raw_app_meta_data, raw_user_meta_data,
          confirmation_token, recovery_token, email_change, email_change_token_new
        )
        select '00000000-0000-0000-0000-000000000000', id, 'authenticated', 'authenticated', email,
               extensions.crypt(%s, extensions.gen_salt('bf')), now(), created_at, now(), last_sign_in_at,
               '{"provider": "email", "providers": ["email"]}',
               jsonb_build_object('full_name', 'Manager ' || left(id::text, 8)),
               '', '', '', ''
          from copied_users
        """,
        [REPLICA_PASSWORD],
    )
    return count


def _pipe(prod: psycopg.Connection, local: psycopg.Connection, source: sql.Composable, target: sql.Composable) -> int:
    with prod.cursor() as read, local.cursor() as write:
        with read.copy(source) as rows, write.copy(target) as out:
            for block in rows:
                out.write(block)
        return write.rowcount


def _copy_sequences(prod: psycopg.Connection, local: psycopg.Connection) -> None:
    """New rows here carry on from production's ids instead of colliding with them."""
    rows = prod.execute(
        "select schemaname, sequencename, last_value from pg_sequences where schemaname = any(%s)", [list(SCHEMAS)]
    )
    for schema, name, last in rows:
        if last is not None:
            local.execute("select setval(%s::regclass, %s)", [f'"{schema}"."{name}"', last])
