import { logs, SeverityNumber } from "@opentelemetry/api-logs";
import type { LoggerProvider } from "@opentelemetry/sdk-logs";

type Fault = { name: string; message: string; stack: string; digest: string };

const FLUSH_MS = 2000;

/** Log a web error with the trace it happened in. Never pass what a user typed. */
export async function reportError(error: unknown, where: string, extra: Record<string, string> = {}): Promise<void> {
  const known = error instanceof Error ? error : new Error(String(error));
  const digest = "digest" in known ? String(known.digest) : "";
  await reportFault({ name: known.name, message: known.message, stack: withCauses(known), digest }, where, extra);
}

export async function reportFault(fault: Fault, where: string, extra: Record<string, string> = {}): Promise<void> {
  const attributes = {
    ...extra,
    where,
    digest: fault.digest,
    "exception.type": fault.name,
    "exception.message": fault.message,
    "exception.stacktrace": fault.stack,
  };
  const body = `web error where=${where} digest=${fault.digest || "-"} ${fault.name}: ${fault.message}`;
  console.error(body, fault.stack);
  logs.getLogger("fplbud-web").emit({ severityNumber: SeverityNumber.ERROR, severityText: "ERROR", body, attributes });
  await flush();
}

/** "fetch failed" says nothing without its cause, such as a refused connection. */
function withCauses(error: Error): string {
  const parts = [error.stack ?? error.message];
  let cause = error.cause;
  while (cause && parts.length < 4) {
    // A refused connection has an empty message, and says so only in its code.
    const code = typeof cause === "object" && "code" in cause ? ` [${String(cause.code)}]` : "";
    parts.push(`Caused by${code}: ${cause instanceof Error ? (cause.stack ?? cause.message) : String(cause)}`);
    cause = cause instanceof Error ? cause.cause : undefined;
  }
  return parts.join("\n");
}

/** Vercel freezes the function once the response is sent, so the log has to leave first. */
async function flush(): Promise<void> {
  // Next bundles this file more than once, so ask for the provider instrumentation.ts registered. Importing
  // the log processor here would flush a copy that never logged anything.
  const provider = logs.getLoggerProvider() as Partial<LoggerProvider>;
  const capped = new Promise<void>((resolve) => setTimeout(resolve, FLUSH_MS));
  await Promise.race([provider.forceFlush?.().catch(() => undefined), capped]);
}
