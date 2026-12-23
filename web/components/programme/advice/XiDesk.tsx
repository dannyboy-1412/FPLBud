import type { ReactNode } from "react";
import { ReasonCard, Warnings } from "@/components/programme/advice/Versus";
import { Pitch, Shirt } from "@/components/programme/Pitch";
import type { LineupChange, PublicTeam, SuggestedXi } from "@/lib/api";
import type { SquadPlayer } from "@/lib/lineup";
import { percent, signed } from "@/lib/squad-advice";

// Below this the two players are level, and either choice is fine.
const LEVEL = 0.15;

function Change({ change, advice }: { change: LineupChange; advice: SuggestedXi }) {
  const out = advice.players[change.out_id];
  const into = advice.players[change.in_id];
  return (
    <article className="swap">
      <header>
        <span className="swap-player is-in">
          <Shirt club={into?.team_short} />
          <span>
            <span className="duel-tag">Start</span>
            <span className="swap-name">{change.in_name}</span>
          </span>
          <span className="nums">{into?.proj?.toFixed(1)}</span>
        </span>
        <span className="swap-player is-out">
          <Shirt club={out?.team_short} />
          <span>
            <span className="duel-tag">Bench</span>
            <span className="swap-name">{change.out_name}</span>
          </span>
          <span className="nums">{out?.proj?.toFixed(1)}</span>
        </span>
        <span className="swap-gain">
          <span className="stat">{signed(change.gain)}</span>
          <span className="caption">{change.gain < LEVEL ? "a coin toss" : "pts"}</span>
        </span>
      </header>
      <ul className="reason-grid is-compact">
        {change.reasons.slice(0, 2).map((reason) => (
          <ReasonCard key={reason.title} reason={reason} outName={change.out_name} inName={change.in_name} />
        ))}
      </ul>
      <Warnings title="Against it" items={change.warnings.slice(0, 1)} />
    </article>
  );
}

function CaptainRace({ advice }: { advice: SuggestedXi }) {
  const [first, second] = advice.captain;
  const top = Math.max(0.1, ...advice.captain.map((player) => player.points));
  const level = first && second && first.points - second.points < LEVEL;
  return (
    <section className="panel">
      <h3>Who gets the armband</h3>
      <p className="caption">
        Points with the captain&apos;s double.
        {level ? ` ${first.name} and ${second.name} are almost level, so go with the one you trust.` : ""}
      </p>
      <ol className="captains">
        {advice.captain.map((player) => (
          <li key={player.id} className={player.id === advice.captain_id ? "is-captain" : undefined}>
            <p className="captain-line">
              <span className="captain-name">{player.name}</span>
              {player.id === advice.captain_id ? <span className="captain-tag is-c">Captain</span> : null}
              {player.id === advice.vice_id ? <span className="captain-tag">Vice</span> : null}
              {player.is_current ? <span className="captain-tag">Yours now</span> : null}
              <span className="nums">{(player.points * 2).toFixed(1)}</span>
            </p>
            <span className="captain-track" aria-hidden>
              <span style={{ width: `${(Math.max(player.points, 0) / top) * 100}%` }} />
            </span>
            <p className="caption">{player.note}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Bench({ advice }: { advice: SuggestedXi }) {
  const name = (id: number) => advice.players[id]?.web_name ?? "A player";
  return (
    <section className="panel">
      <h3>Bench order</h3>
      <p className="caption">How likely each one is to come on, if your starters miss out.</p>
      <ol className="bench-order">
        {advice.bench_notes.map((note, index) => (
          <li key={note.id}>
            <span className="bench-place">{index === 0 ? "GK" : index}</span>
            <span>{name(note.id)}</span>
            <span className="caption nums">{note.points.toFixed(1)} pts</span>
            <span className="nums">{note.needed < 0.01 ? "under 1%" : percent(note.needed)}</span>
          </li>
        ))}
      </ol>
      {advice.close_calls.map((call) => (
        <p key={call.bench_id} className="caption mt-3">
          {call.gap < 0.05
            ? `${name(call.starter_id)} and ${name(call.bench_id)} are level. Start whichever you prefer.`
            : `${name(call.starter_id)} starts ahead of ${name(call.bench_id)} by only ${call.gap.toFixed(1)}.`}
        </p>
      ))}
    </section>
  );
}

function headline(advice: SuggestedXi) {
  if (advice.gain < 0.05) return "You already have it right";
  if (advice.changes.length) return "There are points on your bench";
  return "Right players, better captain";
}

export function XiDesk({
  team,
  placed,
  advice,
  saving,
  error,
  onUse,
}: {
  team: PublicTeam;
  placed: PublicTeam;
  advice: SuggestedXi;
  saving: boolean;
  error: ReactNode;
  onUse: (players: SquadPlayer[]) => void;
}) {
  const settled = advice.gain < 0.05;
  const starting = new Set(team.squad_players.filter((p) => p.squad_position <= 11).map((p) => p.element));
  return (
    <div className="desk">
      <section className="verdict">
        <div className="verdict-copy">
          <p className="kicker">Gameweek {advice.gameweek}. Your best 11</p>
          <h2>{headline(advice)}</h2>
          <p className="verdict-summary">{advice.summary}</p>
          {advice.matches_current ? null : (
            <div className="verdict-action">
              <button type="button" className={`btn ${settled ? "btn-secondary" : "btn-primary"}`} onClick={() => onUse(placed.squad_players)} disabled={saving}>
                {saving ? "Saving…" : "Use this lineup"}
              </button>
              <p className="caption">
                {settled ? "The only differences are small, such as the bench order. " : ""}Saves it here. You still set
                it on the FPL site.
              </p>
            </div>
          )}
          {error}
        </div>
        <div className="verdict-figures">
          <p className="verdict-number">
            <span className="stat-xl">{settled ? advice.points.toFixed(1) : signed(advice.gain)}</span>
            <span className="caption">{settled ? "projected points" : "projected points this week"}</span>
          </p>
          {settled ? null : (
            <dl className="before-after">
              <div>
                <dt>Your lineup now</dt>
                <dd className="nums">{advice.current_points.toFixed(1)}</dd>
              </div>
              <div>
                <dt>This one</dt>
                <dd className="nums">{advice.points.toFixed(1)}</dd>
              </div>
            </dl>
          )}
        </div>
      </section>
      <div className="xi-board">
        <div className="xi-pitch">
          <Pitch team={placed} incomingIds={advice.starters.filter((id) => !starting.has(id))} />
          <Bench advice={advice} />
        </div>
        <div className="xi-notes">
          {advice.changes.map((change) => (
            <Change key={change.in_id} change={change} advice={advice} />
          ))}
          <CaptainRace advice={advice} />
        </div>
      </div>
    </div>
  );
}
