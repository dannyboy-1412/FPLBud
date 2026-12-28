"use client";

import Link from "next/link";
import { useEffect, useId, useRef, useState } from "react";
import { useFormStatus } from "react-dom";
import { GearSix, SignOut } from "@phosphor-icons/react";
import { clearAllQueues } from "@/lib/chat-queue";
import { signOut } from "@/lib/server/actions";

function SignOutItem() {
  const { pending } = useFormStatus();
  return (
    <button type="submit" role="menuitem" className="account-menu-item" disabled={pending}>
      <SignOut size={16} weight="bold" aria-hidden="true" />
      {pending ? "Signing out..." : "Sign out"}
    </button>
  );
}

export function AccountMenu({ initial }: { initial: string }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuId = useId();

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setOpen(false);
      triggerRef.current?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="account-menu" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className="masthead-account"
        aria-label="Account"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={menuId}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="masthead-avatar">{initial}</span>
      </button>
      {open ? (
        <div id={menuId} role="menu" className="account-menu-panel">
          <Link href="/settings" role="menuitem" className="account-menu-item" onClick={() => setOpen(false)}>
            <GearSix size={16} weight="bold" aria-hidden="true" />
            Settings
          </Link>
          <form action={signOut} onSubmit={clearAllQueues}>
            <SignOutItem />
          </form>
        </div>
      ) : null}
    </div>
  );
}
