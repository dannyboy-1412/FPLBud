import { parseClientError } from "@/lib/client-error";
import { reportError } from "@/lib/server/report";
import { createClient } from "@/lib/supabase/server";

/** Errors that only the browser sees. Signed-in readers only, so strangers cannot fill the log. */
export async function POST(request: Request) {
  const supabase = await createClient();
  const { data } = await supabase.auth.getClaims();
  if (!data?.claims) return new Response(null, { status: 401 });
  const report = parseClientError(await request.text());
  if (!report) return new Response(null, { status: 400 });
  const error = new Error(report.message);
  error.name = "BrowserError";
  error.stack = report.stack || report.message;
  await reportError(Object.assign(error, { digest: report.digest }), `browser ${report.path}`, {
    "user.id": String(data.claims.sub),
  });
  return new Response(null, { status: 204 });
}
