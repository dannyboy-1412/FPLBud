import { TierLabel } from "@/components/programme/Tier";
import type { Tier } from "@/lib/api";

const TIERS: Tier[] = ["great", "good", "fair", "weak", "out"];

const FACTORS = [
  { name: "Minutes", detail: "How often they start and how long they stay on." },
  {
    name: "Chances",
    detail:
      "Expected goals and assists per 90 minutes: how good the chances they get and make are. First-choice penalty takers start higher.",
  },
  {
    name: "Defence",
    detail: "For defenders and goalkeepers, how little their club gives away and how much the opponent creates.",
  },
  { name: "Fixture", detail: "How strong the opponent is, and whether the game is at home." },
  { name: "Returns", detail: "Points per game across this season, mostly for midfielders and forwards." },
  { name: "Defensive work", detail: "How often they make enough tackles and clearances to earn the FPL points for it." },
  { name: "Ceiling", detail: "For the captain only, how big their best games can be." },
] as const;

const LIMITS = [
  { name: "One big haul", detail: "Barely counts. A single recent score said little about the next one." },
  { name: "Goalkeeper saves", detail: "Barely count. A busy keeper last month didn't predict points this week." },
  {
    name: "One match",
    detail: "Nobody can predict it. A great pick can blank and a weak one can score twice.",
  },
] as const;

function Factors({ rows }: { rows: readonly { name: string; detail: string }[] }) {
  return (
    <dl className="method-factors">
      {rows.map((row) => (
        <div key={row.name}>
          <dt>{row.name}</dt>
          <dd>{row.detail}</dd>
        </div>
      ))}
    </dl>
  );
}

export function JudgeMethod() {
  return (
    <section className="method" aria-labelledby="method-title">
      <h2 id="method-title" className="method-title">
        How we judge a player
      </h2>
      <p className="method-lead">
        We look at the football and compare players for the next gameweek. We don&apos;t guess how many points anyone will
        score.
      </p>
      <ul className="method-tiers" aria-label="Labels, best to worst">
        {TIERS.map((tier) => (
          <li key={tier}>
            <TierLabel tier={tier} />
          </li>
        ))}
      </ul>
      <p className="caption mt-2">Out means injured, suspended or without a game.</p>

      <div className="method-body">
        <div>
          <h3 className="method-subhead">What counts</h3>
          <Factors rows={FACTORS} />
        </div>
        <div>
          <h3 className="method-subhead">What doesn&apos;t</h3>
          <Factors rows={LIMITS} />
          <p className="method-aside">
            How much each part counts was set by what separated good picks from bad ones in real matches from 2023/24 to
            2026/27.
          </p>
        </div>
      </div>
    </section>
  );
}
