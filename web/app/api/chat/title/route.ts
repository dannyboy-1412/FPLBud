import { createClient } from "@/lib/supabase/server";

export const maxDuration = 60;

const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

export async function POST(request: Request) {
  const supabase = await createClient();
  const { data } = await supabase.auth.getSession();
  const token = data.session?.access_token;
  if (!token) {
    return Response.json({ detail: "sign in required" }, { status: 401 });
  }
  const body = (await request.json()) as { thread_id?: unknown };
  const threadId = typeof body.thread_id === "string" ? body.thread_id : "";
  if (!threadId) {
    return Response.json({ detail: "Thread not found." }, { status: 404 });
  }
  const upstream = await fetch(`${API_URL}/chat/threads/${encodeURIComponent(threadId)}/title`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/json",
    },
  });
  return new Response(upstream.body, {
    status: upstream.status,
    headers: { "Content-Type": upstream.headers.get("content-type") ?? "application/json" },
  });
}
