"""Chat threads, turns, traces and the daily caps. Callers commit."""

from __future__ import annotations

from typing import Any, cast

from psycopg import Connection
from psycopg.errors import UniqueViolation
from psycopg.types.json import Json

MEMORY_KEYS = frozenset(
    {
        "risk_appetite",
        "favourite_team",
        "avoid_player_ids",
        "prefers_differentials",
        "notes_short",
    }
)
# For a running turn with no slot row, which only a server from before chat_slots can leave behind.
# Longer than CHAT_TURN_HARD_STOP_SECONDS, so a slow turn is not marked abandoned while it runs.
STALE_RUNNING_SECONDS = 300
# How long a slot outlives its last renewal. A server that dies stops renewing, so this is how long
# its slots stay taken. A place in line is renewed on every look, so it can lapse much sooner.
SLOT_LEASE_SECONDS = 90
QUEUE_LEASE_SECONDS = 20
_SLOT_LOCK = "fplbud:chat-slots"


def _json(value: Any) -> Json | None:
    if value is None:
        return None
    return Json(value)


def _mapped(row: Any) -> dict[str, Any]:
    if row is None:
        raise RuntimeError("expected a database row")
    return cast(dict[str, Any], row)


def _one(conn: Connection, sql: str, params: list[Any]) -> dict[str, Any] | None:
    row = conn.execute(sql, params).fetchone()
    if row is None:
        return None
    return dict(_mapped(row))


def _sid(value: object) -> str:
    return str(value)


def get_thread(conn: Connection, thread_id: str, user_id: str) -> dict[str, Any] | None:
    return _one(
        conn,
        """
        select id, user_id, title, context, context_data_version, summary,
               message_count, created_at, updated_at
          from chat_threads
         where id = %s and user_id = %s and archived_at is null
        """,
        [thread_id, user_id],
    )


def list_threads(conn: Connection, user_id: str, *, limit: int = 30) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        select id, title, message_count, updated_at, created_at
          from chat_threads
         where user_id = %s and archived_at is null
         order by updated_at desc
         limit %s
        """,
        [user_id, limit],
    ).fetchall()
    return [_mapped(row) for row in rows]


def create_thread(conn: Connection, user_id: str, title: str | None = None) -> dict[str, Any]:
    row = conn.execute(
        """
        insert into chat_threads (user_id, title)
        values (%s, %s)
        returning id, title, message_count, created_at, updated_at
        """,
        [user_id, title],
    ).fetchone()
    return _mapped(row)


def delete_thread(conn: Connection, thread_id: str, user_id: str) -> bool:
    cur = conn.execute(
        "delete from chat_threads where id = %s and user_id = %s",
        [thread_id, user_id],
    )
    return cur.rowcount > 0


def delete_all_threads(conn: Connection, user_id: str) -> int:
    cur = conn.execute("delete from chat_threads where user_id = %s", [user_id])
    return int(cur.rowcount)


def pin_context(
    conn: Connection,
    thread_id: str,
    context: dict[str, Any],
    data_version: int | None,
) -> bool:
    """Write the pinned CONTEXT block once. Later turns append an update instead."""
    cur = conn.execute(
        """
        update chat_threads
           set context = %s, context_data_version = %s
         where id = %s and context is null
        """,
        [_json(context), data_version, thread_id],
    )
    return cur.rowcount > 0


def replace_context(
    conn: Connection,
    thread_id: str,
    context: dict[str, Any],
    data_version: int | None,
) -> bool:
    """Replace the pinned block when the published squad has changed."""
    cur = conn.execute(
        """
        update chat_threads
           set context = %s, context_data_version = %s
         where id = %s
        """,
        [_json(context), data_version, thread_id],
    )
    return cur.rowcount > 0


def visible_messages(conn: Connection, thread_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        select id, turn_id, role, content, citations, feedback, created_at, seq
          from chat_messages
         where thread_id = %s
           and role in ('user', 'assistant')
           and tool_calls is null
         order by seq
        """,
        [thread_id],
    ).fetchall()
    return [_mapped(row) for row in rows]


def chart_results(conn: Connection, thread_id: str, *, turn_id: int | None = None) -> list[dict[str, Any]]:
    """Saved show_chart results in a thread, or in one turn of it, oldest first."""
    rows = conn.execute(
        """
        select result.turn_id, result.content
          from chat_messages result
         where result.thread_id = %(thread)s
           and result.role = 'tool'
           and (%(turn)s::bigint is null or result.turn_id = %(turn)s)
           and exists (
               select 1
                 from chat_messages asked,
                      jsonb_array_elements(
                          case when jsonb_typeof(asked.tool_calls) = 'array' then asked.tool_calls else '[]' end
                      ) as call
                where asked.thread_id = result.thread_id
                  and asked.turn_id = result.turn_id
                  and asked.role = 'assistant'
                  and call ->> 'name' = 'show_chart'
                  and call ->> 'id' = result.tool_call_id
           )
         order by result.seq
        """,
        {"thread": thread_id, "turn": turn_id},
    ).fetchall()
    return [_mapped(row) for row in rows]


