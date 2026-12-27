export type Citation = {
  player_id: number;
  name: string;
  team?: string | null;
  price_m?: number | null;
};

export type ToolUse = { name: string; args_brief: string };

export type ChartMatch = { opponent: string; home: boolean; fdr: number };

/** A line per player, or a grid of fixtures. Every figure comes from the server. */
export type Chart = {
  kind: "line" | "fixtures";
  title: string;
  unit: string;
  labels: string[];
  /** One value per label. Null is a gameweek without a match. */
  series: { name: string; team: string | null; values: (number | null)[] }[];
  rows: { name: string; cells: ChartMatch[][] }[];
};

export type ParsedEvent = { name: string; data: Record<string, unknown> };

export type WorkStep = { label: string; done: boolean };

export type LiveTurn = {
  /** Set once the server has started on the question. It is what a dropped reader reconnects to. */
  turnId: number | null;
  draft: string;
  finalText: string | null;
  round: number | null;
  attempt: number | null;
  phase: string | null;
  /** Place in line while the phase is "queued". 1 is next. */
  position: number | null;
  toolLabel: string | null;
  steps: WorkStep[];
  citations: Citation[];
  toolsUsed: ToolUse[];
  grounding: string | null;
  dataAsOf: string | null;
  disclaimers: string[];
  charts: Chart[];
  error: string | null;
  turnsLeft: number | null;
  done: boolean;
  messageId: number | null;
  proposal: { id: number; key: string; value: string; label: string } | null;
};

export type StoredThread = {
  id: string;
  title: string | null;
  message_count: number;
  updated_at: string | null;
  /** Gameweek being planned when the chat was last used. Only the thread list sends it. */
  gameweek: number | null;
};

export type StoredMessage = {
  id: number;
  role: "user" | "assistant";
  content: string;
  citations: Citation[];
  charts: Chart[];
  feedback: 1 | -1 | null;
  created_at: string | null;
};

export type ChatBubble = {
  role: "user" | "assistant";
  text: string;
  citations: Citation[];
  toolsUsed: ToolUse[];
  dataAsOf: string | null;
  messageId: number | null;
  disclaimers: string[];
  charts: Chart[];
  createdAt: string | null;
  feedback: 1 | -1 | null;
  stopped: boolean;
  steps: WorkStep[];
};

export type ChatPlan = "free" | "paid" | "super";

/** A null cap means the account has no daily limit. */
export type ChatUsage = {
  plan: ChatPlan;
  turns_used: number;
  turns_left: number | null;
  daily_cap: number | null;
  resets_at: string;
};

const CHECKING_LABEL = "Checking the answer";

export function emptyTurn(): LiveTurn {
  return {
    turnId: null,
    draft: "",
    finalText: null,
    round: null,
    attempt: null,
    phase: null,
    position: null,
    toolLabel: null,
    steps: [],
    citations: [],
    toolsUsed: [],
    grounding: null,
    dataAsOf: null,
    disclaimers: [],
    charts: [],
    error: null,
    turnsLeft: null,
    done: false,
    messageId: null,
    proposal: null,
  };
}

export function pushSse(buffer: string, chunk: string): { events: ParsedEvent[]; buffer: string } {
  const text = (buffer + chunk).replace(/\r\n/g, "\n");
  const parts = text.split("\n\n");
  const rest = parts.pop() ?? "";
  const events: ParsedEvent[] = [];
  for (const part of parts) {
    const parsed = parseBlock(part);
    if (parsed) events.push(parsed);
  }
  return { events, buffer: rest };
}

export function parseBlock(block: string): ParsedEvent | null {
  const lines = block.split("\n");
  if (lines.every((line) => line.trim() === "" || line.startsWith(":"))) return null;
  let name = "";
  const dataLines: string[] = [];
  for (const line of lines) {
    if (line.startsWith(":")) continue;
    if (line.startsWith("event:")) name = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  }
  if (!name || dataLines.length === 0) return null;
  try {
    const data = JSON.parse(dataLines.join("\n")) as Record<string, unknown>;
    return { name, data };
  } catch {
    return null;
  }
}

