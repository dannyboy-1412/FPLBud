import type { PublicTeam } from "@/lib/api";

export type SquadPlayer = PublicTeam["squad_players"][number];

export type LineupPick = {
  element: number;
  position: number;
  is_captain: boolean;
  is_vice_captain: boolean;
  selling_price?: number | null;
};

export type Chip = "wildcard" | "freehit" | "bboost" | "3xc";

export type CurrentLineup = {
  entry_id: number;
  source: "fpl" | "manual";
  picks: LineupPick[];
  bank?: number | null;
  free_transfers?: number | null;
  active_chip?: Chip | null;
};

const CHIPS: readonly string[] = ["wildcard", "freehit", "bboost", "3xc"];
const MAX_FREE_TRANSFERS = 5;
const MIN_PLAY: Record<number, number> = { 1: 1, 2: 3, 3: 2, 4: 1 };
const GOALKEEPER = 1;
const XI = 11;

/** A link older than this is from browser history, not from the click that just happened. */
export const SYNC_MAX_AGE_MS = 30 * 60 * 1000;

function whole(value: unknown, min: number, max: number): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= min && value <= max ? value : null;
}

/** Read what the FPL bookmark put after the # in the address. Anyone can write such a link, so check it all. */
export function parseSyncHash(hash: string, now: number): { lineup: CurrentLineup } | { error: string } {
  const unreadable = { error: "That didn't include a lineup. Open your team on FPL and use the bookmark again." };
  let raw: unknown;
  try {
    raw = JSON.parse(decodeURIComponent(hash.replace(/^#/, "")));
  } catch {
    return unreadable;
  }
  if (typeof raw !== "object" || raw === null) return unreadable;
  const data = raw as Record<string, unknown>;
  const entry = whole(data.entry, 1, 2 ** 31 - 1);
  const at = whole(data.at, 0, Number.MAX_SAFE_INTEGER);
  if (entry == null || at == null || !Array.isArray(data.picks) || data.picks.length !== 15) return unreadable;
  if (Math.abs(now - at) > SYNC_MAX_AGE_MS) {
    return { error: "That lineup is out of date. Open your team on FPL and use the bookmark again." };
  }
  const picks: LineupPick[] = [];
  for (const row of data.picks as unknown[]) {
    if (!Array.isArray(row)) return unreadable;
    const element = whole(row[0], 1, 2 ** 31 - 1);
    const position = whole(row[1], 1, 15);
    if (element == null || position == null) return unreadable;
    picks.push({
      element,
      position,
      is_captain: row[2] === 1,
      is_vice_captain: row[2] === 2,
      selling_price: whole(row[3], 0, 1000),
    });
  }
  const free = whole(data.ft, 0, 100);
  return {
    lineup: {
      entry_id: entry,
      source: "fpl",
      picks,
      bank: whole(data.bank, 0, 10_000),
      free_transfers: free == null ? null : Math.min(free, MAX_FREE_TRANSFERS),
      active_chip: typeof data.chip === "string" && CHIPS.includes(data.chip) ? (data.chip as Chip) : null,
    },
  };
}

function legalStarters(players: SquadPlayer[]): boolean {
  const counts: Record<number, number> = {};
  for (const player of players) {
    if (player.squad_position <= XI) counts[player.position_id] = (counts[player.position_id] ?? 0) + 1;
  }
  return counts[GOALKEEPER] === 1 && Object.entries(MIN_PLAY).every(([id, min]) => (counts[Number(id)] ?? 0) >= min);
}

/** Swap two players, or null when FPL would not allow it. A benched captain hands the armband to the player coming on. */
export function swapPlayers(players: SquadPlayer[], a: number, b: number): SquadPlayer[] | null {
  const first = players.find((player) => player.element === a);
  const second = players.find((player) => player.element === b);
  if (!first || !second || a === b) return null;
  if (first.squad_position <= XI && second.squad_position <= XI) return null;
  // The bench goalkeeper has a slot of their own.
  if ((first.position_id === GOALKEEPER) !== (second.position_id === GOALKEEPER)) return null;
  const trade = (player: SquadPlayer, other: SquadPlayer): SquadPlayer => {
    const comingOn = player.squad_position > XI && other.squad_position <= XI;
    const goingOff = player.squad_position <= XI;
    return {
      ...player,
      squad_position: other.squad_position,
      is_captain: comingOn ? other.is_captain : goingOff ? false : player.is_captain,
      is_vice_captain: comingOn ? other.is_vice_captain : goingOff ? false : player.is_vice_captain,
    };
  };
  const next = players.map((player) => {
    if (player.element === a) return trade(player, second);
    if (player.element === b) return trade(player, first);
    return player;
  });
  return legalStarters(next) ? next : null;
}

/** Give a starter the armband. Naming the current vice as captain swaps the two, as on FPL. */
export function setArmband(players: SquadPlayer[], element: number, role: "captain" | "vice"): SquadPlayer[] {
  const key = role === "captain" ? "is_captain" : "is_vice_captain";
  const other = role === "captain" ? "is_vice_captain" : "is_captain";
  const chosen = players.find((player) => player.element === element);
  if (!chosen || chosen.squad_position > XI || chosen[key]) return players;
  const holdsOther = chosen[other];
  return players.map((player) => {
    if (player.element === element) return { ...player, [key]: true, [other]: false };
    if (player[key]) return { ...player, [key]: false, [other]: holdsOther };
    return player;
  });
}

export function toPicks(players: SquadPlayer[]): LineupPick[] {
  return players.map((player) => ({
    element: player.element,
    position: player.squad_position,
    is_captain: player.is_captain,
    is_vice_captain: player.is_vice_captain,
  }));
}

/** Changes when the squad, the lineup or the armbands do. */
export function lineupKey(players: SquadPlayer[]): string {
  return players
    .map((p) => `${p.element}:${p.squad_position}${p.is_captain ? "c" : ""}${p.is_vice_captain ? "v" : ""}`)
    .sort()
    .join(",");
}

/** Projected points of the starting 11 with the captain doubled, or null when a player has no projection. */
export function lineupPoints(players: SquadPlayer[]): number | null {
  let total = 0;
  for (const player of players) {
    if (player.squad_position > XI) continue;
    if (player.proj == null) return null;
    total += player.is_captain ? player.proj * 2 : player.proj;
  }
  return total;
}
