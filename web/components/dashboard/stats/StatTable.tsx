import type { ReactNode } from "react";
import type { StatPlayer } from "@/lib/api";
import { POS } from "./format";

export function PlayerCell({
  player,
  ownedIds = [],
}: {
  player: Pick<StatPlayer, "id" | "web_name" | "team_short" | "position_id">;
  ownedIds?: number[];
}) {
  const owned = ownedIds.includes(player.id);
  return (
    <>
      {player.web_name}
{" "}
      <span className="caption">
        {player.team_short} {POS[player.position_id]}
      </span>
      {owned ? <span className="badge is-owned ml-2">Owned</span> : null}
    </>
  );
}

export function MetricBar({ value, max, label }: { value: number; max: number; label: string }) {
  const width = max > 0 ? Math.min(100, Math.max(0, (value / max) * 100)) : 0;
  return (
    <span className="metric-bar">
      <span className="metric-bar-track" aria-hidden>
        <span style={{ width: `${width}%` }} />
      </span>
      <span className="nums">{label}</span>
    </span>
  );
}

export function StatTable({
  headers,
  rows,
}: {
  headers: string[];
  rows: { id: string | number; cells: ReactNode[] }[];
}) {
  if (rows.length === 0) {
    return <p className="caption">Nothing to show yet.</p>;
  }
  return (
    <div className="table-scroll">
      <table className="insight-table w-full text-sm nums">
        <thead>
          <tr>
            {headers.map((header, index) => (
              <th key={header} className={index === 0 ? "text-left" : "text-right"}>
                {header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id}>
              {row.cells.map((cell, index) => (
                <td key={index} className={index === 0 ? "" : "text-right"}>
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