def search_past_answers(
    conn: Connection,
    user_id: str,
    *,
    words: list[str],
    exclude_thread: str | None,
    days: int | None,
    limit: int,
) -> list[dict[str, Any]]:
    """A user's questions and answers from other threads. Best match first, or newest first without words.

    Any word can match, so "Isak transfer plan" still finds a chat that only names Isak. Only this user's
    threads are read, and those are pruned, so no text index is needed.
    """
    rows = conn.execute(
        """
        with mine as (
            select t.title, asked.content as question, answer.content as answer, asked.created_at as asked_at,
                   setweight(to_tsvector('english', coalesce(t.title, '')), 'A')
                   || setweight(to_tsvector('english', asked.content), 'A')
                   || setweight(to_tsvector('english', answer.content), 'B') as body
              from chat_threads t
              join chat_messages answer
                on answer.thread_id = t.id and answer.role = 'assistant' and answer.tool_calls is null
              join chat_messages asked
                on asked.thread_id = t.id and asked.role = 'user' and asked.turn_id = answer.turn_id
             where t.user_id = %(user)s
               and t.archived_at is null
               and (%(skip)s::uuid is null or t.id <> %(skip)s::uuid)
               and (%(days)s::int is null or asked.created_at > now() - make_interval(days => %(days)s::int))
        ), wanted as (
            select to_tsquery('english', %(query)s) as query
        )
        select title, question, answer, asked_at
          from mine, wanted
         where %(query)s = '' or body @@ query
         order by ts_rank(body, query) desc, asked_at desc
         limit %(limit)s
        """,
        {
            "user": user_id,
            "skip": exclude_thread,
            "days": days,
            # Letters and digits only, so nothing in a search can be read as query syntax.
            "query": " | ".join(word for word in words if word.isalnum()),
            "limit": limit,
        },
    ).fetchall()
    return [_mapped(row) for row in rows]


def latest_turn(conn: Connection, thread_id: str) -> dict[str, Any] | None:
    return _one(
        conn,
        "select id, status, error_code from chat_turns where thread_id = %s order by id desc limit 1",
        [thread_id],
    )


def turn_with_answer(conn: Connection, turn_id: int, user_id: str) -> dict[str, Any] | None:
    """A user's own turn, with its final answer if it has one."""
    turn = _one(
        conn,
        """
        select t.id, t.thread_id, t.status, t.error_code, t.repaired
          from chat_turns t join chat_threads c on c.id = t.thread_id
         where t.id = %s and t.user_id = %s and c.archived_at is null
        """,
        [turn_id, user_id],
    )
    if turn is None:
        return None
    answer = _final_answer(conn, turn_id) if turn["status"] in {"ok", "fallback"} else None
    return {**turn, "answer": answer, "grounding": _grounding(turn)}


