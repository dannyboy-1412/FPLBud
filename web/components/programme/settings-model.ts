export const HORIZON_OPTIONS = [
  { value: 1, label: "1 week" },
  { value: 3, label: "3 weeks" },
  { value: 5, label: "5 weeks" },
] as const;

export const MIN_HITS = 0;
export const MAX_HITS = 3;

export type PlanningSettings = {
  default_horizon: number;
  max_hits: number;
};

export function hasUnsavedSettings(
  current: PlanningSettings,
  saved: PlanningSettings,
): boolean {
  return (
    current.default_horizon !== saved.default_horizon ||
    current.max_hits !== saved.max_hits
  );
}

export function hitLimitNote(maxHits: number): string {
  if (maxHits <= 0) return "Free transfers only";
  const points = maxHits * 4;
  return maxHits === 1 ? `Up to 1 extra transfer (-${points} pts)` : `Up to ${maxHits} extra transfers (-${points} pts)`;
}

export function formatMemoryKey(key: string): string {
  const cleaned = key.trim().replace(/[_-]+/g, " ").replace(/\s+/g, " ");
  if (!cleaned) return key;
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}
