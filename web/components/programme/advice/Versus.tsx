import type { AdviceReason, FixtureChip } from "@/lib/api";

export type PairRow = {
  key: string;
  label: string;
  out: number;
  in: number;
  outFixtures?: FixtureChip[];
  inFixtures?: FixtureChip[];
};

function Fixtures({ fixtures }: { fixtures: FixtureChip[] }) {
  if (!fixtures.length) return <span className="fixture-chip is-blank">No match</span>;
  return fixtures.map((fixture, index) => (
    <span
      key={`${fixture.opponent}-${index}`}
      className={`fixture-chip fdr-${fixture.fdr}`}
      title={`Fixture difficulty ${fixture.fdr} of 5`}
    >
      {fixture.opponent} ({fixture.is_home ? "H" : "A"})
    </span>
  ));
}

function Side({ side, value, scale, fixtures }: { side: "out" | "in"; value: number; scale: number; fixtures?: FixtureChip[] }) {
  return (
    <div className={`pair-side is-${side}`}>
      <span className="pair-line">
        <span className="pair-value nums">{value.toFixed(1)}</span>
        {fixtures ? <Fixtures fixtures={fixtures} /> : null}
      </span>
      <span className="pair-track" aria-hidden>
        <span className="pair-bar" style={{ width: `${(Math.max(value, 0) / scale) * 100}%` }} />
      </span>
    </div>
  );
}

/** Two players back to back on one scale: the one leaving on the left, the one arriving on the right. */
export function PairChart({
  title,
  rows,
  outName,
  inName,
  note,
}: {
  title: string;
  rows: PairRow[];
  outName: string;
  inName: string;
  note?: string;
}) {
  const scale = Math.max(1, ...rows.flatMap((row) => [row.out, row.in]));
  return (
    <figure className="pair-chart">
      <figcaption className="kicker">{title}</figcaption>
      <div className="pair-names" aria-hidden>
        <span className="is-out">
          <i /> {outName}
        </span>
        <span className="is-in">
          {inName} <i />
        </span>
      </div>
      <ul>
        {rows.map((row) => (
          <li key={row.key} className="pair-row">
            <Side side="out" value={row.out} scale={scale} fixtures={row.outFixtures} />
            <span className="pair-label">{row.label}</span>
            <Side side="in" value={row.in} scale={scale} fixtures={row.inFixtures} />
          </li>
        ))}
      </ul>
      {note ? <p className="caption">{note}</p> : null}
    </figure>
  );
}

const ICONS: Record<string, string> = {
  availability: "M12 5v14M5 12h14",
  matches: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  fixtures: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  minutes: "M12 7v5l3 2M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Z",
  goals: "M3 18V7h18v11M3 11h18M3 15h18M8 7v11M13 7v11M18 7v11",
  assists: "M4 17c6 0 8-10 15-10M15 4l4 3-3 4",
  clean_sheets: "M12 3 5 6v6c0 4.5 3 7.5 7 9 4-1.5 7-4.5 7-9V6Z",
  defensive: "M12 3 5 6v6c0 4.5 3 7.5 7 9 4-1.5 7-4.5 7-9V6Z",
  saves: "M7 20v-6L5 9l2-1 2 4V5l2-.5V11V4l2 .3V11l1-5.5 2 .5-1 8v6Z",
  bonus: "m12 4 2.5 5.2 5.5.8-4 4 1 5.7-5-2.7-5 2.7 1-5.7-4-4 5.5-.8Z",
  captain: "M16 8.5A5 5 0 1 0 16 15.5",
  money: "M16 7.5C15 6 13.5 5.5 12.5 5.5 10 5.5 9 7.5 9 9.5V19M6 12.5h7M6 19h11",
};

function Pair({ name, text, share, side }: { name: string; text: string; share: number; side: "out" | "in" }) {
  return (
    <div className={`versus-row is-${side}`}>
      <span className="versus-name">{name}</span>
      <span className="versus-track" aria-hidden>
        <span style={{ width: `${Math.max(share * 100, share > 0 ? 3 : 0)}%` }} />
      </span>
      <span className="versus-value nums">{text}</span>
    </div>
  );
}

export function ReasonCard({ reason, outName, inName }: { reason: AdviceReason; outName: string; inName: string }) {
  const versus = reason.versus;
  const top = versus ? Math.max(versus.out_value, versus.in_value, 0.0001) : 1;
  return (
    <li className="reason-card">
      <svg className="reason-icon" viewBox="0 0 24 24" aria-hidden>
        <path d={ICONS[reason.kind] ?? "m5 12 5 5 9-10"} />
      </svg>
      <div>
        <h4>{reason.title}</h4>
        <p>{reason.detail}</p>
        {versus ? (
          <div className="versus">
            <p className="caption">{versus.label}</p>
            <Pair side="out" name={outName} text={versus.out_text} share={versus.out_value / top} />
            <Pair side="in" name={inName} text={versus.in_text} share={versus.in_value / top} />
          </div>
        ) : null}
      </div>
    </li>
  );
}

export function Warnings({ title, items }: { title: string; items: AdviceReason[] }) {
  if (!items.length) return null;
  return (
    <section className="watch">
      <p className="kicker">{title}</p>
      <ul>
        {items.map((item) => (
          <li key={item.title}>
            <strong>{item.title}.</strong> {item.detail}
          </li>
        ))}
      </ul>
    </section>
  );
}
