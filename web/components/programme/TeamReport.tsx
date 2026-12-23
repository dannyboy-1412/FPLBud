import { AttentionList } from "@/components/dashboard/stats/AttentionList";
import { POSITIONS } from "@/components/dashboard/stats/format";
import { StatTable } from "@/components/dashboard/stats/StatTable";
import { PitchSwitcher, type PitchLineup } from "@/components/programme/PitchSwitcher";
import type { PlayerRow, PublicTeam, SquadScoreNotes } from "@/lib/api";
import { lineupKey } from "@/lib/lineup";

function scoreLabel(value: number | undefined) {
  if (value == null || Number.isNaN(value)) return "—";
  return value.toFixed(1);
}

export function ReportHeader({
  name,
  manager,
  overallRank,
}: {
  name: string;
  manager: string;
  overallRank?: number | null;
}) {
  return (
    <>
      <p className="kicker">Team report</p>
      <h1 className="mt-1">{name}</h1>
      <p className="caption mt-2">{manager}</p>
      {overallRank ? <p className="caption">Overall rank {overallRank.toLocaleString("en-GB")}</p> : null}
    </>
  );
}

const SCORE_FALLBACK = "How strong your starting 11 looks this week.";
const SCORE_SCALE =
  "Each starter is marked from 0, an ordinary player with a game, up to 10, a premium one. This is the average of the 11.";
const EMPTY_NOTES: SquadScoreNotes = { added: [], short_of_10: [] };

const PROJECTED_SCALE = "Your starting 11 as picked for the next gameweek, with the captain counted twice.";

export function SquadScore({
  value,
  reason,
  notes = EMPTY_NOTES,
  projected,
}: {
  value: number;
  reason?: string;
  notes?: SquadScoreNotes;
  projected?: number | null;
}) {
  const added = (notes?.added ?? []).filter((line) => line.trim());
  const shortOfTen = (notes?.short_of_10 ?? []).filter((line) => line.trim());
  const explained = added.length > 0 || shortOfTen.length > 0;
  return (
    <div className="mt-8 pb-8 border-b border-rule">
      <div className="grid max-w-3xl gap-x-12 gap-y-6 sm:grid-cols-2">
        {projected != null ? (
          <section aria-label="Projected points">
            <p className="kicker">Projected points</p>
            <p className="stat-xl mt-2 flex items-baseline gap-2">
              <span>{scoreLabel(projected)}</span>
              <span className="caption">pts</span>
            </p>
            <p className="caption mt-3 max-w-xs">{PROJECTED_SCALE}</p>
          </section>
        ) : null}
        <section aria-label="Squad score">
          <p className="kicker">Squad score</p>
          <p className="stat-xl mt-2 flex items-baseline gap-2">
            <span>{scoreLabel(value)}</span>
            <span className="caption">/10</span>
          </p>
          <p className={`caption mt-3 ${projected != null ? "max-w-xs" : "max-w-xl"}`}>{SCORE_SCALE}</p>
        </section>
      </div>
      {explained ? (
        <ScoreNotes added={added} shortOfTen={shortOfTen} />
      ) : (
        <p className="mt-3 max-w-xl text-sm leading-relaxed">{reason?.trim() || SCORE_FALLBACK}</p>
      )}
    </div>
  );
}

function ScoreNotes({ added, shortOfTen }: { added: string[]; shortOfTen: string[] }) {
  const both = added.length > 0 && shortOfTen.length > 0;
  return (
    <div className={`mt-5 grid gap-x-12 gap-y-6 ${both ? "max-w-3xl sm:grid-cols-2" : "max-w-xl"}`}>
      {added.length > 0 ? <ScoreNoteList title="Strong picks" items={added} mark="+" markClass="text-racing" /> : null}
      {shortOfTen.length > 0 ? (
        <ScoreNoteList title="Why it isn't a 10" items={shortOfTen} mark="–" markClass="text-ochre" />
      ) : null}
    </div>
  );
}

function ScoreNoteList({
  title,
  items,
  mark,
  markClass,
}: {
  title: string;
  items: string[];
  mark: string;
  markClass: string;
}) {
  return (
    <section aria-label={title}>
      <p className="kicker">{title}</p>
      <ul className="mt-2 space-y-3">
        {items.map((item) => (
          <li key={item} className="flex gap-2 text-sm leading-relaxed">
            <span className={`${markClass} shrink-0 font-semibold`} aria-hidden="true">
              {mark}
            </span>
            <span>{item}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function TeamView({
  team,
  leaders,
  showHeader = true,
  lineup = "locked",
  showStats = true,
}: {
  team: PublicTeam;
  leaders?: Record<number, PlayerRow[]>;
  showHeader?: boolean;
  lineup?: PitchLineup;
  showStats?: boolean;
}) {
  return (
    <>
      {showHeader ? (
        <ReportHeader name={team.name} manager={team.manager} overallRank={team.overall_rank} />
      ) : null}
      <SquadScore
        value={team.squad_score}
        reason={team.squad_score_reason}
        notes={team.squad_score_notes}
        projected={team.projected_points}
      />
      <div className="mt-8">
        {/* A new lineup starts over: suggestions and edits belong to the one they were made for. */}
        <PitchSwitcher key={lineupKey(team.squad_players)} team={team} lineup={lineup} />
      </div>
      {showStats ? <TeamStats team={team} leaders={leaders} /> : null}
    </>
  );
}

function TeamStats({ team, leaders }: { team: PublicTeam; leaders?: Record<number, PlayerRow[]> }) {
  return (
    <>
      <div className="grid md:grid-cols-2 gap-4 mt-10">
        <section className="insight-card">
          <h2 className="insight-title mb-2">Sort out</h2>
          <p className="caption mb-3">A flag, too few starts, or a hard next three.</p>
          <AttentionList players={team.sort_out} empty="Nobody in the squad needs a look this week." />
        </section>
        <section className="insight-card">
          <h2 className="insight-title mb-2">Leave alone</h2>
          <p className="caption mb-3">No flag, starting most weeks, and an easy next three.</p>
          <AttentionList players={team.leave_alone} empty="Nobody in the squad is secure through an easy run." />
        </section>
      </div>
      <div className="grid md:grid-cols-2 xl:grid-cols-4 gap-4 mt-4">
        {POSITIONS.map((position) => (
          <section key={position.id} className="insight-card">
            <h2 className="insight-title mb-2">{position.label}</h2>
            <p className="caption mb-3">Top five by expected points.</p>
            <StatTable
              headers={["Player", "Projected"]}
              rows={(leaders?.[position.id] ?? []).map((player) => ({
                id: player.id,
                cells: [
                  <>
                    {player.web_name} <span className="caption">{player.team_short}</span>
                  </>,
                  player.proj.toFixed(1),
                ],
              }))}
            />
          </section>
        ))}
      </div>
    </>
  );
}
