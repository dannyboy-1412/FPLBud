const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export class TeamNotFoundError extends Error {
  readonly code = "TEAM_NOT_FOUND" as const;
  constructor(public entryId: number) {
    super("team not found");
    this.name = "TeamNotFoundError";
  }
}

export function isTeamNotFound(err: unknown): boolean {
  if (err instanceof TeamNotFoundError) return true;
  if (err instanceof ApiError && err.status === 404) return true;
  return (
    typeof err === "object" &&
    err !== null &&
    "code" in err &&
    (err as { code: unknown }).code === "TEAM_NOT_FOUND"
  );
}

const TRANSIENT_STATUS = new Set([502, 503, 504]);

function isFetchFailure(err: unknown): boolean {
  if (!(err instanceof Error)) return false;
  if (err.name === "AbortError" || err.name === "TimeoutError") return false;
  if (err.message === "fetch failed" || err.message === "Failed to fetch") return true;
  const cause = err.cause;
  if (cause instanceof Error && isFetchFailure(cause)) return true;
  if (typeof cause === "object" && cause !== null && "code" in cause) {
    const code = String((cause as { code: unknown }).code);
    return code === "ECONNREFUSED" || code === "ECONNRESET" || code === "ETIMEDOUT" || code === "ENOTFOUND" || code === "EAI_AGAIN";
  }
  if (typeof cause === "object" && cause !== null && "errors" in cause && Array.isArray((cause as { errors: unknown }).errors)) {
    return (cause as { errors: unknown[] }).errors.some(isFetchFailure);
  }
  return false;
}

/** True when the API host is asleep, restarting, or unreachable. */
export function isTransientApiError(err: unknown): boolean {
  if (err instanceof ApiError && TRANSIENT_STATUS.has(err.status)) return true;
  return isFetchFailure(err);
}

function wait(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function api<T>(
  path: string,
  init: RequestInit & { token?: string | null } = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (init.token) {
    headers.set("Authorization", `Bearer ${init.token}`);
  }
  const method = (init.method ?? "GET").toUpperCase();
  const retryable = method === "GET" || method === "HEAD";
  const attempts = retryable ? 3 : 1;
  let response: Response | null = null;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      response = await fetch(`${API_URL}${path}`, { ...init, headers });
    } catch (err) {
      if (!retryable || attempt === attempts - 1 || !isFetchFailure(err)) throw err;
      await wait(400 * (attempt + 1));
      continue;
    }
    if (!retryable || !TRANSIENT_STATUS.has(response.status) || attempt === attempts - 1) break;
    await response.body?.cancel();
    await wait(400 * (attempt + 1));
  }
  if (!response) throw new TypeError("fetch failed");
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = body.detail ?? JSON.stringify(body);
    } catch {
      /* ignore */
    }
    if (response.status === 429) {
      throw new ApiError(429, "Easy, gaffer. Too many requests. Try again in a minute.");
    }
    throw new ApiError(response.status, typeof detail === "string" ? detail : "request failed");
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export type Weights = {
  form: number;
  fixture: number;
  home: number;
  xgi: number;
  value: number;
  minutes: number;
  trend: number;
};

export type Flag = {
  element: number;
  web_name?: string;
  status: string;
  chance_of_playing_next_round: number | null;
  news: string;
};

export type ChipTip = {
  chip: string;
  recommend: string;
  reason_codes: string[];
  expires_soon?: boolean;
  stop_event?: number;
};

export type Transfer = {
  out: number;
  in: number;
  out_name: string;
  in_name: string;
  cost_delta: number;
  metric_deltas?: Record<string, number>;
};

export type HorizonPlan = {
  horizon: number;
  transfers: Transfer[];
  hits: number;
  roll_alternative?: unknown;
  fewer_alternative?: unknown;
  xi: Array<Record<string, unknown>>;
  bench: Array<Record<string, unknown>>;
  captain: Record<string, unknown>;
  vice: Record<string, unknown>;
  chips: ChipTip[];
  flags: Flag[];
  reason_codes: string[];
  bank_after?: number;
  headline?: string;
  explanation?: string;
  explanation_source?: string;
};

export type SquadScoreNotes = {
  added: string[];
  short_of_10: string[];
};

/** How good a pick a player is for the gameweek. "out" is injured, suspended or without a game. */
export type Tier = "great" | "good" | "fair" | "weak" | "out";

export type LensKey = "minutes" | "chances" | "defence" | "fixture" | "returns" | "ceiling";

/** One thing a player is judged on. Grade 5 is best. */
export type Lens = { key: LensKey; label: string; grade: 1 | 2 | 3 | 4 | 5; text: string };

