"use client";

import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useSearchParams } from "next/navigation";
import { Composer } from "@/components/chat/Composer";
import { Conversation } from "@/components/chat/Conversation";
import { PromptChips } from "@/components/chat/EmptyBriefing";
import { RailResizer } from "@/components/chat/RailResizer";
import { ThreadRail } from "@/components/chat/ThreadRail";
import { threadTitle } from "@/components/chat/stamps";
import type { BriefingSquad } from "@/components/chat/briefing";
import {
  applyThreadTitle,
  emptyTurn,
  plainChatText,
  pushSse,
  queueLabel,
  reduceTurn,
  refusalFrom,
  bubbleFromStored,
  isOpenChat,
  serverTitleIsReady,
  TITLE_POLL_MS,
  type ChatBubble,
  type ChatUsage,
  type LiveTurn,
  type StoredMessage,
  type StoredThread,
} from "@/lib/chat";
import {
  adoptQueue,
  clearQueue,
  EMPTY_QUEUE,
  enqueue,
  holdQueue,
  NEW_CHAT,
  readQueue,
  subscribeQueues,
  takeQueued,
} from "@/lib/chat-queue";
import { applyRail, currentRail, saveRail, type Rail } from "@/lib/chat-rail";
import { readChatThreadTitle } from "@/lib/server/actions";

/** Questions typed but not sent, by chat. Opening another chat builds this screen again. */
const drafts = new Map<string, string>();

type BriefingEvent = { id: number; name: string; deadline_time: string };

