import { registerOTel } from "@vercel/otel";
import type { Instrumentation } from "next";
import { after } from "next/server";

const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

export async function register() {
  // Without a collector there is nowhere to send logs. Errors still reach the Vercel log.
  const exporting = Boolean(process.env.OTEL_EXPORTER_OTLP_ENDPOINT) && process.env.NEXT_RUNTIME === "nodejs";
  registerOTel({
    serviceName: "fplbud-web",
    // The API continues the page's trace, so one id covers both.
    instrumentationConfig: { fetch: { propagateContextUrls: [API_URL] } },
    logRecordProcessors: exporting ? [(await import("@/lib/server/log-export")).logProcessor] : [],
  });
}

export const onRequestError: Instrumentation.onRequestError = (error, request, context) => {
  if (process.env.NEXT_RUNTIME !== "nodejs") return;
  const sending = import("@/lib/server/report").then(({ reportError }) =>
    reportError(error, `${context.routeType} ${context.routePath}`, { method: request.method }),
  );
  // Next does not wait for this when a page fails while it renders.
  after(sending);
  return sending;
};
