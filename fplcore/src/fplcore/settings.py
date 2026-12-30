from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from fplcore.constants import CHAT_MODEL


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".env").exists() or (
            (parent / "pyproject.toml").exists() and (parent / "fplcore").is_dir() and (parent / "api").is_dir()
        ):
            return parent
    return Path.cwd()


_ROOT = _repo_root()


def split_origins(value: str) -> list[str]:
    return [item.strip().rstrip("/") for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    next_public_site_url: str = "http://localhost:3000"
    next_public_api_url: str = "http://localhost:8000"

    next_public_supabase_url: str = ""
    next_public_supabase_anon_key: str = ""
    supabase_service_role_key: str = ""
    supabase_jwt_secret: str = ""
    database_url: str = ""
    db_pool_min_size: int = 1
    db_pool_max_size: int = 8

    fpl_api_base_url: str = "https://fantasy.premierleague.com/api"
    fpl_request_timeout_seconds: float = 15
    fpl_max_requests_per_second: float = 3
    archive_base_url: str = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data"
    archive_seasons: int = 4

    internal_api_secret: str = ""
    agent_poll_interval_seconds: float = 5
    agent_job_timeout_seconds: float = 300
    agent_max_attempts: int = 3
    agent_tracking_window_days: int = 30

    llm_provider: str = "openrouter"
    llm_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("LLM_API_KEY", "OPENROUTER_API_KEY"),
    )
    llm_model: str = ""
    llm_title_model: str = ""
    llm_title_daily_cap: int = 50
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_timeout_seconds: float = 10
    llm_daily_call_cap: int = 200

    sentry_dsn: str = ""
    # Where logs and traces go. Empty keeps logs on stdout and sends no traces.
    otel_exporter_otlp_endpoint: str = ""
    otel_exporter_otlp_headers: str = ""
    # The commit that is running. Render and GitHub Actions set theirs.
    release: str = Field(
        default="dev",
        validation_alias=AliasChoices("RELEASE", "RENDER_GIT_COMMIT", "GITHUB_SHA"),
    )

    guest_rate_limit_per_minute: int = 10
    user_rate_limit_per_minute: int = 30
    agent_rerun_limit_per_hour: int = 6

    chat_llm_fallback_model: str = ""
    chat_llm_base_url: str = ""
    chat_llm_api_key: str = ""
    chat_price_input_per_mtok: float | None = None
    chat_price_output_per_mtok: float | None = None
    chat_price_cached_per_mtok: float | None = None
    chat_max_tool_rounds: int = 10
    chat_max_tool_calls: int = 24
    # After this the turn starts no new lookups and answers with what it has.
    chat_turn_timeout_seconds: float = 180
    # After this the turn ends whatever is still running and sends its best answer. With the queue
    # wait on top it must stay under the web route's maxDuration (300).
    chat_turn_hard_stop_seconds: float = 240
    # Longest silence on the model connection before the call counts as dead.
    chat_model_silence_seconds: float = 60
    chat_max_output_tokens: int = 9000
    chat_turn_input_token_cap: int = 400_000
    chat_max_input_chars: int = 1500
    chat_history_token_budget: int = 16_000
    chat_tool_result_token_cap: int = 3000
    # Reasoning effort for the chat model: none, minimal, low, medium or high. Blank sends none
    # and leaves the provider default. The model's reasoning is carried across tool rounds.
    chat_reasoning_effort: str = "medium"
    # The provider's queue for the chat model. default is the standard queue. priority is the same model, faster,
    # at a higher token price, and falls back to the standard queue when it is full. Blank sends nothing.
    chat_service_tier: str = "default"
    # search_news: a web search sub-call for team news newer than the FPL flags.
    chat_web_search_enabled: bool = True
    # A search about one player or club is shared between users for this long.
    chat_news_cache_minutes: int = 30
    # Answers running at once, counted in the database across every API server.
    chat_max_concurrent_turns: int = 12
    # When every slot is taken a question waits in line this long. Past the line length it is refused.
    chat_queue_seconds: float = 30
    # An answer takes about a minute, so a longer line would mostly be waiting to be refused.
    chat_queue_length: int = 12
    # Daily question limits by plan. Super users have none.
    chat_free_turns_per_day: int = 10
    chat_paid_turns_per_day: int = 100
    # Answers one account may have running at once, over all its threads.
    chat_free_running_turns: int = 1
    chat_paid_running_turns: int = 2
    # What one account's questions may cost per day.
    chat_free_daily_cost_usd: float = 0.30
    chat_paid_daily_cost_usd: float = 3.0
    chat_user_turns_per_minute: int = 4
    # Emergency brake over all free and paid accounts. Super users neither count towards it nor stop at it.
    chat_global_daily_cost_usd: float = 20.0
    chat_guest_enabled: bool = False
    chat_retention_days: int = 90
    chat_trace_retention_days: int = 14
    chat_store_tool_results: bool = True
    chat_allowed_user_ids: str = ""
    chat_admin_user_ids: str = ""
    # Comma-separated sign-in emails that skip every per-account usage limit.
    super_user_emails: str = ""

    cors_allowed_origins: str = "http://localhost:3000,https://fplbud.vercel.app"

    @field_validator(
        "chat_price_input_per_mtok",
        "chat_price_output_per_mtok",
        "chat_price_cached_per_mtok",
        mode="before",
    )
    @classmethod
    def blank_price_is_unset(cls, value: object) -> object:
        if value is None or value == "":
            return None
        return value

    @field_validator("fpl_api_base_url")
    @classmethod
    def strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def supabase_url(self) -> str:
        return self.next_public_supabase_url.rstrip("/").removesuffix("/rest/v1")

    @property
    def cors_origins(self) -> list[str]:
        return split_origins(self.cors_allowed_origins)

    @property
    def resolved_chat_model(self) -> str:
        return CHAT_MODEL

    @property
    def resolved_title_model(self) -> str:
        return self.llm_title_model or self.llm_model

    @property
    def resolved_chat_api_key(self) -> str:
        return self.chat_llm_api_key or self.llm_api_key

    @property
    def resolved_chat_base_url(self) -> str:
        return (self.chat_llm_base_url or self.llm_base_url).rstrip("/")

    @property
    def chat_allowed_ids(self) -> set[str]:
        return {item.strip() for item in self.chat_allowed_user_ids.split(",") if item.strip()}

    @property
    def chat_admin_ids(self) -> set[str]:
        return {item.strip() for item in self.chat_admin_user_ids.split(",") if item.strip()}

    def is_super_user(self, email: object) -> bool:
        if not isinstance(email, str) or not email.strip():
            return False
        allowed = {item.strip().casefold() for item in self.super_user_emails.split(",") if item.strip()}
        return email.strip().casefold() in allowed


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
