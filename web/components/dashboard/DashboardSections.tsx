"use client";

import { useLinkStatus } from "next/link";
import { useSelectedLayoutSegment } from "next/navigation";
import { IntentPrefetchLink } from "@/components/dashboard/IntentPrefetchLink";

/** Hidden sections keep their pages. Set `hidden` to false to bring a tab back. */
export const DASHBOARD_SECTIONS = [
  { id: "team", label: "Team", href: "/dashboard", available: true, hidden: false },
  { id: "squad", label: "My squad", href: "/dashboard/squad", available: true, hidden: true },
  { id: "insights", label: "Insights", href: "/dashboard/insights", available: true, hidden: true },
  { id: "plans", label: "Plans", href: "/dashboard/plans", available: false, hidden: true },
] as const;

const VISIBLE_SECTIONS = DASHBOARD_SECTIONS.filter((section) => !section.hidden);

function PendingDot() {
  const { pending } = useLinkStatus();
  return (
    <span
      aria-hidden
      className={`inline-block w-1.5 h-1.5 -ml-1 rounded-full bg-vermilion align-middle ${pending ? "opacity-100" : "opacity-0"}`}
    />
  );
}

function SectionTab({
  section,
  active,
}: {
  section: (typeof DASHBOARD_SECTIONS)[number];
  active: boolean;
}) {
  if (!section.available) {
    return (
      <span
        role="link"
        aria-disabled="true"
        className="section-tab"
      >
        {section.label}
        <span className="badge">Soon</span>
      </span>
    );
  }

  return (
    <IntentPrefetchLink
      href={section.href}
      prefetchOnIntent="shell"
      aria-current={active ? "page" : undefined}
      className="section-tab"
    >
      {section.label}
      <PendingDot />
    </IntentPrefetchLink>
  );
}

export function DashboardSections() {
  const segment = useSelectedLayoutSegment();
  const current = segment ?? "team";

  // One tab on its own has nothing to switch to.
  if (VISIBLE_SECTIONS.length < 2) return null;

  return (
    <nav className="section-tabs" aria-label="Team">
      {VISIBLE_SECTIONS.map((section) => (
        <SectionTab key={section.id} section={section} active={current === section.id} />
      ))}
    </nav>
  );
}
