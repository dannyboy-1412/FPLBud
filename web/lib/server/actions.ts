"use server";

import { cookies } from "next/headers";
import { refresh, updateTag } from "next/cache";
import { redirect } from "next/navigation";
import {
  api,
  ApiError,
  isTeamNotFound,
  type PublicTeam,
  type SuggestedTransfers,
  type SuggestedXi,
} from "@/lib/api";
import type { CurrentLineup } from "@/lib/lineup";
import { getPublicTeam } from "@/lib/server/data";
import { getAccessToken } from "@/lib/server/session";
import { createClient } from "@/lib/supabase/server";
import {
  LAST_ENTRY_COOKIE,
  LAST_ENTRY_MAX_AGE,
  PENDING_ENTRY_COOKIE,
  PENDING_ENTRY_MAX_AGE,
  pendingEntryValue,
  type PendingDestination,
} from "@/lib/pending-entry";
import { parseTeamId, type TeamLookupError } from "@/lib/team-id";

export async function rememberPendingEntry(
  entryId: number,
  destination: PendingDestination = "team",
): Promise<void> {
  const parsed = parseTeamId(String(entryId));
  if (!parsed.ok) return;
  const store = await cookies();
  store.set(PENDING_ENTRY_COOKIE, pendingEntryValue(parsed.id, destination), {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    maxAge: PENDING_ENTRY_MAX_AGE,
    secure: process.env.NODE_ENV === "production",
  });
}

async function rememberLastEntry(entryId: number): Promise<void> {
  const store = await cookies();
  store.set(LAST_ENTRY_COOKIE, String(entryId), {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    maxAge: LAST_ENTRY_MAX_AGE,
    secure: process.env.NODE_ENV === "production",
  });
}

export async function forgetLastEntry(): Promise<void> {
  const store = await cookies();
  store.delete(LAST_ENTRY_COOKIE);
  refresh();
}

export type LookupState =
  | { status: "idle" }
  | { status: "ok"; team: PublicTeam }
  | { status: "error"; error: TeamLookupError };

export async function lookupTeam(_prev: LookupState, formData: FormData): Promise<LookupState> {
  const parsed = parseTeamId(String(formData.get("teamId") ?? ""));
  if (!parsed.ok) return { status: "error", error: parsed.reason };
  try {
    const team = await getPublicTeam(parsed.id);
    await rememberLastEntry(team.entry_id);
    return { status: "ok", team };
  } catch (err) {
    if (isTeamNotFound(err)) return { status: "error", error: "not_found" };
    return { status: "error", error: "unreachable" };
  }
}

export type SaveTeamState = { error?: string };

export async function saveTeam(_prev: SaveTeamState, formData: FormData): Promise<SaveTeamState> {
  const parsed = parseTeamId(String(formData.get("entryId") ?? ""));
  if (!parsed.ok) return { error: "That doesn't look like a team ID." };
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    await api("/me/team", {
      method: "PUT",
      token,
      body: JSON.stringify({ entry_id: parsed.id }),
    });
  } catch (err) {
    if (isTeamNotFound(err) || (err instanceof ApiError && err.status === 404)) {
      return { error: "No team with that ID. Check the number in your Points page URL." };
    }
    return { error: "We can't reach the press room right now." };
  }
  updateTag(`team:${parsed.id}`);
  refresh();
  redirect("/chat");
}

export type RerunResult = { ok: true; runId: number } | { error: string };

export async function rerunAgent(): Promise<RerunResult> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    const result = await api<{ run_id: number }>("/me/agent/rerun", { method: "POST", token });
    refresh();
    return { ok: true, runId: result.run_id };
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "We can't reach the press room right now." };
  }
}

export type SaveSettingsState = { error?: string; saved?: boolean };

