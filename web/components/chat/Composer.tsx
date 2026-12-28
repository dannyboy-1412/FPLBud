"use client";

import { Suspense, use, useLayoutEffect, type FormEvent, type MouseEvent, type RefObject } from "react";
import { ArrowUp, CalendarBlank, Stop, TShirt } from "@phosphor-icons/react";
import type { BriefingEvent, BriefingSquad } from "@/components/chat/briefing";

const MAX = 1500;
const COUNTER_AT = 1200;
const MAX_HEIGHT = 224;
const LOW_AT = 3;

export function Composer({
  inputRef,
  value,
  busy,
  turnsLeft,
  event,
  teamPromise,
  onChange,
  onSend,
  onStop,
}: {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  value: string;
  busy: boolean;
  turnsLeft: number | null;
  event: BriefingEvent;
  teamPromise: Promise<BriefingSquad | null>;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
}) {
  useLayoutEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    function fit(field: HTMLTextAreaElement) {
      field.style.height = "0px";
      const wanted = field.scrollHeight;
      field.style.height = `${Math.min(wanted, MAX_HEIGHT)}px`;
      field.classList.toggle("is-full", wanted > MAX_HEIGHT);
    }
    fit(el);
    // The same text wraps onto more lines when the field gets narrower.
    let width = el.clientWidth;
    const observer = new ResizeObserver(() => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      fit(el);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [inputRef, value]);

  function submit(formEvent: FormEvent) {
    formEvent.preventDefault();
    onSend();
  }

  function focusField(press: MouseEvent<HTMLDivElement>) {
    if (press.target instanceof Element && press.target.closest("button, textarea")) return;
    press.preventDefault();
    inputRef.current?.focus();
  }

  const low = turnsLeft != null && turnsLeft <= LOW_AT;

  return (
    <form className="chat-composer" onSubmit={submit}>
      <div className="chat-notepad" onMouseDown={focusField}>
        <label className="sr-only" htmlFor="chat-question">
          Question
        </label>
        <textarea
          id="chat-question"
          ref={inputRef}
          rows={1}
          value={value}
          maxLength={MAX}
          placeholder="Ask about your team or this gameweek…"
          enterKeyHint="send"
          aria-describedby="chat-disclaimer"
          onChange={(change) => onChange(change.target.value)}
          onKeyDown={(keyEvent) => {
            if (keyEvent.key === "Enter" && !keyEvent.shiftKey && !keyEvent.nativeEvent.isComposing) {
              keyEvent.preventDefault();
              onSend();
            }
          }}
        />
        <div className="chat-toolbar">
          <Suspense fallback={<Context event={event} squad={false} />}>
            <ResolvedContext teamPromise={teamPromise} event={event} />
          </Suspense>
          {value.length > COUNTER_AT ? (
            <span className="chat-left">
              {value.length}/{MAX}
            </span>
          ) : null}
          {turnsLeft != null ? (
            <span className={low ? "chat-left is-low" : "chat-left"} title={questionsLeft(turnsLeft)}>
              <span aria-hidden>{turnsLeft} left today</span>
              <span className="sr-only">{questionsLeft(turnsLeft)}</span>
            </span>
          ) : null}
          {busy ? (
            <button type="button" className="chat-send is-stop" aria-label="Stop" onClick={onStop}>
              <Stop size={16} weight="fill" />
            </button>
          ) : null}
          {!busy || value.trim() ? (
            <button
              type="submit"
              className="chat-send"
              disabled={!value.trim()}
              aria-label={busy ? "Add to queue" : "Ask"}
              title={busy ? "Add to queue" : undefined}
            >
              <ArrowUp size={18} weight="bold" />
            </button>
          ) : null}
        </div>
      </div>
      <p id="chat-disclaimer" className="chat-disclaimer">
        FPLBud can make mistakes. Check before the deadline.
      </p>
    </form>
  );
}

function ResolvedContext({ teamPromise, event }: { teamPromise: Promise<BriefingSquad | null>; event: BriefingEvent }) {
  const team = use(teamPromise);
  return <Context event={event} squad={team != null} />;
}

function Context({ event, squad }: { event: BriefingEvent; squad: boolean }) {
  return (
    <div className="chat-context">
      {event ? (
        <span>
          <CalendarBlank size={16} aria-hidden />
          GW{event.id}
        </span>
      ) : null}
      {squad ? (
        <span>
          <TShirt size={16} aria-hidden />
          My squad
        </span>
      ) : null}
    </div>
  );
}

function questionsLeft(left: number): string {
  return left === 1 ? "1 question left today" : `${left} questions left today`;
}
