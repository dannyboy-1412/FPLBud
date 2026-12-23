"use client";

import { useId, useState } from "react";
import { PairChart, ReasonCard, Warnings } from "@/components/programme/advice/Versus";
import { Pitch, Shirt } from "@/components/programme/Pitch";
import type { AdvicePlayer, PublicTeam, SuggestedTransfers, TransferMove, TransferOption } from "@/lib/api";
import {
  applyOption,
  money,
  nextMoveLine,
  optionKey,
  optionLabel,
  optionTitle,
  percent,
  signed,
  sourceRows,
} from "@/lib/squad-advice";

const STAMPS = { strong: "Strong move", good: "Good move", close: "Close call", hold: "Hold" };

function freeTransfers(count: number) {
  if (count === 0) return "No free transfer";
  return count === 1 ? "1 free transfer" : `${count} free transfers`;
}

function WeeklyGain({ option }: { option: TransferOption }) {
  const gains = option.by_gw.map((week) => ({ gw: week.gw, gain: week.points - week.roll }));
  const top = Math.max(1, ...gains.map((week) => Math.abs(week.gain)));
  return (
    <div className="weekly-gain">
      <p className="caption">Extra points for your team</p>
      <ul>
        {gains.map((week) => (
          <li key={week.gw}>
            <span className="caption">GW{week.gw}</span>
            <span className={`weekly-track${week.gain < 0 ? " is-down" : ""}`} aria-hidden>
              <span style={{ width: `${(Math.abs(week.gain) / top) * 100}%` }} />
            </span>
            <span className="nums">{signed(week.gain)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Odds({ odds }: { odds: number }) {
  return (
    <div className="odds">
      <p>
        <strong className="nums">{percent(odds)}</strong> chance this pays off
      </p>
      <span className="odds-track" aria-hidden>
        <span style={{ width: percent(odds) }} />
        <i />
      </span>
      <p className="caption">Halfway is a coin toss. Football is noisy, so even a strong move can lose.</p>
    </div>
  );
}

function Verdict({ advice, option, chosen }: { advice: SuggestedTransfers; option: TransferOption; chosen: TransferOption }) {
  const moving = option.moves.length > 0;
  const next = nextMoveLine(option, advice.gameweeks[0]);
  return (
    <section className="verdict" aria-live="polite">
      <div className="verdict-copy">
        <p className="kicker">
          Gameweek {advice.gameweeks[0]}. {freeTransfers(advice.free_transfers)}, {money(advice.bank)} in the bank
        </p>
        {option.moves.length > 2 ? (
          <>
            <h2>Make these {option.moves.length} transfers</h2>
            <ul className="verdict-moves">
              {option.moves.map((move) => (
                <li key={move.in_id}>
                  <span>{move.out_name}</span> for <strong>{move.in_name}</strong>
                </li>
              ))}
            </ul>
          </>
        ) : (
          <h2>{option.chosen ? advice.headline : optionTitle(option)}</h2>
        )}
        <p className="verdict-summary">{option.summary}</p>
        {next ? <p className="caption">{next}</p> : null}
        {option.chosen ? <span className={`stamp is-${advice.verdict}`}>{STAMPS[advice.verdict]}</span> : null}
      </div>
      <div className="verdict-figures">
        {moving ? (
          <>
            <p className="verdict-number">
              <span className="stat-xl">{signed(option.gain)}</span>
              <span className="caption">points over {advice.gameweeks.length} gameweeks</span>
            </p>
            <WeeklyGain option={option} />
            {option.odds != null ? <Odds odds={option.odds} /> : null}
          </>
        ) : (
          <p className="verdict-number">
            <span className="stat-xl">{option.chosen ? option.free_next : signed(-chosen.edge)}</span>
            <span className="caption">
              {option.chosen
                ? `free ${option.free_next === 1 ? "transfer" : "transfers"} in GW${advice.gameweeks[0] + 1}`
                : "points against our pick"}
            </span>
          </p>
        )}
      </div>
    </section>
  );
}

function OptionStrip({
  options,
  chosen,
  viewing,
  onView,
}: {
  options: TransferOption[];
  chosen: TransferOption;
  viewing: string;
  onView: (key: string) => void;
}) {
  if (options.length < 2) return null;
  return (
    <section aria-label="Your options">
      <p className="kicker">Compare your options</p>
      <p className="caption">Points against waiting a week, with next week&apos;s best moves counted either way.</p>
      <div className="option-strip">
        {options.map((option) => {
          const key = optionKey(option);
          return (
            <button
              key={key}
              type="button"
              className={`option-card${option.chosen ? " is-pick" : ""}`}
              aria-pressed={key === viewing}
              onClick={() => onView(key)}
            >
              <span className="option-label">{optionLabel(option, chosen)}</span>
              <span className="option-title">{optionTitle(option)}</span>
              <span className="option-figure">
                <span className="stat">{option.moves.length ? signed(option.edge) : "0.0"}</span>
                <span className="caption">
                  {option.moves.length
                    ? `${signed(option.gain)} from the ${option.moves.length === 1 ? "move" : "moves"} alone`
                    : `${freeTransfers(option.free_next)} next week`}
                </span>
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

function DuelSide({ player, side, points }: { player: AdvicePlayer; side: "out" | "in"; points: number }) {
  return (
    <span className={`duel-side is-${side}`}>
      <Shirt club={player.team_short} />
      <span className="duel-who">
        <span className="duel-tag">{side === "out" ? "Out" : "In"}</span>
        <span className="duel-name">{player.web_name}</span>
        <span className="caption">
          {player.team_short}, {money(player.now_cost)}
        </span>
      </span>
      <span className="duel-points">
        <span className="stat">{points.toFixed(1)}</span>
        <span className="caption">pts</span>
      </span>
    </span>
  );
}

function role(move: TransferMove, weeks: number) {
  if (move.in_starts === 0) return "Improves your bench";
  if (move.out_starts === 0) return `Joins your best 11 in ${move.in_starts} of ${weeks} gameweeks`;
  if (move.in_starts === weeks) return "Starts every gameweek for you";
  return `Starts ${move.in_starts} of ${weeks} gameweeks for you`;
}

function Duel({
  move,
  players,
  weeks,
  open: initiallyOpen,
}: {
  move: TransferMove;
  players: Record<string, AdvicePlayer>;
  weeks: number;
  open: boolean;
}) {
  const [open, setOpen] = useState(initiallyOpen);
  const panel = useId();
  const out = players[move.out_id];
  const into = players[move.in_id];
  if (!out || !into) return null;
  const total = (player: AdvicePlayer) => player.weeks.reduce((sum, week) => sum + week.points, 0);
  return (
    <article className="duel">
      <button type="button" className="duel-head" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)}>
        <DuelSide player={out} side="out" points={total(out)} />
        <span className="duel-gain">
          <svg viewBox="0 0 40 12" aria-hidden>
            <path d="M1 6h36M32 1.5l5 4.5-5 4.5" />
          </svg>
          <span className="nums">{signed(move.gain)}</span>
        </span>
        <DuelSide player={into} side="in" points={total(into)} />
        <span className="duel-foot">
          <span>
            {role(move, weeks)}. {percent(move.odds)} chance {move.in_name} outscores {move.out_name}.
          </span>
          <span className="duel-more">{open ? "Hide the working" : "See why"}</span>
        </span>
      </button>
      {open ? (
        <div id={panel} className="duel-body">
          <section>
            <h3>Why {move.in_name}</h3>
            <ul className="reason-grid">
              {move.reasons.map((reason) => (
                <ReasonCard key={reason.title} reason={reason} outName={move.out_name} inName={move.in_name} />
              ))}
            </ul>
          </section>
          <div className="duel-charts">
            <PairChart
              title="Projected points by gameweek"
              note="The stronger the colour, the harder the fixture."
              outName={move.out_name}
              inName={move.in_name}
              rows={out.weeks.map((week, index) => ({
                key: String(week.gw),
                label: `GW${week.gw}`,
                out: week.points,
                in: into.weeks[index]?.points ?? 0,
                outFixtures: week.fixtures,
                inFixtures: into.weeks[index]?.fixtures ?? [],
              }))}
            />
            <PairChart
              title="Where the points come from"
              outName={move.out_name}
              inName={move.in_name}
              rows={sourceRows(out, into)}
            />
          </div>
          <div className="duel-extra">
            <Warnings title="Worth knowing first" items={move.warnings} />
            {move.rivals.length ? (
              <section>
                <p className="kicker">Who else we looked at</p>
                <ul className="rivals">
                  {move.rivals.map((rival) => (
                    <li key={rival.id} className={`is-${rival.kind}`}>
                      <span className="rival-name">{rival.name}</span>
                      <span className="nums">{rival.points.toFixed(1)}</span>
                      <span className="caption">{rival.note}</span>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
          </div>
        </div>
      ) : null}
    </article>
  );
}

export function TransferDesk({ team, advice }: { team: PublicTeam; advice: SuggestedTransfers }) {
  const chosen = advice.options.find((option) => option.chosen) ?? advice.options[0];
  const [viewing, setViewing] = useState(optionKey(chosen));
  const option = advice.options.find((item) => optionKey(item) === viewing) ?? chosen;
  const after = applyOption(team, option, advice.players);
  return (
    <div className="desk">
      <Verdict advice={advice} option={option} chosen={chosen} />
      <OptionStrip options={advice.options} chosen={chosen} viewing={viewing} onView={setViewing} />
      {option.moves.length ? (
        <section className="duels" aria-label="The moves">
          {option.moves.map((move, index) => (
            <Duel
              key={`${viewing}:${move.in_id}`}
              move={move}
              players={advice.players}
              weeks={advice.gameweeks.length}
              open={index === 0}
            />
          ))}
          <Warnings title="Before you confirm" items={option.warnings} />
        </section>
      ) : null}
      {after ? (
        <section>
          <h3 className="desk-title">
            {option.moves.length ? "Your team after it" : "Your best team as it is"} in GW{advice.gameweeks[0]}
          </h3>
          <Pitch team={after} incomingIds={option.moves.map((move) => move.in_id)} />
        </section>
      ) : null}
      <p className="caption desk-note">
        Points come from expected goals, assists, clean sheets, minutes and fixtures. Price, ownership and transfers play
        no part. FPLBud never suggests a points hit.
      </p>
    </div>
  );
}
