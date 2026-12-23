import { levelById, levelText, serverOf } from "./levels";
import {
  BLACK,
  type Cell,
  emptyGrid,
  isFull,
  isLegal,
  type Player,
  placeStone,
  positionLabel,
  WHITE,
  winningLine,
} from "./rules";
import {
  type GameState,
  type LoadedGame,
  type MoveRecord,
  type Outcome,
  type RecordedPlayer,
  type SideSettings,
  sideSettings,
} from "./state";

/**
 * Games as files, in the recording format of the CLIs (`format_version` 1,
 * packages/gomoku/docs/RECORDING.md): `gomoku playback` reads what this page
 * saves, and this page reads what `gomoku play --record` writes.
 */
const FORMAT_VERSION = 1;
const HUMAN = "human";
/** The CLIs name the human who types the moves after the keyboard. */
const HUMANS: readonly unknown[] = [HUMAN, "keyboard"];

/** A full 25×25 board takes about 130 kB. */
export const MAX_FILE_BYTES = 1024 * 1024;

/** Why a file cannot be loaded. */
export type LoadProblem =
  | { readonly kind: "size" | "format" | "version" | "result" }
  /** Move `n` breaks the rules. */
  | { readonly kind: "move"; readonly n: number };

const position = ({ row, col }: Cell) => ({ row, col, position: positionLabel({ row, col }) });

function recordedPlayer(state: GameState, stone: Player) {
  const side = sideSettings(state.settings, stone);
  if (side.kind === "human") return { stone, provider: HUMAN, settings: {} };
  const level = levelById(side.preset);
  const server = serverOf(level).label;
  return {
    stone,
    provider: level.brain,
    settings: { ...level.overrides, level: levelText(level).label, level_id: level.id, ...(server && { server }) },
  };
}

function recordedResult(outcome: Outcome | null) {
  if (outcome === null) return null;
  if (outcome.kind === "draw") return { winner: null, winning_moves: null };
  // The format has no field for a resignation: a winner without a line.
  return { winner: outcome.winner, winning_moves: outcome.kind === "win" ? outcome.line.map(position) : null };
}

/** The game so far as a recording; `result` is null while it is being played. */
export function toRecording(state: GameState): string {
  const iso = (ms: number) => new Date(ms).toISOString();
  const record = {
    format_version: FORMAT_VERSION,
    started_at: iso(state.startedAt),
    ended_at: state.endedAt === null ? null : iso(state.endedAt),
    game_config: { board_size: state.settings.size, win_length: state.settings.winLength },
    players: [recordedPlayer(state, BLACK), recordedPlayer(state, WHITE)],
    moves: state.moves.map((m, i) => ({
      number: i + 1,
      stone: m.stone,
      move: position(m),
      timestamp: iso(m.at),
      think_time_ms: Math.round(m.spentMs),
    })),
    result: recordedResult(state.outcome),
  };
  return `${JSON.stringify(record, null, 2)}\n`;
}

/** `gomoku_YYYYMMDD_HHMMSS.json`, the start in UTC, as the CLIs name it. */
export function recordingName(startedAt: number): string {
  const [date, time] = new Date(startedAt).toISOString().slice(0, 19).replace(/[-:]/g, "").split("T");
  return `gomoku_${date}_${time}.json`;
}

type Json = Readonly<Record<string, unknown>>;
const isObject = (v: unknown): v is Json => typeof v === "object" && v !== null && !Array.isArray(v);
const isInt = (v: unknown, min: number, max: number): v is number =>
  typeof v === "number" && Number.isInteger(v) && v >= min && v <= max;

class Invalid extends Error {
  constructor(readonly problem: LoadProblem) {
    super(problem.kind);
  }
}

function check(ok: boolean, problem: LoadProblem = { kind: "format" }): asserts ok {
  if (!ok) throw new Invalid(problem);
}

function time(raw: unknown): number {
  check(typeof raw === "string");
  // Python writes microseconds; only milliseconds are certain to parse in every browser.
  const ms = Date.parse(raw.replace(/(\.\d{3})\d+/, "$1"));
  check(Number.isFinite(ms));
  return ms;
}

