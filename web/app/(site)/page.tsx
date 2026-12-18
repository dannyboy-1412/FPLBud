import Link from "next/link";
import { Suspense } from "react";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { GoogleButton } from "@/components/programme/GoogleButton";
import { LandingLookup } from "@/components/programme/LandingLookup";
import { LandingPitch } from "@/components/programme/LandingPitch";
import { type Profile } from "@/lib/api";
import { LAST_ENTRY_COOKIE } from "@/lib/pending-entry";
import { forgetLastEntry } from "@/lib/server/actions";
import { getMe, getPublicTeam, loadMeta } from "@/lib/server/data";
import { getSignedIn } from "@/lib/server/session";
import { parseTeamId } from "@/lib/team-id";

const PLAIN_HEADLINE = "Your XI, captain and transfer, worked out";
const guestLede = "Paste your public team ID to see your projected points and why. No sign-in needed.";

const STEPS = [
  ["Import", "A public team ID. No FPL password. Free transfers and selling prices come from the public record."],
  ["Score", "Form, fixture difficulty, home games and expected goals and assists, ranked within position."],
  ["Solve", "FPLBud picks the XI, the bench, the captain and the transfers that project the most points."],
] as const;

export default function LandingPage() {
  return (
    <div className="landing">
      <div className="landing-hero">
        <div className="landing-copy">
          <h1>
            <Suspense fallback={PLAIN_HEADLINE}>
              <GameweekHeadline />
            </Suspense>
          </h1>
          <Suspense fallback={<LandingCopyFallback />}>
            <LandingCopy />
          </Suspense>
        </div>
        <LandingPitch />
      </div>
      <section className="landing-sequence">
        <h2>How a squad is chosen</h2>
        <ol className="landing-steps">
          {STEPS.map(([title, detail]) => (
            <li key={title} className="landing-step">
              <h3>{title}</h3>
              <p className="prose-body">{detail}</p>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}

async function GameweekHeadline() {
  const meta = await loadMeta().catch(() => null);
  const event = meta?.next_event ?? meta?.current_event;
  if (!event) return PLAIN_HEADLINE;
  return `Gameweek ${event.id}: your XI, captain and transfer`;
}

async function LandingCopy() {
  const signedIn = await getSignedIn();
  if (!signedIn) {
    const last = await lastTeam();
    return (
      <>
        <p className="prose-body landing-lede">{guestLede}</p>
        <GuestAction last={last} />
      </>
    );
  }
  const profile = await memberProfile();
  if (profile && !profile.fpl_entry_id) redirect("/onboarding");
  if (profile?.fpl_entry_id) redirect("/chat");
  return (
    <>
      <p className="prose-body landing-lede">The assistant is open. Your team name did not load with it.</p>
      <MemberAction />
    </>
  );
}

async function memberProfile(): Promise<Profile | null> {
  try {
    return (await getMe()).profile;
  } catch {
    return null;
  }
}

type LastTeam = { id: number; name: string | null };

async function lastTeam(): Promise<LastTeam | null> {
  const store = await cookies();
  const parsed = parseTeamId(store.get(LAST_ENTRY_COOKIE)?.value ?? "");
  if (!parsed.ok) return null;
  try {
    const team = await getPublicTeam(parsed.id);
    return { id: parsed.id, name: team.name };
  } catch {
    return { id: parsed.id, name: null };
  }
}

function GuestAction({ last }: { last: LastTeam | null }) {
  return (
    <div className="landing-action">
      {last ? (
        <div>
          <Link href={`/try/${last.id}`} className="btn btn-primary">
            See {last.name ?? `team ${last.id}`}&apos;s projected points
          </Link>
          <form action={forgetLastEntry} className="mt-2">
            <button type="submit" className="btn-text caption">
              Not your team? Look up another
            </button>
          </form>
        </div>
      ) : (
        <LandingLookup />
      )}
      <div className="landing-signin">
        <p className="prose-body">Sign in and ask the assistant about this team.</p>
        <GoogleButton entryId={last?.id} destination="chat" />
      </div>
    </div>
  );
}

function MemberAction() {
  return (
    <div className="landing-action">
      <Link href="/chat" className="btn btn-primary">
        Ask about your team
      </Link>
      <p className="prose-body">
        <Link href="/dashboard">Open your team</Link>
      </p>
    </div>
  );
}

function LandingCopyFallback() {
  return (
    <div aria-hidden="true">
      <div className="skeleton landing-skeleton-lede" />
      <div className="skeleton landing-skeleton-field" />
    </div>
  );
}
