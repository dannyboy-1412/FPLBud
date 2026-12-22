"""Put an account on the paid plan, or take it off.

uv run python scripts/paid_account.py grant someone@example.com --until 2027-06-30
uv run python scripts/paid_account.py revoke someone@example.com
"""

from __future__ import annotations

import argparse
from datetime import UTC, date, datetime, time

import psycopg

from fplcore.db.connection import _dsn
from fplcore.settings import get_settings


def set_paid(conn: psycopg.Connection, email: str, *, paid: bool, until: date | None = None) -> bool:
    """Return False when nobody has signed in with that email."""
    row = conn.execute("select id from auth.users where lower(email) = lower(%s)", [email.strip()]).fetchone()
    if row is None:
        return False
    if not paid:
        conn.execute("delete from fpl.paid_accounts where user_id = %s", [row[0]])
        return True
    ends = datetime.combine(until, time.max, UTC) if until else None
    conn.execute(
        """
        insert into fpl.paid_accounts (user_id, paid_until) values (%s, %s)
        on conflict (user_id) do update set paid_until = excluded.paid_until
        """,
        [row[0], ends],
    )
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["grant", "revoke"])
    parser.add_argument("email")
    parser.add_argument("--until", type=date.fromisoformat, help="last paid day, YYYY-MM-DD (UTC)")
    args = parser.parse_args()
    with psycopg.connect(_dsn(get_settings().database_url)) as conn:
        found = set_paid(conn, args.email, paid=args.action == "grant", until=args.until)
    if not found:
        raise SystemExit("No account has signed in with that email.")
    print("paid" if args.action == "grant" else "free")


if __name__ == "__main__":
    main()
