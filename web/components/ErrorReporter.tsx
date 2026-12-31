"use client";

import { useEffect } from "react";
import { sendClientError } from "@/lib/client-error";

/** Reports errors nothing on the page caught. */
export function ErrorReporter() {
  useEffect(() => {
    const onError = (event: ErrorEvent) => sendClientError(event.error ?? event.message);
    const onRejection = (event: PromiseRejectionEvent) => {
      // Leaving a page or stopping an answer aborts its requests.
      if (event.reason instanceof Error && event.reason.name === "AbortError") return;
      sendClientError(event.reason);
    };
    window.addEventListener("error", onError);
    window.addEventListener("unhandledrejection", onRejection);
    return () => {
      window.removeEventListener("error", onError);
      window.removeEventListener("unhandledrejection", onRejection);
    };
  }, []);
  return null;
}
