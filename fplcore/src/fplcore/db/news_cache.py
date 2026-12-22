"""News digests shared between users, so one web search answers everyone who asks the same thing.

A row with no result is a claim: somebody is searching right now. All times come from the database,
because the API servers' clocks need not agree.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import Connection
from psycopg.types.json import Json


@dataclass(frozen=True)
class CacheLook:
    """What one look found: a digest, a claim that is now ours, or neither (someone is searching)."""

    result: dict[str, Any] | None = None
    age_seconds: float = 0.0
    claimed_at: datetime | None = None


def look_or_claim(
    conn: Connection[Any], key: str, *, max_age_seconds: float, claim_seconds: float
) -> CacheLook:
    """Return a digest no older than max_age_seconds, or claim the search if nobody else has it.

    A digest can be too old for this reader before its own expiry, for example near a deadline.
    """
    row = conn.execute(
        """
        select result, extract(epoch from now() - searched_at)::float8 as age
          from chat_news_cache
         where key = %s
           and expires_at > now()
           and (result is null or searched_at > now() - make_interval(secs => %s))
        """,
        [key, max_age_seconds],
    ).fetchone()
    if row is not None:
        return CacheLook(result=row["result"], age_seconds=max(float(row["age"]), 0.0))
    # The where clause is checked again under the row lock, so only one of several askers wins.
    claim = conn.execute(
        """
        insert into chat_news_cache as c (key, result, searched_at, expires_at)
        values (%s, null, now(), now() + make_interval(secs => %s))
        on conflict (key) do update
           set result = null, searched_at = excluded.searched_at, expires_at = excluded.expires_at
         where c.expires_at <= now()
            or (c.result is not null and c.searched_at <= now() - make_interval(secs => %s))
        returning searched_at
        """,
        [key, claim_seconds, max_age_seconds],
    ).fetchone()
    if claim is None:
        return CacheLook()
    _drop_old(conn)
    return CacheLook(claimed_at=claim["searched_at"])


def store(conn: Connection[Any], key: str, result: dict[str, Any], *, ttl_seconds: float) -> None:
    """Save a finished digest. The newest one wins, whoever holds the claim, since all are fresh."""
    conn.execute(
        """
        insert into chat_news_cache (key, result, searched_at, expires_at)
        values (%s, %s, now(), now() + make_interval(secs => %s))
        on conflict (key) do update
           set result = excluded.result, searched_at = excluded.searched_at,
               expires_at = excluded.expires_at
        """,
        [key, Json(result), ttl_seconds],
    )


def release(conn: Connection[Any], key: str, claimed_at: datetime) -> None:
    """Give up a claim after a failed search. A later claim or a digest on the same key stays."""
    conn.execute(
        "delete from chat_news_cache where key = %s and result is null and searched_at = %s",
        [key, claimed_at],
    )


def _drop_old(conn: Connection[Any]) -> None:
    """Runs only when a search starts. Locked rows are skipped so two clean-ups cannot deadlock."""
    conn.execute(
        """
        delete from chat_news_cache
         where key in (
           select key from chat_news_cache
            where expires_at < now() - interval '1 day'
            limit 100
              for update skip locked
         )
        """
    )
