# Saved on profiles and agent runs. Projections stopped reading these when they became expected points.
DEFAULT_WEIGHTS: dict[str, float] = {
    "form": 0.30,
    "fixture": 0.25,
    "home": 0.10,
    "xgi": 0.35,
    "value": 0.15,
    "minutes": 0.15,
    "trend": 0.0,
}

OPTIONAL_METRICS = ("value", "minutes", "trend")
DEFAULT_METRICS = ("form", "fixture", "home", "xgi")
ALL_METRICS = DEFAULT_METRICS + OPTIONAL_METRICS

OPTIONAL_METRIC_ON_WEIGHT = 0.15

POSITION_IDS = {"GKP": 1, "DEF": 2, "MID": 3, "FWD": 4}

# FPL caps saved free transfers at 5. A week that starts on 5 and rolls gains nothing:
# next week is still 5, so the unused transfer is simply lost.
MAX_FREE_TRANSFERS = 5
# Each half of the season has its own set of chips. This is the first gameweek of the second half.
SECOND_HALF_START = 20
POSITION_SHORT = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}

SQUAD_SELECT = {1: 2, 2: 5, 3: 5, 4: 3}
SQUAD_MIN_PLAY = {1: 1, 2: 3, 3: 2, 4: 1}
SQUAD_MAX_PLAY = {1: 1, 2: 5, 3: 5, 4: 3}

GOAL_POINTS = {1: 10, 2: 6, 3: 5, 4: 4}

# Each starter is placed on 0–10 between these percentiles of players who have a fixture.
# 0 is an ordinary starter (25th). 10 is a premium starter (98th). The squad score is the mean of the 11.
SQUAD_SCORE_LOW_PERCENTILE = 25.0
SQUAD_SCORE_HIGH_PERCENTILE = 98.0

FORM_EWMA_ALPHA = 0.5
MINUTES_EWMA_ALPHA = 0.4
START_POINTS_FLOOR = 0.35
XGI_MINUTES_PRIOR = 270
TREND_DEADLINE_HOURS_FLOOR = 1.0
TEAM_FORM_MATCHES = 6
TEAM_FORM_PRIOR_MATCHES = 3
FIXTURE_FORM_WEIGHT = 0.5

ENTRY_CACHE_TTL_SECONDS = 300
ENTRY_CACHE_PRUNE_SECONDS = 600
MATCH_STATS_RETENTION_ROUNDS = 8
METRIC_FORWARD_GWS = 6
DAILY_SNAPSHOT_RETENTION_DAYS = 8
AGENT_RUN_KEEP_HOURS = 24
LOG_RETENTION_DAYS = 14
# Chat is on for every signed-in user unless CHAT_ALLOWED_USER_IDS narrows it.
# The model id is the OpenRouter tool-calling model. The API key stays in the environment.
CHAT_ENABLED = True
CHAT_MODEL = "openai/gpt-6-luna"
CHAT_THREAD_RETENTION_DAYS = 90
CHAT_TRACE_RETENTION_DAYS = 14
CHAT_USAGE_RETENTION_DAYS = 35
CHAT_PROPOSAL_RETENTION_DAYS = 1
PREFILTER_PER_POSITION = 40

DC_THRESHOLD = {2: 10, 3: 12, 4: 12}
TEMPLATE_OWNERSHIP = 20.0
DIFFERENTIAL_OWNERSHIP = 10.0
INSIGHTS_MIN_MINUTES = 180
STATS_TOP_N = 10
PRICE_PRESSURE_CAVEAT = (
    "Price pressure is an estimate. FPL does not publish the price-change algorithm."
)

METRIC_LABELS: dict[str, str] = {
    "form": "Form",
    "fixture": "Fixture difficulty",
    "home": "Home/away",
    "xgi": "Expected stats",
    "value": "Value for money",
    "minutes": "Minutes security",
    "trend": "Price/ownership trend",
}

METRIC_DESCRIPTIONS: dict[str, str] = {
    "form": "Recent points blended with FPL's own form rating.",
    "fixture": "How easy the next fixtures look, from the FDR and the opponent's recent form.",
    "home": "Share of upcoming fixtures played at home.",
    "xgi": "Expected goals and assists, shrunk toward the position mean.",
    "value": "Points per million of price.",
    "minutes": "How often the player has started lately, and how much of the match they play.",
    "trend": "Transfer momentum and recent price movement.",
}
