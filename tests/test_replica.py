import argparse
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from investigate import NotConnected, Place, log_query, parse_since, span_tree  # noqa: E402
from replica_copy import (  # noqa: E402
    NotLocal,
    assert_local,
    assert_remote,
    copy_production,
    select_list,
)

LOCAL = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
PROD = "postgresql://postgres.ref:secret@aws-0-region.pooler.supabase.com:5432/postgres"


def test_only_a_database_on_this_machine_can_be_overwritten() -> None:
    assert_local(LOCAL)
    with pytest.raises(NotLocal, match="supabase.com"):
        assert_local(PROD)


def test_production_cannot_be_the_target_and_the_replica_cannot_be_the_source() -> None:
    with pytest.raises(NotLocal):
        copy_production(PROD, PROD, super_emails=[])
    with pytest.raises(NotLocal):
        assert_remote(LOCAL)


def test_names_and_emails_are_masked_in_the_query_itself() -> None:
    text = select_list("public", "profiles", ["id", "display_name", "avatar_url"]).as_string(None)
    assert '"display_name"' not in text and '"avatar_url"' not in text
    assert "regexp_replace" in select_list("fpl", "chat_messages", ["content"]).as_string(None)


def test_a_renamed_column_stops_the_copy_instead_of_going_unmasked() -> None:
    with pytest.raises(RuntimeError, match="display_name"):
        select_list("public", "profiles", ["id", "full_name", "avatar_url"])


def test_since_reads_minutes_hours_and_days() -> None:
    assert abs(parse_since("6h") - (datetime.now(UTC) - timedelta(hours=6))) < timedelta(seconds=5)
    with pytest.raises(argparse.ArgumentTypeError):
        parse_since("yesterday")


def test_search_text_is_escaped_in_the_log_query() -> None:
    query = log_query('a"} | drop (x', "id-1", errors=False)
    assert query == '{service_name=~"fplbud-.*"} |~ "(?i)a\\"\\\\}\\\\ \\\\|\\\\ drop\\\\ \\\\(x" | user_id="id-1"'


def test_spans_are_shown_under_their_parents_with_the_failure() -> None:
    page = {"spanId": "a", "name": "GET /chat", "service": "fplbud-web"}
    query = {"spanId": "b", "parentSpanId": "a", "name": "SELECT", "service": "fplbud-api"}
    page |= {"startTimeUnixNano": "1000000", "endTimeUnixNano": "9000000"}
    query |= {"startTimeUnixNano": "3000000", "endTimeUnixNano": "4000000"}
    query["status"] = {"code": "STATUS_CODE_ERROR", "message": "no such column"}
    first, second = span_tree([query, page])
    assert "web: GET /chat" in first
    assert "  api: SELECT" in second and "FAILED no such column" in second


def test_a_store_that_does_not_exist_is_not_reported_as_nothing_found(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(url: str, **_: object) -> httpx.Response:
        if url.endswith("/api/datasources"):
            return httpx.Response(200, json=[{"uid": "their-logs", "type": "loki"}, {"uid": "m", "type": "prometheus"}])
        if "/uid/wrong/" in url:
            return httpx.Response(404, json={"message": "Unable to find datasource", "traceID": ""})
        return httpx.Response(404)

    monkeypatch.setattr(httpx, "get", answer)
    place = Place("production", "", "", "https://stack.example", "token", "wrong", "traces")
    with pytest.raises(NotConnected, match="no store called wrong. It has: their-logs$"):
        place.grafana(place.loki, "loki/api/v1/query_range", {})
    assert place.grafana(place.tempo, "api/traces/abc", {}).status_code == 404
