"use client";

import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { figure, linePath, nearest, segments, shownLabels, ticks } from "@/components/chat/chart";
import type { Chart } from "@/lib/chat";

const HEIGHT = 220;
const PAD = { top: 12, right: 22, bottom: 26, left: 34 };

/** A chart under an answer. The server sends the figures; the model only chose what to show. */
export function AnswerChart({ chart }: { chart: Chart }) {
  return (
    <figure className="chat-chart">
      <figcaption>{chart.title}</figcaption>
      {chart.kind === "fixtures" ? <FixtureGrid chart={chart} /> : <LineChart chart={chart} />}
    </figure>
  );
}

function LineChart({ chart }: { chart: Chart }) {
  const boxRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const [active, setActive] = useState<number | null>(null);
  const count = chart.labels.length;

  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const watcher = new ResizeObserver(([entry]) => {
      if (entry && entry.contentRect.width > 0) setWidth(entry.contentRect.width);
    });
    watcher.observe(box);
    return () => watcher.disconnect();
  }, []);

  const marks = ticks(chart.series.flatMap((line) => line.values.filter((value) => value != null)));
  const low = marks[0] ?? 0;
  const high = marks[marks.length - 1] ?? 1;
  const plotWidth = Math.max(width - PAD.left - PAD.right, 1);
  const plotHeight = HEIGHT - PAD.top - PAD.bottom;
  const xAt = (index: number) => PAD.left + (count < 2 ? 0 : (index / (count - 1)) * plotWidth);
  const yAt = (value: number) => PAD.top + plotHeight - ((value - low) / (high - low)) * plotHeight;
  const labelled = shownLabels(count, plotWidth);

  function onMove(event: PointerEvent<HTMLDivElement>) {
    const left = event.currentTarget.getBoundingClientRect().left;
    setActive(nearest(event.clientX - left, PAD.left, plotWidth, count));
  }

  function onKey(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") return setActive(null);
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (step === 0) return;
    event.preventDefault();
    setActive((now) => Math.min(count - 1, Math.max(0, (now ?? count - 1) + (now == null ? 0 : step))));
  }

  return (
    <>
      {chart.series.length > 1 ? (
        <ul className="chat-chart-legend">
          {chart.series.map((line, index) => (
            <li key={index}>
              <i className={`chart-key series-${index + 1}`} aria-hidden />
              {line.name}
              {line.team ? <span className="chart-team">{line.team}</span> : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="caption">
          {chart.series[0]?.name} {chart.series[0]?.team}
        </p>
      )}
      <div
        ref={boxRef}
        className="chat-chart-plot"
        role="group"
        tabIndex={0}
        aria-label={`${chart.title}: ${chart.series.map((line) => line.name).join(", ")}. Use the left and right arrow keys to read each gameweek.`}
        onPointerMove={onMove}
        onPointerDown={onMove}
        onPointerLeave={(event) => {
          // A finger leaves as soon as it lifts. The reading stays until the next tap elsewhere.
          if (event.pointerType === "mouse") setActive(null);
        }}
        onFocus={(event) => {
          if (event.currentTarget.matches(":focus-visible")) setActive(count - 1);
        }}
        onBlur={() => setActive(null)}
        onKeyDown={onKey}
      >
        <svg width={width} height={HEIGHT} viewBox={`0 0 ${width} ${HEIGHT}`} aria-hidden>
          {marks.map((mark) => (
            <g key={mark}>
              <line className="chart-grid" x1={PAD.left} x2={width - PAD.right} y1={yAt(mark)} y2={yAt(mark)} />
              <text className="chart-axis" x={PAD.left - 8} y={yAt(mark)} dy="0.32em" textAnchor="end">
                {mark}
              </text>
            </g>
          ))}
          {chart.labels.map((label, index) =>
            labelled.has(index) ? (
              <text key={label} className="chart-axis" x={xAt(index)} y={HEIGHT - 6} textAnchor="middle">
                {label}
              </text>
            ) : null,
          )}
          {active == null ? null : (
            <line className="chart-cross" x1={xAt(active)} x2={xAt(active)} y1={PAD.top} y2={PAD.top + plotHeight} />
          )}
          {chart.series.map((line, index) => (
            <g key={index} className={`series-${index + 1}`}>
              {segments(line.values, (at, value) => ({ x: xAt(at), y: yAt(value) })).map((run, at) =>
                run.length === 1 && run[0] ? (
                  <circle key={at} className="chart-dot" cx={run[0].x} cy={run[0].y} r={4} />
                ) : (
                  <path key={at} className="chart-line" d={linePath(run)} />
                ),
              )}
              <Dot line={line.values} at={active ?? lastPlayed(line.values)} x={xAt} y={yAt} />
            </g>
          ))}
        </svg>
        {active == null ? null : (
          <div
            className="chat-chart-tip"
            role="status"
            style={xAt(active) > width / 2 ? { right: width - xAt(active) + 10 } : { left: xAt(active) + 10 }}
          >
            <span>{chart.labels[active]}</span>
            {chart.series.map((line, index) => (
              <p key={index}>
                <i className={`chart-key series-${index + 1}`} aria-hidden />
                <strong>{figure(line.values[active] ?? null, chart.unit)}</strong>
                {line.name}
              </p>
            ))}
          </div>
        )}
      </div>
      <details className="chat-checked">
        <summary>Show the figures</summary>
        <div className="chat-chart-scroll">
          <table className="chat-chart-table">
            <thead>
              <tr>
                <th scope="col">Player</th>
                {chart.labels.map((label) => (
                  <th key={label} scope="col">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {chart.series.map((line, index) => (
                <tr key={index}>
                  <th scope="row">{line.name}</th>
                  {chart.labels.map((label, at) => (
                    <td key={label}>{line.values[at] == null ? "–" : figure(line.values[at], chart.unit)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </>
  );
}

function Dot({
  line,
  at,
  x,
  y,
}: {
  line: (number | null)[];
  at: number;
  x: (index: number) => number;
  y: (value: number) => number;
}) {
  const value = line[at];
  return value == null ? null : <circle className="chart-dot" cx={x(at)} cy={y(value)} r={4} />;
}

function lastPlayed(values: (number | null)[]): number {
  return values.findLastIndex((value) => value != null);
}

function FixtureGrid({ chart }: { chart: Chart }) {
  return (
    <>
      <div className="chat-chart-scroll" tabIndex={0} role="group" aria-label={chart.title}>
        <table className="chat-chart-table is-fixtures">
          <thead>
            <tr>
              <th scope="col">Club</th>
              {chart.labels.map((label) => (
                <th key={label} scope="col">
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {chart.rows.map((row) => (
              <tr key={row.name}>
                <th scope="row">{row.name}</th>
                {chart.labels.map((label, at) => {
                  const matches = row.cells[at] ?? [];
                  return (
                    <td key={label}>
                      {matches.length === 0 ? <span className="fixture-chip is-blank">Blank</span> : null}
                      {matches.map((match, index) => (
                        <span
                          key={index}
                          className={`fixture-chip fdr-${match.fdr}`}
                          title={`${match.opponent} ${match.home ? "at home" : "away"}, difficulty ${match.fdr} of 5`}
                        >
                          {match.opponent} {match.home ? "H" : "A"} <small>{match.fdr}</small>
                        </span>
                      ))}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="caption">H is home, A is away. Difficulty runs from 1, easiest, to 5, hardest.</p>
    </>
  );
}
