"use client";

import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import Link, { useLinkStatus } from "next/link";
import { NotePencil, SidebarSimple, Trash, X } from "@phosphor-icons/react";
import { groupByGameweek, threadTitle } from "@/components/chat/stamps";
import type { StoredThread } from "@/lib/chat";
import { deleteChatThread } from "@/lib/server/actions";

/** Opening a chat builds this list again, so where it was scrolled to is kept here. */
let listTop = 0;

export function ThreadRail({
  threads,
  gameweek,
  activeId,
  open,
  drawer,
  collapsed,
  canStart,
  onClose,
  onToggle,
  onNew,
  onDeleted,
}: {
  threads: StoredThread[];
  gameweek: number | null;
  activeId: string | null;
  open: boolean;
  drawer: boolean;
  collapsed: boolean;
  canStart: boolean;
  onClose: () => void;
  onToggle: () => void;
  onNew: () => void;
  onDeleted: (id: string) => void;
}) {
  const newRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const [apple, setApple] = useState(false);
  const grouped = groupByGameweek(threads, gameweek);

  useEffect(() => {
    if (open) newRef.current?.focus();
  }, [open]);

  useEffect(() => {
    setApple(/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent));
  }, []);

  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    list.scrollTop = listTop;
    const row = list.querySelector(".chat-thread.is-active");
    if (!row) return;
    const view = list.getBoundingClientRect();
    const at = row.getBoundingClientRect();
    if (at.top < view.top || at.bottom > view.bottom) {
      list.scrollTop += at.top - view.top - (view.height - at.height) / 2;
    }
  }, [activeId]);

  const toggleLabel = collapsed ? "Expand chats" : "Collapse chats";

  return (
    <aside id="chat-notebook" className={open ? "chat-rail is-open" : "chat-rail"} aria-label="Chats">
      <div className="chat-rail-head">
        <p className="chat-rail-label">Chats</p>
        {drawer ? (
          <button type="button" className="chat-rail-close" onClick={onClose}>
            <X size={16} weight="bold" />
            Close
          </button>
        ) : (
          <button
            type="button"
            className="chat-rail-toggle"
            aria-label={toggleLabel}
            aria-expanded={!collapsed}
            title={`${toggleLabel} (${apple ? "⌘B" : "Ctrl+B"})`}
            onClick={onToggle}
          >
            <SidebarSimple size={18} />
          </button>
        )}
      </div>
      <button
        ref={newRef}
        type="button"
        className="chat-new"
        onClick={onNew}
        disabled={!canStart}
        aria-label="New chat"
        title="New chat"
      >
        <NotePencil size={18} weight="bold" />
        <span>New chat</span>
        <kbd>{apple ? "⌘⇧O" : "Ctrl+Shift+O"}</kbd>
      </button>
      <div
        className="chat-rail-list"
        ref={listRef}
        onScroll={(event) => {
          listTop = event.currentTarget.scrollTop;
        }}
      >
        {grouped.map((group) => (
          <section key={group.id} aria-label={group.label}>
            <h2 className="chat-group-label">{group.label}</h2>
            <ul>
              {group.threads.map((thread) => (
                <ThreadRow
                  key={thread.id}
                  thread={thread}
                  active={thread.id === activeId}
                  onClose={onClose}
                  onDeleted={onDeleted}
                />
              ))}
            </ul>
          </section>
        ))}
      </div>
    </aside>
  );
}

/** Shows that a chat is on its way while the server fetches it. */
function OpeningDot() {
  const { pending } = useLinkStatus();
  return <span className="chat-thread-opening" data-pending={pending ? "true" : undefined} aria-hidden />;
}

function ThreadRow({
  thread,
  active,
  onClose,
  onDeleted,
}: {
  thread: StoredThread;
  active: boolean;
  onClose: () => void;
  onDeleted: (id: string) => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const deleteRef = useRef<HTMLButtonElement>(null);
  const askedRef = useRef(false);
  const title = threadTitle(thread.title);

  // The row and its confirmation replace each other, so focus has to be carried across.
  useEffect(() => {
    if (confirming) askedRef.current = true;
    else if (askedRef.current) deleteRef.current?.focus();
  }, [confirming]);

  function onConfirmKey(event: KeyboardEvent) {
    if (event.key !== "Escape" || pending) return;
    event.stopPropagation();
    setConfirming(false);
  }

  if (confirming) {
    return (
      <li className="chat-thread is-confirm" onKeyDown={onConfirmKey}>
        <p>Delete this chat?</p>
        <div className="chat-confirm-actions">
          <button type="button" className="chat-quiet" autoFocus onClick={() => setConfirming(false)} disabled={pending}>
            Keep
          </button>
          <button type="button" className="chat-retry is-danger" onClick={() => void remove()} disabled={pending}>
            {pending ? "Deleting" : "Delete"}
          </button>
        </div>
        {error ? (
          <p className="text-vermilion-ink" role="alert">
            {error}
          </p>
        ) : null}
      </li>
    );
  }

  return (
    <li className={active ? "chat-thread is-active" : "chat-thread"}>
      {active ? (
        <span className="chat-thread-link" aria-current="page" title={title}>
          <span className="chat-thread-title">{title}</span>
        </span>
      ) : (
        <Link href={`/chat?t=${thread.id}`} className="chat-thread-link" title={title} onClick={onClose}>
          <span className="chat-thread-title">{title}</span>
          <OpeningDot />
        </Link>
      )}
      <button
        ref={deleteRef}
        type="button"
        className="chat-thread-delete"
        aria-label={`Delete ${title}`}
        onClick={() => {
          setError(null);
          setConfirming(true);
        }}
      >
        <Trash size={14} />
      </button>
    </li>
  );

  async function remove() {
    setPending(true);
    const result = await deleteChatThread(thread.id);
    if (result.error) {
      setPending(false);
      setError(result.error);
      return;
    }
    onDeleted(thread.id);
  }
}
