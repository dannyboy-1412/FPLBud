import { parseClientError } from "@/lib/client-error";
import { reportFault } from "@/lib/server/report";
import { createClient } from "@/lib/supabase/server";

/** Errors that only the browser sees. Signed-in readers only, so strangers cannot fill the log. */
export async function POST(request: Request) {
  const supabase = await createClient();
  const { data } = await supabase.auth.getClaims();
  if (!data?.claims) return new Response(null, { status: 401 });
  const report = parseClientError(await request.text());
  if (!report) return new Response(null, { status: 400 });
  const { message, stack, digest, path } = report;
  const fault = { name: "BrowserError", message, stack: stack || message, digest };
  await reportFault(fault, `browser ${path}`, { "user.id": String(data.claims.sub) });
  return new Response(null, { status: 204 });
}
