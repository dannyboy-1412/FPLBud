import { describe, expect, it } from "vitest";
import {
  formatMemoryKey,
  hasUnsavedSettings,
  hitLimitNote,
} from "./settings-model";

describe("settings dirty checks", () => {
  it("detects changes to horizon or max hits", () => {
    const saved = { default_horizon: 3, max_hits: 1 };
    expect(hasUnsavedSettings({ ...saved }, saved)).toBe(false);
    expect(hasUnsavedSettings({ ...saved, default_horizon: 5 }, saved)).toBe(true);
    expect(hasUnsavedSettings({ ...saved, max_hits: 0 }, saved)).toBe(true);
  });
});

describe("copy helpers", () => {
  it("explains hit limits in plain terms", () => {
    expect(hitLimitNote(0)).toBe("Free transfers only");
    expect(hitLimitNote(1)).toBe("Up to 1 extra transfer (-4 pts)");
    expect(hitLimitNote(2)).toBe("Up to 2 extra transfers (-8 pts)");
  });

  it("formats snake_case memory keys into sentence case", () => {
    expect(formatMemoryKey("captain_style")).toBe("Captain style");
    expect(formatMemoryKey("avoid-hits")).toBe("Avoid hits");
  });
});
