import type { ReactNode } from "react";
import { answerBlocks } from "@/components/chat/blocks";
import { PlayerChip } from "@/components/chat/PlayerChip";
import type { Citation } from "@/lib/chat";

const TOKEN = /(\[\[p:\d+\|[^\]]+\]\]|\*\*[^*]+\*\*)/g;

export function SafeMarkdown({
  text,
  citations,
  trailing,
}: {
  text: string;
  citations: Citation[];
  trailing?: ReactNode;
}) {
  const blocks = answerBlocks(text);
  if (blocks.length === 0) {
    return trailing ? <div className="chat-column">{trailing}</div> : null;
  }
  return (
    <div className="chat-column">
      {blocks.map((block, index) => {
        const end = index === blocks.length - 1 ? trailing : null;
        if (block.kind === "table") {
          return (
            <div key={index}>
              <AnswerTable head={block.head} rows={block.rows} citations={citations} />
              {end}
            </div>
          );
        }
        if (block.kind === "list") {
          return (
            <div key={index}>
              <ul className="chat-list">
                {block.items.map((item, itemIndex) => (
                  <li key={itemIndex}>
                    <Inline text={item} citations={citations} />
                  </li>
                ))}
              </ul>
              {end}
            </div>
          );
        }
        return (
          <p key={index}>
            {block.lines.map((line, lineIndex) => (
              <span key={lineIndex}>
                {lineIndex > 0 ? <br /> : null}
                <Inline text={line} citations={citations} />
              </span>
            ))}
            {end}
          </p>
        );
      })}
    </div>
  );
}

function AnswerTable({ head, rows, citations }: { head: string[]; rows: string[][]; citations: Citation[] }) {
  return (
    <div className="chat-chart-scroll" tabIndex={0} role="group" aria-label="Table">
      <table className="chat-chart-table chat-answer-table">
        <thead>
          <tr>
            {head.map((cell, index) => (
              <th key={index} scope="col">
                <Inline text={cell} citations={citations} />
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, rowIndex) => (
            <tr key={rowIndex}>
              {row.map((cell, index) => {
                const Cell = index === 0 ? "th" : "td";
                return (
                  <Cell key={index} scope={index === 0 ? "row" : undefined}>
                    <Inline text={cell} citations={citations} />
                  </Cell>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Inline({ text, citations }: { text: string; citations: Citation[] }) {
  const parts = text.split(TOKEN);
  return (
    <>
      {parts.map((part, index) => {
        const markup = /^\[\[p:(\d+)\|([^\]]+)\]\]$/.exec(part);
        if (markup) {
          const playerId = Number(markup[1]);
          const known = citations.find((item) => item.player_id === playerId);
          return (
            <PlayerChip
              key={index}
              citation={known ?? { player_id: playerId, name: markup[2] ?? "" }}
            />
          );
        }
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
          return (
            <strong key={index} className="chat-strong">
              {part.slice(2, -2)}
            </strong>
          );
        }
        return <span key={index}>{part}</span>;
      })}
    </>
  );
}
