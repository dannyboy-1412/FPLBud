import { X } from "@phosphor-icons/react";
import type { QueuedQuestion } from "@/lib/chat-queue";

export function QueuedNotes({
  items,
  paused,
  onSend,
  onRemove,
}: {
  items: readonly QueuedQuestion[];
  /** The queue is not moving by itself, after a stop or an error. */
  paused: boolean;
  onSend: (id: string) => void;
  onRemove: (id: string) => void;
}) {
  if (items.length === 0) return null;
  return (
    <ul className="chat-queue" aria-label="Queued questions">
      {items.map((item) => (
        <li key={item.id} className="chat-note is-queued chat-arrive">
          <p>{item.text}</p>
          <div className="chat-queued-row">
            <span>{paused ? "Not sent yet" : "Queued"}</span>
            {paused ? (
              <button type="button" aria-label={`Send now: ${item.text}`} onClick={() => onSend(item.id)}>
                Send now
              </button>
            ) : null}
            <button type="button" aria-label={`Remove from queue: ${item.text}`} title="Remove" onClick={() => onRemove(item.id)}>
              <X size={14} weight="bold" />
            </button>
          </div>
        </li>
      ))}
    </ul>
  );
}
