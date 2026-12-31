import type { ReactNode } from "react";
import { ErrorReporter } from "@/components/ErrorReporter";
import { Masthead } from "@/components/programme/Masthead";

export default function SiteLayout({ children }: { children: ReactNode }) {
  return (
    <div className="page">
      <ErrorReporter />
      <Masthead />
      {children}
    </div>
  );
}
