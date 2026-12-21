import { describe, expect, it } from "vitest";
import { clockTime, threadBucket, threadTitle } from "./stamps";

describe("chat stamps", () => {
  const sunday = new Date("2026-11-01T12:00:00Z");

  it("groups a thread by the London calendar", () => {
    expect(threadBucket("2026-11-01T08:00:00Z", sunday)).toBe("today");
    expect(threadBucket("2026-10-31T12:00:00Z", sunday)).toBe("week");
    expect(threadBucket("2026-10-20T12:00:00Z", sunday)).toBe("earlier");
    expect(threadBucket("2026-06-01T23:30:00Z", new Date("2026-06-02T10:00:00Z"))).toBe("today");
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
