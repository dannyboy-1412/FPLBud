import { describe, expect, it } from "vitest";
import type { AdvicePlayer, PublicTeam, TransferMove, TransferOption } from "./api";
import { applyOption, nextMoveLine, optionLabel, optionTitle, placeSquad, signed, sourceRows } from "./squad-advice";

const NO_POINTS = { goals: 0, assists: 0, clean_sheets: 0, saves: 0, defensive: 0, bonus: 0, minutes: 0 };

function player(element: number, sources = {}): AdvicePlayer {
  return { element, web_name: `P${element}`, sources: { ...NO_POINTS, ...sources } } as AdvicePlayer;
}

const team = {
  squad_players: Array.from({ length: 15 }, (_, index) => ({ ...player(index + 1), squad_position: index + 1 })),
} as unknown as PublicTeam;

function option(pairs: Array<[number, number]>, extra: Partial<TransferOption> = {}): TransferOption {
  const ids = Array.from({ length: 15 }, (_, index) => index + 1).map(
    (id) => pairs.find(([out]) => out === id)?.[1] ?? id,
  );
  return {
    chosen: false,
    moves: pairs.map(([out, into]) => ({
      out_id: out,
      in_id: into,
      out_name: `P${out}`,
      in_name: `P${into}`,
    })) as TransferMove[],
    next_moves: [],
    starters: ids.slice(0, 11),
    bench: ids.slice(11),
    captain_id: ids[0],
    vice_id: ids[1],
    ...extra,
  } as TransferOption;
}

describe("placing a suggestion on the pitch", () => {
  it("puts the player bought where the lineup says and gives them the armband", () => {
    const placed = applyOption(team, option([[1, 99]]), { "99": player(99) });
    expect(placed?.squad_players).toHaveLength(15);
    expect(placed?.squad_players[0]).toMatchObject({ element: 99, squad_position: 1, is_captain: true });
    expect(placed?.squad_players.some((row) => row.element === 1)).toBe(false);
  });

  it("refuses a suggestion made for another squad", () => {
    expect(applyOption(team, option([[1, 99]]), {})).toBeNull();
    expect(placeSquad(team, { ...option([]), bench: [12, 13, 14, 14] })).toBeNull();
  });
});

describe("option wording", () => {
  const pair = option([[1, 98], [2, 99]], { chosen: true });

  it("names every move", () => {
    expect(optionTitle(pair)).toBe("Sell P1 for P98 and P2 for P99");
    expect(optionTitle(option([]))).toBe("Wait a week");
  });

  it("says how an option differs from the pick", () => {
    expect(optionLabel(pair, pair)).toBe("Our pick");
    expect(optionLabel(option([[1, 98]]), pair)).toBe("Just one move");
    expect(optionLabel(option([]), pair)).toBe("Save it");
    expect(optionLabel(option([[1, 98]]), option([], { chosen: true }))).toBe("Not worth it yet");
  });

  it("mentions next week only when there is a plan for it", () => {
    expect(nextMoveLine(option([]), 17)).toBeNull();
    expect(nextMoveLine(option([], { next_moves: [{ out_name: "A", in_name: "B" }] }), 17)).toContain("GW18 is A to B");
  });
});

describe("figures", () => {
  it("signs a gain and leaves nothing unsigned", () => {
    expect([signed(1.25), signed(-0.8), signed(-0.04)]).toEqual(["+1.3", "−0.8", "0.0"]);
  });

  it("drops empty sources and keeps playing time last", () => {
    const rows = sourceRows(player(1, { goals: 1, minutes: 6 }), player(2, { goals: 2, bonus: 3, minutes: 6 }));
    expect(rows.map((row) => row.key)).toEqual(["bonus", "goals", "minutes"]);
  });
});