def model_messages(conn: Connection, thread_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        select id, role, content, tool_call_id, tool_calls, seq, turn_id
          from chat_messages
         where thread_id = %s
         order by seq
        """,
        [thread_id],
    ).fetchall()
    return [_mapped(row) for row in rows]


def claim_turn(
    conn: Connection,
    *,
    user_id: str,
    thread_id: str,
    text: str,
    client_msg_id: str | None,
    client: str | None,
    prompt_version: str,
    rules_version: str | None,
    data_version: int | None,
    daily_cap: int | None,
    global_cap_usd: float | None,
    daily_cost_usd: float | None = None,
    running_cap: int | None = None,
    minute_cap: int | None = None,
    slots: int | None = None,
    queue_length: int = 0,
) -> dict[str, Any]:
    """Start a turn, replay a finished one, or refuse.

    The first retry of a failed turn with the same client_msg_id does not spend another
    daily turn. Later retries do. Every new run needs room under the global spend cap.
    The one-running index is the lock on a thread; a clash comes back as busy.

    With slots set, a started turn also takes an answer slot or a place in line. "active" in the
    result says which. Call sweep_dead_turns first, in its own transaction.
    """
    # Two questions sent at once from two tabs must not both see room for one.
    conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"fplbud:chat-user:{user_id}"])
    locked = _one(
        conn,
        """
        select id, title, title_generated from chat_threads
         where id = %s and user_id = %s and archived_at is null
           for update
        """,
        [thread_id, user_id],
    )
    if locked is None:
        return {"status": "missing"}

    existing = None
    if client_msg_id:
        existing = _one(
            conn,
            """
            select id, turn_id, created_at from chat_messages
             where thread_id = %s and client_msg_id = %s and role = 'user'
            """,
            [thread_id, client_msg_id],
        )
    if existing is not None and existing["turn_id"] is not None:
        prior = _one(conn, "select * from chat_turns where id = %s", [existing["turn_id"]])
        if prior is not None and prior["status"] == "running":
            return {"status": "busy"}
        answer = _final_answer(conn, int(existing["turn_id"]))
        if prior is not None and prior["status"] in {"ok", "fallback"} and answer is not None:
            return {
                "status": "replay",
                "turn_id": int(prior["id"]),
                "message_id": int(answer["id"]),
                "text": answer["content"],
                "citations": answer["citations"] or [],
                "grounding": _grounding(prior),
                "turns_left": turns_remaining(conn, user_id, daily_cap),
            }
        return _open_turn(
            conn,
            user_id=user_id,
            thread_id=thread_id,
            text=text,
            client_msg_id=None,
            client=client,
            prompt_version=prompt_version,
            rules_version=rules_version,
            data_version=data_version,
            daily_cap=daily_cap,
            global_cap_usd=global_cap_usd,
            user_message_id=int(existing["id"]),
            charge=not _free_retry(existing, prior),
            title_seed=None,
            name_thread=False,
            daily_cost_usd=daily_cost_usd,
            running_cap=running_cap,
            minute_cap=minute_cap,
            slots=slots,
            queue_length=queue_length,
        )

    return _open_turn(
        conn,
        user_id=user_id,
        thread_id=thread_id,
        text=text,
        client_msg_id=client_msg_id,
        client=client,
        prompt_version=prompt_version,
        rules_version=rules_version,
        data_version=data_version,
        daily_cap=daily_cap,
        global_cap_usd=global_cap_usd,
        user_message_id=None,
        charge=True,
        title_seed=text,
        name_thread=_untitled(locked, opening_user_text(conn, thread_id, user_id) or text),
        daily_cost_usd=daily_cost_usd,
        running_cap=running_cap,
        minute_cap=minute_cap,
        slots=slots,
        queue_length=queue_length,
    )


def record_blocked(
    conn: Connection,
    *,
    user_id: str,
    thread_id: str,
    text: str,
    client_msg_id: str | None,
    client: str | None,
    prompt_version: str,
    error_code: str,
) -> dict[str, Any] | None:
    """Store a rejected message without spending a daily turn."""
    locked = _one(
        conn,
        """
        select id from chat_threads
         where id = %s and user_id = %s and archived_at is null
           for update
        """,
        [thread_id, user_id],
    )
    if locked is None:
        return None
    conn.execute("savepoint blocked_msg")
    try:
        saved = _insert_blocked(
            conn,
            user_id=user_id,
            thread_id=thread_id,
            text=text,
            client_msg_id=client_msg_id,
            client=client,
            prompt_version=prompt_version,
            error_code=error_code,
        )
        conn.execute("release savepoint blocked_msg")
    except UniqueViolation:
        conn.execute("rollback to savepoint blocked_msg")
        return None
    return saved


def _insert_blocked(
    conn: Connection,
    *,
    user_id: str,
    thread_id: str,
    text: str,
    client_msg_id: str | None,
    client: str | None,
    prompt_version: str,
    error_code: str,
) -> dict[str, Any]:
    turn_id = _insert_turn(
        conn,
        thread_id=thread_id,
        user_id=user_id,
        prompt_version=prompt_version,
        rules_version=None,
        data_version=None,
        client=client,
        user_text_len=len(text),
        status="blocked",
        error_code=error_code,
    )
    message_id = _insert_message(
        conn,
        thread_id=thread_id,
        turn_id=turn_id,
        role="user",
        content=text,
        client_msg_id=client_msg_id,
    )
    conn.execute(
        """
        update chat_threads
           set message_count = message_count + 1,
               updated_at = now(),
               title = coalesce(title, left(%s, 60))
         where id = %s
        """,
        [text, thread_id],
    )
    return {"turn_id": turn_id, "message_id": message_id}


def append_messages(
    conn: Connection,
    thread_id: str,
    turn_id: int,
    rows: list[dict[str, Any]],
) -> list[int]:
    ids: list[int] = []
    for row in rows:
        ids.append(
            _insert_message(
                conn,
                thread_id=thread_id,
                turn_id=turn_id,
                role=str(row["role"]),
                content=str(row.get("content") or ""),
                tool_call_id=row.get("tool_call_id"),
                tool_calls=row.get("tool_calls"),
                citations=row.get("citations"),
            )
        )
    return ids


def save_round(conn: Connection, thread_id: str, turn_id: int, rows: list[dict[str, Any]]) -> bool:
    """Save one round of lookups, unless its turn is over or the round is already there.

    A slow save can still be running when its turn is closed, and the closing write saves that round itself.
    The lock on the turn makes one wait for the other, so a round is saved once and never after the answer.
    """
    turn = _one(conn, "select status from chat_turns where id = %s for update", [turn_id])
    if turn is None or turn["status"] != "running":
        return False
    saved = _one(
        conn,
        "select 1 as found from chat_messages where turn_id = %s and role = 'assistant' and tool_calls = %s::jsonb limit 1",
        [turn_id, _json(rows[0].get("tool_calls"))],
    )
    if saved is not None:
        return False
    append_messages(conn, thread_id, turn_id, rows)
    return True


def record_tool_call(
    conn: Connection,
    *,
    turn_id: int | None,
    round_no: int,
    name: str,
    args: dict[str, Any] | None,
    ok: bool,
    error_code: str | None,
    result_tokens: int | None,
    result: dict[str, Any] | None,
    duration_ms: int | None,
    user_id: str | None = None,
    thread_id: str | None = None,
    model: str | None = None,
    cached: bool = False,
) -> None:
    conn.execute(
        """
        insert into chat_tool_calls
          (turn_id, user_id, thread_id, model, round, name, args, ok, error_code,
           cached, result_tokens, result, duration_ms)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        [
            turn_id,
            user_id,
            thread_id,
            model,
            round_no,
            name,
            _json(args),
            ok,
            error_code,
            cached,
            result_tokens,
            _json(result),
            duration_ms,
        ],
    )


