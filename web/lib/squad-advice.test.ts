import { describe, expect, it } from "vitest";
import type { AdvicePlayer, Lens, PublicTeam, TransferMove, TransferOption } from "./api";
import {
  applyOption,
  lensPairs,
  nextMoveLine,
  optionLabel,
  optionStamp,
  optionTitle,
  placeSquad,
  signed,
  weeksBetter,
} from "./squad-advice";

function player(element: number): AdvicePlayer {
  return { element, web_name: `P${element}` } as AdvicePlayer;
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

describe("how strong an option is", () => {
  it("only says hold about waiting", () => {
    expect(optionStamp(option([], { verdict: "hold" }))).toBe("Hold");
    expect(optionStamp(option([[1, 98]], { verdict: "hold" }))).toBe("Not worth it");
    expect(optionStamp(option([[1, 98]], { verdict: "strong" }))).toBe("Strong move");
  });

  it("counts the gameweeks that get better", () => {
    const weeks = (...changes: TransferOption["weeks"][number]["change"][]) =>
      weeksBetter(option([], { weeks: changes.map((change, index) => ({ gw: index + 1, change })) }));
    expect(weeks("up", "same", "down")).toBe("Better in 1 of 3 gameweeks");
    expect(weeks("up", "up")).toBe("Better every gameweek");
    expect(weeks("same", "down")).toBe("No gameweek gets better");
  });
});

describe("comparing two players", () => {
  it("lines up the same lens and keeps one that only one player has", () => {
    const lens = (key: Lens["key"], grade: Lens["grade"]): Lens => ({ key, label: key, grade, text: "" });
    const rows = lensPairs([lens("defence", 2), lens("minutes", 5)], [lens("minutes", 4), lens("chances", 3)]);
    expect(rows.map((row) => [row.key, row.out?.grade ?? null, row.in?.grade ?? null])).toEqual([
      ["minutes", 5, 4],
      ["chances", null, 3],
      ["defence", 2, null],
    ]);
  });
});

describe("figures", () => {
  it("signs a change and leaves nothing unsigned", () => {
    expect([signed(1.25), signed(-0.8), signed(-0.04)]).toEqual(["+1.3", "−0.8", "0.0"]);
  });
});
