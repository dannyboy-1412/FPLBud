"use client";

import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { RAIL_MIN, RAIL_STEP, clampRail, currentRail, draggedRail, railMax, type Rail } from "@/lib/chat-rail";

/** The sidebar's edge. Drag it, use the arrow keys, or double-click to fit the longest chat title. */
export function RailResizer({ onChange }: { onChange: (rail: Rail, done: boolean) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; width: number; before: Rail; moved: boolean } | null>(null);
  const [dragging, setDragging] = useState(false);
  const [size, setSize] = useState({ now: RAIL_MIN, max: RAIL_MIN });

  useEffect(() => {
    const slot = ref.current?.parentElement;
    if (!slot) return;
    const measure = () => setSize({ now: Math.round(slot.offsetWidth), max: railMax(window.innerWidth) });
    const observer = new ResizeObserver(measure);
    observer.observe(slot);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, []);

  function slotWidth(): number {
    return ref.current?.parentElement?.offsetWidth ?? RAIL_MIN;
  }

  function start(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, width: slotWidth(), before: currentRail(), moved: false };
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    const from = drag.current;
    if (!from) return;
    const shift = event.clientX - from.x;
    if (!from.moved && Math.abs(shift) < 3) return;
    from.moved = true;
    setDragging(true);
    onChange(draggedRail(from.width + shift, window.innerWidth, from.before), false);
  }

  function end() {
    if (drag.current?.moved) onChange(currentRail(), true);
    drag.current = null;
    setDragging(false);
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const rail = currentRail();
    if (event.key === "Enter") {
      event.preventDefault();
      onChange({ ...rail, collapsed: !rail.collapsed }, true);
      return;
    }
    // The saved width, because the one on screen may still be moving from the last press.
    const from = rail.width == null ? slotWidth() : clampRail(rail.width, window.innerWidth);
    const wanted = {
      ArrowLeft: from - RAIL_STEP,
      ArrowRight: from + RAIL_STEP,
      Home: RAIL_MIN,
      End: railMax(window.innerWidth),
    }[event.key];
    if (wanted == null || (rail.collapsed && event.key === "ArrowLeft")) return;
    event.preventDefault();
    onChange({ collapsed: false, width: clampRail(wanted, window.innerWidth) }, true);
  }

  function fit() {
    const rail = currentRail();
    const slot = ref.current?.parentElement;
    if (!slot || rail.collapsed) {
      onChange({ ...rail, collapsed: false }, true);
      return;
    }
    const range = document.createRange();
    let widest = 0;
    for (const link of slot.querySelectorAll<HTMLElement>(".chat-thread-link")) {
      const title = link.querySelector(".chat-thread-title");
      if (!title) continue;
      range.selectNodeContents(title);
      const inset = Number.parseFloat(getComputedStyle(link).paddingLeft) * 2;
      widest = Math.max(widest, range.getBoundingClientRect().width + inset + slot.offsetWidth - link.offsetWidth);
    }
    if (widest > 0) onChange({ collapsed: false, width: clampRail(Math.ceil(widest) + 1, window.innerWidth) }, true);
  }

  return (
    <div
      ref={ref}
      className={dragging ? "chat-rail-edge is-dragging" : "chat-rail-edge"}
      role="separator"
      tabIndex={0}
      aria-label="Resize chats"
      aria-orientation="vertical"
      aria-controls="chat-notebook"
      aria-valuenow={size.now}
      aria-valuemin={Math.min(RAIL_MIN, size.now)}
      aria-valuemax={size.max}
      title="Drag to resize. Double-click to fit the titles."
      onPointerDown={start}
      onPointerMove={move}
      onPointerUp={end}
      onPointerCancel={end}
      onDoubleClick={fit}
      onKeyDown={onKeyDown}
    />
  );
}