export type PublicTeam = {
  entry_id: number;
  name: string;
  manager: string;
  overall_rank: number | null;
  event: number;
  picks: Array<Record<string, unknown>>;
  squad_players: Array<{
    element: number;
    web_name: string;
    team_id: number;
    team_short?: string;
    position_id: number;
    now_cost: number;
    status: string;
    chance_of_playing_next_round: number | null;
    news: string | null;
    is_captain: boolean;
    is_vice_captain: boolean;
    squad_position: number;
    fixtures?: FixtureChip[];
    tier?: Tier;
    /** This player's part of the squad score, 0 to 10. */
    mark?: number;
    lenses?: Lens[];
  }>;
  bank: number;
  team_value: number;
  free_transfers: number;
  selling_prices: Record<string, number>;
  chips_available: Array<{ name: string; stop_event: number }>;
  chips_used: Array<{ name: string; event: number }>;
  active_chip: string | null;
  flags: Flag[];
  estimated: boolean;
  caveat: string;
  /** Where the lineup comes from. FPL only publishes it at a deadline. */
  lineup_source: "published" | "fpl" | "manual";
  /** FPL put this squad back after a Free Hit in `event`. */
  after_free_hit?: boolean;
  lineup_saved_at?: string | null;
  squad_score: number;
  squad_score_reason: string;
  squad_score_notes: SquadScoreNotes;
  sort_out: AttentionRow[];
  leave_alone: AttentionRow[];
};

export type Meta = {
  season_id: string | null;
  current_event: { id: number; name: string; deadline_time: string } | null;
  next_event: { id: number; name: string; deadline_time: string } | null;
  data_version: number | null;
  default_weights: Weights;
  metric_labels: Record<string, string>;
  metric_descriptions: Record<string, string>;
};

export type AgentRun = {
  id: number;
  status: string;
  stage: string | null;
  progress: number;
  error: string | null;
  trigger?: string;
  created_at: string;
  finished_at: string | null;
  data_version: number | null;
  results: Record<string, HorizonPlan> | null;
};

export type Profile = {
  display_name: string | null;
  avatar_url?: string | null;
  fpl_entry_id: number | null;
  fpl_team_name: string | null;
  weights: Weights;
  default_horizon: number;
  max_hits: number;
};

export type MeResponse = {
  profile: Profile;
  snapshot: unknown | null;
  latest_run_id: number | null;
  current_team_saved_at?: string | null;
};

export type PlayerRow = {
  id: number;
  web_name: string;
  team_short: string;
  position_id: number;
  now_cost: number;
  tier: Tier;
  mark: number;
  /** The next match, such as "SUN (H)". */
  fixture: string;
  rank: number;
  scores: Record<string, number>;
};

export type HorizonTab = "1" | "3" | "5";

/** One measure for both players, drawn as a pair of bars. */
export type Versus = {
  label: string;
  out_value: number;
  in_value: number;
  out_text: string;
  in_text: string;
};

export type AdviceReason = { kind: string; title: string; detail: string; versus: Versus | null };

/** A player with the evidence behind the advice. */
export type AdvicePlayer = PublicTeam["squad_players"][number] & {
  weeks: Array<{ gw: number; tier: Tier; fixtures: FixtureChip[] }>;
  lenses: Lens[];
  /** Points actually scored in recent matches, newest first. */
  last_points: number[];
  start_pct: number;
  recent_starts: number;
  recent_matches: number;
  takes_penalties: boolean;
};

export type LineupChange = {
  out_id: number;
  in_id: number;
  out_name: string;
  in_name: string;
  /** Too close to separate, so either choice is fine. */
  close: boolean;
  reasons: AdviceReason[];
  warnings: AdviceReason[];
};

export type SuggestedXi = {
  gameweek: number;
  starters: number[];
  bench: number[];
  captain_id: number;
  vice_id: number;
  summary: string;
  verdict: "settled" | "small" | "clear";
  matches_current: boolean;
  /** Squad score of this 11 and of the lineup now, 0 to 10. */
  score: number;
  current_score: number;
  changes: LineupChange[];
  captain: Array<{
    id: number;
    name: string;
    tier: Tier;
    ceiling: Lens["grade"];
    is_current: boolean;
    note: string;
  }>;
  /** The first two captains are too close to separate. */
  captain_close: boolean;
  close_calls: Array<{ starter_id: number; bench_id: number }>;
  bench_notes: Array<{ id: number; needed: number }>;
  players: Record<string, AdvicePlayer>;
};

export type TransferMove = LineupChange & {
  strength: "clear" | "slight" | "level" | "worse";
  freed: number;
  out_starts: number;
  in_starts: number;
  in_captain: number;
  rivals: Array<{
    id: number;
    name: string;
    tier: Tier;
    kind: "in_budget" | "too_expensive" | "club_limit";
    note: string;
  }>;
};

