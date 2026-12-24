import { describe, expect, it } from "vitest";
import type { EngineMove } from "../api/client";
import cliPython from "./fixtures/cli-python.json?raw";
import cliRust from "./fixtures/cli-rust.json?raw";
import { engineOf, levelById, setLevelChange } from "./levels";
import { enginePlayer, MAX_FILE_BYTES, parseRecording, readRecording, recordingName, toRecording } from "./recording";
import { BLACK, WHITE } from "./rules";
import {
  type GameSettings,
  type GameState,
  gameReducer,
  HUMAN_PLAYER,
  initialState,
  type LoadedGame,
  sideSettings,
} from "./state";

const START = Date.UTC(2026, 11, 23, 20, 5, 9, 120);
const human = { kind: "human", preset: "hard" } as const;
const medium = { kind: "engine", preset: "medium" } as const;
const hve: GameSettings = { size: 15, winLength: 5, black: human, white: medium };

type Played = NonNullable<EngineMove["played"]>;
/** What the server of "medium" says it played with. */
const python: Played = {
  settings: { depth: 2, vcf_depth: 0, lmr: true, time_limit_s: 10, threats: { own: { open_three: true } } },
  engine: { name: "gomoku", version: "0.9.0", revision: "4438862c0a9f6b7e5d3c2b1a0f9e8d7c6b5a4938" },
};
const rust: Played = {
  settings: { depth: 5, time_limit_s: 10 },
  engine: { name: "gomoku-rs", version: "0.1.0", revision: "8d5d98a8688944d12c50921eaf65051fd4d7c5ca" },
};

/** `state` after one more move, by whoever plays the side to move. */
function move(s: GameState, [row, col]: readonly [number, number], played: Played | null = python): GameState {
  const ply = s.moves.length;
  const side = sideSettings(s.settings, ply % 2 === 0 ? BLACK : WHITE);
  const player = side.kind === "human" ? HUMAN_PLAYER : enginePlayer(engineOf(side), played);
  const thinkMs = side.kind === "engine" ? 812.4 : undefined;
  const at = START + (ply + 1) * 1500;
  return gameReducer(s, { type: "play", gameId: s.gameId, ply, cell: { row, col }, player, thinkMs, at });
}

/** A game of `cells`, one move every 1.5 s. */
function game(settings: GameSettings, cells: readonly (readonly [number, number])[], played = python as Played | null) {
  return cells.reduce((s, cell) => move(s, cell, played), initialState(settings, 1, START));
}

const row = (r: number, n: number) => Array.from({ length: n }, (_, c) => [r, c] as const);
const alternate = (black: readonly (readonly [number, number])[], white: readonly (readonly [number, number])[]) =>
  black.flatMap((b, i) => (white[i] ? [b, white[i]] : [b]));

/** 5×5 filled without five in a row: BBWWB and WWBBW in turn. */
function drawCells() {
  const black: [number, number][] = [];
  const white: [number, number][] = [];
  for (let r = 0; r < 5; r++)
    for (let c = 0; c < 5; c++) (["BBWWB", "WWBBW"][r % 2]?.[c] === "B" ? black : white).push([r, c]);
  return alternate(black, white);
}

const win = game(hve, alternate(row(7, 5), row(8, 4)));
const unfinished = game(hve, alternate(row(7, 3), row(8, 3)));
const resigned = gameReducer(unfinished, { type: "resign", at: START + 20_000 });
const draw = game({ ...hve, size: 5, white: human }, drawCells());

function load(text: string): LoadedGame {
  const read = parseRecording(text);
  if ("problem" in read) throw new Error(JSON.stringify(read.problem));
  return read.game;
}

const places = (moves: readonly { row: number; col: number; stone: number }[]) =>
  moves.map((m) => [m.stone, m.row, m.col]);