export function ChatWorkspace({
  threads,
  gameweek,
  thread,
  messages,
  runningTurn,
  unanswered,
  usage,
  event,
  missing,
  teamPromise,
}: {
  threads: StoredThread[];
  gameweek: number | null;
  thread: StoredThread | null;
  messages: StoredMessage[];
  /** The answer to the last question, when it is still being written. */
  runningTurn: number | null;
  /** Why the last question has no answer, when it has none. */
  unanswered: string | null;
  usage: ChatUsage | null;
  event: BriefingEvent | null;
  missing: boolean;
  teamPromise: Promise<BriefingSquad | null>;
}) {
  const requestedId = useSearchParams().get("t");
  const [notebook, setNotebook] = useState(threads);
  const [threadId, setThreadId] = useState<string | null>(thread?.id ?? null);
  const [bubbles, setBubbles] = useState<ChatBubble[]>(() => messages.map(bubbleFromStored));
  const [live, setLive] = useState<LiveTurn>(() => ({ ...emptyTurn(), turnId: runningTurn, error: unanswered }));
  const [draft, setDraft] = useState(() => drafts.get(thread?.id ?? NEW_CHAT) ?? "");
  const [busy, setBusy] = useState(runningTurn != null);
  const [drawer, setDrawer] = useState(false);
  const [narrow, setNarrow] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const [fresh, setFresh] = useState(false);
  const [asks, setAsks] = useState(0);
  /** Preferences the reader has not decided on, kept while queued questions carry on below them. */
  const [openProposals, setOpenProposals] = useState<Proposal[]>([]);
  const chatKey = threadId ?? NEW_CHAT;
  const queue = useSyncExternalStore(
    subscribeQueues,
    () => readQueue(chatKey),
    () => EMPTY_QUEUE,
  );
  const abortRef = useRef<AbortController | null>(null);
  const genRef = useRef(0);
  const liveRef = useRef(live);
  const busyRef = useRef(runningTurn != null);
  const askedRef = useRef<string | null>(null);
  const leftEarlyRef = useRef(false);
  const stoppingRef = useRef<Promise<unknown> | null>(null);
  const drawerRef = useRef(false);
  const stopRef = useRef<() => void>(() => {});
  const startRef = useRef<() => void>(() => {});
  const closeRef = useRef<() => void>(() => {});
  const chatsRef = useRef<() => void>(() => {});
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const titleWatch = useRef(new Map<string, () => void>());
  const titled = useRef(new Set<string>());

  useLayoutEffect(() => {
    const page = document.querySelector(".page");
    page?.classList.add("page--app");
    return () => page?.classList.remove("page--app");
  }, []);

  useLayoutEffect(() => {
    setCollapsed(currentRail().collapsed);
  }, []);

  useEffect(() => {
    const query = window.matchMedia("(max-width: 1023px)");
    const sync = () => {
      setNarrow(query.matches);
      if (!query.matches) setDrawer(false);
    };
    sync();
    query.addEventListener("change", sync);
    return () => query.removeEventListener("change", sync);
  }, []);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        if (event.defaultPrevented) return;
        if (drawerRef.current) {
          closeRef.current();
          return;
        }
        if (busyRef.current) {
          event.preventDefault();
          stopRef.current();
        }
        return;
      }
      const command = event.metaKey || event.ctrlKey;
      if (command && event.shiftKey && event.key.toLowerCase() === "o") {
        event.preventDefault();
        startRef.current();
        return;
      }
      if (command && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "b") {
        event.preventDefault();
        chatsRef.current();
        return;
      }
      if (event.key !== "/" || command || event.altKey) return;
      const target = event.target;
      if (target instanceof HTMLElement && target.closest("input, textarea, select, [contenteditable='true']")) return;
      event.preventDefault();
      composerRef.current?.focus();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // A new chat is ready to type in. On a touch screen this would open the keyboard over the page.
  useEffect(() => {
    if (thread || !window.matchMedia("(hover: hover)").matches) return;
    composerRef.current?.focus({ preventScroll: true });
  }, []);

  useEffect(
    () => () => {
      for (const stop of titleWatch.current.values()) stop();
    },
    [],
  );

  useEffect(() => {
    const id = thread?.id;
    const shown = thread?.title?.trim() ?? "";
    const opening = messages.find((item) => item.role === "user")?.content ?? "";
    if (!id || !opening) return;
    if (serverTitleIsReady(opening.slice(0, 60), shown)) {
      titled.current.add(id);
      return;
    }
    if (!shown) return;
    watchTitle(id, shown);
  }, []);

  // Starting a chat, or a new one, changes the address without a page load, so the
  // router can later restore this screen for an address that names another chat.
  useEffect(() => {
    if ((!missing || fresh) && !isOpenChat(new URL(window.location.href).searchParams.get("t"), threadId)) {
      window.location.reload();
    }
  }, [requestedId]);

  // Leaving an answer only stops watching it. It carries on, and coming back picks it up. Next keeps a page
  // it navigates away from and runs this again when it returns, so what to pick up is whatever is on screen
  // now, not what was running when the page was first loaded.
  useEffect(() => {
    if (leftEarlyRef.current) {
      // Left before the server had named the answer. Only the server knows what became of the question.
      window.location.reload();
      return;
    }
    const { turnId, done } = liveRef.current;
    if (turnId != null && !done) {
      const watching = watch();
      void settle(watching, (onTurn) => resume(turnId, watching.controller.signal, onTurn));
    }
    return () => {
      leftEarlyRef.current = abortRef.current != null && liveRef.current.turnId == null;
      abortRef.current?.abort();
    };
  }, []);

  // Send the next queued question once the answer before it is in. A stop or an error leaves the rest to the
  // reader. This stays below the effect above, which claims the screen first when it picks an answer back up.
  const flowing = threadId != null && !queue.held && !live.error;
  const nextQueued = flowing ? queue.items[0] : undefined;
  useEffect(() => {
    if (busy || busyRef.current || leftEarlyRef.current || !nextQueued) return;
    // The address names another chat, so this screen is about to be replaced.
    if (!isOpenChat(new URL(window.location.href).searchParams.get("t"), threadId)) return;
    const question = takeQueued(chatKey, nextQueued.id);
    if (!question) return;
    const { proposal } = live;
    if (proposal) setOpenProposals((open) => [...open, proposal]);
    void ask(question.text);
  }, [busy, nextQueued]);

  // The error itself is gone after a reload, so the hold is stored with the queue.
  useEffect(() => {
    if (live.error && queue.items.length > 0) holdQueue(chatKey, true);
  }, [live.error, queue.items.length, chatKey]);

  function stop() {
    if (!busyRef.current) return;
    holdQueue(chatKey, true);
    const current = liveRef.current;
    stoppingRef.current = stopAnswer(current.turnId, askedRef.current);
    leave();
    if (current.draft) {
      setBubbles((existing) => [...existing, answerFromTurn(current, true)]);
    }
    const cleared = {
      ...emptyTurn(),
      turnsLeft: current.turnsLeft,
      error: current.draft ? null : "You stopped this answer before it finished.",
      done: true,
    };
    liveRef.current = cleared;
    setLive(cleared);
  }

  function leave() {
    genRef.current += 1;
    abortRef.current?.abort();
    setAnnouncement("");
    busyRef.current = false;
    setBusy(false);
  }

  function startFresh() {
    if (busyRef.current) leave();
    setFresh(true);
    setDrawer(false);
    setThreadId(null);
    setBubbles([]);
    setOpenProposals([]);
    // Questions queued before their chat had an id have no chat to wait in. They go back to being typed text.
    const unsent = readQueue(NEW_CHAT).items.map((item) => item.text);
    clearQueue(NEW_CHAT);
    const typed = [...unsent, drafts.get(NEW_CHAT) ?? ""].filter(Boolean).join("\n\n");
    drafts.set(NEW_CHAT, typed);
    setDraft(typed);
    setAnnouncement("");
    const cleared = emptyTurn();
    liveRef.current = cleared;
    setLive(cleared);
    // Not a router push: that remounts the page when it lands and drops anything typed meanwhile.
    if (window.location.search) window.history.pushState(null, "", "/chat");
    composerRef.current?.focus();
  }

  useEffect(() => {
    drawerRef.current = drawer;
    stopRef.current = stop;
    startRef.current = startFresh;
    closeRef.current = closeDrawer;
    chatsRef.current = () => {
      if (!showRail) return;
      if (!narrow) toggleRail();
      else if (drawer) closeDrawer();
      else setDrawer(true);
    };
  });

  function changeDraft(value: string) {
    setDraft(value);
    drafts.set(chatKey, value);
  }

  /** A question from the reader. It waits its turn while an answer is being written. */
  function send(text: string) {
    const question = text.trim();
    if (!question) return;
    changeDraft("");
    setAsks((count) => count + 1);
    if (busyRef.current) {
      enqueue(chatKey, question);
      composerRef.current?.focus();
      return;
    }
    setAnnouncement("");
    setOpenProposals([]);
    void ask(question);
  }

  function sendQueued(id: string) {
    if (busyRef.current) return;
    const question = takeQueued(chatKey, id);
    if (!question) return;
    setAsks((count) => count + 1);
    void ask(question.text);
    composerRef.current?.focus();
  }

  function removeQueued(id: string) {
    takeQueued(chatKey, id);
    composerRef.current?.focus();
  }

  async function ask(question: string) {
    if (busyRef.current) return;
    holdQueue(chatKey, false);
    const startedWithoutThread = threadId == null;
    const clientMsgId = crypto.randomUUID();
    askedRef.current = clientMsgId;
    setBubbles((existing) => [...existing, userBubble(question)]);
    const cleared = emptyTurn();
    liveRef.current = cleared;
    setLive(cleared);
    const watching = watch();
    await settle(watching, async (onTurn) => {
      // The one before may still be closing, and only then is there room for this one.
      await stoppingRef.current;
      const response = await fetch("/api/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: question,
          thread_id: threadId,
          client_msg_id: clientMsgId,
        }),
        signal: watching.controller.signal,
      });
      if (!watching.current()) return null;
      const nextThread = response.headers.get("X-FPLBud-Thread");
      if (nextThread) touchThread(nextThread, question, startedWithoutThread);
      if (response.status === 429) {
        return refusedTurn(await readRefusal(response, "You're asking too quickly. Wait a minute and try again."));
      }
      if (!response.ok || !response.body) return refusedTurn(await readRefusal(response));
      return readStream(response.body, onTurn);
    });
  }

  /** Take over the screen for one answer. Anything watched before is dropped. */
  function watch(): Watching {
    const gen = genRef.current + 1;
    genRef.current = gen;
    const controller = new AbortController();
    abortRef.current = controller;
    busyRef.current = true;
    setBusy(true);
    return { gen, controller, current: () => genRef.current === gen && !controller.signal.aborted };
  }

  /** Show an answer as it arrives, and what it ended as. A lost connection is picked up where it can be. */
  async function settle(
    watching: Watching,
    read: (onTurn: (turn: LiveTurn) => void) => Promise<LiveTurn | null>,
  ): Promise<void> {
    const { gen, controller, current } = watching;
    const onTurn = (turn: LiveTurn) => {
      if (!current()) return;
      liveRef.current = turn;
      setLive(turn);
      // Read out only when the wording changes, so a repeated place stays quiet.
      setAnnouncement(queueLabel(turn) ?? "");
    };
    try {
      let finished: LiveTurn | null = null;
      for (let attempt = 0; ; attempt += 1) {
        const turnId = liveRef.current.turnId;
        try {
          finished = attempt === 0 || turnId == null ? await read(onTurn) : await resume(turnId, controller.signal, onTurn);
          if (!finished || finished.done || finished.turnId == null) break;
        } catch (err) {
          if (isAbort(err) || liveRef.current.turnId == null || attempt >= RECONNECT_MS.length) throw err;
        }
        if (!current() || attempt >= RECONNECT_MS.length) break;
        await new Promise((resolve) => setTimeout(resolve, RECONNECT_MS[attempt]));
        if (!current()) return;
      }
      if (!finished || !current()) return;
      if (finished.finalText) {
        setBubbles((existing) => [...existing, answerFromTurn(finished, false)]);
        setAnnouncement(plainChatText(finished.finalText));
        const resting = { ...emptyTurn(), turnsLeft: finished.turnsLeft, proposal: finished.proposal };
        liveRef.current = resting;
        setLive(resting);
      } else if (finished.draft && !finished.error) {
        const incomplete = { ...finished, error: "The answer stopped before it finished.", done: true };
        liveRef.current = incomplete;
        setLive(incomplete);
      } else {
        liveRef.current = finished;
        setLive(finished);
      }
    } catch (err) {
      if (!current() || isAbort(err)) return;
      const failed = { ...liveRef.current, error: "Chat is unavailable right now.", done: true };
      liveRef.current = failed;
      setLive(failed);
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      if (genRef.current === gen) {
        busyRef.current = false;
        setBusy(false);
      }
    }
  }

  function touchThread(id: string, question: string, startedWithoutThread: boolean) {
    setThreadId(id);
    if (startedWithoutThread) {
      rememberThread(id);
      // Anything typed since the question was sent belongs to the chat it started.
      drafts.set(id, drafts.get(NEW_CHAT) ?? "");
      drafts.delete(NEW_CHAT);
      adoptQueue(id);
    }
    const existing = notebook.find((item) => item.id === id);
    const seed = question.slice(0, 60);
    const provisional = existing?.title?.trim() || seed;
    setNotebook((current) => {
      const prior = current.find((item) => item.id === id);
      const next: StoredThread = {
        id,
        title: prior?.title ?? seed,
        message_count: (prior?.message_count ?? 0) + 1,
        updated_at: new Date().toISOString(),
        gameweek,
      };
      return [next, ...current.filter((item) => item.id !== id)];
    });
    if (!titled.current.has(id)) watchTitle(id, provisional);
  }

  function watchTitle(id: string, provisional: string) {
    titleWatch.current.get(id)?.();
    let stopped = false;
    const timers = TITLE_POLL_MS.map((delay) =>
      window.setTimeout(() => {
        if (stopped) return;
        void readChatThreadTitle(id).then((title) => {
          if (stopped) return;
          const ready = serverTitleIsReady(provisional, title);
          if (!ready) return;
          titled.current.add(id);
          setNotebook((current) => applyThreadTitle(current, id, ready));
          cancel();
        });
      }, delay),
    );
    const cancel = () => {
      stopped = true;
      for (const timer of timers) window.clearTimeout(timer);
      titleWatch.current.delete(id);
    };
    titleWatch.current.set(id, cancel);
  }

  function retry() {
    const last = [...bubbles].reverse().find((message) => message.role === "user");
    if (!last || busyRef.current) return;
    setAsks((count) => count + 1);
    setAnnouncement("");
    void ask(last.text);
  }

  function closeDrawer() {
    setDrawer(false);
    document.getElementById("chat-open-notebook")?.focus();
  }

  function toggleRail() {
    const rail = currentRail();
    changeRail({ ...rail, collapsed: !rail.collapsed }, true);
  }

  function changeRail(rail: Rail, done: boolean) {
    applyRail(rail);
    setCollapsed(rail.collapsed);
    if (done) saveRail(rail);
  }

  function onDeleted(id: string) {
    drafts.delete(id);
    clearQueue(id);
    setNotebook((current) => current.filter((item) => item.id !== id));
    if (id === threadId) startFresh();
    else if (drawer) closeDrawer();
    else composerRef.current?.focus();
  }

  const asked = bubbles.find((message) => message.role === "user")?.text.trim().slice(0, 60);
  const title = threadTitle(notebook.find((item) => item.id === threadId)?.title?.trim() || asked, "New chat");
  const turnsLeft = live.turnsLeft ?? usage?.turns_left ?? null;
  const showLive = busy || Boolean(live.draft) || Boolean(live.error);
  const empty = bubbles.length === 0 && queue.items.length === 0 && !showLive;
  const showRail = notebook.length > 0;
  const canStart = threadId != null || bubbles.length > 0;

  return (
    <div className={showRail ? "chat-workspace has-rail" : "chat-workspace"}>
      {narrow && drawer ? (
        <button type="button" className="chat-backdrop" aria-label="Close chats" onClick={() => setDrawer(false)} />
      ) : null}
      {showRail ? (
        <div
          className="chat-rail-slot"
          inert={narrow && !drawer ? true : undefined}
          aria-hidden={narrow && !drawer ? true : undefined}
        >
          <ThreadRail
            threads={notebook}
            gameweek={gameweek}
            activeId={threadId}
            open={drawer}
            drawer={narrow}
            collapsed={collapsed && !narrow}
            canStart={canStart}
            onClose={closeDrawer}
            onToggle={toggleRail}
            onNew={startFresh}
            onDeleted={onDeleted}
          />
          {narrow ? null : <RailResizer onChange={changeRail} />}
        </div>
      ) : null}
      <div className={empty ? "chat-stage is-empty" : "chat-stage"} inert={narrow && drawer ? true : undefined}>
        <Conversation
          title={title}
          bubbles={bubbles}
          live={live}
          proposals={live.proposal ? [...openProposals, live.proposal] : openProposals}
          queued={queue.items}
          paused={!busy && !flowing}
          asks={asks}
          busy={busy}
          event={event}
          missing={missing && !fresh}
          teamPromise={teamPromise}
          onRetry={retry}
          onSendQueued={sendQueued}
          onRemoveQueued={removeQueued}
          onOpenNotebook={narrow && showRail ? () => setDrawer(true) : null}
          onNew={narrow && canStart ? startFresh : null}
        />
        <Composer
          inputRef={composerRef}
          value={draft}
          busy={busy}
          turnsLeft={turnsLeft}
          event={event}
          teamPromise={teamPromise}
          onChange={changeDraft}
          onSend={() => send(draft)}
          onStop={stop}
        />
        {empty ? <PromptChips teamPromise={teamPromise} onAsk={send} /> : null}
      </div>
      <div className="sr-only" aria-live="polite">
        {announcement}
      </div>
    </div>
  );
}