export type TransferOption = {
  action: "roll" | "transfer";
  chosen: boolean;
  summary: string;
  verdict: "strong" | "good" | "close" | "hold";
  /** Whether your best 11 gets better each gameweek. */
  weeks: Array<{ gw: number; change: "up" | "same" | "down" }>;
  bank_after: number;
  free_next: number;
  next_moves: Array<{ out_name: string; in_name: string }>;
  moves: TransferMove[];
  warnings: AdviceReason[];
  starters: number[];
  bench: number[];
  captain_id: number;
  vice_id: number;
};

export type SuggestedTransfers = {
  action: "roll" | "transfer";
  free_transfers: number;
  bank: number;
  gameweeks: number[];
  verdict: "strong" | "good" | "close" | "hold";
  headline: string;
  summary: string;
  options: TransferOption[];
  players: Record<string, AdvicePlayer>;
};

export type StatPlayer = {
  id: number;
  web_name: string;
  team_short: string;
  position_id: number;
  now_cost: number;
  selected_by_percent: number;
};

export type TransferMover = StatPlayer & {
  transfers_in_event: number;
  transfers_out_event: number;
  net: number;
};

export type PriceMover = StatPlayer & {
  cost_change_event: number;
  cost_change_start: number;
  daily_change: number;
};

export type NetMover = StatPlayer & {
  net_24h: number;
  daily_change: number;
};

export type PressureRow = StatPlayer & {
  net: number;
  owners: number;
  pressure: number;
};

export type MarketStats = {
  top_in: TransferMover[];
  top_out: TransferMover[];
  risers: PriceMover[];
  fallers: PriceMover[];
  movers_24h: NetMover[];
  likely_to_rise: PressureRow[];
  likely_to_fall: PressureRow[];
  total_players: number;
  caveat: string;
};

export type FormRow = StatPlayer & {
  recent_points: number;
  form: number;
  xgi90: number;
};

export type AttentionRow = StatPlayer & {
  detail: string;
  run: string;
};

export type DiffRow = StatPlayer & { tier: Tier; mark: number; fixture: string };

export type DefensiveRow = StatPlayer & {
  dc_per_90: number;
  hit_rate: number;
  threshold: number;
  dc_hits: number;
  dc_starts: number;
};

export type BonusRow = StatPlayer & {
  bonus: number;
  bps90: number;
  bonus_per_start: number;
};

export type SetPiecePlayer = { id: number; web_name: string; order: number };

export type SetPieceTeam = {
  team_id: number;
  team_short: string;
  penalties: SetPiecePlayer[];
  corners: SetPiecePlayer[];
  freekicks: SetPiecePlayer[];
};

export type InsightsStats = {
  in_form: FormRow[];
  easy_runs: AttentionRow[];
  hard_runs: AttentionRow[];
  differentials: DiffRow[];
  defensive: DefensiveRow[];
  bonus: BonusRow[];
  set_pieces: SetPieceTeam[];
};

export type FixtureChip = { opponent: string; fdr: number; is_home: boolean };

export type CaptaincyRow = StatPlayer & {
  tier: Tier;
  mark: number;
  status: string;
  chance_of_playing_next_round: number | null;
  is_captain: boolean;
  is_vice_captain: boolean;
  fixtures: FixtureChip[];
};

export type CrowdCaptain = {
  event: number;
  id: number;
  web_name: string;
  team_short: string;
  event_points: number;
};

export type ThreatRow = StatPlayer & { tier: Tier; mark: number; threat: number };

export type SquadStats = {
  /** The board is in order, best first. */
  captaincy: { board: CaptaincyRow[]; crowd: CrowdCaptain | null };
  template_threats: ThreatRow[];
  differentials: DiffRow[];
  ownership: {
    xi_avg_ownership: number;
    template_count: number;
    differential_count: number;
    squad_size: number;
  };
};

export type SeasonGwRow = {
  event: number;
  points: number;
  total_points: number;
  average: number | null;
  delta_vs_avg: number | null;
  highest: number | null;
  rank: number | null;
  overall_rank: number | null;
  percentile_rank: number | null;
  points_on_bench: number;
  transfers: number;
  hit_cost: number;
  value: number;
  chip: string | null;
};

export type SeasonSummary = {
  best_gw: { event: number; points: number } | null;
  worst_gw: { event: number; points: number } | null;
  gws_above_average: number;
  bench_points_total: number;
  hit_cost_total: number;
  latest_percentile: number | null;
  latest_overall_rank: number | null;
  total_points: number;
};

export type CaptainReturnRow = {
  event: number;
  captain_id: number;
  captain_name: string;
  multiplier: number;
  points: number;
  crowd_id: number | null;
  crowd_name: string | null;
  crowd_points: number;
  delta: number;
};

export type SeasonStats = {
  rows: SeasonGwRow[];
  summary: SeasonSummary;
  captain_returns: { rows: CaptainReturnRow[]; total: number; crowd_total: number };
};