describe("saving", () => {
  // The files are also read by the Python tests (packages/gomoku/tests/test_web_recordings.py).
  it.each([
    ["web-win", win, "win"],
    ["web-draw", draw, "draw"],
    ["web-resigned", resigned, "resign"],
    ["web-unfinished", unfinished, undefined],
  ] as const)("writes %s.json", async (name, state, outcome) => {
    expect(state.outcome?.kind).toBe(outcome);
    await expect(toRecording(state)).toMatchFileSnapshot(`fixtures/${name}.json`);
  });

  it("names the file as the CLIs do, by the start in UTC", () => {
    expect(recordingName(START)).toBe("gomoku_20261223_200509.json");
  });
});

describe("loading what was saved", () => {
  it.each([
    ["win", win],
    ["draw", draw],
    ["resignation", resigned],
    ["unfinished game", unfinished],
  ])("gives the same %s", (_, state) => {
    const g = load(toRecording(state));
    expect(places(g.moves)).toEqual(places(state.moves));
    expect(g.moves.map((m) => m.spentMs)).toEqual(state.moves.map((m) => Math.round(m.spentMs)));
    expect(g.moves.map((m) => m.at)).toEqual(state.moves.map((m) => m.at));
    expect([g.startedAt, g.endedAt]).toEqual([START, state.endedAt]);
    expect(g.settings).toEqual({ ...state.settings, black: g.settings.black, white: g.settings.white });
    expect(g.outcome).toEqual(state.outcome?.kind === "resign" ? { kind: "decided", winner: WHITE } : state.outcome);
  });

  it("keeps the players and takes no level here for an engine", () => {
    const g = load(toRecording(win));
    expect(g.players.black).toEqual(HUMAN_PLAYER);
    expect(g.players.white).toEqual({
      kind: "engine",
      provider: levelById("medium").brain,
      level: "Medium",
      levelId: "medium",
      server: "Python",
      ...python,
    });
    expect(g.settings.black).toEqual(human);
    // Nor for one that is gone: it is the file's engine, or the user chooses.
    for (const text of [toRecording(win), toRecording(win).replace('"medium"', '"own-deleted"')])
      expect(load(text).settings.white).toEqual({ kind: "engine", preset: "" });
  });
});

