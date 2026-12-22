"use client";

import { useActionState, useEffect, useState } from "react";
import { useFormStatus } from "react-dom";
import { TeamIdInput } from "@/components/programme/TeamIdInput";
import { lookupTeam, saveTeam, type LookupState, type SaveTeamState } from "@/lib/server/actions";
import { teamIdErrorMessage } from "@/lib/team-id";

const idleLookup: LookupState = { status: "idle" };
const idleSave: SaveTeamState = {};

function SaveButton() {
  const { pending } = useFormStatus();
  return (
    <button type="submit" className="btn btn-primary mt-4" disabled={pending}>
      {pending ? "Saving your team..." : "This is my team"}
    </button>
  );
}

export function OnboardingForm() {
  const [lookup, lookupAction] = useActionState(lookupTeam, idleLookup);
  const [save, saveAction] = useActionState(saveTeam, idleSave);
  const [dismissed, setDismissed] = useState(false);
  useEffect(() => {
    setDismissed(false);
  }, [lookup]);
  const error = lookup.status === "error" ? teamIdErrorMessage(lookup.error) : null;
  const preview = lookup.status === "ok" && !dismissed ? lookup.team : null;

  return (
    <>
      <div className="mt-8 max-w-xl">
        <TeamIdInput action={lookupAction} error={error} />
      </div>
      {preview ? (
        <div className="panel mt-8 max-w-xl">
          <p className="kicker">Is this your team?</p>
          <h2 className="mt-2">{preview.name}</h2>
          <p className="caption">{preview.manager}</p>
          {preview.overall_rank ? <p className="caption">Overall rank {preview.overall_rank.toLocaleString("en-GB")}</p> : null}
          <form action={saveAction}>
            <input type="hidden" name="entryId" value={preview.entry_id} />
            <SaveButton />
            <button type="button" className="btn-text ml-3" onClick={() => setDismissed(true)}>
              Not you? Try again
            </button>
          </form>
          {save.error ? <p className="caption text-claret mt-3">{save.error}</p> : null}
        </div>
      ) : null}
    </>
  );
}