function userBubble(text: string): ChatBubble {
  return {
    role: "user",
    text,
    citations: [],
    toolsUsed: [],
    dataAsOf: null,
    messageId: null,
    disclaimers: [],
    charts: [],
    createdAt: new Date().toISOString(),
    feedback: null,
    stopped: false,
    steps: [],
  };
}

function answerFromTurn(turn: LiveTurn, stopped: boolean): ChatBubble {
  return {
    role: "assistant",
    text: stopped ? turn.draft : (turn.finalText ?? ""),
    citations: stopped ? [] : turn.citations,
    toolsUsed: stopped ? [] : turn.toolsUsed,
    dataAsOf: stopped ? null : turn.dataAsOf,
    messageId: stopped ? null : turn.messageId,
    disclaimers: stopped ? [] : turn.disclaimers,
    charts: stopped ? [] : turn.charts,
    createdAt: new Date().toISOString(),
    feedback: null,
    stopped,
    steps: stopped ? turn.steps.map((step) => ({ ...step, done: true })) : [],
  };
}

function rememberThread(id: string) {
  const url = new URL(window.location.href);
  if (url.searchParams.get("t") === id) return;
  url.searchParams.set("t", id);
  // Next only learns about the new address when the state passed in is not its own.
  window.history.replaceState(null, "", `${url.pathname}${url.search}`);
}