function player(raw: readonly unknown[], stone: Player): RecordedPlayer {
  const [p, ...more] = raw.filter((v) => isObject(v) && v.stone === stone) as Json[];
  check(p !== undefined && more.length === 0 && typeof p.provider === "string" && p.provider !== "");
  const settings = p.settings ?? {};
  check(isObject(settings));
  const { level, level_id: levelId, server } = settings;
  return {
    kind: HUMANS.includes(p.provider) ? "human" : "engine",
    provider: p.provider,
    ...(typeof level === "string" && { level }),
    ...(typeof levelId === "string" && { levelId }),
    ...(typeof server === "string" && { server }),
  };
}

/** Who plays this colour if the game is played on, as far as the file and the levels here tell. */
function suggestedSide(p: RecordedPlayer): SideSettings {
  // `levelById` falls back to the default level.
  return { kind: p.kind, preset: levelById(p.levelId ?? "").id };
}

function recordedOutcome(raw: unknown, line: Outcome | null, full: boolean): Outcome | null {
  // No result: the recording stopped, perhaps between the last move and the result.
  if (raw === null || raw === undefined) return line ?? (full ? { kind: "draw" } : null);
  check(isObject(raw));
  const winner = raw.winner ?? null;
  const problem: LoadProblem = { kind: "result" };
  check(winner === null || winner === BLACK || winner === WHITE, problem);
  if (line?.kind === "win") {
    check(line.winner === winner, problem);
    return line;
  }
  if (winner === null) {
    check(full, problem);
    return { kind: "draw" };
  }
  const claimed = raw.winning_moves ?? [];
  check(Array.isArray(claimed) && claimed.length === 0, problem);
  return { kind: "decided", winner };
}

function parse(text: string): LoadedGame {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    throw new Invalid({ kind: "format" });
  }
  check(isObject(raw) && isObject(raw.game_config) && Array.isArray(raw.players));
  check((raw.format_version ?? FORMAT_VERSION) === FORMAT_VERSION, { kind: "version" });
  const size = raw.game_config.board_size ?? 15;
  check(isInt(size, 5, 25));
  const winLength = raw.game_config.win_length ?? 5;
  check(isInt(winLength, 3, size));
  const players = { black: player(raw.players, BLACK), white: player(raw.players, WHITE) };

  const recorded = raw.moves ?? [];
  check(Array.isArray(recorded));
  const moves: MoveRecord[] = [];
  let grid = emptyGrid(size);
  let win: Outcome | null = null;
  recorded.forEach((m: unknown, i) => {
    check(isObject(m) && isObject(m.move));
    const illegal: LoadProblem = { kind: "move", n: i + 1 };
    const stone = i % 2 === 0 ? BLACK : WHITE;
    const { row, col } = m.move;
    check(m.number === i + 1 && m.stone === stone && win === null, illegal);
    check(isInt(row, 0, size - 1) && isInt(col, 0, size - 1), illegal);
    const cell = { row, col };
    check(isLegal(grid, cell), illegal);
    check(isInt(m.think_time_ms, 0, Number.MAX_SAFE_INTEGER));
    const by = (stone === BLACK ? players.black : players.white).kind;
    const spentMs = m.think_time_ms;
    moves.push({ ...cell, stone, by, ...(by === "engine" && { thinkMs: spentMs }), spentMs, at: time(m.timestamp) });
    grid = placeStone(grid, cell, stone);
    const line = winningLine(grid, cell, winLength);
    if (line) win = { kind: "win", winner: stone, line };
  });

  return {
    settings: { size, winLength, black: suggestedSide(players.black), white: suggestedSide(players.white) },
    players,
    startedAt: time(raw.started_at),
    endedAt: (raw.ended_at ?? null) === null ? null : time(raw.ended_at),
    moves,
    outcome: recordedOutcome(raw.result, win, isFull(grid)),
  };
}

/** The game in a file's text, or why it cannot be loaded. */
export function parseRecording(text: string): { game: LoadedGame } | { problem: LoadProblem } {
  try {
    return { game: parse(text) };
  } catch (err) {
    if (err instanceof Invalid) return { problem: err.problem };
    throw err;
  }
}

export async function readRecording(file: File): Promise<ReturnType<typeof parseRecording>> {
  if (file.size > MAX_FILE_BYTES) return { problem: { kind: "size" } };
  try {
    return parseRecording(await file.text());
  } catch {
    // The file is gone or unreadable.
    return { problem: { kind: "format" } };
  }
}
