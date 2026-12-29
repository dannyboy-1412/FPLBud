"""Read-only tools. Identity comes from ToolContext, never from the model."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from api.chat.tools.analysis import analyse_player
from api.chat.tools.captain import get_captain_options
from api.chat.tools.chart import show_chart
from api.chat.tools.common import limit_queries
from api.chat.tools.compare import compare_players
from api.chat.tools.draft import draft_full_squad
from api.chat.tools.fixtures import get_fixtures
from api.chat.tools.gameweek import get_gameweek_context
from api.chat.tools.head_to_head import get_head_to_head
from api.chat.tools.insights import get_insights
from api.chat.tools.leaders import rank_players
from api.chat.tools.lineup import get_best_lineup
from api.chat.tools.link import read_link
from api.chat.tools.live import get_live_gameweek
from api.chat.tools.market import get_market_movers
from api.chat.tools.my_team import get_my_team
from api.chat.tools.news import search_news
from api.chat.tools.past_chats import search_past_chats
from api.chat.tools.past_squad import get_my_past_squad
from api.chat.tools.player import get_player
from api.chat.tools.preference import save_preference
from api.chat.tools.record import get_player_record
from api.chat.tools.resolve import resolve_players
from api.chat.tools.review import review_my_squad
from api.chat.tools.rules import explain_topic
from api.chat.tools.scout import scout_my_squad, scout_targets
from api.chat.tools.search import search_players
from api.chat.tools.season import get_my_season
from api.chat.tools.team_results import get_team_results
from api.chat.tools.team_stats import analyse_matchup, get_team_stats
from api.chat.tools.transfers import evaluate_transfers
from fplcore.chat.calc import calculate
from fplcore.chat.registry import BoundTool, ToolRegistry
from fplcore.chat.skills import load_skill
from fplcore.db import chat_repo
from fplcore.settings import Settings

ConnFactory = Callable[[], Any]


def tool_set() -> list[BoundTool]:
    return [
        scout_my_squad,
        scout_targets,
        draft_full_squad,
        get_gameweek_context,
        get_my_team,
        search_players,
        get_player,
        compare_players,
        get_fixtures,
        get_market_movers,
        get_insights,
        explain_topic,
        evaluate_transfers,
        save_preference,
        resolve_players,
        get_captain_options,
        get_best_lineup,
        review_my_squad,
        get_player_record,
        get_team_results,
        analyse_player,
        get_head_to_head,
        analyse_matchup,
        get_team_stats,
        rank_players,
        load_skill,
        calculate,
        search_news,
        get_live_gameweek,
        get_my_season,
        get_my_past_squad,
        read_link,
        search_past_chats,
        show_chart,
    ]


def build_registry(
    open_conn: ConnFactory,
    settings: Settings,
    *,
    db_slots: int,
) -> ToolRegistry:
    tools = [
        tool
        for tool in tool_set()
        if settings.chat_web_search_enabled or tool.name not in {search_news.name, read_link.name}
    ]
    return ToolRegistry(
        tools,
        open_conn=_with_time_limit(open_conn),
        db_slots=db_slots,
        result_soft_cap=settings.chat_tool_result_token_cap,
        result_hard_cap=max(settings.chat_tool_result_token_cap * 2, 3000),
        record_span=_span(settings),
    )


def _with_time_limit(open_conn: ConnFactory) -> ConnFactory:
    @contextmanager
    def limited() -> Any:
        with open_conn() as conn:
            # The registry stops waiting for a slow lookup but cannot stop its thread. This ends the
            # query too, so the connection comes back.
            limit_queries(conn)
            yield conn

    return limited


def _span(settings: Settings) -> Callable[[Any, dict[str, Any]], None]:
    def record(conn: Any, payload: dict[str, Any]) -> None:
        result = payload.get("result") if settings.chat_store_tool_results else None
        chat_repo.record_tool_call(
            conn,
            turn_id=int(payload["turn_id"]),
            user_id=payload.get("user_id"),
            thread_id=payload.get("thread_id"),
            model=payload.get("model"),
            round_no=int(payload["round"]),
            name=str(payload["name"]),
            args=payload.get("args"),
            ok=bool(payload["ok"]),
            error_code=payload.get("error_code"),
            cached=bool(payload.get("cached", False)),
            result_tokens=payload.get("result_tokens"),
            result=result if isinstance(result, dict) else None,
            duration_ms=payload.get("duration_ms"),
        )

    return record
