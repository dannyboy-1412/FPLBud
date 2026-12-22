"use client";

import { FormEvent, useState } from "react";
import { useFormStatus } from "react-dom";
import { ArrowRight } from "@phosphor-icons/react";
import { parseTeamId } from "@/lib/team-id";

function SubmitIcon({ pending }: { pending: boolean }) {
  if (pending) {
    return (
      <span className="inline-block w-[18px] h-[18px] border-2 border-current border-t-transparent rounded-full animate-spin" />
    );
  }
  return (
    <ArrowRight size={18} weight="bold" aria-hidden />
  );
}

function Fields({
  value,
  error,
  onChange,
}: {
  value: string;
  error?: string | null;
  onChange: (value: string) => void;
}) {
  const { pending } = useFormStatus();
  const helpId = "team-id-help";
  return (
    <>
      <label className="id-label" htmlFor="team-id">
        Your FPL team ID
      </label>
      <div className={error ? "id-box is-invalid" : "id-box"}>
        <input
          id="team-id"
          name="teamId"
          inputMode="numeric"
          autoComplete="off"
          enterKeyHint="go"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder="1234567"
          aria-invalid={Boolean(error)}
          aria-describedby={helpId}
          className="nums"
        />
        <button className="chat-send" type="submit" disabled={pending} aria-label="Look up team">
          <SubmitIcon pending={pending} />
        </button>
      </div>
      {error ? (
        <p id={helpId} role="alert" className="caption id-help text-claret">
          {error}
        </p>
      ) : (
        <p id={helpId} className="caption id-help">
          It&apos;s the number in the address bar on your FPL Points page:
          fantasy.premierleague.com/entry/<mark>1234567</mark>/event/6
        </p>
      )}
    </>
  );
}

export function TeamIdInput({
  action,
  error,
}: {
  action: (formData: FormData) => void;
  error?: string | null;
}) {
  const [value, setValue] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  const shown = localError ?? error;

  function handleSubmit(e: FormEvent<HTMLFormElement>) {
    const parsed = parseTeamId(value);
    if (!parsed.ok) {
      e.preventDefault();
      setLocalError(
        parsed.reason === "empty"
          ? "Enter your team ID"
          : "That doesn't look like a team ID; it's the number in your Points page URL.",
      );
    }
  }

  return (
    <form className="id-field" action={action} onSubmit={handleSubmit}>
      <Fields
        value={value}
        error={shown}
        onChange={(next) => {
          setValue(next);
          setLocalError(null);
        }}
      />
    </form>
  );
}
