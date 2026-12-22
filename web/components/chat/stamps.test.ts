import { describe, expect, it } from "vitest";
import { clockTime, groupByGameweek, threadTitle } from "./stamps";

describe("chat stamps", () => {
  it("groups chats under this gameweek, the two before it, then the rest", () => {
    const threads = [17, 17, 16, 15, 14, 3, null].map((gameweek, id) => ({ id, gameweek }));
    const summary = groupByGameweek(threads, 17).map((group) => [group.label, group.threads.map((item) => item.id)]);
    expect(summary).toEqual([
      ["Gameweek 17", [0, 1]],
      ["Gameweek 16", [2]],
      ["Gameweek 15", [3]],
      ["Earlier gameweeks", [4, 5, 6]],
    ]);
  });

  it("leaves out gameweeks with no chats", () => {
    expect(groupByGameweek([{ gameweek: 1 }], 1).map((group) => group.label)).toEqual(["Gameweek 1"]);
    expect(groupByGameweek([{ gameweek: null }], null).map((group) => group.label)).toEqual(["Earlier gameweeks"]);
    expect(groupByGameweek([], 17)).toEqual([]);
  });

  it("prints the clock in London", () => {
    expect(clockTime("2026-11-01T18:30:00Z")).toBe("18:30");
    expect(clockTime("2026-06-01T23:30:00Z")).toBe("00:30");
  });

  it("capitalises a title typed in lower case", () => {
    expect(threadTitle("suggest my 11 for this gameweek")).toBe("Suggest my 11 for this gameweek");
    expect(threadTitle("do i have szoboslai in my team?")).toBe("Do I have szoboslai in my team?");
    expect(threadTitle("what do you think i'm missing")).toBe("What do you think I'm missing");
    expect(threadTitle("  ")).toBe("Untitled");
    expect(threadTitle(null, "New chat")).toBe("New chat");
    expect(threadTitle("Haaland or Salah captaincy")).toBe("Haaland or Salah captaincy");
  });
});
