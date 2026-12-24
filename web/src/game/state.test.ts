import { describe, expect, it } from "vitest";
import { BLACK, WHITE } from "./rules";
import {
  canPlayOn,
  canResign,
  canUndo,
  clockMs,
  formatClock,
  type GameSettings,
  type GameState,
  gameReducer,
  HUMAN_PLAYER,
  initialState,
  inProgress,
  isEngineTurn,
  isHumanTurn,
  type LoadedGame,
  migrateSettings,
  modeOf,
  type PlayerKind,
  type RecordedPlayer,
  replay,
  sideToMove,
} from "./state";

const human = { kind: "human", preset: "hard" } as const;
const engine = { kind: "engine", preset: "hard" } as const;
const hve: GameSettings = { size: 9, winLength: 5, black: human, white: engine };
const hvh: GameSettings = { ...hve, white: human };
const eve: GameSettings = { ...hve, black: engine };

const threat: RecordedPlayer = { kind: "engine", provider: "threat", settings: { depth: 5 }, engine: null };
const playerOf = (by: PlayerKind) => (by === "human" ? HUMAN_PLAYER : threat);

function play(s: GameState, row: number, col: number, by: PlayerKind, at = 0, thinkMs?: number): GameState {
  const move = { gameId: s.gameId, ply: s.moves.length, cell: { row, col } };
  return gameReducer(s, { type: "play", ...move, player: playerOf(by), at, thinkMs });
}

describe("gameReducer", () => {
  it("knows the three modes", () => {
    expect(modeOf(hve)).toBe("human-engine");
    expect(modeOf(hvh)).toBe("human-human");
    expect(modeOf(eve)).toBe("engine-engine");
  });

  it("human vs engine: alternates and ignores out-of-turn or stale moves", () => {
    let s = initialState(hve);
    expect(isHumanTurn(s)).toBe(true);
    s = play(s, 4, 4, "human");
    expect(sideToMove(s)).toBe(WHITE);
    expect(isEngineTurn(s)).toBe(true);
    // Human cannot move for the engine.
    expect(play(s, 0, 0, "human")).toBe(s);
    // Reply to a previous game is dropped.
    expect(gameReducer(s, { type: "play", gameId: 0, ply: 1, cell: { row: 0, col: 0 }, player: threat, at: 0 })).toBe(
      s,
    );
    // Occupied cell is rejected.
    expect(play(s, 4, 4, "engine")).toBe(s);
  });

  it("ends the game on five in a row and blocks further moves", () => {
    let s = initialState(hve);
    for (let i = 0; i < 5; i++) {
      s = play(s, 0, i, "human");
      if (i < 4) s = play(s, 8, i, "engine");
    }
    expect(s.outcome).toMatchObject({ kind: "win", winner: BLACK });
    expect(isEngineTurn(s)).toBe(false);
    expect(isHumanTurn(s)).toBe(false);
  });

  it("human vs engine: undo drops the engine reply and the human move, keeping the engine's opening", () => {
    let s = initialState({ ...hve, black: engine, white: human });
    s = play(s, 4, 4, "engine");
    expect(canUndo(s)).toBe(false);
    s = play(s, 3, 3, "human");
    s = play(s, 5, 5, "engine");
    s = gameReducer(s, { type: "undo", at: 0 });
    expect(s.moves).toHaveLength(1);
    expect(s.grid[3]?.[3]).toBe(0);
    expect(sideToMove(s)).toBe(WHITE);
  });

  it("human vs human: both colours move by hand and undo takes back one move", () => {
    let s = initialState(hvh);
    s = play(s, 4, 4, "human");
    expect(isHumanTurn(s)).toBe(true);
    expect(play(s, 3, 3, "engine")).toBe(s);
    s = play(s, 3, 3, "human");
    s = gameReducer(s, { type: "undo", at: 0 });
    expect(s.moves).toHaveLength(1);
    expect(sideToMove(s)).toBe(WHITE);
  });

  it("engine vs engine: only engines move and undo does nothing", () => {
    let s = initialState(eve);
    expect(play(s, 4, 4, "human")).toBe(s);
    s = play(s, 4, 4, "engine");
    s = play(s, 3, 3, "engine");
    expect(isEngineTurn(s)).toBe(true);
    expect(canUndo(s)).toBe(false);
    expect(gameReducer(s, { type: "undo", at: 0 })).toBe(s);
  });

  it("resign: the side to move gives up, only on a human turn, and it is final", () => {
    let s = initialState(hve);
    s = play(s, 4, 4, "human");
    // Engine's turn: the human cannot resign now.
    expect(canResign(s)).toBe(false);
    expect(gameReducer(s, { type: "resign", at: 0 })).toBe(s);
    s = play(s, 3, 3, "engine");
    s = gameReducer(s, { type: "resign", at: 0 });
    expect(s.outcome).toMatchObject({ kind: "resign", winner: WHITE });
    expect(isEngineTurn(s)).toBe(false);
    expect(canUndo(s)).toBe(false);
    expect(gameReducer(s, { type: "undo", at: 0 })).toBe(s);
    // Engines never resign.
    const e = initialState(eve);
    expect(gameReducer(e, { type: "resign", at: 0 })).toBe(e);
  });

  it("human vs human: whoever is to move resigns", () => {
    let s = initialState(hvh);
    s = play(s, 4, 4, "human");
    s = gameReducer(s, { type: "resign", at: 0 });
    expect(s.outcome).toMatchObject({ kind: "resign", winner: BLACK });
  });

  it("replays any prefix of the game", () => {
    let s = initialState(hvh);
    s = play(s, 4, 4, "human");
    s = play(s, 3, 3, "human");
    expect(replay(s.settings, s.moves.slice(0, 1))[3]?.[3]).toBe(0);
    expect(replay(s.settings, s.moves)).toEqual(s.grid);
  });

  it("before New game: nobody moves, no clock runs, a new game starts it", () => {
    const idle = initialState(hve, 1, 0, false);
    expect(isHumanTurn(idle)).toBe(false);
    expect(isEngineTurn(idle)).toBe(false);
    expect(canResign(idle)).toBe(false);
    expect(play(idle, 4, 4, "human")).toBe(idle);
    expect(clockMs(idle, BLACK, 60_000, null)).toEqual({ ms: 0, running: false });
    const s = gameReducer(idle, { type: "new", settings: hve, at: 1_000 });
    expect(s.started).toBe(true);
    expect(isHumanTurn(s)).toBe(true);
  });

  it("starts a new game with a fresh id", () => {
    const s = initialState(hve);
    const n = gameReducer(s, { type: "new", settings: { ...hve, size: 15 }, at: 0 });
    expect(n.gameId).toBe(s.gameId + 1);
    expect(n.grid).toHaveLength(15);
  });
});

