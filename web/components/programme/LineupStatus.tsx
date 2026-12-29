"use client";

import { londonStamp } from "@/components/chat/stamps";
import type { PublicTeam } from "@/lib/api";
import { bookmarkHref } from "@/lib/fpl-bookmark";

function setBookmark(link: HTMLAnchorElement | null) {
  // React blocks javascript: addresses, and this one has to be dragged to the bookmarks bar.
  link?.setAttribute("href", bookmarkHref(window.location.origin));
}

function origin(team: PublicTeam) {
  const when = team.lineup_saved_at ? ` ${londonStamp(team.lineup_saved_at)}` : "";
  if (team.lineup_source === "fpl") return `Your current lineup, sent from FPL${when}.`;
  if (team.lineup_source === "manual") return `Your current lineup, edited here${when}.`;
  if (team.after_free_hit) {
    return `Your squad from before your Gameweek ${team.event} Free Hit. FPL hides changes made since then.`;
  }
  return `Your lineup at the Gameweek ${team.event} deadline. FPL hides changes made since then.`;
}

export function LineupStatus({
  team,
  busy,
  onEdit,
  onReset,
}: {
  team: PublicTeam;
  busy: boolean;
  onEdit: () => void;
  onReset: () => void;
}) {
  const saved = team.lineup_source === "fpl" || team.lineup_source === "manual";
  return (
    <div className="lineup-status mb-4">
      <p className="caption">{origin(team)}</p>
      <div className="lineup-actions">
        <button type="button" className="btn-text" onClick={onEdit} disabled={busy}>
          Edit lineup
        </button>
        {saved ? (
          <button type="button" className="btn-text" onClick={onReset} disabled={busy}>
            Go back to the published lineup
          </button>
        ) : null}
      </div>
      <details className="lineup-sync">
        <summary>Update from FPL in one click</summary>
        <ol className="caption">
          <li>
            Drag this button to your bookmarks bar:{" "}
            <a ref={setBookmark} className="lineup-bookmark" onClick={(event) => event.preventDefault()}>
              Send to FPLBud
            </a>
          </li>
          <li>After you save a change on the FPL site, click the bookmark there.</li>
        </ol>
        <p className="caption">
          It sends your lineup, captain, bank and free transfers. Your FPL login stays on the FPL site. On a phone, use
          Edit lineup instead.
        </p>
      </details>
    </div>
  );
}
