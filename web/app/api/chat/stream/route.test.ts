import { createServer, type RequestListener, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/server", () => ({
  createClient: async () => ({
    auth: { getSession: async () => ({ data: { session: { access_token: "token" } } }) },
  }),
}));

let server: Server | null = null;

afterEach(() => {
  server?.closeAllConnections();
  server?.close();
  vi.unstubAllEnvs();
  vi.resetModules();
});

async function routeFor(listener: RequestListener) {
  const running = createServer(listener);
  server = running;
  await new Promise<void>((resolve) => running.listen(0, "127.0.0.1", resolve));
  vi.stubEnv("NEXT_PUBLIC_API_URL", `http://127.0.0.1:${(running.address() as AddressInfo).port}`);
  return (await import("./route")).POST;
}

function ask(signal: AbortSignal, threadId?: string) {
  return new Request("http://localhost/api/chat/stream", {
    method: "POST",
    body: JSON.stringify({ text: "Who should I captain?", thread_id: threadId }),
    signal,
  });
}

it("drops the API request when the browser leaves before headers arrive", async () => {
  const controller = new AbortController();
  let closed = () => {};
  const dropped = new Promise<void>((resolve) => (closed = resolve));
  const post = await routeFor((_, res) => {
    res.on("close", closed);
    controller.abort();
  });
  expect((await post(ask(controller.signal, "thread"))).status).toBe(499);
  await dropped;
});

it("drops the API request while the chat is still being created", async () => {
  const controller = new AbortController();
  const paths: (string | undefined)[] = [];
  const post = await routeFor((req) => {
    paths.push(req.url);
    controller.abort();
  });
  expect((await post(ask(controller.signal))).status).toBe(499);
  expect(paths).toEqual(["/chat/threads"]);
});

it("drops the API request when the browser stops part way through", async () => {
  const controller = new AbortController();
  let closed = () => {};
  const dropped = new Promise<void>((resolve) => (closed = resolve));
  const post = await routeFor((_, res) => {
    res.on("close", closed);
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.write(": ping\n\n");
  });
  const response = await post(ask(controller.signal, "thread"));
  const reader = response.body!.getReader();
  await reader.read();
  controller.abort();
  await expect(reader.read()).rejects.toMatchObject({ name: "AbortError" });
  await dropped;
});

it("passes a refusal through unchanged", async () => {
  const refusal = { detail: { code: "USER_BUSY", message: "Another chat is still answering." } };
  const post = await routeFor((_, res) => {
    res.writeHead(409, { "Content-Type": "application/json" });
    res.end(JSON.stringify(refusal));
  });
  const response = await post(ask(new AbortController().signal, "thread"));
  expect(response.status).toBe(409);
  expect(await response.json()).toEqual(refusal);
});

it("still reports an API failure nobody cancelled", async () => {
  const post = await routeFor((req) => req.socket.destroy());
  await expect(post(ask(new AbortController().signal, "thread"))).rejects.toThrow();
});

it("does not leave an empty chat behind a refused question", async () => {
  const calls: string[] = [];
  const post = await routeFor((req, res) => {
    calls.push(`${req.method} ${req.url}`);
    if (req.method === "DELETE") return res.writeHead(204).end();
    const made = req.url === "/chat/threads";
    res.writeHead(made ? 200 : 409, { "Content-Type": "application/json" });
    res.end(JSON.stringify(made ? { id: "new" } : { detail: { code: "USER_BUSY", message: "Busy." } }));
  });
  const response = await post(ask(new AbortController().signal));
  expect(response.status).toBe(409);
  expect(response.headers.get("X-FPLBud-Thread")).toBeNull();
  expect(calls).toEqual(["POST /chat/threads", "POST /chat/threads/new/messages", "DELETE /chat/threads/new"]);
});

it("asks for an answer that carries on, and can pick one up again", async () => {
  const seen: [string | undefined, unknown][] = [];
  const post = await routeFor((req, res) => {
    seen.push([req.url, req.headers["x-fplbud-background"]]);
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    res.end(": ping\n\n");
  });
  await (await post(ask(new AbortController().signal, "thread"))).text();
  const { GET } = await import("./route");
  await (await GET(new Request("http://localhost/api/chat/stream?turn=7"))).text();
  expect((await GET(new Request("http://localhost/api/chat/stream?turn=../me"))).status).toBe(404);
  expect(seen).toEqual([
    ["/chat/threads/thread/messages", "1"],
    ["/chat/turns/7/stream", undefined],
  ]);
});
