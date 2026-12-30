import { logs, SeverityNumber } from "@opentelemetry/api-logs";

const FLUSH_MS = 2000;

/** Log a web error with the trace it happened in. Never pass what a user typed. */
export async function reportError(error: unknown, where: string, extra: Record<string, string> = {}): Promise<void> {
  const known = error instanceof Error ? error : new Error(String(error));
  const digest = "digest" in known ? String(known.digest) : "";
  const attributes = {
    ...extra,
    where,
    digest,
    "exception.type": known.name,
    "exception.message": known.message,
    "exception.stacktrace": withCauses(known),
  };
  const body = `web error where=${where} digest=${digest || "-"} ${known.name}: ${known.message}`;
  console.error(body, attributes["exception.stacktrace"]);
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
  if (!process.env.OTEL_EXPORTER_OTLP_ENDPOINT) return;
  const { logProcessor } = await import("@/lib/server/log-export");
  const capped = new Promise<void>((resolve) => setTimeout(resolve, FLUSH_MS));
  await Promise.race([logProcessor.forceFlush().catch(() => undefined), capped]);
}
