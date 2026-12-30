export type ClientError = { message: string; stack: string; digest: string; path: string };

const MAX_BODY = 6000;
const MAX_PER_PAGE = 5;
const LIMITS: Record<keyof ClientError, number> = { message: 300, stack: 3000, digest: 40, path: 200 };

/** The report a browser sent, cut to size. Null when it is not one. */
export function parseClientError(body: string): ClientError | null {
  if (body.length > MAX_BODY) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(body);
  } catch {
    return null;
  }
  if (typeof raw !== "object" || raw === null) return null;
  const field = (key: keyof ClientError) => {
    const value = (raw as Record<string, unknown>)[key];
    return typeof value === "string" ? value.replace(/[\r\t]/g, " ").slice(0, LIMITS[key]) : "";
  };
  const message = field("message").replace(/\n/g, " ");
  if (!message) return null;
  return { message, stack: field("stack"), digest: field("digest"), path: field("path").replace(/\n/g, " ") };
}

let sent = 0;

/** Tell the server about an error only this browser saw. A broken page can throw in a loop, so it stops at five. */
export function sendClientError(error: unknown): void {
  if (sent >= MAX_PER_PAGE) return;
  sent += 1;
  const known = error instanceof Error ? error : new Error(String(error));
  const report: ClientError = {
    message: known.message.slice(0, LIMITS.message) || known.name,
    stack: (known.stack ?? "").slice(0, LIMITS.stack),
    digest: "digest" in known ? String(known.digest) : "",
    path: window.location.pathname,
  };
  void fetch("/api/client-error", { method: "POST", body: JSON.stringify(report), keepalive: true }).catch(() => undefined);
}
