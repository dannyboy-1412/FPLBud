"use client";

import { useRef, useState, useTransition, type KeyboardEvent } from "react";
import { TransferDesk } from "@/components/programme/advice/TransferDesk";
import { XiDesk } from "@/components/programme/advice/XiDesk";
import { GoogleButton } from "@/components/programme/GoogleButton";
import { LineupStatus } from "@/components/programme/LineupStatus";
import { Pitch } from "@/components/programme/Pitch";
import { DeskSkeleton } from "@/components/programme/Skeletons";
import { WhyPitch } from "@/components/programme/WhyPitch";
import type { PublicTeam, SuggestedTransfers, SuggestedXi } from "@/lib/api";
import { lineupKey, setArmband, squadScore, swapPlayers, toPicks, type SquadPlayer } from "@/lib/lineup";
import {
  fetchSuggestedTransfers,
  fetchSuggestedXi,
  resetCurrentLineup,
  saveCurrentLineup,
} from "@/lib/server/actions";
import { applyLineup, applyOption, signed } from "@/lib/squad-advice";

export type PitchLineup = "ready" | "locked";

type PitchTab = "squad" | "suggested" | "transfers";

/** Chat covers the suggested 11 and transfers, so their tabs are hidden. Set to true to bring them back. */
const SHOW_SUGGESTION_TABS: boolean = false;

const TABS: PitchTab[] = ["squad", "suggested", "transfers"];

function PitchViewToggle({
  tab,
  locked,
  onSelect,
  onPoint,
}: {
  tab: PitchTab;
  locked: boolean;
  onSelect: (tab: PitchTab) => void;
  onPoint: (tab: PitchTab) => void;
}) {
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const index = TABS.indexOf(tab);
    if (event.key === "ArrowLeft" && index > 0) {
      event.preventDefault();
      const next = TABS[index - 1];
      onSelect(next);
      document.getElementById(`pitch-tab-${next}`)?.focus();
      return;
    }
    if (event.key === "ArrowRight" && index < TABS.length - 1 && !locked) {
      event.preventDefault();
      const next = TABS[index + 1];
      onSelect(next);
      document.getElementById(`pitch-tab-${next}`)?.focus();
    }
  }

  const thumb =
    tab === "transfers" ? " is-transfers" : tab === "suggested" ? " is-suggested" : "";

  return (
    <div className="pitch-toggle">
      <div role="tablist" aria-label="Pitch view" className="pitch-toggle-track" onKeyDown={onKeyDown}>
        <span aria-hidden className={`pitch-toggle-thumb${thumb}`} />
        <div className="pitch-toggle-options">
          <button
            type="button"
            role="tab"
            id="pitch-tab-squad"
            aria-selected={tab === "squad"}
            aria-controls="pitch-tab-panel"
            tabIndex={tab === "squad" ? 0 : -1}
            onClick={() => onSelect("squad")}
          >
            Your squad
          </button>
          <button
            type="button"
            role="tab"
            id="pitch-tab-suggested"
            aria-selected={tab === "suggested"}
            aria-controls="pitch-tab-panel"
            tabIndex={tab === "suggested" ? 0 : -1}
            disabled={locked}
            onPointerEnter={() => onPoint("suggested")}
            onClick={() => onSelect("suggested")}
          >
            Suggested 11
          </button>
          <button
            type="button"
            role="tab"
            id="pitch-tab-transfers"
            aria-selected={tab === "transfers"}
            aria-controls="pitch-tab-panel"
            tabIndex={tab === "transfers" ? 0 : -1}
            disabled={locked}
            onPointerEnter={() => onPoint("transfers")}
            onClick={() => onSelect("transfers")}
          >
            Transfers
          </button>
        </div>
      </div>
    </div>
  );
}

