import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type Queues = typeof import("./chat-queue");

let stored: Map<string, string>;
let queues: Queues;

/** The module as a freshly loaded page has it. What the tab stored is still there. */
async function reload() {
  vi.resetModules();
  queues = await import("./chat-queue");
}

const texts = (chat: string) => queues.readQueue(chat).items.map((item) => item.text);

beforeEach(async () => {
  stored = new Map();
  vi.stubGlobal("sessionStorage", {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => void stored.set(key, value),
    removeItem: (key: string) => void stored.delete(key),
  });
  await reload();
});

afterEach(() => vi.unstubAllGlobals());

describe("chat queue", () => {
  it("keeps questions in the order they were asked, apart for each chat", () => {
    queues.enqueue("a", "one");
    queues.enqueue("a", "two");
    queues.enqueue("b", "other");
    expect(texts("a")).toEqual(["one", "two"]);
    expect(texts("b")).toEqual(["other"]);
  });

  it("gives a question out once", () => {
    queues.enqueue("a", "one");
    const id = queues.readQueue("a").items[0]!.id;
    expect(queues.takeQueued("a", id)?.text).toBe("one");
    expect(queues.takeQueued("a", id)).toBeNull();
    expect(stored.size).toBe(0);
  });

  it("moves to the chat its first question started", () => {
    queues.enqueue(queues.NEW_CHAT, "one");
    queues.adoptQueue("a");
    expect(texts("a")).toEqual(["one"]);
    expect(texts(queues.NEW_CHAT)).toEqual([]);
  });

  it("survives a reload, held or not", async () => {
    queues.enqueue("a", "one");
    queues.holdQueue("a", true);
    await reload();
    expect(texts("a")).toEqual(["one"]);
    expect(queues.readQueue("a").held).toBe(true);
  });

  it("leaves nothing behind once everything is cleared", async () => {
    queues.enqueue("a", "one");
    queues.enqueue("b", "two");
    await reload();
    vi.stubGlobal("sessionStorage", Object.assign(Object.fromEntries(stored), {
      removeItem: (key: string) => void stored.delete(key),
      getItem: (key: string) => stored.get(key) ?? null,
    }));
    queues.clearAllQueues();
    expect(stored.size).toBe(0);
    expect(texts("a")).toEqual([]);
  });

  it("returns the same snapshot until something changes, and tells listeners when it does", () => {
    const heard = vi.fn();
    const stop = queues.subscribeQueues(heard);
    const before = queues.readQueue("a");
    expect(queues.readQueue("a")).toBe(before);
    queues.holdQueue("a", false);
    expect(heard).not.toHaveBeenCalled();
    queues.enqueue("a", "one");
    expect(heard).toHaveBeenCalledTimes(1);
    stop();
  });

  it("starts empty when the stored queue is unreadable or storage is off", () => {
    stored.set("fplbud-chat-queue:a", "{nope");
    expect(texts("a")).toEqual([]);
    expect(queues.queueFrom({ items: [{ id: 1 }, null] })).toBe(queues.EMPTY_QUEUE);
    vi.stubGlobal("sessionStorage", undefined);
    queues.enqueue("b", "one");
    expect(texts("b")).toEqual(["one"]);
  });
});