def complete_turn(
    conn: Connection,
    *,
    turn_id: int,
    thread_id: str,
    user_id: str,
    text: str,
    citations: list[dict[str, Any]] | None,
    status: str,
    model: str | None,
    rounds: int,
    tool_call_count: int,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    cost_usd: float | None,
    latency_ms: int | None,
    first_token_ms: int | None,
    grounding_flags: dict[str, Any] | None,
    repaired: bool,
    error_code: str | None,
    shared_budget: bool = True,
) -> int:
    message_id = _insert_message(
        conn,
        thread_id=thread_id,
        turn_id=turn_id,
        role="assistant",
        content=text,
        citations=citations,
    )
    conn.execute(
        """
        update chat_turns
           set status = %s, finished_at = now(), model = %s, rounds = %s,
               tool_call_count = %s, input_tokens = %s, output_tokens = %s,
               cached_tokens = %s, cost_usd = %s, latency_ms = %s, first_token_ms = %s,
               grounding_flags = %s, repaired = %s, error_code = %s
         where id = %s
        """,
        [
            status,
            model,
            rounds,
            tool_call_count,
            input_tokens,
            output_tokens,
            cached_tokens,
            cost_usd,
            latency_ms,
            first_token_ms,
            _json(grounding_flags),
            repaired,
            error_code,
            turn_id,
        ],
    )
    conn.execute(
        """
        update chat_threads
           set message_count = message_count + 1, updated_at = now()
         where id = %s
        """,
        [thread_id],
    )
    _add_usage(
        conn,
        user_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd or 0,
    )
    if shared_budget:
        _add_global(conn, cost_usd=cost_usd or 0, turns=1)
    _leave_slot(conn, turn_id)
    return message_id


def abandon_turn(
    conn: Connection,
    turn_id: int,
    *,
    user_id: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    cost_usd: float | None = None,
    shared_budget: bool = True,
) -> bool:
    cur = conn.execute(
        """
        update chat_turns
           set status = 'abandoned', finished_at = now(), error_code = 'abandoned',
               input_tokens = %s, output_tokens = %s, cached_tokens = %s, cost_usd = %s
         where id = %s and status = 'running'
        """,
        [input_tokens, output_tokens, cached_tokens, cost_usd, turn_id],
    )
    _leave_slot(conn, turn_id)
    if cur.rowcount < 1:
        return False
    _add_usage(
        conn,
        user_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd or 0,
    )
    if shared_budget:
        _add_global(conn, cost_usd=cost_usd or 0, turns=0)
    return True


def fail_turn(
    conn: Connection,
    turn_id: int,
    *,
    user_id: str,
    error_code: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float | None = None,
    shared_budget: bool = True,
) -> None:
    _leave_slot(conn, turn_id)
    conn.execute(
        """
        update chat_turns
           set status = 'error', finished_at = now(), error_code = %s,
               input_tokens = %s, output_tokens = %s, cost_usd = %s
         where id = %s and status = 'running'
        """,
        [error_code, input_tokens, output_tokens, cost_usd, turn_id],
    )
    _add_usage(
        conn,
        user_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd or 0,
    )
    if shared_budget:
        _add_global(conn, cost_usd=cost_usd or 0, turns=0)


def set_feedback(
    conn: Connection,
    message_id: int,
    user_id: str,
    value: int,
    reason: str | None,
) -> bool:
    cur = conn.execute(
        """
        update chat_messages as m
           set feedback = %s, feedback_reason = %s
          from chat_threads as t
         where m.id = %s and m.thread_id = t.id and t.user_id = %s
           and m.role = 'assistant'
        """,
        [value, reason, message_id, user_id],
    )
    return cur.rowcount > 0


def usage_today(conn: Connection, user_id: str) -> dict[str, Any]:
    row = _one(
        conn,
        """
        select turns, input_tokens, output_tokens, cost_usd
          from chat_usage
         where user_id = %s and day = current_date
        """,
        [user_id],
    )
    if row is None:
        return {
            "turns": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
        }
    row["cost_usd"] = float(row["cost_usd"])
    return row


def is_paid(conn: Connection, user_id: str) -> bool:
    row = conn.execute(
        """
        select 1 as paid from paid_accounts
         where user_id = %s and (paid_until is null or paid_until > now())
        """,
        [user_id],
    ).fetchone()
    return row is not None


def turns_remaining(conn: Connection, user_id: str, daily_cap: int | None) -> int | None:
    if daily_cap is None:
        return None
    used = int(usage_today(conn, user_id)["turns"])
    return max(0, daily_cap - used)


def global_spend(conn: Connection) -> float:
    row = _one(
        conn,
        "select cost_usd from chat_usage_global where day = current_date",
        [],
    )
    if row is None:
        return 0.0
    return float(row["cost_usd"])