function LineupEditor({
  draft,
  before,
  selected,
  changed,
  saving,
  onArmband,
  onSave,
  onCancel,
}: {
  draft: SquadPlayer[];
  /** Squad score of the lineup being edited, before any change. */
  before: number | null;
  selected: number | null;
  changed: boolean;
  saving: boolean;
  onArmband: (role: "captain" | "vice") => void;
  onSave: () => void;
  onCancel: () => void;
}) {
  const player = draft.find((row) => row.element === selected);
  const score = squadScore(draft);
  const change = signed(score != null && before != null ? score - before : 0);
  const starts = player != null && player.squad_position <= 11;
  return (
    <div className="lineup-status mb-4">
      {score != null ? (
        <p className="lineup-total" aria-live="polite">
          <span className="stat">{score.toFixed(1)}</span>
          <span className="caption">/10 squad score</span>
          {change !== "0.0" ? (
            <span className={`lineup-change${change.startsWith("−") ? " is-down" : ""}`}>{change}</span>
          ) : null}
        </p>
      ) : null}
      <p className="caption" role="status">
        {player
          ? `Tap who ${player.web_name} should swap with.`
          : "Tap a player to swap them or give them the armband. This doesn't change your team on FPL."}
      </p>
      <div className="lineup-actions">
        <button type="button" className="btn btn-primary" onClick={onSave} disabled={!changed || saving}>
          {saving ? "Saving…" : "Save lineup"}
        </button>
        <button type="button" className="btn btn-secondary" onClick={onCancel} disabled={saving}>
          Cancel
        </button>
        {starts && !player.is_captain ? (
          <button type="button" className="btn-text" onClick={() => onArmband("captain")} disabled={saving}>
            Make captain
          </button>
        ) : null}
        {starts && !player.is_vice_captain ? (
          <button type="button" className="btn-text" onClick={() => onArmband("vice")} disabled={saving}>
            Make vice-captain
          </button>
        ) : null}
      </div>
    </div>
  );
}

const MISMATCH = "This suggestion doesn't match the squad on screen. Refresh the page.";
const UNREACHABLE = "We can't reach the press room right now.";

type Loaded<T> = { data: T } | { error: string } | null;

/** Fetches once, when a tab is first opened or pointed at. A failed fetch can be tried again. */
function useSuggestion<T>(fetchIt: () => Promise<Loaded<T>>) {
  const [loaded, setLoaded] = useState<Loaded<T>>(null);
  const busy = useRef(false);
  async function load() {
    if (busy.current) return;
    busy.current = true;
    setLoaded(null);
    setLoaded(await fetchIt().catch(() => ({ error: UNREACHABLE })));
    busy.current = false;
  }
  return { loaded, load, open: () => (loaded ? undefined : load()) };
}

function LoadError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <p className="caption" role="alert">
      {message}{" "}
      <button type="button" className="btn-text" onClick={onRetry}>
        Try again
      </button>
    </p>
  );
}

