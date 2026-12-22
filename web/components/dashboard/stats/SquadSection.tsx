import { loadAccount, renderApi } from "@/lib/server/render-api";
import { getMySquadStats } from "@/lib/server/data";
import { PlayerCell, StatTable } from "./StatTable";

function fixtureLabel(fixtures: { opponent: string; fdr: number; is_home: boolean }[]) {
  if (fixtures.length === 0) return "Blank";
  return fixtures.map((f) => `${f.opponent} (${f.is_home ? "H" : "A"}), FDR ${f.fdr}`).join(" and ");
}

const AVAILABILITY: Record<string, string> = {
  a: "Available",
  d: "Doubtful",
  i: "Injured",
  s: "Suspended",
  u: "Unavailable",
  n: "Ineligible",
};

function availability(status: string, chance: number | null) {
  if (chance != null) return `${chance}%`;
  return AVAILABILITY[status] ?? status;
}

export async function SquadSection() {
  const account = await loadAccount();
  if (!account.ok) return null;
  return renderApi(() => loadSquad());
}

async function loadSquad() {
  const data = await getMySquadStats();
  const { board, gap, crowd } = data.captaincy;
  return (
    <div className="space-y-4">
      <section className="insight-card">
        <h2 className="insight-title mb-2">Captaincy board</h2>
        {crowd ? (
          <p className="caption mb-3">
            Last gameweek the crowd captained {crowd.web_name} ({crowd.team_short}) for {crowd.event_points} pts.
          </p>
        ) : null}
        {board.length >= 2 ? (
          <p className="caption mb-3">
            {gap.toFixed(1) === "0.0"
              ? `${board[0].web_name} and ${board[1].web_name} are level on projected points.`
              : `${board[0].web_name} leads ${board[1].web_name} by ${gap.toFixed(1)} projected points.`}
          </p>
        ) : null}
        <StatTable
          headers={["Player", "Projected", "Owned by", "Fixture", "Availability"]}
          rows={board.map((p) => ({
            id: p.id,
            cells: [
              <>
                <PlayerCell player={p} />
                {p.is_captain ? <span className="badge ml-1">Captain</span> : null}
                {p.is_vice_captain ? <span className="badge ml-1">Vice</span> : null}
              </>,
              p.proj.toFixed(1),
              `${p.selected_by_percent.toFixed(1)}%`,
              fixtureLabel(p.fixtures),
              availability(p.status, p.chance_of_playing_next_round),
            ],
          }))}
        />
      </section>
      <dl className="stat-strip">
        <div>
          <dt>XI ownership</dt>
          <dd className="stat">{data.ownership.xi_avg_ownership.toFixed(1)}%</dd>
        </div>
        <div>
          <dt>Template in squad</dt>
          <dd className="stat">
            {data.ownership.template_count}
            <span className="caption ml-2">of {data.ownership.squad_size}</span>
          </dd>
        </div>
        <div>
          <dt>Differentials</dt>
          <dd className="stat">{data.ownership.differential_count}</dd>
        </div>
      </dl>
      <div className="grid lg:grid-cols-2 gap-4">
        <section className="insight-card min-w-0">
          <h2 className="insight-title mb-2">Template threats</h2>
          <p className="caption mb-3">High-owned players you don&apos;t have, ranked by ownership × projection.</p>
          <StatTable
            headers={["Player", "Owned by", "Projected", "Threat"]}
            rows={data.template_threats.map((p) => ({
              id: p.id,
              cells: [
                <PlayerCell key="n" player={p} />,
                `${p.selected_by_percent.toFixed(1)}%`,
                p.proj.toFixed(1),
                p.threat.toFixed(0),
              ],
            }))}
          />
        </section>
        <section className="insight-card min-w-0">
          <h2 className="insight-title mb-2">Your differentials</h2>
          <p className="caption mb-3">Squad players under 10% owned.</p>
          <StatTable
            headers={["Player", "Owned by", "Projected"]}
            rows={data.differentials.map((p) => ({
              id: p.id,
              cells: [
                <PlayerCell key="n" player={p} />,
                `${p.selected_by_percent.toFixed(1)}%`,
                p.proj.toFixed(1),
              ],
            }))}
          />
        </section>
      </div>
    </div>
  );
}
