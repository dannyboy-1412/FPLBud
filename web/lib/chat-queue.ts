/** Questions asked while an answer was still being written, by chat. They go out one at a time, in order. */

export type QueuedQuestion = { id: string; text: string };

/** Held after a stop, so stopping one answer does not start the next. */
export type ChatQueue = { items: readonly QueuedQuestion[]; held: boolean };

export const EMPTY_QUEUE: ChatQueue = { items: [], held: false };

/** A chat has no id until its first question reaches the server. */
export const NEW_CHAT = "new";

const PREFIX = "fplbud-chat-queue:";
const queues = new Map<string, ChatQueue>();
const listeners = new Set<() => void>();

export function subscribeQueues(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function readQueue(chat: string): ChatQueue {
  const known = queues.get(chat);
  if (known) return known;
  const stored = load(chat);
  queues.set(chat, stored);
  return stored;
}

export function enqueue(chat: string, text: string) {
  const queue = readQueue(chat);
  write(chat, { ...queue, items: [...queue.items, { id: crypto.randomUUID(), text }] });
}

/** Take a question out, to send it or to drop it. Null when it has already gone. */
export function takeQueued(chat: string, id: string): QueuedQuestion | null {
  const queue = readQueue(chat);
  const taken = queue.items.find((item) => item.id === id);
  if (!taken) return null;
  write(chat, { ...queue, items: queue.items.filter((item) => item.id !== id) });
  return taken;
}

export function holdQueue(chat: string, held: boolean) {
  const queue = readQueue(chat);
  if (queue.held !== held) write(chat, { ...queue, held });
}

export function clearQueue(chat: string) {
  write(chat, EMPTY_QUEUE);
}

/** For signing out or deleting chats, so no question stays in the tab for whoever uses it next. */
export function clearAllQueues() {
  queues.clear();
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith(PREFIX)) sessionStorage.removeItem(key);
    }
  } catch {
    // Storage is off, so nothing was stored.
  }
  for (const listener of listeners) listener();
}

/** The first question gave its chat an id, so what was queued behind it belongs there. */
export function adoptQueue(id: string) {
  const { items, held } = readQueue(NEW_CHAT);
  if (items.length === 0) return;
  clearQueue(NEW_CHAT);
  write(id, { items: [...readQueue(id).items, ...items], held });
}

export function queueFrom(value: unknown): ChatQueue {
  if (!value || typeof value !== "object") return EMPTY_QUEUE;
  const row = value as { items?: unknown; held?: unknown };
  if (!Array.isArray(row.items)) return EMPTY_QUEUE;
  const items = row.items.filter(
    (item): item is QueuedQuestion => typeof item?.id === "string" && typeof item?.text === "string",
  );
  return items.length > 0 ? { items, held: row.held === true } : EMPTY_QUEUE;
}

function write(chat: string, queue: ChatQueue) {
  queues.set(chat, queue);
  save(chat, queue);
  for (const listener of listeners) listener();
}

// Kept for the tab, because going back to a chat can reload the page. A chat without an id has nothing to go back to.
function save(chat: string, queue: ChatQueue) {
  if (chat === NEW_CHAT) return;
  try {
    if (queue.items.length === 0) sessionStorage.removeItem(PREFIX + chat);
    else sessionStorage.setItem(PREFIX + chat, JSON.stringify(queue));
  } catch {
    // Storage is off or full. The queue still works until the page reloads.
  }
}

function load(chat: string): ChatQueue {
  if (chat === NEW_CHAT) return EMPTY_QUEUE;
  try {
    return queueFrom(JSON.parse(sessionStorage.getItem(PREFIX + chat) ?? "null"));
  } catch {
    return EMPTY_QUEUE;
  }
}