type Proposal = NonNullable<LiveTurn["proposal"]>;

type Watching = { gen: number; controller: AbortController; current: () => boolean };

const RECONNECT_MS = [500, 2_000, 5_000];

async function resume(
  turnId: number,
  signal: AbortSignal,
  onTurn: (turn: LiveTurn) => void,
): Promise<LiveTurn> {
  const response = await fetch(`/api/chat/stream?turn=${turnId}`, { signal });
  if (!response.ok || !response.body) throw new Error("answer not available");
  return readStream(response.body, onTurn);
}

/** Resolves once the server has let go of the answer, or after a few seconds if it does not say. */
function stopAnswer(turnId: number | null, clientMsgId: string | null): Promise<unknown> {
  return fetch("/api/chat/stop", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ turn_id: turnId, client_msg_id: clientMsgId }),
    keepalive: true,
    signal: AbortSignal.timeout(6_000),
  }).catch(() => null);
}

function refusedTurn(refused: { message: string; turnsLeft: number | null }): LiveTurn {
  return { ...emptyTurn(), error: refused.message, turnsLeft: refused.turnsLeft, done: true };
}

function isAbort(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

async function readStream(body: ReadableStream<Uint8Array>, onTurn: (turn: LiveTurn) => void): Promise<LiveTurn> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let turn = emptyTurn();
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    const pushed = pushSse(buffer, decoder.decode(value, { stream: true }));
    buffer = pushed.buffer;
    for (const event of pushed.events) {
      turn = reduceTurn(turn, event);
      onTurn(turn);
    }
  }
  return turn;
}

async function readRefusal(response: Response, fallback = "Chat is unavailable right now.") {
  const body: unknown = await response.json().catch(() => null);
  return refusalFrom(body, fallback);
}
