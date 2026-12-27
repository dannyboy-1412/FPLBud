"use client";

import { useId, useState } from "react";
import { PairTable, ReasonCard, Warnings, WeekCell } from "@/components/programme/advice/Versus";
import { Shirt } from "@/components/programme/Pitch";
import { LensMeter, TierLabel } from "@/components/programme/Tier";
import { WhyPitch } from "@/components/programme/WhyPitch";
import type { AdvicePlayer, Lens, PublicTeam, SuggestedTransfers, TransferMove, TransferOption } from "@/lib/api";
import {
  applyOption,
  lensPairs,
  money,
  nextMoveLine,
  optionKey,
  optionLabel,
  optionStamp,
  optionTitle,
  weeksBetter,
} from "@/lib/squad-advice";

const CHANGES = {
  up: { label: "Better", path: "M6 10V2M2.5 5.5 6 2l3.5 3.5" },
  same: { label: "Same", path: "M2 6h8" },
  down: { label: "Weaker", path: "M6 2v8M2.5 6.5 6 10l3.5-3.5" },
};

const STRENGTHS = { clear: "Clear upgrade", slight: "Slight upgrade", level: "Level", worse: "Step down" };

function freeTransfers(count: number) {
  if (count === 0) return "No free transfer";
  return count === 1 ? "1 free transfer" : `${count} free transfers`;
}

function Weeks({ option }: { option: TransferOption }) {
  return (
    <ul className="weeks">
      {option.weeks.map((week) => (
        <li key={week.gw} className={`is-${week.change}`}>
          <span>GW{week.gw}</span>
          <svg viewBox="0 0 12 12" aria-hidden>
            <path d={CHANGES[week.change].path} />
          </svg>
          <span>{CHANGES[week.change].label}</span>
        </li>
      ))}
    </ul>
  );
}

function Verdict({ advice, option }: { advice: SuggestedTransfers; option: TransferOption }) {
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
        <span className={`stamp is-${option.verdict}`}>{optionStamp(option)}</span>
      </div>
      <div className="verdict-figures">
        {option.moves.length ? (
          <div>
            <h3>{weeksBetter(option)}</h3>
            <p className="caption">Your best 11, against making no move.</p>
            <Weeks option={option} />
          </div>
        ) : (
          <p className="verdict-number">
            <span className="stat-xl">{option.free_next}</span>
            <span className="caption">
              free {option.free_next === 1 ? "transfer" : "transfers"} {advice.gameweeks[0] < 38 ? `in GW${advice.gameweeks[0] + 1}` : "left"}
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
                <strong>{optionStamp(option)}</strong>
                <span className="caption">
                  {option.moves.length ? weeksBetter(option) : `${freeTransfers(option.free_next)} next week`}
                </span>
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

function DuelSide({ player, side }: { player: AdvicePlayer; side: "out" | "in" }) {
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
      {player.tier ? <TierLabel tier={player.tier} /> : null}
    </span>
  );
}

function role(move: TransferMove, weeks: number) {
  if (move.in_starts === 0) return "Improves your bench";
  if (move.out_starts === 0) return `Joins your best 11 in ${move.in_starts} of ${weeks} gameweeks`;
  if (move.in_starts === weeks) return "Starts every gameweek for you";
  return `Starts ${move.in_starts} of ${weeks} gameweeks for you`;
}

function LensCell({ lens }: { lens: Lens | null }) {
  if (!lens) return <p>Doesn&apos;t apply</p>;
  return (
    <>
      <LensMeter grade={lens.grade} />
      <p>{lens.text}</p>
    </>
  );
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
  return (
    <article className="duel">
      <button type="button" className="duel-head" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)}>
        <DuelSide player={out} side="out" />
        <span className="duel-gain">
          <svg viewBox="0 0 40 12" aria-hidden>
            <path d="M1 6h36M32 1.5l5 4.5-5 4.5" />
          </svg>
          <span>{STRENGTHS[move.strength]}</span>
        </span>
        <DuelSide player={into} side="in" />
        <span className="duel-foot">
          <span>
            {role(move, weeks)}.{move.freed > 0 ? ` Frees ${money(move.freed)}.` : ""}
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
            <PairTable
              title="How we judge them"
              note="Five bars is best."
              outName={move.out_name}
              inName={move.in_name}
              rows={lensPairs(out.lenses, into.lenses).map((pair) => ({
                key: pair.key,
                label: pair.label,
                out: <LensCell lens={pair.out} />,
                in: <LensCell lens={pair.in} />,
              }))}
            />
            <PairTable
              title="Fixtures ahead"
              note="The stronger the fixture colour, the harder the game."
              outName={move.out_name}
              inName={move.in_name}
              rows={out.weeks.map((week, index) => ({
                key: String(week.gw),
                label: `GW${week.gw}`,
                out: <WeekCell week={week} />,
                in: <WeekCell week={into.weeks[index]} />,
              }))}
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
                      <TierLabel tier={rival.tier} />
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
      <Verdict advice={advice} option={option} />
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
          <WhyPitch team={after} incomingIds={option.moves.map((move) => move.in_id)} />
        </section>
      ) : null}
      <p className="caption desk-note">
        Moves are judged on minutes, chances, defence and fixtures. How many people own a player plays no part. FPLBud
        never suggests a points hit.
      </p>
    </div>
  );
}
