import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  applyThreadTitle,
  bubbleFromStored,
  emptyTurn,
  isOpenChat,
  messageFrom,
  plainChatText,
  planSummary,
  pushSse,
  queueLabel,
  reduceTurn,
  refusalFrom,
  serverTitleIsReady,
  TITLE_POLL_MS,
  usageFrom,
} from "./chat";

const here = dirname(fileURLToPath(import.meta.url));
const queued = readFileSync(join(here, "../../contracts/chat/sse/queued.sse"), "utf8");
const golden = readFileSync(join(here, "../../contracts/chat/sse/deadline.sse"), "utf8");

describe("open chat", () => {
  const id = "d87c5b1b-8be7-4e00-870a-711f6fda3049";

  it("matches the address to the chat on screen", () => {
    expect(isOpenChat(id, id)).toBe(true);
    expect(isOpenChat(null, null)).toBe(true);
    expect(isOpenChat(id, null)).toBe(false);
    expect(isOpenChat(null, id)).toBe(false);
    expect(isOpenChat("c5ea2164-49d0-4020-8478-3e8dd3a41e97", id)).toBe(false);
  });

  it("accepts other spellings of the same id, and ignores what is not an id", () => {
    expect(isOpenChat(id.toUpperCase(), id)).toBe(true);
    expect(isOpenChat(id.replaceAll("-", ""), id)).toBe(true);
    expect(isOpenChat("not-a-chat", null)).toBe(true);
    expect(isOpenChat(" ", null)).toBe(true);
  });
});

describe("chat sse", () => {
  it("reduces the golden transcript", () => {
    const parsed = pushSse("", golden);
    expect(parsed.buffer).toBe("");
    let turn = emptyTurn();
    for (const event of parsed.events) {
      turn = reduceTurn(turn, event);
    }
    expect(turn.done).toBe(true);
    expect(turn.finalText).toContain("Haaland");
    expect(turn.citations[0]?.name).toBe("Haaland");
    expect(turn.citations[0]?.price_m).toBe(15);
    expect(turn.messageId).toBe(3);
    expect(turn.turnsLeft).toBe(19);
    expect(turn.toolsUsed[0]?.name).toBe("get_gameweek_context");
    expect(turn.dataAsOf).toBe("2026-10-25T12:00:00Z");
  });

  it("resets the draft when the attempt changes", () => {
    let turn = reduceTurn(emptyTurn(), {
      name: "message.delta",
      data: { text: "old", round: 1, attempt: 1 },
    });
    turn = reduceTurn(turn, {
      name: "message.delta",
      data: { text: "new", round: 1, attempt: 2 },
    });
    expect(turn.draft).toBe("new");
  });

  it("records working steps as tools start, finish, and the answer is checked", () => {
    let turn = reduceTurn(emptyTurn(), {
      name: "tool.start",
      data: { label: "Reading the deadline" },
    });
    expect(turn.steps).toEqual([{ label: "Reading the deadline", done: false }]);
    turn = reduceTurn(turn, { name: "tool.end", data: {} });
    expect(turn.steps).toEqual([{ label: "Reading the deadline", done: true }]);
    turn = reduceTurn(turn, {
      name: "tool.start",
      data: { label: "Checking the squad" },
    });
    turn = reduceTurn(turn, { name: "status", data: { phase: "checking" } });
    expect(turn.steps).toEqual([
      { label: "Reading the deadline", done: true },
      { label: "Checking the squad", done: true },
      { label: "Checking the answer", done: false },
    ]);
    turn = reduceTurn(turn, { name: "status", data: { phase: "checking" } });
    expect(turn.steps.filter((step) => step.label === "Checking the answer")).toHaveLength(1);
  });

  it("maps a stored answer without the live-only footers", () => {
    const stored = messageFrom({
      id: 9,
      role: "assistant",
      content: "Captain **[[p:13|Haaland]]**.",
      citations: [{ player_id: 13, name: "Haaland", team: "MCI", price_m: 15 }],
      feedback: 1,
      created_at: "2026-10-25T12:00:00Z",
    });
    expect(stored?.citations[0]?.team).toBe("MCI");
    const bubble = bubbleFromStored(stored!);
    expect(bubble.messageId).toBe(9);
    expect(bubble.feedback).toBe(1);
    expect(bubble.toolsUsed).toEqual([]);
    expect(bubble.dataAsOf).toBeNull();
    expect(plainChatText(bubble.text)).toBe("Captain Haaland.");
  });

  it("keeps the charts of an answer, live and after a reload", () => {
    const line = {
      kind: "line",
      title: "FPL points by gameweek",
      unit: "points",
      labels: ["GW 1", "GW 2"],
      series: [{ name: "Haaland", team: "MCI", values: [2, null] }],
      rows: [],
    };
    const grid = {
      kind: "fixtures",
      title: "Fixture difficulty",
      unit: "fdr",
      labels: ["GW 3"],
      series: [],
      rows: [{ name: "ARS", cells: [[{ opponent: "CHE", home: true, fdr: 3 }, { opponent: 4 }]] }],
    };
    const broken = [{ kind: "pie", labels: ["GW 1"] }, { ...line, series: [] }, null, "chart"];
    const turn = reduceTurn(emptyTurn(), {
      name: "message.final",
      data: { text: "Here.", message_id: 3, charts: [line, grid, ...broken] },
    });
    expect(turn.charts).toHaveLength(2);
    expect(turn.charts[0]?.series[0]?.values).toEqual([2, null]);
    expect(turn.charts[1]?.rows[0]?.cells).toEqual([[{ opponent: "CHE", home: true, fdr: 3 }]]);
    const stored = messageFrom({ id: 3, role: "assistant", content: "Here.", charts: [line] });
    expect(bubbleFromStored(stored!).charts).toEqual([line]);
    const older = messageFrom({ id: 4, role: "assistant", content: "Before charts." });
    expect(bubbleFromStored(older!).charts).toEqual([]);
  });

  it("replaces a provisional thread title and leaves the others", () => {
    const threads = [
      { id: "a", title: "should i captain haaland", message_count: 1, updated_at: null, gameweek: 10 },
      { id: "b", title: "Bench order", message_count: 4, updated_at: null, gameweek: 10 },
    ];
    expect(applyThreadTitle(threads, "a", " Haaland vs Salah Captaincy ")).toEqual([
      { id: "a", title: "Haaland vs Salah Captaincy", message_count: 1, updated_at: null, gameweek: 10 },
      { id: "b", title: "Bench order", message_count: 4, updated_at: null, gameweek: 10 },
    ]);
    expect(applyThreadTitle(threads, "a", "   ")).toBe(threads);
    expect(applyThreadTitle(threads, "a", "should i captain haaland")).toBe(threads);
  });

  it("keeps polling while the server still has the truncated first message", () => {
    const provisional = "do analysis on morgan roge";
    expect(serverTitleIsReady(provisional, provisional)).toBeNull();
    expect(serverTitleIsReady(provisional, "  ")).toBeNull();
    expect(serverTitleIsReady(provisional, null)).toBeNull();
    expect(serverTitleIsReady(provisional, " Morgan Rogers Replacements ")).toBe(
      "Morgan Rogers Replacements",
    );
    expect(TITLE_POLL_MS).toEqual([5_000, 10_000, 15_000, 20_000, 25_000, 30_000]);
  });
});

