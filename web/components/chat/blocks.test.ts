import { describe, expect, it } from "vitest";
import { answerBlocks } from "./blocks";

describe("answer blocks", () => {
  it("reads a table, with player marks and short rows", () => {
    const text = [
      "Keep Haaland.",
      "",
      "| Evidence | [[p:411|Haaland]] | [[p:379|Isak]] |",
      "|---|---:|:---:|",
      "| Starts | 6 | 6 |",
      "| Penalties | yes |",
      "The chart shows both.",
    ].join("\n");
    expect(answerBlocks(text)).toEqual([
      { kind: "text", lines: ["Keep Haaland."] },
      {
        kind: "table",
        head: ["Evidence", "[[p:411|Haaland]]", "[[p:379|Isak]]"],
        rows: [
          ["Starts", "6", "6"],
          ["Penalties", "yes", ""],
        ],
      },
      { kind: "text", lines: ["The chart shows both."] },
    ]);
  });

  it("leaves a bar in ordinary text alone, and a table whose rule has not arrived yet", () => {
    expect(answerBlocks("Home | away")).toEqual([{ kind: "text", lines: ["Home | away"] }]);
    expect(answerBlocks("| Evidence | Haaland |")).toEqual([{ kind: "text", lines: ["| Evidence | Haaland |"] }]);
  });

  it("reads bullets straight after a line of text", () => {
    expect(answerBlocks("Watch:\n- Saka\n- Palmer\nBoth are fit.\n\n- One\n\nLast.")).toEqual([
      { kind: "text", lines: ["Watch:"] },
      { kind: "list", items: ["Saka", "Palmer"] },
      { kind: "text", lines: ["Both are fit."] },
      { kind: "list", items: ["One"] },
      { kind: "text", lines: ["Last."] },
    ]);
  });

  it("keeps bold openings and negative numbers as text, and shows a heading as bold", () => {
    expect(answerBlocks("**Risk:** rotation\n-4 for a hit")).toEqual([
      { kind: "text", lines: ["**Risk:** rotation", "-4 for a hit"] },
    ]);
    expect(answerBlocks("## Captain **pick**\nHaaland")).toEqual([
      { kind: "text", lines: ["**Captain pick**", "Haaland"] },
    ]);
    expect(answerBlocks("  \n\n")).toEqual([]);
  });
});