describe("who played", () => {
  // biome-ignore lint/suspicious/noExplicitAny: the JSON as a reader sees it
  const playersIn = (s: GameState): any[] => JSON.parse(toRecording(s)).players;
  const playOn = (s: GameState, black: GameSettings["black"], white: GameSettings["white"]) =>
    gameReducer(gameReducer({ ...s, started: false }, { type: "load", game: load(toRecording(s)) }), {
      type: "playOn",
      black,
      white,
      at: START + 60_000,
    });
  const at = (level: string) => ({ level, level_id: level.toLowerCase(), server: "Python" });
  const master = { kind: "engine", preset: "master" } as const;
  const both: GameSettings = { ...hve, black: medium, white: master };

  it("holds every setting and the build of each engine", () => {
    let s = initialState(both, 1, START);
    s = move(move(s, [7, 7]), [0, 0], rust);
    const [black, white] = playersIn(s);
    expect(black).toEqual({
      stone: 1,
      provider: levelById("medium").brain,
      settings: { ...python.settings, ...at("Medium") },
      engine: python.engine,
    });
    expect(white).toMatchObject({ stone: 2, settings: rust.settings, engine: rust.engine });
    expect(white).not.toHaveProperty("earlier");
  });

  it("before an engine's first move, or from a server that does not say, holds what the level changes", () => {
    const settings = { ...levelById("medium").overrides, ...at("Medium") };
    for (const s of [game(hve, [[7, 7]]), game(hve, alternate(row(7, 2), row(8, 1)), null)])
      expect(playersIn(s)[1]).toEqual({ stone: 2, provider: levelById("medium").brain, settings, engine: null });
  });

  it("keeps the settings of the moves before a level was edited or the server updated", () => {
    let s = game(hve, alternate(row(7, 3), row(8, 2)));
    const provider = levelById("medium").brain;
    setLevelChange("medium", { brain: "threat", overrides: { depth: 6 } });
    try {
      // Not asked yet: the moves so far were played with the old ones.
      expect(playersIn(s)[1]).toMatchObject({ provider, ...python });
      s = move(s, [8, 2], { ...python, settings: { depth: 6 } });
      s = move(move(s, [7, 3]), [8, 3], { settings: { depth: 6 }, engine: { ...python.engine, revision: "new" } });
    } finally {
      setLevelChange("medium", null);
    }
    expect(playersIn(s)[1]).toMatchObject({
      provider: "threat",
      settings: { depth: 6 },
      engine: { revision: "new" },
      earlier: [
        { until_move: 4, provider, ...python },
        { until_move: 6, provider: "threat", settings: { depth: 6 }, engine: python.engine },
      ],
    });
    expect(playersIn(s)[0]).toEqual({ stone: 1, provider: "human", settings: {} });
  });

  it("does not take a renamed level for another player", () => {
    const text = toRecording(game(hve, alternate(row(7, 2), row(8, 2)))).replace('"Medium"', '"Mój poziom"');
    const loaded = gameReducer(initialState(hve, 1, START, false), { type: "load", game: load(text) });
    let s = gameReducer(loaded, { type: "playOn", black: human, white: medium, at: START });
    s = move(move(s, [7, 2]), [8, 2]);
    const white = playersIn(s)[1];
    expect(white.settings.level).toBe("Medium");
    expect(white).not.toHaveProperty("earlier");
  });

  it("names the new players of a game played on once they have moved, and Undo takes them back", () => {
    let s = playOn(unfinished, medium, human);
    expect(playersIn(s)).toEqual(playersIn(unfinished));
    s = move(move(s, [7, 3], rust), [8, 3]);
    const changed = playersIn(s);
    expect(changed).toMatchObject([
      { stone: 1, ...rust, earlier: [{ until_move: 5, provider: "human", settings: {} }] },
      { stone: 2, provider: "human", settings: {}, earlier: [{ until_move: 6, ...python }] },
    ]);
    // Saved, loaded, and played on by the same players: nothing is lost.
    expect(playersIn(playOn(s, human, human))).toEqual(changed);
    expect(load(toRecording(s)).moves.map((m) => m.player)).toEqual(s.moves.map((m) => m.player));
    // White's move, then the one before it: back to the players of the file.
    s = gameReducer(gameReducer(s, { type: "undo", at: START }), { type: "undo", at: START });
    expect(s.moves).toHaveLength(5);
    expect(playersIn(s)).toEqual(playersIn(unfinished));
  });

  it("names an engine of the file that plays on as before", () => {
    const source = load(toRecording(unfinished)).players.white;
    const file = { ...levelById("medium"), label: "Medium", overrides: source.settings, source };
    const s = playOn(unfinished, human, { kind: "engine", preset: "", file });
    // Not moved yet: still the file's description.
    expect(playersIn(s)).toEqual(playersIn(unfinished));
    const later = load(toRecording(move(move(s, [7, 3]), [8, 3])));
    expect(later.players.white).toEqual(load(toRecording(unfinished)).players.white);
    // Another build since: both are in the file.
    const updated = { ...python, engine: { ...python.engine, revision: "f".repeat(40) } };
    expect(playersIn(move(move(s, [7, 3]), [8, 3], updated))[1]).toMatchObject({
      ...updated,
      settings: { ...python.settings, level: "Medium", level_id: "medium", server: "Python" },
      earlier: [{ until_move: 6, ...python }],
    });
  });

  it("keeps two humans apart whom the file describes differently", () => {
    const record = JSON.parse(toRecording(win));
    record.players[0] = {
      stone: 1,
      provider: "human",
      settings: { name: "Bob" },
      earlier: [{ until_move: 3, provider: "keyboard", settings: { name: "Ann" } }],
    };
    const loaded = gameReducer(initialState(hve, 1, START, false), {
      type: "load",
      game: load(JSON.stringify(record)),
    });
    expect(playersIn(loaded)[0]).toEqual(record.players[0]);
  });

  it("writes web-played-on.json", async () => {
    const s = move(move(playOn(unfinished, master, human), [7, 3], { ...python, settings: { depth: 5 } }), [8, 3]);
    await expect(toRecording(s)).toMatchFileSnapshot("fixtures/web-played-on.json");
  });

  it("reads a build that it does not understand as not known", () => {
    for (const engine of ["x", {}, { name: "gomoku", version: 1, revision: "x" }]) {
      const record = JSON.parse(toRecording(win));
      record.players[1].engine = engine;
      expect(load(JSON.stringify(record)).players.white.engine).toBeNull();
    }
  });

  it.each([
    ["nested too deep", JSON.parse("[".repeat(20) + "]".repeat(20))],
    ["too many", Array(1000).fill(0)],
  ])("loads a game whose settings are %s without them", (_, x) => {
    const record = JSON.parse(toRecording(win));
    record.players[1].settings.x = x;
    const g = load(JSON.stringify(record));
    expect(g.moves).toHaveLength(9);
    expect(g.players.white).toMatchObject({ level: "Medium", settings: {}, engine: null });
  });

  it("takes the keyboard of the CLIs and the human of this page for one player", () => {
    const record = JSON.parse(toRecording(unfinished));
    record.players[0].provider = "keyboard";
    const loaded = gameReducer(initialState(hve, 1, START, false), {
      type: "load",
      game: load(JSON.stringify(record)),
    });
    const s = gameReducer(loaded, { type: "playOn", black: human, white: medium, at: START });
    expect(playersIn(move(s, [7, 3]))[0]).toEqual({ stone: 1, provider: "human", settings: {} });
  });

  it("reads files saved before the players had an engine", () => {
    const record = JSON.parse(toRecording(win));
    record.players[1] = { stone: 2, provider: "alphabeta", settings: { depth: 2, ...at("Medium") } };
    const g = load(JSON.stringify(record));
    expect(g.players.white).toMatchObject({ levelId: "medium", settings: { depth: 2 }, engine: null });
    expect(g.moves[1]?.player).toEqual(g.players.white);
  });
});

