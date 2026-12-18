export const PENDING_ENTRY_COOKIE = "pending_entry";
export const PENDING_ENTRY_MAX_AGE = 600;

export const LAST_ENTRY_COOKIE = "last_entry";
export const LAST_ENTRY_MAX_AGE = 60 * 60 * 24 * 365;

export type PendingDestination = "team" | "chat";

export function pendingEntryValue(entryId: number, destination: PendingDestination): string {
  return destination === "chat" ? `${entryId}:chat` : String(entryId);
}

export function parsePendingEntry(raw: string | undefined): { id: string; destination: PendingDestination } {
  const [id = "", destination] = (raw ?? "").split(":", 2);
  return { id, destination: destination === "chat" ? "chat" : "team" };
}