export function reduceTurn(state: LiveTurn, event: ParsedEvent): LiveTurn {
  const data = event.data;
  if (event.name === "turn.start") {
    return { ...state, turnId: numberOf(data.turn_id) };
  }
  if (event.name === "status") {
    const phase = stringOf(data.phase);
    const position = phase === "queued" ? numberOf(data.position) : null;
    if (phase !== "checking") return { ...state, phase, position };
    const alreadyOpen = state.steps.some((step) => !step.done && step.label === CHECKING_LABEL);
    if (alreadyOpen) return { ...state, phase, position };
    return { ...state, phase, position, steps: appendStep(state.steps, CHECKING_LABEL) };
  }
  if (event.name === "tool.start") {
    const label = stringOf(data.label);
    return {
      ...state,
      phase: "tool",
      toolLabel: label || null,
      steps: label ? appendStep(state.steps, label) : finishSteps(state.steps),
    };
  }
  if (event.name === "tool.end") {
    return { ...state, toolLabel: null, steps: finishSteps(state.steps) };
  }
  if (event.name === "message.delta") {
    const round = numberOf(data.round);
    const attempt = numberOf(data.attempt) ?? 1;
    const same = state.round === round && state.attempt === attempt;
    return {
      ...state,
      round,
      attempt,
      draft: (same ? state.draft : "") + stringOf(data.text),
    };
  }
  if (event.name === "message.final") {
    return {
      ...state,
      draft: "",
      finalText: stringOf(data.text),
      citations: citationsOf(data.citations),
      toolsUsed: toolsOf(data.tools_used),
      grounding: stringOf(data.grounding),
      dataAsOf: data.data_as_of == null ? null : stringOf(data.data_as_of),
      disclaimers: stringsOf(data.disclaimers),
      charts: chartsOf(data.charts),
      messageId: numberOf(data.message_id),
      steps: finishSteps(state.steps),
    };
  }
  if (event.name === "usage") {
    return { ...state, turnsLeft: numberOf(data.turns_left_today) };
  }
  if (event.name === "error") {
    return {
      ...state,
      error: stringOf(data.message),
      draft: "",
      turnsLeft: numberOf(data.turns_left_today) ?? state.turnsLeft,
    };
  }
  if (event.name === "done") {
    return { ...state, done: true };
  }
  if (event.name === "memory.proposal") {
    return {
      ...state,
      proposal: {
        id: numberOf(data.proposal_id) ?? 0,
        key: stringOf(data.key),
        value: stringOf(data.value),
        label: stringOf(data.label),
      },
    };
  }
  return state;
}

/** What to show while the question waits its turn, or null once work has started. */
export function queueLabel(turn: LiveTurn): string | null {
  if (turn.phase !== "queued" || turn.error || turn.done) return null;
  const place = turn.position;
  if (place == null || !Number.isInteger(place) || place < 1) return "Chat is busy. You're in line.";
  if (place === 1) return "Chat is busy. You're next.";
  return `Chat is busy. You're ${ordinal(place)} in line.`;
}

function ordinal(value: number): string {
  const tens = value % 100;
  if (tens >= 11 && tens <= 13) return `${value}th`;
  return `${value}${["th", "st", "nd", "rd"][value % 10] ?? "th"}`;
}

/** The message and turns left from a question the server refused before it started. */
export function refusalFrom(body: unknown, fallback: string): { message: string; turnsLeft: number | null } {
  const detail = body && typeof body === "object" ? (body as { detail?: unknown }).detail : null;
  if (typeof detail === "string" && detail) return { message: detail, turnsLeft: null };
  if (!detail || typeof detail !== "object") return { message: fallback, turnsLeft: null };
  const row = detail as Record<string, unknown>;
  return { message: stringOf(row.message) || fallback, turnsLeft: numberOf(row.turns_left_today) };
}

function finishSteps(steps: WorkStep[]): WorkStep[] {
  if (steps.every((step) => step.done)) return steps;
  return steps.map((step) => (step.done ? step : { label: step.label, done: true }));
}

function appendStep(steps: WorkStep[], label: string): WorkStep[] {
  return [...finishSteps(steps), { label, done: false }];
}

export function plainChatText(text: string): string {
  return text.replace(/\[\[p:\d+\|([^\]]+)\]\]/g, "$1").replace(/\*\*([^*]+)\*\*/g, "$1");
}

export const TITLE_POLL_MS = [5_000, 10_000, 15_000, 20_000, 25_000, 30_000];

export function serverTitleIsReady(provisional: string, incoming: string | null): string | null {
  const next = incoming?.trim() ?? "";
  if (!next || next === provisional.trim()) return null;
  return next;
}

export function applyThreadTitle(threads: StoredThread[], id: string, title: string): StoredThread[] {
  const next = title.trim();
  if (!next) return threads;
  const current = threads.find((thread) => thread.id === id);
  if (!current || current.title === next) return threads;
  return threads.map((thread) => (thread.id === id ? { ...thread, title: next } : thread));
}

/** Whether the chat named in the address is the one open. An address that is not a chat id counts as a match. */
export function isOpenChat(requested: string | null, openId: string | null): boolean {
  if (!requested?.trim()) return openId == null;
  const id = requested.replace(/[^0-9a-f]/gi, "").toLowerCase();
  return id.length !== 32 || id === openId?.replaceAll("-", "").toLowerCase();
}

