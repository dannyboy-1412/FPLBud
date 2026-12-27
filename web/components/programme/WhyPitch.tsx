"use client";

import { useEffect, useId, useRef, useState } from "react";
import { fixtureText, Pitch, pitchCardId, Shirt } from "@/components/programme/Pitch";
import { LensMeter, TierLabel } from "@/components/programme/Tier";
import type { PublicTeam } from "@/lib/api";
import type { SquadPlayer } from "@/lib/lineup";

function WhyPanel({ id, player, onClose }: { id: string; player: SquadPlayer; onClose: () => void }) {
  const title = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  // The panel sits below the pitch on a phone, so bring it into view for whoever was opened.
  useEffect(() => heading.current?.focus(), [player.element]);
  return (
    <section
      id={id}
      className="why-panel"
      aria-labelledby={title}
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <header>
        <Shirt club={player.team_short} />
        <div>
          <h3 id={title} ref={heading} tabIndex={-1}>
            {player.web_name}
          </h3>
          <p className="caption">
            {player.team_short ? `${player.team_short}, ` : ""}
            {fixtureText(player.fixtures)}
          </p>
        </div>
        {player.tier ? <TierLabel tier={player.tier} /> : null}
        <button type="button" className="why-close" onClick={onClose} aria-label={`Close ${player.web_name}`}>
          <svg viewBox="0 0 16 16" aria-hidden>
            <path d="m4 4 8 8M12 4l-8 8" />
          </svg>
        </button>
      </header>
      {player.news ? <p className="why-news">{player.news}</p> : null}
      <ul className="lens-list">
        {player.lenses?.map((lens) => (
          <li key={lens.key}>
            <span className="lens-label">{lens.label}</span>
            <LensMeter grade={lens.grade} />
            <p>{lens.text}</p>
          </li>
        ))}
      </ul>
      <p className="caption">Five bars is the best a player can get.</p>
    </section>
  );
}

/** A pitch where tapping a player shows what they are judged on. */
export function WhyPitch({ team, incomingIds }: { team: PublicTeam; incomingIds?: number[] }) {
  const [openId, setOpenId] = useState<number | null>(null);
  const panel = useId();
  const player = team.squad_players.find((row) => row.element === openId);

  function close() {
    setOpenId(null);
    if (openId != null) document.getElementById(pitchCardId(openId))?.focus();
  }

  return (
    <div className="why-pitch">
      <div className={player ? "why-layout is-open" : "why-layout"}>
        <Pitch
          team={team}
          incomingIds={incomingIds}
          inspect={{
            open: player ? openId : null,
            panelId: panel,
            onOpen: (element) => (element === openId ? close() : setOpenId(element)),
          }}
        />
        {player ? <WhyPanel id={panel} player={player} onClose={close} /> : null}
      </div>
    </div>
  );
}
