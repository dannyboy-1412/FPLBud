/** Geometry and wording for the charts under an answer. No React, so it can be tested alone. */

export type Point = { x: number; y: number };

/** Round tick values from the lowest to the highest figure, always including zero. */
export function ticks(values: number[], count = 4): number[] {
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  if (high === low) return [0, 1];
  const rough = (high - low) / count;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = ([1, 2, 5, 10].find((size) => size * power >= rough) ?? 10) * power;
  const first = Math.floor(low / step + 1e-9);
  const last = Math.ceil(high / step - 1e-9);
  return Array.from({ length: last - first + 1 }, (_, index) => Number(((first + index) * step).toFixed(4)));
}

/** Runs of neighbouring points. A gameweek without a match breaks the line instead of drawing a zero. */
export function segments(values: (number | null)[], place: (index: number, value: number) => Point): Point[][] {
  const runs: Point[][] = [];
  let run: Point[] = [];
  values.forEach((value, index) => {
    if (value == null) {
      if (run.length > 0) runs.push(run);
      run = [];
      return;
    }
    run.push(place(index, value));
  });
  if (run.length > 0) runs.push(run);
  return runs;
}

export function linePath(run: Point[]): string {
  return run.map((point, index) => `${index === 0 ? "M" : "L"}${point.x.toFixed(1)} ${point.y.toFixed(1)}`).join("");
}

/** Every nth label, so they never touch. The latest gameweek is always kept. */
export function shownLabels(count: number, width: number, each = 46): Set<number> {
  const every = Math.max(1, Math.ceil((count * each) / Math.max(width, 1)));
  const shown = new Set<number>();
  for (let index = count - 1; index >= 0; index -= every) shown.add(index);
  return shown;
}

export function figure(value: number | null, unit: string): string {
  if (value == null) return "No match";
  return unit === "xg" || unit === "xa" || unit === "xgi" ? value.toFixed(2) : String(value);
}

/** The index of the point nearest to x, for a plot that starts at `left` and is `width` wide. */
export function nearest(x: number, left: number, width: number, count: number): number {
  if (count < 2 || width <= 0) return 0;
  return Math.min(count - 1, Math.max(0, Math.round(((x - left) / width) * (count - 1))));
}