export function threadFrom(value: unknown): StoredThread | null {
  if (!value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  if (typeof row.id !== "string") return null;
  return {
    id: row.id,
    title: typeof row.title === "string" ? row.title : null,
    message_count: typeof row.message_count === "number" ? row.message_count : 0,
    updated_at: typeof row.updated_at === "string" ? row.updated_at : null,
    gameweek: typeof row.gameweek === "number" ? row.gameweek : null,
  };
}

export function messageFrom(value: unknown): StoredMessage | null {
  if (!value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  if (typeof row.id !== "number") return null;
  if (row.role !== "user" && row.role !== "assistant") return null;
  return {
    id: row.id,
    role: row.role,
    content: typeof row.content === "string" ? row.content : "",
    citations: citationsOf(row.citations),
    charts: chartsOf(row.charts),
    feedback: row.feedback === 1 || row.feedback === -1 ? row.feedback : null,
    created_at: typeof row.created_at === "string" ? row.created_at : null,
  };
}

export function usageFrom(value: unknown): ChatUsage | null {
  if (!value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  const unlimited = row.turns_left === null && row.daily_cap === null;
  if (!unlimited && (typeof row.turns_left !== "number" || typeof row.daily_cap !== "number")) return null;
  return {
    plan: row.plan === "paid" || row.plan === "super" ? row.plan : "free",
    turns_used: typeof row.turns_used === "number" ? row.turns_used : 0,
    turns_left: numberOf(row.turns_left),
    daily_cap: numberOf(row.daily_cap),
    resets_at: typeof row.resets_at === "string" ? row.resets_at : "00:00 UTC",
  };
}

export function planSummary(usage: ChatUsage): string {
  if (usage.daily_cap == null) return "Unlimited questions.";
  const name = usage.plan === "paid" ? "Paid plan" : "Free plan";
  return `${name}: ${usage.turns_left} of ${usage.daily_cap} questions left today. Resets at ${usage.resets_at}.`;
}

export function bubbleFromStored(message: StoredMessage): ChatBubble {
  return {
    role: message.role,
    text: message.content,
    citations: message.citations,
    toolsUsed: [],
    dataAsOf: null,
    messageId: message.role === "assistant" ? message.id : null,
    disclaimers: [],
    charts: message.charts,
    createdAt: message.created_at,
    feedback: message.feedback,
    stopped: false,
    steps: [],
  };
}

function stringOf(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function numberOf(value: unknown): number | null {
  return typeof value === "number" ? value : null;
}

function stringsOf(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

function citationsOf(value: unknown): Citation[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const row = item as Record<string, unknown>;
    if (typeof row.player_id !== "number" || typeof row.name !== "string") return [];
    return [
      {
        player_id: row.player_id,
        name: row.name,
        team: typeof row.team === "string" ? row.team : null,
        price_m: typeof row.price_m === "number" ? row.price_m : null,
      },
    ];
  });
}

function rowsOf(value: unknown): Record<string, unknown>[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is Record<string, unknown> => item !== null && typeof item === "object");
}

function chartsOf(value: unknown): Chart[] {
  return rowsOf(value).flatMap((row) => {
    if (row.kind !== "line" && row.kind !== "fixtures") return [];
    const labels = stringsOf(row.labels);
    const chart: Chart = {
      kind: row.kind,
      title: stringOf(row.title),
      unit: stringOf(row.unit),
      labels,
      series: rowsOf(row.series).map((line) => ({
        name: stringOf(line.name),
        team: typeof line.team === "string" ? line.team : null,
        values: Array.isArray(line.values) ? line.values.map(numberOf) : [],
      })),
      rows: rowsOf(row.rows).map((club) => ({
        name: stringOf(club.name),
        cells: Array.isArray(club.cells) ? club.cells.map(matchesOf) : [],
      })),
    };
    const drawn = chart.kind === "line" ? chart.series.length : chart.rows.length;
    return labels.length > 0 && drawn > 0 ? [chart] : [];
  });
}

function matchesOf(value: unknown): ChartMatch[] {
  return rowsOf(value).flatMap((match) => {
    const fdr = numberOf(match.fdr);
    if (fdr == null || typeof match.opponent !== "string") return [];
    return [{ opponent: match.opponent, home: match.home === true, fdr }];
  });
}

function toolsOf(value: unknown): ToolUse[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const row = item as Record<string, unknown>;
    if (typeof row.name !== "string") return [];
    return [{ name: row.name, args_brief: typeof row.args_brief === "string" ? row.args_brief : "" }];
  });
}
