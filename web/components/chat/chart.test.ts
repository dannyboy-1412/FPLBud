import { describe, expect, it } from "vitest";
import { figure, linePath, nearest, segments, shownLabels, ticks } from "./chart";

describe("answer charts", () => {
  it("rounds the axis and always includes zero", () => {
    expect(ticks([2, 13])).toEqual([0, 5, 10, 15]);
    expect(ticks([0.12, 0.84])).toEqual([0, 0.5, 1]);
    expect(ticks([-2, 6])).toEqual([-2, 0, 2, 4, 6]);
    expect(ticks([0, 0])).toEqual([0, 1]);
    expect(ticks([])).toEqual([0, 1]);
  });

  it("breaks the line at a gameweek without a match", () => {
    const runs = segments([1, 2, null, 4], (index, value) => ({ x: index, y: value }));
    expect(runs.map((run) => run.length)).toEqual([2, 1]);
    expect(linePath(runs[0] ?? [])).toBe("M0.0 1.0L1.0 2.0");
  });

  it("thins the labels on a narrow screen and keeps the latest", () => {
    expect(shownLabels(6, 600).size).toBe(6);
    const narrow = shownLabels(17, 280);
    expect(narrow.has(16)).toBe(true);
    expect(narrow.size * 46).toBeLessThanOrEqual(280 + 46);
  });

  it("finds the nearest gameweek and stays inside the plot", () => {
    expect(nearest(34, 34, 500, 6)).toBe(0);
    expect(nearest(290, 34, 500, 6)).toBe(3);
    expect(nearest(9999, 34, 500, 6)).toBe(5);
    expect(nearest(10, 34, 500, 1)).toBe(0);
  });

  it("writes chances with two decimals and points without", () => {
    expect(figure(0.7, "xg")).toBe("0.70");
    expect(figure(6, "points")).toBe("6");
    expect(figure(null, "points")).toBe("No match");
  });
});
