import { describe, expect, it } from "vitest";
import { parsePendingEntry, pendingEntryValue } from "./pending-entry";

describe("pending entry cookie", () => {
  it("round-trips a team destination", () => {
    expect(parsePendingEntry(pendingEntryValue(123, "team"))).toEqual({ id: "123", destination: "team" });
  });

  it("round-trips a chat destination", () => {
    expect(parsePendingEntry(pendingEntryValue(123, "chat"))).toEqual({ id: "123", destination: "chat" });
  });

  it("treats a missing or old cookie as the team view", () => {
    expect(parsePendingEntry(undefined)).toEqual({ id: "", destination: "team" });
    expect(parsePendingEntry("456")).toEqual({ id: "456", destination: "team" });
  });
});
