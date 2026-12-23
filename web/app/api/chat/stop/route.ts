import { createClient } from "@/lib/supabase/server";

const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

/** Stop an answer. Dropping its stream only stops watching it. */
export async function POST(request: Request) {
  const supabase = await createClient();
  const { data } = await supabase.auth.getSession();
  const token = data.session?.access_token;
  if (!token) return Response.json({ detail: "sign in required" }, { status: 401 });
  const body = (await request.json().catch(() => null)) as { turn_id?: unknown; client_msg_id?: unknown } | null;
  const upstream = await fetch(`${API_URL}/chat/stop`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({
      turn_id: typeof body?.turn_id === "number" ? body.turn_id : null,
      client_msg_id: typeof body?.client_msg_id === "string" ? body.client_msg_id : null,
    }),
  });
  return new Response(upstream.body, {
    status: upstream.status,
    headers: { "Content-Type": upstream.headers.get("content-type") ?? "application/json" },
  });
}
