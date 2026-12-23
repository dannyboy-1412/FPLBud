"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { parseSyncHash, type CurrentLineup } from "@/lib/lineup";
import { saveCurrentLineup } from "@/lib/server/actions";

const FPL_ORIGIN = "https://fantasy.premierleague.com";

type SyncState =
  | { step: "reading" }
  | { step: "confirm"; lineup: CurrentLineup }
  | { step: "saving" }
  | { step: "failed"; message: string };

function cameFromFpl() {
  try {
    return new URL(document.referrer).origin === FPL_ORIGIN;
  } catch {
    return false;
  }
}

/** Where the FPL bookmark lands. The lineup is in the address after the #, so it never reaches a server log. */
export function SyncReceiver() {
  const router = useRouter();
  const [state, setState] = useState<SyncState>({ step: "reading" });
  const started = useRef(false);

  async function save(lineup: CurrentLineup) {
    setState({ step: "saving" });
    const result = await saveCurrentLineup(lineup).catch(() => ({ error: "We can't reach the press room right now." }));
    if (result.error) {
      setState({ step: "failed", message: result.error });
      return;
    }
    router.replace("/dashboard");
  }

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const parsed = parseSyncHash(window.location.hash, Date.now());
    window.history.replaceState(null, "", window.location.pathname);
    // Read after mount because the server never sees the part of an address after the #.
    queueMicrotask(() => {
      if ("error" in parsed) setState({ step: "failed", message: parsed.error });
      // Any site can link here, so only a click on the FPL site saves without asking.
      else if (cameFromFpl()) void save(parsed.lineup);
      else setState({ step: "confirm", lineup: parsed.lineup });
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (state.step === "confirm") {
    return (
      <div className="mt-4 max-w-md">
        <p className="prose-body">
          This replaces your lineup in FPLBud for the next gameweek. Only continue if you just clicked the FPLBud bookmark
          on the FPL site.
        </p>
        <button type="button" className="btn btn-primary mt-4" onClick={() => void save(state.lineup)}>
          Use this lineup
        </button>
      </div>
    );
  }
  if (state.step === "failed") {
    return (
      <div className="mt-4 max-w-md">
        <p className="prose-body" role="alert">
          {state.message}
        </p>
        <p className="mt-4">
          <Link href="/dashboard" className="btn btn-secondary">
            Back to your team
          </Link>
        </p>
      </div>
    );
  }
  return (
    <p className="caption mt-4" role="status">
      {state.step === "saving" ? "Saving your lineup…" : "Reading your lineup…"}
    </p>
  );
}
