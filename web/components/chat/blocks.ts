export type Block =
  | { kind: "text"; lines: string[] }
  | { kind: "list"; items: string[] }
  | { kind: "table"; head: string[]; rows: string[][] };

const RULE_CELL = /^:?-+:?$/;
const HEADING = /^#{1,6}\s+(.*?)\s*#*$/;
const BULLET = /^[-*•]\s+(.*)$/;

/** Splits an answer into paragraphs, lists and tables. Anything else stays as the text it is. */
export function answerBlocks(text: string): Block[] {
  const blocks: Block[] = [];
  for (const part of text.split(/\n\s*\n+/)) {
    const lines = part.split("\n").filter((line) => line.trim().length > 0);
    for (let at = 0; at < lines.length; at += 1) {
      const line = lines[at] ?? "";
      const head = tableHead(line, lines[at + 1]);
      if (head) {
        const rows: string[][] = [];
        at += 2;
        while (at < lines.length && isRow(lines[at] ?? "")) {
          const cells = rowCells(lines[at] ?? "");
          rows.push(head.map((_, column) => cells[column] ?? ""));
          at += 1;
        }
        at -= 1;
        blocks.push({ kind: "table", head, rows });
        continue;
      }
      // The first line of a part always starts a new block, so blank lines keep paragraphs apart.
      const open = at > 0 ? blocks[blocks.length - 1] : undefined;
      const bullet = BULLET.exec(line)?.[1];
      if (bullet != null) {
        if (open?.kind === "list") open.items.push(bullet);
        else blocks.push({ kind: "list", items: [bullet] });
        continue;
      }
      const shown = asText(line);
      if (open?.kind === "text") open.lines.push(shown);
      else blocks.push({ kind: "text", lines: [shown] });
    }
  }
  return blocks;
}

/** A heading reads as a bold line. */
function asText(line: string): string {
  const heading = HEADING.exec(line)?.[1];
  return heading ? `**${heading.replaceAll("**", "")}**` : line;
}

function isRow(line: string): boolean {
  return line.trim().startsWith("|");
}

function tableHead(line: string, next: string | undefined): string[] | null {
  if (!isRow(line) || next == null || !isRow(next)) return null;
  const rule = rowCells(next);
  const head = rowCells(line);
  return rule.length === head.length && rule.every((cell) => RULE_CELL.test(cell)) ? head : null;
}

/** Cells of one row. The bar inside a player mark, [[p:13|Haaland]], does not end a cell. */
function rowCells(line: string): string[] {
  const inner = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return inner.split(/\|(?![^[]*\]\])/).map((cell) => cell.trim());
}