describe("clocks", () => {
  it("count each player's time like a chess clock", () => {
    let s = initialState(hve, 1, 1_000);
    // Black (human) thinks 4 s, then White (engine) answers in 1.5 s.
    expect(clockMs(s, BLACK, 3_000, null)).toEqual({ ms: 2_000, running: true });
    s = play(s, 4, 4, "human", 5_000);
    expect(clockMs(s, BLACK, 9_000, null)).toEqual({ ms: 4_000, running: false });
    // Engine clock runs only while its request is in flight.
    expect(clockMs(s, WHITE, 6_000, null)).toEqual({ ms: 0, running: false });
    expect(clockMs(s, WHITE, 6_000, 5_500)).toEqual({ ms: 500, running: true });
    s = play(s, 3, 3, "engine", 7_000, 1_500);
    expect(clockMs(s, WHITE, 9_000, null)).toEqual({ ms: 1_500, running: false });
    // Black's second turn started when White's reply arrived.
    expect(clockMs(s, BLACK, 9_000, null)).toEqual({ ms: 6_000, running: true });
  });

  it("stop at a resignation, counting the resigning turn, and roll back on undo", () => {
    let s = initialState(hve, 1, 0);
    s = play(s, 4, 4, "human", 2_000);
    s = play(s, 3, 3, "engine", 3_000, 1_000);
    s = gameReducer(s, { type: "resign", at: 8_000 });
    expect(clockMs(s, BLACK, 99_000, null)).toEqual({ ms: 7_000, running: false });
    let u = initialState(hvh, 1, 0);
    u = play(u, 4, 4, "human", 2_000);
    u = play(u, 3, 3, "human", 5_000);
    u = gameReducer(u, { type: "undo", at: 10_000 });
    expect(clockMs(u, WHITE, 11_000, null)).toEqual({ ms: 1_000, running: true });
  });

  it("formats m:ss and h:mm:ss", () => {
    expect(formatClock(0)).toBe("0:00");
    expect(formatClock(65_900)).toBe("1:05");
    expect(formatClock(3_725_000)).toBe("1:02:05");
  });
});

