import { describe, expect, it } from "vitest";
import cliPython from "./fixtures/cli-python.json?raw";
import cliRust from "./fixtures/cli-rust.json?raw";
import { levelById } from "./levels";
import { MAX_FILE_BYTES, parseRecording, readRecording, recordingName, toRecording } from "./recording";
import { BLACK, WHITE } from "./rules";
import { type GameSettings, type GameState, gameReducer, initialState, type LoadedGame, sideSettings } from "./state";

const START = Date.UTC(2026, 11, 23, 20, 5, 9, 120);
const human = { kind: "human", preset: "hard" } as const;
const medium = { kind: "engine", preset: "medium" } as const;
const hve: GameSettings = { size: 15, winLength: 5, black: human, white: medium };

/** A game of `cells`, one move every 1.5 s. */
function game(settings: GameSettings, cells: readonly (readonly [number, number])[]): GameState {
  return cells.reduce(
    (s, [row, col], i) => {
      const by = sideSettings(settings, i % 2 === 0 ? BLACK : WHITE).kind;
      const at = START + (i + 1) * 1500;
      const thinkMs = by === "engine" ? 812.4 : undefined;
      return gameReducer(s, { type: "play", gameId: 1, ply: i, cell: { row, col }, by, thinkMs, at });
    },
    initialState(settings, 1, START),
  );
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

  it("keeps the players and finds their level again", () => {
    const g = load(toRecording(win));
    expect(g.players.black).toEqual({ kind: "human", provider: "human" });
    expect(g.players.white).toEqual({
      kind: "engine",
      provider: levelById("medium").brain,
      level: "Medium",
      levelId: "medium",
      server: "Python",
    });
    expect(g.settings.black.kind).toBe("human");
    expect(g.settings.white).toEqual(medium);
  });

  it("finds the level by its id, whatever language named it", () => {
    const g = load(toRecording(win).replace('"Medium"', '"Średni"'));
    expect(g.players.white.level).toBe("Średni");
    expect(g.settings.white).toEqual(medium);
  });

  it("offers the default level for one that is gone", () => {
    const g = load(toRecording(win).replace('"medium"', '"own-deleted"'));
    expect(g.players.white.level).toBe("Medium");
    expect(g.settings.white).toEqual({ kind: "engine", preset: "hard" });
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
