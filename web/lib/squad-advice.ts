import type { AdvicePlayer, PointsSource, PublicTeam, SuggestedXi, TransferOption } from "@/lib/api";
import type { SquadPlayer } from "@/lib/lineup";

const SOURCE_LABELS: Record<PointsSource, string> = {
  goals: "Goals",
  assists: "Assists",
  clean_sheets: "Clean sheets",
  saves: "Saves",
  defensive: "Defending",
  bonus: "Bonus",
  minutes: "Playing time",
};

type Placing = {
  starters: number[];
  bench: number[];
  captain_id: number;
  vice_id: number;
};

/** Put a suggested lineup on the squad on screen, or null when they are not the same squad. */
export function placeSquad(team: PublicTeam, placing: Placing, extras: SquadPlayer[] = []): PublicTeam | null {
  const byId = new Map([...extras, ...team.squad_players].map((player) => [player.element, player]));
  const ids = [...placing.starters, ...placing.bench];
  if (placing.starters.length !== 11 || new Set(ids).size !== 15) return null;
  const squad: SquadPlayer[] = [];
  for (const [index, id] of ids.entries()) {
    const player = byId.get(id);
    if (!player) return null;
    squad.push({
      ...player,
      squad_position: index + 1,
      is_captain: id === placing.captain_id,
      is_vice_captain: id === placing.vice_id,
    });
  }
  return { ...team, squad_players: squad };
}

export function applyLineup(team: PublicTeam, lineup: SuggestedXi): PublicTeam | null {
  return placeSquad(team, lineup);
}

export function applyOption(
  team: PublicTeam,
  option: TransferOption,
  players: Record<string, AdvicePlayer>,
): PublicTeam | null {
  const arriving = option.moves.map((move) => players[move.in_id]).filter((player) => player != null);
  return placeSquad(team, option, arriving);
}

export function optionKey(option: TransferOption): string {
  return option.moves.map((move) => `${move.out_id}-${move.in_id}`).join(",") || "roll";
}

function sentence(parts: string[]): string {
  if (parts.length < 2) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

export function optionTitle(option: TransferOption): string {
  if (!option.moves.length) return "Wait a week";
  return `Sell ${sentence(option.moves.map((move) => `${move.out_name} for ${move.in_name}`))}`;
}

/** What makes this option different from the recommended one. */
export function optionLabel(option: TransferOption, chosen: TransferOption): string {
  if (option.chosen) return "Our pick";
  if (!option.moves.length) return "Save it";
  if (!chosen.moves.length) return "Not worth it yet";
  if (option.moves.length < chosen.moves.length) return option.moves.length === 1 ? "Just one move" : "Fewer moves";
  if (option.moves.length > chosen.moves.length) return "One step further";
  return "Another idea";
}

export function nextMoveLine(option: TransferOption, gameweek: number): string | null {
  if (!option.next_moves.length) return null;
  const moves = sentence(option.next_moves.map((move) => `${move.out_name} to ${move.in_name}`));
  return `If nothing changes, the next step in GW${gameweek + 1} is ${moves}.`;
}

export function money(tenths: number): string {
  return `£${(tenths / 10).toFixed(1)}m`;
}

/** Points with a sign, such as +2.1. Anything that rounds to nothing has none. */
export function signed(points: number): string {
  const shown = Math.abs(points).toFixed(1);
  if (shown === "0.0") return shown;
  return `${points > 0 ? "+" : "−"}${shown}`;
}

export function percent(share: number): string {
  return `${Math.round(share * 100)}%`;
}

/** Scoring sources worth drawing for a pair of players, biggest first. Playing time goes last. */
export function sourceRows(out: AdvicePlayer, into: AdvicePlayer) {
  return (Object.keys(SOURCE_LABELS) as PointsSource[])
    .map((key) => ({ key, label: SOURCE_LABELS[key], out: out.sources[key], in: into.sources[key] }))
    .filter((row) => Math.max(Math.abs(row.out), Math.abs(row.in)) >= 0.1)
    .sort(
      (a, b) =>
        Number(a.key === "minutes") - Number(b.key === "minutes") ||
        Math.max(b.out, b.in) - Math.max(a.out, a.in),
    );
}
