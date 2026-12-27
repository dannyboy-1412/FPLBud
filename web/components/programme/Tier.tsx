import type { Lens, Tier } from "@/lib/api";

export const TIER_LABELS: Record<Tier, string> = {
  great: "Great pick",
  good: "Good pick",
  fair: "Fair",
  weak: "Weak",
  out: "Out",
};

export function TierLabel({ tier }: { tier: Tier }) {
  return <span className={`tier is-${tier}`}>{TIER_LABELS[tier]}</span>;
}

/** Five steps, the more filled the better. */
export function LensMeter({ grade }: { grade: Lens["grade"] }) {
  return (
    <span className={`lens-meter${grade <= 2 ? " is-low" : ""}`} role="img" aria-label={`${grade} out of 5`}>
      {[1, 2, 3, 4, 5].map((step) => (
        <i key={step} className={step <= grade ? "is-on" : undefined} />
      ))}
    </span>
  );
}