def list_memory(conn: Connection, user_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        select key, value, confirmed_at
          from chat_memory
         where user_id = %s
         order by key
        """,
        [user_id],
    ).fetchall()
    return [_mapped(row) for row in rows]


def delete_memory(conn: Connection, user_id: str, key: str) -> bool:
    cur = conn.execute(
        "delete from chat_memory where user_id = %s and key = %s",
        [user_id, key],
    )
    return cur.rowcount > 0


def delete_all_memory(conn: Connection, user_id: str) -> int:
    cur = conn.execute("delete from chat_memory where user_id = %s", [user_id])
    return int(cur.rowcount)


def propose_memory(
    conn: Connection,
    *,
    user_id: str,
    thread_id: str,
    key: str,
    value: str,
) -> int | None:
    if key not in MEMORY_KEYS:
        return None
    clipped = value.strip()[:80]
    if not clipped:
        return None
    row = conn.execute(
        """
        insert into chat_memory_proposals (user_id, thread_id, key, value)
        values (%s, %s, %s, %s)
        returning id
        """,
        [user_id, thread_id, key, clipped],
    ).fetchone()
    return int(_mapped(row)["id"]) if row is not None else None


def confirm_proposal(conn: Connection, proposal_id: int, user_id: str) -> dict[str, Any] | None:
    row = _one(
        conn,
        """
        select id, key, value
          from chat_memory_proposals
         where id = %s and user_id = %s and status = 'pending'
           and created_at > now() - interval '1 day'
           for update
        """,
        [proposal_id, user_id],
    )
    if row is None or row["key"] not in MEMORY_KEYS:
        if row is not None:
            conn.execute(
                "update chat_memory_proposals set status = 'dismissed' where id = %s",
                [proposal_id],
            )
        return None
    conn.execute(
        """
        insert into chat_memory (user_id, key, value)
        values (%s, %s, %s)
        on conflict (user_id, key) do update
          set value = excluded.value, confirmed_at = now()
        """,
        [user_id, row["key"], row["value"]],
    )
    conn.execute(
        "update chat_memory_proposals set status = 'confirmed' where id = %s",
        [proposal_id],
    )
    return {"key": row["key"], "value": row["value"]}


def dismiss_proposal(conn: Connection, proposal_id: int, user_id: str) -> bool:
    cur = conn.execute(
        """
        update chat_memory_proposals
           set status = 'dismissed'
         where id = %s and user_id = %s and status = 'pending'
        """,
        [proposal_id, user_id],
    )
    return cur.rowcount > 0


def load_turn_trace(conn: Connection, turn_id: int) -> dict[str, Any] | None:
    turn = _one(conn, "select * from chat_turns where id = %s", [turn_id])
    if turn is None:
        return None
    messages = conn.execute(
        """
        select seq, role, content, tool_call_id, tool_calls, citations
          from chat_messages
         where turn_id = %s
         order by seq
        """,
        [turn_id],
    ).fetchall()
    tools = conn.execute(
        """
        select round, name, args, ok, error_code, cached, model, result_tokens, duration_ms, result
          from chat_tool_calls
         where turn_id = %s
         order by id
        """,
        [turn_id],
    ).fetchall()
    return {
        "turn": turn,
        "messages": [_mapped(row) for row in messages],
        "tool_calls": [_mapped(row) for row in tools],
    }


def latest_snapshot(conn: Connection, user_id: str) -> dict[str, Any] | None:
    return _one(
        conn,
        """
        select id, entry_id, event, season_id, picks, bank, team_value, free_transfers,
               selling_prices, chips_available, chips_used, active_chip, flags,
               overrides, content_hash, fetched_at
          from team_snapshots
         where created_by = %s
         order by fetched_at desc
         limit 1
        """,
        [user_id],
    )


def profile_for_chat(conn: Connection, user_id: str) -> dict[str, Any] | None:
    return _one(
        conn,
        """
        select display_name, fpl_team_name, fpl_entry_id, onboarded_at,
               max_hits, weights, default_horizon
          from public.profiles
         where id = %s
        """,
        [user_id],
    )


def prune_chat(
    conn: Connection,
    *,
    thread_days: int,
    trace_days: int,
    usage_days: int,
    proposal_days: int = 1,
) -> dict[str, int]:
    scrubbed = conn.execute(
        """
        update chat_tool_calls
           set args = null, result = null
         where turn_id in (
               select t.id
                 from chat_turns t
                 join chat_threads th on th.id = t.thread_id
                where th.updated_at < now() - (%s || ' days')::interval
         )
           and (args is not null or result is not null)
        """,
        [thread_days],
    )
    threads = conn.execute(
        """
        delete from chat_threads
         where updated_at < now() - (%s || ' days')::interval
        """,
        [thread_days],
    )
    traces = conn.execute(
        """
        update chat_tool_calls
           set result = null
         where result is not null
           and created_at < now() - (%s || ' days')::interval
        """,
        [trace_days],
    )
    usage = conn.execute(
        "delete from chat_usage where day < current_date - %s",
        [usage_days],
    )
    global_usage = conn.execute(
        "delete from chat_usage_global where day < current_date - %s",
        [usage_days],
    )
    proposals = conn.execute(
        """
        delete from chat_memory_proposals
         where created_at < now() - (%s || ' days')::interval
        """,
        [proposal_days],
    )
    return {
        "chat_threads": int(threads.rowcount),
        "chat_tool_calls": int(traces.rowcount),
        "chat_tool_calls_scrubbed": int(scrubbed.rowcount),
        "chat_usage": int(usage.rowcount),
        "chat_usage_global": int(global_usage.rowcount),
        "chat_memory_proposals": int(proposals.rowcount),
    }


def _open_turn(
    conn: Connection,
    *,
    user_id: str,
    thread_id: str,
    text: str,
    client_msg_id: str | None,
    client: str | None,
    prompt_version: str,
    rules_version: str | None,
    data_version: int | None,
    daily_cap: int | None,
    global_cap_usd: float | None,
    user_message_id: int | None,
    charge: bool,
    title_seed: str | None,
    name_thread: bool,
    daily_cost_usd: float | None,
    running_cap: int | None,
    minute_cap: int | None,
    slots: int | None,
    queue_length: int,
) -> dict[str, Any]:
    refused = _over_a_limit(
        conn,
        user_id=user_id,
        thread_id=thread_id,
        global_cap_usd=global_cap_usd,
        daily_cost_usd=daily_cost_usd,
        running_cap=running_cap,
        minute_cap=minute_cap,
    )
    if refused is not None:
        return refused
    place: int | None = 0
    conn.execute("savepoint claim_turn")
    try:
        if charge:
            consumed = _consume_turn(conn, user_id, daily_cap)
            if consumed is None:
                _release_claim(conn, rollback=True)
                return {
                    "status": "capped",
                    "scope": "user",
                    "turns_left": 0,
                }
            turns_left = None if daily_cap is None else max(0, daily_cap - consumed)
        else:
            turns_left = turns_remaining(conn, user_id, daily_cap)
        turn_id = _insert_turn(
            conn,
            thread_id=thread_id,
            user_id=user_id,
            prompt_version=prompt_version,
            rules_version=rules_version,
            data_version=data_version,
            client=client,
            user_text_len=len(text),
            status="running",
            error_code=None,
        )
        if slots is not None:
            place = _enter_line(conn, turn_id, charged=charge, slots=slots, queue_length=queue_length)
            if place is None:
                _release_claim(conn, rollback=True)
                return {"status": "full"}
        named = False
        if user_message_id is None:
            user_message_id = _insert_message(
                conn,
                thread_id=thread_id,
                turn_id=turn_id,
                role="user",
                content=text,
                client_msg_id=client_msg_id,
            )
            conn.execute(
                """
                update chat_threads
                   set message_count = message_count + 1,
                       updated_at = now(),
                       title = coalesce(title, left(%s, 60))
                 where id = %s
                """,
                [title_seed or text, thread_id],
            )
            named = name_thread
        else:
            conn.execute(
                "update chat_messages set turn_id = %s where id = %s",
                [turn_id, user_message_id],
            )
        conn.execute("release savepoint claim_turn")
    except UniqueViolation:
        conn.execute("rollback to savepoint claim_turn")
        return {"status": "busy"}
    return {
        "status": "start",
        "turn_id": turn_id,
        "user_message_id": user_message_id,
        "turns_left": turns_left,
        "charged": charge,
        "active": place == 0,
        "needs_title": named,
    }


def _over_a_limit(
    conn: Connection,
    *,
    user_id: str,
    thread_id: str,
    global_cap_usd: float | None,
    daily_cost_usd: float | None,
    running_cap: int | None,
    minute_cap: int | None,
) -> dict[str, Any] | None:
    # Read without a lock. A few turns in flight can carry the day slightly past a cap, but a lock
    # here would make every user's question wait for every other one.
    if global_cap_usd is not None and global_spend(conn) >= global_cap_usd:
        return {"status": "capped", "scope": "global", "turns_left": 0}
    if daily_cost_usd is not None and usage_today(conn, user_id)["cost_usd"] >= daily_cost_usd:
        return {"status": "capped", "scope": "cost", "turns_left": 0}
    if running_cap is None and minute_cap is None:
        return None
    row = conn.execute(
        """
        select count(*) filter (where status = 'running') as running,
               count(*) filter (where status = 'running' and thread_id = %s) as here,
               count(*) filter (where status not in ('blocked', 'capped')
                                  and started_at > now() - interval '1 minute') as lately
          from chat_turns
         where user_id = %s and started_at > now() - interval '1 hour'
        """,
        [thread_id, user_id],
    ).fetchone()
    counts = _mapped(row)
    if int(counts["here"]) > 0:
        return {"status": "busy"}
    if running_cap is not None and int(counts["running"]) >= running_cap:
        return {"status": "user_busy"}
    if minute_cap is not None and int(counts["lately"]) >= minute_cap:
        return {"status": "too_fast"}
    return None


def _free_retry(message: dict[str, Any], prior: dict[str, Any] | None) -> bool:
    """Whether this retry rides on the daily turn the message already paid for.

    A message and its first turn are inserted in one transaction, so their now() defaults are
    equal. A retry moves the message to a newer turn, so a mismatch means the free one is gone.
    A blocked message never paid, and one that never left the line was paid back.
    """
    if prior is None or prior["status"] in {"blocked", "capped"}:
        return False
    return bool(prior["started_at"] == message["created_at"])


def opening_user_text(conn: Connection, thread_id: str, user_id: str) -> str | None:
    """First user message. A title claim matches left(this, 60)."""
    row = _one(
        conn,
        """
        select m.content
          from chat_messages m
          join chat_threads t on t.id = m.thread_id
         where m.thread_id = %s
           and t.user_id = %s
           and m.role = 'user'
         order by m.seq
         limit 1
        """,
        [thread_id, user_id],
    )
    if row is None:
        return None
    content = row.get("content")
    return content if isinstance(content, str) and content else None


def claim_thread_title(conn: Connection, thread_id: str, user_id: str, source: str) -> bool:
    """Take the one title slot while the thread still shows the truncated first message."""
    row = conn.execute(
        """
        update chat_threads
           set title_generated = true
         where id = %s
           and user_id = %s
           and title_generated = false
           and title = left(%s, 60)
        returning id
        """,
        [thread_id, user_id, source],
    ).fetchone()
    return row is not None


def release_thread_title(conn: Connection, thread_id: str, user_id: str) -> None:
    """Give the title slot back when generation did not produce a usable title."""
    conn.execute(
        """
        update chat_threads
           set title_generated = false
         where id = %s and user_id = %s and title_generated = true
        """,
        [thread_id, user_id],
    )


def set_generated_title(conn: Connection, thread_id: str, user_id: str, title: str) -> None:
    conn.execute(
        """
        update chat_threads
           set title = %s
         where id = %s and user_id = %s and title_generated = true
        """,
        [title, thread_id, user_id],
    )


def try_title_cap(conn: Connection, cap: int) -> bool:
    """Reserve one daily title call. A full day leaves the counter unchanged."""
    row = conn.execute(
        """
        insert into llm_title_usage (day, calls) values (current_date, 1)
        on conflict (day) do update
          set calls = llm_title_usage.calls + 1
          where llm_title_usage.calls < %s
        returning calls
        """,
        [cap],
    ).fetchone()
    return row is not None


def _untitled(locked: dict[str, Any], opening: str) -> bool:
    if bool(locked.get("title_generated")):
        return False
    title = locked.get("title")
    if title is None:
        return True
    return title == opening[:60]


def _release_claim(conn: Connection, *, rollback: bool) -> None:
    if rollback:
        conn.execute("rollback to savepoint claim_turn")
    conn.execute("release savepoint claim_turn")


def _consume_turn(conn: Connection, user_id: str, daily_cap: int | None) -> int | None:
    if daily_cap is not None and daily_cap <= 0:
        return None
    row = conn.execute(
        """
        insert into chat_usage (user_id, day, turns)
        values (%s, current_date, 1)
        on conflict (user_id, day) do update
          set turns = chat_usage.turns + 1
          where %s::int is null or chat_usage.turns < %s
        returning turns
        """,
        [user_id, daily_cap, daily_cap],
    ).fetchone()
    if row is None:
        return None
    return int(_mapped(row)["turns"])


def _add_usage(
    conn: Connection,
    user_id: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
) -> None:
    conn.execute(
        """
        insert into chat_usage (user_id, day, input_tokens, output_tokens, cost_usd)
        values (%s, current_date, %s, %s, %s)
        on conflict (user_id, day) do update
          set input_tokens = chat_usage.input_tokens + excluded.input_tokens,
              output_tokens = chat_usage.output_tokens + excluded.output_tokens,
              cost_usd = chat_usage.cost_usd + excluded.cost_usd
        """,
        [user_id, input_tokens, output_tokens, cost_usd],
    )


def sweep_dead_turns(conn: Connection) -> None:
    """Free the slots of servers that died, and close the turns they were running.

    A question that was still in line never ran, so it is given back. Rows another transaction holds
    are skipped: that turn is finishing right now. Commit straight after: the locks taken here must
    not be held while waiting for any other.
    """
    conn.execute(
        """
        with dead as (
          select t.id, t.user_id, t.started_at::date as day, s.active, s.charged
            from chat_turns t join chat_slots s on s.turn_id = t.id
           where s.expires_at < clock_timestamp()
             for update of t, s skip locked
        ), freed as (
          delete from chat_slots where turn_id in (select id from dead)
        ), closed as (
          update chat_turns t
             set finished_at = now(),
                 status = case when d.active then 'abandoned' else 'capped' end,
                 error_code = case when d.active then 'abandoned' else 'BUSY' end
            from dead d
           where t.id = d.id and t.status = 'running'
          returning t.id
        ), owed as (
          select user_id, day, count(*) as n
            from dead
           where charged and not active and id in (select id from closed)
           group by user_id, day
        )
        update chat_usage u set turns = greatest(u.turns - owed.n, 0)
          from owed where u.user_id = owed.user_id and u.day = owed.day
        """
    )
    conn.execute(
        """
        update chat_turns
           set status = 'abandoned', finished_at = now(), error_code = 'abandoned'
         where id in (
           select t.id from chat_turns t
            where t.status = 'running' and t.started_at < now() - make_interval(secs => %s)
              and not exists (select 1 from chat_slots s where s.turn_id = t.id)
              for update skip locked)
        """,
        [STALE_RUNNING_SECONDS],
    )


def _enter_line(conn: Connection, turn_id: int, *, charged: bool, slots: int, queue_length: int) -> int | None:
    """Join the line. Returns the place, 0 for a slot straight away, None when the line is full."""
    conn.execute(
        """
        insert into chat_slots (turn_id, charged, expires_at)
        values (%s, %s, clock_timestamp() + make_interval(secs => %s))
        """,
        [turn_id, charged, QUEUE_LEASE_SECONDS],
    )
    place = take_slot(conn, turn_id, slots=slots)
    if place is None or place > queue_length:
        return None
    return place


def take_slot(conn: Connection, turn_id: int, *, slots: int) -> int | None:
    """Take a free slot if it is this turn's go. Returns 0 when it has one, else the place in line.

    First come, first served across every server. None means the place lapsed. The lock lasts until
    the caller commits, so commit straight after.
    """
    conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", [_SLOT_LOCK])
    row = conn.execute(
        """
        select (select active from chat_slots where turn_id = %(turn)s) as mine,
               count(*) filter (where active) as busy,
               count(*) filter (where not active and turn_id < %(turn)s) as ahead
          from chat_slots
         where expires_at >= clock_timestamp()
        """,
        {"turn": turn_id},
    ).fetchone()
    found = _mapped(row)
    if found["mine"] is None:
        return None
    free = max(0, slots - int(found["busy"]))
    ahead = int(found["ahead"])
    active = bool(found["mine"]) or ahead < free
    conn.execute(
        """
        update chat_slots
           set active = %s, expires_at = clock_timestamp() + make_interval(secs => %s)
         where turn_id = %s
        """,
        [active, SLOT_LEASE_SECONDS if active else QUEUE_LEASE_SECONDS, turn_id],
    )
    return 0 if active else ahead - free + 1


def renew_slot(conn: Connection, turn_id: int) -> bool:
    cur = conn.execute(
        """
        update chat_slots set expires_at = clock_timestamp() + make_interval(secs => %s)
         where turn_id = %s
        """,
        [SLOT_LEASE_SECONDS, turn_id],
    )
    return cur.rowcount > 0


def release_slot(conn: Connection, user_id: str, *, turn_id: int | None, client_msg_id: str | None) -> bool:
    """Take the slot from a user's running answer. The server running it stops when it notices."""
    cur = conn.execute(
        """
        delete from chat_slots s
         using chat_turns t
         where s.turn_id = t.id and t.user_id = %s and t.status = 'running'
           and (t.id = %s or t.id = (
             select m.turn_id from chat_messages m
              where m.thread_id = t.thread_id and m.turn_id = t.id and m.client_msg_id = %s))
        """,
        [user_id, turn_id, client_msg_id],
    )
    return cur.rowcount > 0


def _leave_slot(conn: Connection, turn_id: int) -> None:
    conn.execute("delete from chat_slots where turn_id = %s", [turn_id])


def refund_turn(conn: Connection, turn_id: int, *, user_id: str, charged: bool, error_code: str) -> bool:
    """Close a turn that never got to run, and give its daily question back."""
    row = conn.execute(
        """
        update chat_turns
           set status = 'capped', finished_at = now(), error_code = %s
         where id = %s and status in ('running', 'abandoned')
        returning started_at::date as day
        """,
        [error_code, turn_id],
    ).fetchone()
    _leave_slot(conn, turn_id)
    if row is None:
        return False
    if charged:
        conn.execute(
            "update chat_usage set turns = greatest(turns - 1, 0) where user_id = %s and day = %s",
            [user_id, _mapped(row)["day"]],
        )
    return True


def _add_global(conn: Connection, *, cost_usd: float, turns: int) -> None:
    conn.execute(
        """
        insert into chat_usage_global (day, turns, cost_usd)
        values (current_date, %s, %s)
        on conflict (day) do update
          set turns = chat_usage_global.turns + excluded.turns,
              cost_usd = chat_usage_global.cost_usd + excluded.cost_usd
        """,
        [turns, cost_usd],
    )


def _insert_turn(
    conn: Connection,
    *,
    thread_id: str,
    user_id: str,
    prompt_version: str,
    rules_version: str | None,
    data_version: int | None,
    client: str | None,
    user_text_len: int,
    status: str,
    error_code: str | None,
) -> int:
    row = conn.execute(
        """
        insert into chat_turns
          (thread_id, user_id, status, prompt_version, rules_version, data_version,
           client, user_text_len, error_code, finished_at)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                case when %s = 'running' then null else now() end)
        returning id
        """,
        [
            thread_id,
            user_id,
            status,
            prompt_version,
            rules_version,
            data_version,
            client,
            user_text_len,
            error_code,
            status,
        ],
    ).fetchone()
    return int(_mapped(row)["id"])


def _insert_message(
    conn: Connection,
    *,
    thread_id: str,
    turn_id: int | None,
    role: str,
    content: str,
    tool_call_id: str | None = None,
    tool_calls: Any = None,
    citations: Any = None,
    client_msg_id: str | None = None,
) -> int:
    row = conn.execute(
        """
        insert into chat_messages
          (thread_id, turn_id, seq, role, content, tool_call_id, tool_calls, citations, client_msg_id)
        values (
          %s, %s,
          coalesce((select max(seq) from chat_messages where thread_id = %s), 0) + 1,
          %s, %s, %s, %s, %s, %s
        )
        returning id
        """,
        [
            thread_id,
            turn_id,
            thread_id,
            role,
            content,
            tool_call_id,
            _json(tool_calls),
            _json(citations),
            client_msg_id,
        ],
    ).fetchone()
    return int(_mapped(row)["id"])


def _final_answer(conn: Connection, turn_id: int) -> dict[str, Any] | None:
    return _one(
        conn,
        """
        select id, content, citations
          from chat_messages
         where turn_id = %s and role = 'assistant' and tool_calls is null
         order by seq desc
         limit 1
        """,
        [turn_id],
    )


def _grounding(turn: dict[str, Any]) -> str:
    if turn["status"] == "fallback":
        return "fallback"
    if turn["repaired"]:
        return "repaired"
    return "ok"


def thread_id_str(row: dict[str, Any]) -> str:
    return _sid(row["id"])