describe("loading recordings of the CLIs", () => {
  it.each([
    ["Python", cliPython, "negamax,depth=2", "random", BLACK],
    ["Rust", cliRust, "random", "negamax,depth=2", WHITE],
  ])("%s", (_, text, black, white, winner) => {
    const g = load(text);
    expect(g.settings.size).toBe(9);
    expect(g.moves).toHaveLength(JSON.parse(text).moves.length);
    expect([g.players.black.provider, g.players.white.provider]).toEqual([black, white]);
    expect(g.outcome).toMatchObject({ kind: "win", winner });
    expect(g.startedAt).toBe(Date.parse(JSON.parse(text).started_at));
  });

  it("knows the human of the CLIs", () => {
    expect(load(cliPython.replace('"random"', '"keyboard"')).players.white.kind).toBe("human");
  });

  it("takes the winner from the moves when the CLI stopped before writing the result", () => {
    const { result: _, ended_at: __, ...rest } = JSON.parse(cliPython);
    expect(load(JSON.stringify(rest))).toMatchObject({ endedAt: null, outcome: { kind: "win", winner: BLACK } });
  });
});

describe("files that cannot be loaded", () => {
  // biome-ignore lint/suspicious/noExplicitAny: the test breaks the JSON on purpose
  const broken = (state: GameState, change: (r: any) => void) => {
    const record = JSON.parse(toRecording(state));
    change(record);
    return parseRecording(JSON.stringify(record));
  };

  it.each(["", "not json", "null", "[]", "{}", '{"levels": []}'])("%j is not a recording", (text) => {
    expect(parseRecording(text)).toEqual({ problem: { kind: "format" } });
  });

  it.each([
    // biome-ignore-start lint/suspicious/noExplicitAny: as above
    ["board too small", (r: any) => (r.game_config.board_size = 4)],
    ["board too large", (r: any) => (r.game_config.board_size = 26)],
    ["board not whole", (r: any) => (r.game_config.board_size = 15.5)],
    ["win length over the board", (r: any) => (r.game_config.win_length = 16)],
    ["a player missing", (r: any) => r.players.pop()],
    ["a colour twice", (r: any) => (r.players[1].stone = 1)],
    ["player without a name", (r: any) => (r.players[0].provider = 7)],
    ["settings not an object", (r: any) => (r.players[0].settings = "x")],
    ["earlier players not a list", (r: any) => (r.players[1].earlier = {})],
    ["an earlier player without a last move", (r: any) => (r.players[1].earlier = [{ provider: "x" }])],
    ["an earlier player without a name", (r: any) => (r.players[1].earlier = [{ until_move: 2 }])],
    [
      "earlier players out of order",
      (r: any) => (r.players[1].earlier = [4, 2].map((until_move) => ({ until_move, provider: "x" }))),
    ],
    ["no start time", (r: any) => (r.started_at = "yesterday")],
    ["bad move time", (r: any) => (r.moves[0].timestamp = null)],
    ["negative think time", (r: any) => (r.moves[0].think_time_ms = -1)],
    ["moves not a list", (r: any) => (r.moves = { length: 3 })],
    ["result not an object", (r: any) => (r.result = 1)],
  ])("%s", (_, change) => {
    expect(broken(win, change)).toEqual({ problem: { kind: "format" } });
  });

  it("unknown version", () => {
    expect(broken(win, (r) => (r.format_version = 2))).toEqual({ problem: { kind: "version" } });
  });

  it.each([
    ["out of turn", 2, (r: any) => (r.moves[1].stone = 1)],
    ["misnumbered", 3, (r: any) => (r.moves[2].number = 4)],
    ["on a stone", 4, (r: any) => (r.moves[3].move = { row: 7, col: 0 })],
    ["off the board", 2, (r: any) => (r.moves[1].move.col = 15)],
    ["negative", 1, (r: any) => (r.moves[0].move.row = -1)],
    ["after a win", 10, (r: any) => r.moves.push({ ...r.moves[1], number: 10, move: { row: 0, col: 0 } })],
    // biome-ignore-end lint/suspicious/noExplicitAny: as above
  ])("a move %s", (_, n, change) => {
    expect(broken(win, change)).toEqual({ problem: { kind: "move", n } });
  });

  it("a result that does not match the moves", () => {
    const result = { problem: { kind: "result" } };
    expect(broken(win, (r) => (r.result.winner = 2))).toEqual(result);
    expect(broken(win, (r) => (r.result.winner = null))).toEqual(result);
    expect(broken(win, (r) => (r.result.winner = 3))).toEqual(result);
    // A draw needs a full board; a winning line needs its stones.
    expect(broken(unfinished, (r) => (r.result = { winner: null }))).toEqual(result);
    expect(broken(unfinished, (r) => (r.result = { winner: 1, winning_moves: [{ row: 0, col: 0 }] }))).toEqual(result);
  });

  it("a file over the size limit, without reading it", async () => {
    const file = { size: MAX_FILE_BYTES + 1, text: () => Promise.reject(new Error("read")) } as unknown as File;
    expect(await readRecording(file)).toEqual({ problem: { kind: "size" } });
  });

  it("a file the browser cannot read", async () => {
    const file = { size: 10, text: () => Promise.reject(new Error("gone")) } as unknown as File;
    expect(await readRecording(file)).toEqual({ problem: { kind: "format" } });
  });
});