describe("loaded games", () => {
  /** What a file with the moves of `s` holds. */
  const saved = (s: GameState): LoadedGame => ({
    settings: s.settings,
    players: { black: HUMAN_PLAYER, white: threat },
    startedAt: s.startedAt,
    endedAt: s.endedAt,
    moves: s.moves,
    outcome: s.outcome,
  });
  const three = () => {
    let s = initialState(hve, 1, 0);
    s = play(s, 4, 4, "human", 1_000);
    s = play(s, 3, 3, "engine", 2_000, 500);
    return play(s, 5, 5, "human", 3_000);
  };
  const idle = () => initialState(hvh, 7, 0, false);

  it("are only looked at: nobody moves and no clock runs", () => {
    const s = gameReducer(idle(), { type: "load", game: saved(three()) });
    expect(s).toMatchObject({ gameId: 8, started: true, startedAt: 0 });
    expect(s.grid[5]?.[5]).toBe(BLACK);
    expect(inProgress(s)).toBe(false);
    // White, an engine, would be to move.
    expect(isEngineTurn(s)).toBe(false);
    expect(play(s, 0, 0, "engine")).toBe(s);
    expect(gameReducer(s, { type: "undo", at: 0 })).toBe(s);
    expect(gameReducer(s, { type: "resign", at: 0 })).toBe(s);
    expect(clockMs(s, BLACK, 99_000, null)).toEqual({ ms: 2_000, running: false });
  });

  it("load only when no game is being played", () => {
    const load = { type: "load", game: saved(three()) } as const;
    const playing = three();
    expect(gameReducer(playing, load)).toBe(playing);
    const over = gameReducer(play(playing, 0, 0, "engine"), { type: "resign", at: 0 });
    const first = gameReducer(over, load);
    expect(first.gameId).toBe(over.gameId + 1);
    // From one loaded game to the next.
    expect(gameReducer(first, load).gameId).toBe(first.gameId + 1);
  });

  it("drop an engine's reply to the game before", () => {
    const before = initialState(eve, 1, 0, false);
    const s = gameReducer(before, { type: "load", game: saved(three()) });
    const on = gameReducer(s, { type: "playOn", black: engine, white: engine, at: 0 });
    for (const gameId of [before.gameId, s.gameId])
      expect(gameReducer(on, { type: "play", gameId, ply: 3, cell: { row: 0, col: 0 }, player: threat, at: 0 })).toBe(
        on,
      );
  });

  it("play on from the last move with the players chosen now, undo included", () => {
    const loaded = gameReducer(idle(), { type: "load", game: saved(three()) });
    expect(canPlayOn(loaded)).toBe(true);
    // The colours change hands: a human now plays White.
    let s = gameReducer(loaded, { type: "playOn", black: engine, white: human, at: 60_000 });
    expect(inProgress(s)).toBe(true);
    expect(isHumanTurn(s)).toBe(true);
    // Whoever goes on, the moves keep who played them.
    expect(s.moves.map((m) => m.player)).toEqual([HUMAN_PLAYER, threat, HUMAN_PLAYER]);
    expect(clockMs(s, WHITE, 61_000, null)).toEqual({ ms: 1_500, running: true });
    s = play(s, 0, 0, "human", 62_000);
    s = play(s, 0, 1, "engine", 63_000, 100);
    s = gameReducer(s, { type: "undo", at: 64_000 });
    expect(s.moves).toHaveLength(3);
    // Again: back into the loaded moves, to White's own last one.
    s = gameReducer(s, { type: "undo", at: 65_000 });
    expect(s.moves).toHaveLength(1);
    expect(isHumanTurn(s)).toBe(true);
  });

  it("do not play on when over, or with a win length the engines do not play", () => {
    const refused = (game: LoadedGame) => {
      const s = gameReducer(idle(), { type: "load", game });
      expect(canPlayOn(s)).toBe(false);
      expect(gameReducer(s, { type: "playOn", black: human, white: human, at: 0 })).toBe(s);
    };
    refused({ ...saved(three()), outcome: { kind: "decided", winner: WHITE } });
    refused({ ...saved(three()), settings: { ...hve, winLength: 4 } });
    const s = three();
    expect(gameReducer(s, { type: "playOn", black: human, white: human, at: 0 })).toBe(s);
  });

  it("change the players only of a game being played", () => {
    const change = { type: "changePlayers", black: human, white: human, at: 60_000 } as const;
    const s = three();
    const changed = gameReducer(s, change);
    expect(changed).toMatchObject({ gameId: s.gameId + 1, settings: { white: human }, turnStartedAt: 60_000 });
    expect(changed.moves.map((m) => m.player)).toEqual(s.moves.map((m) => m.player));
    const over = gameReducer(three(), { type: "resign", at: 0 });
    const loaded = gameReducer(idle(), { type: "load", game: saved(three()) });
    for (const other of [idle(), loaded, over.outcome ? over : idle()]) expect(gameReducer(other, change)).toBe(other);
  });
});

describe("migrateSettings", () => {
  it("converts the old { human, preset } shape", () => {
    expect(migrateSettings({ size: 13, winLength: 5, human: WHITE, preset: "easy" })).toEqual({
      size: 13,
      winLength: 5,
      black: { kind: "engine", preset: "easy" },
      white: { kind: "human", preset: "easy" },
    });
  });

  it("keeps the current shape and rejects garbage", () => {
    expect(migrateSettings(eve)).toEqual(eve);
    expect(migrateSettings("nope").black.kind).toBe("human");
    expect(migrateSettings({ black: { kind: "robot" } }).white.kind).toBe("engine");
  });
});
