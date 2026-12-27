import { afterEach, describe, expect, it, vi } from "vitest";
import { bookmarkHref } from "./fpl-bookmark";
import { lineupKey, parseSyncHash, setArmband, squadScore, swapPlayers, toPicks, type SquadPlayer } from "./lineup";

const NOW = Date.UTC(2026, 11, 23, 5);

// 4-4-2, as in a squad listed 1 to 15: element 10x is a goalkeeper, 20x a defender and so on.
const SLOTS = [101, 201, 202, 203, 204, 301, 302, 303, 304, 401, 402, 102, 305, 403, 205];

function squad(): SquadPlayer[] {
  return SLOTS.map((element, index) => ({
    element,
    web_name: String(element),
    team_id: 1,
    position_id: Math.floor(element / 100),
    now_cost: 50,
    status: "a",
    chance_of_playing_next_round: null,
    news: null,
    is_captain: element === 401,
    is_vice_captain: element === 204,
    squad_position: index + 1,
  }));
}

const starting = (players: SquadPlayer[]) => players.filter((p) => p.squad_position <= 11).map((p) => p.element);
const captain = (players: SquadPlayer[]) => players.find((p) => p.is_captain)?.element;
const vice = (players: SquadPlayer[]) => players.find((p) => p.is_vice_captain)?.element;

describe("squad score", () => {
  const marked = () => squad().map((player) => ({ ...player, mark: player.squad_position <= 11 ? 6 : 0 }));

  it("averages the starters and leaves the bench out", () => {
    expect(squadScore(marked())).toBe(6);
  });

  it("drops when a weaker player comes on", () => {
    expect(squadScore(swapPlayers(marked(), 303, 403)!)).toBeCloseTo(60 / 11);
  });

  it("gives no score when a starter has no mark", () => {
    expect(squadScore(squad())).toBeNull();
  });
});

describe("editing the lineup", () => {
  it("turns a 4-4-2 into a 4-3-3 by swapping a midfielder for a forward", () => {
    const next = swapPlayers(squad(), 303, 403);
    expect(next && starting(next)).toContain(403);
    expect(next && starting(next)).not.toContain(303);
    expect(next && lineupKey(next)).not.toBe(lineupKey(squad()));
  });

  it("refuses a lineup FPL would refuse", () => {
    expect(swapPlayers(squad(), 101, 305)).toBeNull();
    expect(swapPlayers(squad(), 401, 102)).toBeNull();
    const threeAtTheBack = swapPlayers(squad(), 201, 305);
    expect(threeAtTheBack).not.toBeNull();
    expect(swapPlayers(threeAtTheBack!, 202, 403)).toBeNull();
  });

  it("hands the armband to whoever comes on, whichever player was tapped first", () => {
    for (const [a, b] of [[401, 403], [403, 401]]) {
      const next = swapPlayers(squad(), a, b)!;
      expect(captain(next)).toBe(403);
      expect(next.filter((p) => p.is_captain)).toHaveLength(1);
      expect(vice(next)).toBe(204);
    }
  });

  it("reorders the bench without touching the armbands", () => {
    const next = swapPlayers(squad(), 305, 205)!;
    expect(next.find((p) => p.element === 205)?.squad_position).toBe(13);
    expect(captain(next)).toBe(401);
  });

  it("keeps one captain and one vice", () => {
    const swapped = setArmband(squad(), 204, "captain");
    expect([captain(swapped), vice(swapped)]).toEqual([204, 401]);
    const moved = setArmband(squad(), 301, "vice");
    expect([captain(moved), vice(moved)]).toEqual([401, 301]);
    expect(setArmband(squad(), 403, "captain")).toEqual(squad());
  });
});

describe("the bookmark", () => {
  afterEach(() => vi.unstubAllGlobals());

  async function click(hostname: string, answers: Record<string, unknown>) {
    const place = { hostname, href: "" };
    const headers: unknown[] = [];
    const warned = vi.fn();
    const store = {
      "oidc.user:https://account.premierleague.com/as:client": "x",
      getItem: () => JSON.stringify({ access_token: "secret-token" }),
    };
    vi.stubGlobal("location", place);
    vi.stubGlobal("localStorage", store);
    vi.stubGlobal("sessionStorage", {});
    vi.stubGlobal("alert", warned);
    vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
      headers.push(init.headers);
      return { ok: path in answers, status: 403, json: async () => answers[path] };
    });
    const code = decodeURIComponent(bookmarkHref("https://fplbud.test").replace(/^javascript:/, ""));
    (0, eval)(code);
    await new Promise((resolve) => setTimeout(resolve, 5));
    return { place, headers, warned };
  }

  const myTeam = {
    picks: toPicks(squad()).map((pick) => ({ ...pick, selling_price: 55 })),
    transfers: { bank: 14, limit: 2, made: 3 },
    chips: [{ name: "wildcard", status_for_entry: "available" }, { name: "3xc", status_for_entry: "active" }],
  };

  it("sends the lineup and never the login", async () => {
    const { place, headers } = await click("fantasy.premierleague.com", {
      "/api/me/": { player: { entry: 42 } },
      "/api/my-team/42/": myTeam,
    });
    expect(headers).toContainEqual({ "X-Api-Authorization": "Bearer secret-token" });
    expect(place.href.startsWith("https://fplbud.test/sync#")).toBe(true);
    expect(place.href).not.toContain("secret-token");
    const parsed = parseSyncHash(new URL(place.href).hash, Date.now());
    expect(parsed).toEqual({
      lineup: {
        entry_id: 42,
        source: "fpl",
        picks: myTeam.picks,
        bank: 14,
        free_transfers: 0,
        active_chip: "3xc",
      },
    });
  });

  it("opens FPL when clicked anywhere else, and says so when signed out", async () => {
    const elsewhere = await click("example.com", {});
    expect(elsewhere.place.href).toBe("https://fantasy.premierleague.com/my-team");
    expect(elsewhere.headers).toEqual([]);
    const signedOut = await click("fantasy.premierleague.com", {});
    expect(signedOut.warned).toHaveBeenCalledOnce();
    expect(signedOut.place.href).toBe("");
  });
});

describe("reading a sync link", () => {
  const picks = SLOTS.map((element, index) => [element, index + 1, 0, 50]);
  const hash = (data: unknown) => `#${encodeURIComponent(JSON.stringify(data))}`;

  it("rejects old or malformed links", () => {
    const good = { at: NOW, entry: 42, picks };
    expect(parseSyncHash(hash(good), NOW)).toHaveProperty("lineup");
    for (const bad of [
      "",
      "#%",
      hash(null),
      hash({ ...good, entry: "42" }),
      hash({ ...good, picks: picks.slice(1) }),
      hash({ ...good, picks: picks.map(() => null) }),
      hash({ ...good, at: NOW - 60 * 60 * 1000 }),
    ]) {
      expect(parseSyncHash(bad, NOW)).toHaveProperty("error");
    }
  });
});