describe("waiting in line", () => {
  const at = (position: unknown) =>
    queueLabel(reduceTurn(emptyTurn(), { name: "status", data: { phase: "queued", position } }));

  it("shows each place, then clears when work starts", () => {
    let turn = emptyTurn();
    const labels: (string | null)[] = [];
    for (const event of pushSse("", queued).events) {
      turn = reduceTurn(turn, event);
      if (event.name === "status") labels.push(queueLabel(turn));
    }
    expect(labels).toEqual([
      "Chat is busy. You're 3rd in line.",
      "Chat is busy. You're 3rd in line.",
      "Chat is busy. You're next.",
      null,
    ]);
    expect(turn.position).toBeNull();
    expect(turn.steps).toEqual([]);
    expect(turn.finalText).toContain("Haaland");
  });

  it("words the place", () => {
    expect([2, 4, 11, 12, 13, 21, 22].map((place) => at(place)?.match(/\d+\w+/)?.[0])).toEqual([
      "2nd", "4th", "11th", "12th", "13th", "21st", "22nd",
    ]);
    expect(at(null)).toBe("Chat is busy. You're in line.");
    expect(at(0)).toBe("Chat is busy. You're in line.");
  });

  it("gives way to the error when the wait runs out", () => {
    let turn = reduceTurn(emptyTurn(), { name: "status", data: { phase: "queued", position: 2 } });
    turn = reduceTurn(turn, {
      name: "error",
      data: { code: "BUSY", message: "Chat is busy.", retryable: true, turns_left_today: 5 },
    });
    expect(queueLabel(turn)).toBeNull();
    expect(turn.error).toBe("Chat is busy.");
    expect(turn.turnsLeft).toBe(5);
  });

  it("takes an unknown phase as ordinary work", () => {
    const turn = reduceTurn(emptyTurn(), { name: "status", data: { phase: "daydreaming", position: 2 } });
    expect(queueLabel(turn)).toBeNull();
    expect(turn.position).toBeNull();
    expect(turn.steps).toEqual([]);
  });
});

describe("refused questions", () => {
  it("keeps the server's words and count", () => {
    const body = { detail: { code: "USER_BUSY", message: "Another chat is still answering.", turns_left_today: 4 } };
    expect(refusalFrom(body, "Fallback.")).toEqual({ message: "Another chat is still answering.", turnsLeft: 4 });
    expect(refusalFrom({ detail: "sign in required" }, "Fallback.").message).toBe("sign in required");
  });

  it("falls back when there is no message", () => {
    for (const body of [null, "x", {}, { detail: null }, { detail: { code: "BUSY" } }, { error: "Rate limit exceeded" }]) {
      expect(refusalFrom(body, "Fallback.")).toEqual({ message: "Fallback.", turnsLeft: null });
    }
  });
});

describe("question limits", () => {
  const base = { turns_used: 3, resets_at: "00:00 UTC" };

  it("keeps a null limit as unlimited", () => {
    const usage = usageFrom({ ...base, plan: "super", turns_left: null, daily_cap: null });
    expect(usage?.turns_left).toBeNull();
    expect(usage && planSummary(usage)).toBe("Unlimited questions.");
  });

  it("names the plan and what is left", () => {
    const usage = usageFrom({ ...base, plan: "paid", turns_left: 97, daily_cap: 100 });
    expect(usage && planSummary(usage)).toBe("Paid plan: 97 of 100 questions left today. Resets at 00:00 UTC.");
  });

  it("rejects a response with no limit fields", () => {
    expect(usageFrom(base)).toBeNull();
  });
});
