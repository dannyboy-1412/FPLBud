import { OTLPLogExporter } from "@opentelemetry/exporter-logs-otlp-http";
import { BatchLogRecordProcessor } from "@opentelemetry/sdk-logs";

/** Reads OTEL_EXPORTER_OTLP_ENDPOINT and OTEL_EXPORTER_OTLP_HEADERS.
 * SimpleLogRecordProcessor's forceFlush returns before the log is delivered, and Vercel would then drop it.
 */
export const logProcessor = new BatchLogRecordProcessor({ exporter: new OTLPLogExporter() });