export function PitchSwitcher({ team, lineup }: { team: PublicTeam; lineup: PitchLineup }) {
  const [tab, setTab] = useState<PitchTab>("squad");
  const [draft, setDraft] = useState<SquadPlayer[] | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [lineupError, setLineupError] = useState<string | null>(null);
  const [saving, startSaving] = useTransition();
  const locked = lineup === "locked";

  const xi = useSuggestion<{ advice: SuggestedXi; placed: PublicTeam }>(async () => {
    const next = await fetchSuggestedXi();
    if ("error" in next) return next;
    const placed = applyLineup(team, next.lineup);
    return placed ? { data: { advice: next.lineup, placed } } : { error: MISMATCH };
  });
  const transfers = useSuggestion<SuggestedTransfers>(async () => {
    const next = await fetchSuggestedTransfers();
    if ("error" in next) return next;
    const fits = next.advice.options.every((option) => applyOption(team, option, next.advice.players));
    return fits ? { data: next.advice } : { error: MISMATCH };
  });

  function warm(next: PitchTab) {
    if (locked) return;
    if (next === "suggested") void xi.open();
    if (next === "transfers") void transfers.open();
  }

  function onSelect(next: PitchTab) {
    if (locked && next !== "squad") return;
    setTab(next);
    setLineupError(null);
    warm(next);
  }

  function edit(next: SquadPlayer[] | null) {
    setDraft(next);
    setSelected(null);
    setLineupError(null);
  }

  function pick(element: number) {
    if (!draft) return;
    if (selected == null || selected === element) {
      setSelected(selected === element ? null : element);
      return;
    }
    const swapped = swapPlayers(draft, selected, element);
    if (swapped) edit(swapped);
    // Two starters can't swap, so the second tap picks that player instead.
    else setSelected(element);
  }

  function canPick(element: number) {
    if (!draft || selected == null) return true;
    const starts = (id: number) => (draft.find((player) => player.element === id)?.squad_position ?? 0) <= 11;
    return (starts(selected) && starts(element)) || swapPlayers(draft, selected, element) != null;
  }

  function change(work: () => Promise<{ error?: string }>) {
    setLineupError(null);
    startSaving(async () => {
      const result = await work().catch(() => ({ error: UNREACHABLE }));
      if (result.error) setLineupError(result.error);
      else edit(null);
    });
  }

  function save(players: SquadPlayer[]) {
    const picks = toPicks(players);
    change(() => saveCurrentLineup({ entry_id: team.entry_id, source: "manual", picks }));
  }

  const saveError = lineupError ? (
    <p className="caption text-claret" role="alert">
      {lineupError}
    </p>
  ) : null;

  return (
    <div className="team-section">
      {SHOW_SUGGESTION_TABS ? (
        <PitchViewToggle tab={tab} locked={locked} onSelect={onSelect} onPoint={warm} />
      ) : null}
      {locked ? (
        <div className="max-w-sm">
          <p className="caption mb-2">
            {SHOW_SUGGESTION_TABS
              ? "Save this team to see your best 11 and a transfer plan, with the reasons."
              : "Save this team to edit your lineup and ask about transfers in chat."}
          </p>
          <GoogleButton entryId={team.entry_id} label="Save this team with Google" />
        </div>
      ) : null}
      <div
        id="pitch-tab-panel"
        {...(SHOW_SUGGESTION_TABS ? { role: "tabpanel", "aria-labelledby": `pitch-tab-${tab}` } : {})}
      >
        {tab === "squad" ? (
          <>
            {!locked && !draft ? (
              <LineupStatus
                team={team}
                busy={saving}
                onEdit={() => edit(team.squad_players)}
                onReset={() => change(resetCurrentLineup)}
              />
            ) : null}
            {draft ? (
              <LineupEditor
                draft={draft}
                before={squadScore(team.squad_players)}
                selected={selected}
                changed={lineupKey(draft) !== lineupKey(team.squad_players)}
                saving={saving}
                onArmband={(role) => selected != null && edit(setArmband(draft, selected, role))}
                onSave={() => save(draft)}
                onCancel={() => edit(null)}
              />
            ) : null}
            {saveError}
            {draft ? (
              <Pitch
                team={{ ...team, squad_players: draft }}
                edit={saving ? undefined : { selected, canPick, onPick: pick }}
              />
            ) : (
              <>
                {team.squad_players.some((player) => player.lenses?.length) ? (
                  <p className="caption mb-3">Tap a player to see how we judge them.</p>
                ) : null}
                <WhyPitch team={team} />
              </>
            )}
          </>
        ) : null}
        {tab === "suggested" && !xi.loaded ? <DeskSkeleton label="Picking your best 11" /> : null}
        {tab === "suggested" && xi.loaded && "error" in xi.loaded ? (
          <LoadError message={xi.loaded.error} onRetry={() => void xi.load()} />
        ) : null}
        {tab === "suggested" && xi.loaded && "data" in xi.loaded ? (
          <XiDesk
            team={team}
            placed={xi.loaded.data.placed}
            advice={xi.loaded.data.advice}
            saving={saving}
            error={saveError}
            onUse={save}
          />
        ) : null}
        {tab === "transfers" && !transfers.loaded ? <DeskSkeleton label="Comparing thousands of squads" /> : null}
        {tab === "transfers" && transfers.loaded && "error" in transfers.loaded ? (
          <LoadError message={transfers.loaded.error} onRetry={() => void transfers.load()} />
        ) : null}
        {tab === "transfers" && transfers.loaded && "data" in transfers.loaded ? (
          <TransferDesk team={team} advice={transfers.loaded.data} />
        ) : null}
      </div>
    </div>
  );
}
