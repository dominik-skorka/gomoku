import type { EngineBuild, EngineMove } from "../api/client";
import { engineOf, type Level, levelById, levelText, serverOf } from "./levels";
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
  HUMAN_PLAYER,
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
/** The CLIs name the human who types the moves after the keyboard. */
const HUMANS: readonly unknown[] = [HUMAN_PLAYER.provider, "keyboard"];

/** A full 25×25 board takes about 130 kB. */
export const MAX_FILE_BYTES = 1024 * 1024;

/** Why a file cannot be loaded. */
export type LoadProblem =
  | { readonly kind: "size" | "format" | "version" | "result" }
  /** Move `n` breaks the rules. */
  | { readonly kind: "move"; readonly n: number };

const position = ({ row, col }: Cell) => ({ row, col, position: positionLabel({ row, col }) });

/** The engine of `level`, with what its server says it played with (null: nothing). */
export function enginePlayer(level: Level, played: EngineMove["played"]): RecordedPlayer {
  const server = serverOf(level).label;
  return {
    kind: "engine",
    provider: level.brain,
    level: levelText(level).label,
    // A file from elsewhere names no level.
    ...(level.id && { levelId: level.id }),
    ...(server && { server }),
    settings: played?.settings ?? level.overrides,
    engine: played?.engine ?? null,
  };
}

/**
 * The same player to a reader: renaming a level does not make another one,
 * and the CLIs' `keyboard` and this page's `human` are one.
 */
function samePlayer(a: RecordedPlayer, b: RecordedPlayer): boolean {
  const key = (p: RecordedPlayer) =>
    JSON.stringify(recorded({ ...p, level: "", provider: p.kind === "human" ? HUMAN_PLAYER.provider : p.provider }));
  return a === b || key(a) === key(b);
}

function recorded({ kind, provider, level, levelId, server, settings, engine }: RecordedPlayer) {
  if (kind === "human") return { provider, settings };
  return { provider, settings: { ...settings, level, level_id: levelId, server }, engine };
}

/**
 * A colour's player as of its last move, and in `earlier` those who played
 * it before.  Before its first move: whoever is to play it.
 */
function recordedPlayer(state: GameState, stone: Player) {
  const runs: { until: number; player: RecordedPlayer }[] = [];
  state.moves.forEach(({ stone: s, player }, i) => {
    if (s !== stone) return;
    const last = runs.at(-1);
    if (last && samePlayer(last.player, player)) runs.pop();
    runs.push({ until: i + 1, player });
  });
  const side = sideSettings(state.settings, stone);
  const next = () => (side.kind === "human" ? HUMAN_PLAYER : enginePlayer(engineOf(side), null));
  const player = runs.pop()?.player ?? next();
  const earlier = runs.map((r) => ({ until_move: r.until, ...recorded(r.player) }));
  return { stone, ...recorded(player), ...(earlier.length > 0 && { earlier }) };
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

/** Who played one colour: `last` its last move, the others up to the move `until`. */
interface Players {
  readonly last: RecordedPlayer;
  readonly earlier: readonly { readonly until: number; readonly player: RecordedPlayer }[];
}

function playersOf(raw: readonly unknown[], stone: Player): Players {
  const [p, ...more] = raw.filter((v) => isObject(v) && v.stone === stone) as Json[];
  check(p !== undefined && more.length === 0);
  const list = p.earlier ?? [];
  check(Array.isArray(list));
  let after = 0;
  const earlier = list.map((e: unknown) => {
    check(isObject(e) && isInt(e.until_move, after + 1, Number.MAX_SAFE_INTEGER));
    after = e.until_move;
    return { until: after, player: player(e) };
  });
  return { last: player(p), earlier };
}

/** The build is only described, never relied on: one that is not understood is not known. */
function build(raw: unknown): EngineBuild | null {
  if (!isObject(raw)) return null;
  const { name, version, revision } = raw;
  if (typeof name !== "string" || typeof version !== "string" || typeof revision !== "string") return null;
  return { name, version, revision };
}

/** Far above any built-in engine's; more, as from a crafted file, could block the page when it is saved again. */
const MAX_SETTINGS = 1000;
const MAX_DEPTH = 10;

/** The number of values in `v`, itself included; infinite when nested too deep. */
function count(v: unknown, depth = 0): number {
  if (typeof v !== "object" || v === null) return 1;
  if (depth === MAX_DEPTH) return Number.POSITIVE_INFINITY;
  return Object.values(v).reduce((n: number, x) => n + count(x, depth + 1), 1);
}

function player(p: Json): RecordedPlayer {
  check(typeof p.provider === "string" && p.provider !== "");
  const all = p.settings ?? {};
  check(isObject(all));
  const { level, level_id: levelId, server, ...settings } = all;
  // The game matters more than what describes its players: too much of that counts as not known.
  const known = count(settings) <= MAX_SETTINGS;
  return {
    kind: HUMANS.includes(p.provider) ? "human" : "engine",
    provider: p.provider,
    ...(typeof level === "string" && { level }),
    ...(typeof levelId === "string" && { levelId }),
    ...(typeof server === "string" && { server }),
    settings: known ? settings : {},
    engine: known ? build(p.engine) : null,
  };
}

/**
 * Who plays this colour if the game is played on.  An engine: the one of the
 * file, if it still fits; no level here is taken for it, since one of the
 * same name may play differently by now.
 */
function suggestedSide(p: RecordedPlayer): SideSettings {
  return { kind: p.kind, preset: p.kind === "engine" ? "" : levelById("").id };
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
  const black = playersOf(raw.players, BLACK);
  const white = playersOf(raw.players, WHITE);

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
    const { last, earlier } = stone === BLACK ? black : white;
    const player = earlier.find((e) => i < e.until)?.player ?? last;
    const by = player.kind;
    const spentMs = m.think_time_ms;
    moves.push({
      ...cell,
      stone,
      by,
      player,
      ...(by === "engine" && { thinkMs: spentMs }),
      spentMs,
      at: time(m.timestamp),
    });
    grid = placeStone(grid, cell, stone);
    const line = winningLine(grid, cell, winLength);
    if (line) win = { kind: "win", winner: stone, line };
  });

  return {
    settings: { size, winLength, black: suggestedSide(black.last), white: suggestedSide(white.last) },
    players: { black: black.last, white: white.last },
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