export async function saveSettings(input: {
  default_horizon: number;
  max_hits: number;
}): Promise<SaveSettingsState> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    await api("/me", {
      method: "PUT",
      token,
      body: JSON.stringify({
        default_horizon: input.default_horizon,
        max_hits: input.max_hits,
      }),
    });
    refresh();
    return { saved: true };
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "We can't reach the press room right now." };
  }
}

export async function saveCurrentLineup(lineup: CurrentLineup): Promise<{ error?: string }> {
  return changeLineup({ method: "PUT", body: JSON.stringify(lineup) });
}

export async function resetCurrentLineup(): Promise<{ error?: string }> {
  return changeLineup({ method: "DELETE" });
}

async function changeLineup(init: RequestInit): Promise<{ error?: string }> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in to FPLBud, then try again." };
  try {
    await api("/me/team/current", { ...init, token });
    refresh();
    return {};
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "We can't reach the press room right now." };
  }
}

export async function fetchSuggestedXi(): Promise<{ lineup: SuggestedXi } | { error: string }> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    const lineup = await api<SuggestedXi>("/me/suggested-xi", {
      method: "POST",
      token,
      signal: AbortSignal.timeout(60_000),
    });
    return { lineup };
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "We can't reach the press room right now." };
  }
}

export async function fetchSuggestedTransfers(): Promise<{ advice: SuggestedTransfers } | { error: string }> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    const advice = await api<SuggestedTransfers>("/me/suggested-transfers", {
      method: "POST",
      token,
      signal: AbortSignal.timeout(60_000),
    });
    return { advice };
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "We can't reach the press room right now." };
  }
}

export async function sendChatFeedback(
  messageId: number,
  value: 1 | -1,
): Promise<{ error?: string }> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    await api(`/chat/messages/${messageId}/feedback`, {
      method: "POST",
      token,
      body: JSON.stringify({ value }),
    });
    return {};
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "Could not save feedback." };
  }
}

export async function confirmChatMemory(
  proposalId: number,
  accept: boolean,
): Promise<{ error?: string }> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    await api("/chat/memory/confirm", {
      method: "POST",
      token,
      body: JSON.stringify({ proposal_id: proposalId, accept }),
    });
    refresh();
    return {};
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "Could not update that preference." };
  }
}

export async function deleteChatMemory(formData: FormData): Promise<void> {
  const token = await getAccessToken();
  if (!token) return;
  const key = String(formData.get("key") ?? "");
  if (!key) return;
  await api(`/chat/memory?key=${encodeURIComponent(key)}`, { method: "DELETE", token });
  refresh();
}

const THREAD_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export async function readChatThreadTitle(threadId: string): Promise<string | null> {
  if (!THREAD_ID.test(threadId)) return null;
  const token = await getAccessToken();
  if (!token) return null;
  try {
    const body = await api<{ thread?: { title?: unknown } }>(`/chat/threads/${encodeURIComponent(threadId)}`, {
      token,
      cache: "no-store",
    });
    const title = body.thread?.title;
    return typeof title === "string" ? title.trim() || null : null;
  } catch {
    return null;
  }
}

export async function deleteChatThread(threadId: string): Promise<{ error?: string }> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    await api(`/chat/threads/${encodeURIComponent(threadId)}`, { method: "DELETE", token });
    refresh();
    return {};
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "Could not delete that chat." };
  }
}

export async function deleteChatHistory(): Promise<{ error?: string }> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    await api("/chat/threads", { method: "DELETE", token });
    await api("/chat/memory", { method: "DELETE", token });
    refresh();
    return {};
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "Could not delete chat history." };
  }
}

export async function deleteAccount(): Promise<{ error?: string }> {
  const token = await getAccessToken();
  if (!token) return { error: "Sign in required." };
  try {
    await api("/me", { method: "DELETE", token });
    return {};
  } catch {
    return { error: "Could not delete account." };
  }
}

export async function signOut(): Promise<void> {
  const supabase = await createClient();
  await supabase.auth.signOut();
  redirect("/");
}
