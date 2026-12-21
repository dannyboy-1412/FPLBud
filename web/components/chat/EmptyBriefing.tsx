"use client";

import { Suspense, use } from "react";
import Link from "next/link";
import { ArrowRight, ArrowsLeftRight, CalendarBlank, Crown, FirstAid, Ticket } from "@phosphor-icons/react";
import {
  GENERIC_PROMPTS,
  briefingFacts,
  greetingName,
  squadPrompts,
  type BriefingEvent,
  type BriefingFact,
  type BriefingSquad,
  type SquadPrompt,
} from "@/components/chat/briefing";

const ICONS = {
  captain: Crown,
  fitness: FirstAid,
  transfer: ArrowsLeftRight,
  chip: Ticket,
  fixtures: CalendarBlank,
} as const;

export function EmptyBriefing({
  teamPromise,
  event,
  missing,
}: {
  teamPromise: Promise<BriefingSquad | null>;
  event: BriefingEvent;
  missing: boolean;
}) {
  return (
    <section className="chat-brief">
      {missing ? <p className="chat-missing">That chat isn&apos;t here.</p> : null}
      <Suspense fallback={<Greeting team={null} event={event} />}>
        <ResolvedGreeting teamPromise={teamPromise} event={event} />
      </Suspense>
    </section>
  );
}

export function PromptChips({
  teamPromise,
  onAsk,
}: {
  teamPromise: Promise<BriefingSquad | null>;
  onAsk: (question: string) => void;
}) {
  return (
    <Suspense fallback={<PromptRow prompts={GENERIC_PROMPTS} onAsk={onAsk} />}>
      <ResolvedPrompts teamPromise={teamPromise} onAsk={onAsk} />
    </Suspense>
  );
}

function ResolvedGreeting({ teamPromise, event }: { teamPromise: Promise<BriefingSquad | null>; event: BriefingEvent }) {
  return <Greeting team={use(teamPromise)} event={event} />;
}

function Greeting({ team, event }: { team: BriefingSquad | null; event: BriefingEvent }) {
  const now = new Date();
  const facts = briefingFacts(team, event, now);
  return (
    <>
      <h2 className="chat-brief-title" suppressHydrationWarning>
        {greetingName(team, event, now)}
      </h2>
      {facts.length > 0 ? (
        <dl className="chat-facts" aria-label="This gameweek">
          {facts.map((fact) => (
            <Fact key={fact.id} fact={fact} deadline={fact.id === "deadline" ? event?.deadline_time : undefined} />
          ))}
        </dl>
      ) : null}
      <Link href="/dashboard" className="chat-brief-record">
        Open your team
        <ArrowRight size={14} weight="bold" aria-hidden />
      </Link>
    </>
  );
}

function Fact({ fact, deadline }: { fact: BriefingFact; deadline?: string }) {
  const className = fact.tone ? `chat-fact is-${fact.tone}` : "chat-fact";
  return (
    <div className={className}>
      <dt>{fact.label}</dt>
      <dd suppressHydrationWarning>
        {deadline ? (
          <time dateTime={deadline} title={fact.detail} suppressHydrationWarning>
            {fact.value}
          </time>
        ) : (
          fact.value
        )}
        {fact.detail ? <span className="sr-only">, {fact.detail}</span> : null}
      </dd>
    </div>
  );
}

function ResolvedPrompts({
  teamPromise,
  onAsk,
}: {
  teamPromise: Promise<BriefingSquad | null>;
  onAsk: (question: string) => void;
}) {
  return <PromptRow prompts={squadPrompts(use(teamPromise))} onAsk={onAsk} />;
}

function PromptRow({ prompts, onAsk }: { prompts: SquadPrompt[]; onAsk: (question: string) => void }) {
  return (
    <div className="chat-prompts">
      {prompts.map((prompt) => {
        const Icon = ICONS[prompt.icon];
        return (
          <button key={`${prompt.icon}-${prompt.question}`} type="button" className="chat-prompt" onClick={() => onAsk(prompt.question)}>
            <Icon size={16} weight="bold" />
            {prompt.question}
          </button>
        );
      })}
    </div>
  );
}
