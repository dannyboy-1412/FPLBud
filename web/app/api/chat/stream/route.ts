import { createClient } from "@/lib/supabase/server";

// A question may wait 30 seconds in line, and its turn is then stopped at 240 seconds whatever it is doing.
export const maxDuration = 300;

const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

type SendBody = {
  text?: string;
  thread_id?: string;
  client_msg_id?: string;
};

// vercel.json turns on supportsCancellation for this file. Without it, request.signal never fires there.
export async function POST(request: Request) {
  return whileWatched(request, relay);
}

/** Pick up an answer that is still being written, or was finished while the reader was away. */
export async function GET(request: Request) {
  return whileWatched(request, follow);
}

async function whileWatched(request: Request, answer: (request: Request) => Promise<Response>): Promise<Response> {
  try {
    return await answer(request);
  } catch (err) {
    // The browser stopped or left, so nobody is waiting for this response.
    if (request.signal.aborted) return new Response(null, { status: 499 });
    throw err;
  }
}

async function accessToken(): Promise<string | undefined> {
  const supabase = await createClient();
  const { data } = await supabase.auth.getSession();
  return data.session?.access_token;
}

async function follow(request: Request): Promise<Response> {
  const token = await accessToken();
  if (!token) return Response.json({ detail: "sign in required" }, { status: 401 });
  const turn = Number(new URL(request.url).searchParams.get("turn"));
  if (!Number.isSafeInteger(turn) || turn < 1) return Response.json({ detail: "Answer not found." }, { status: 404 });
  const upstream = await fetch(`${API_URL}/chat/turns/${turn}/stream`, {
    headers: { Authorization: `Bearer ${token}`, Accept: "text/event-stream" },
    signal: request.signal,
  });
  return stream(upstream, new Headers());
}

async function relay(request: Request): Promise<Response> {
  const token = await accessToken();
  if (!token) {
    return Response.json({ detail: "sign in required" }, { status: 401 });
  }
  const body = (await request.json()) as SendBody;
  const text = typeof body.text === "string" ? body.text : "";
  const threadId = await ensureThread(token, body.thread_id, request.signal);
  if (threadId instanceof Response) return threadId;

  const upstream = await fetch(`${API_URL}/chat/threads/${threadId}/messages`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "text/event-stream",
      "Content-Type": "application/json",
      "X-FPLBud-Client": "web",
      // The answer carries on if the reader leaves. The Stop button calls /api/chat/stop.
      "X-FPLBud-Background": "1",
    },
    body: JSON.stringify({ text, client_msg_id: body.client_msg_id ?? null }),
    signal: request.signal,
  });
  const headers = new Headers();
  if (!upstream.ok && !body.thread_id) {
    // The question was refused, so the chat made for it would stay behind empty.
    await fetch(`${API_URL}/chat/threads/${threadId}`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    }).catch(() => null);
    return stream(upstream, headers);
  }
  headers.set("X-FPLBud-Thread", threadId);
  return stream(upstream, headers);
}

function stream(upstream: Response, headers: Headers): Response {
  if (!upstream.ok || !upstream.body) {
    headers.set("Content-Type", upstream.headers.get("content-type") ?? "application/json");
    return new Response(upstream.body, { status: upstream.status, headers });
  }
  headers.set("Content-Type", "text/event-stream");
  headers.set("Cache-Control", "no-cache");
  return new Response(upstream.body, { status: 200, headers });
}

async function ensureThread(
  token: string,
  requested: string | undefined,
  signal: AbortSignal,
): Promise<string | Response> {
  if (requested) return requested;
  const created = await fetch(`${API_URL}/chat/threads`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: "{}",
    signal,
  });
  if (!created.ok) {
    return new Response(created.body, {
      status: created.status,
      headers: { "Content-Type": created.headers.get("content-type") ?? "application/json" },
    });
  }
  const thread = (await created.json()) as { id?: string };
  if (!thread.id) {
    return Response.json({ detail: "Could not start a chat." }, { status: 502 });
  }
  return thread.id;
}
