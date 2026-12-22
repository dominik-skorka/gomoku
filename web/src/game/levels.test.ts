import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultsOf, getPath, groupsOf, setPath } from "../components/LevelSettingsDialog";
import { config, loadConfig } from "../lib/config";
import { exportConfig, levelById, levelChanges, levels, resetAllLevels, serverOf, setLevelChange } from "./levels";

describe("levels", () => {
  beforeEach(() => resetAllLevels());

  it("are the config's levels until this browser changes one", () => {
    expect(levels()).toEqual(config.levels);
    setLevelChange("easy", { brain: "mcts", overrides: { iterations: 500 } });
    expect(levelById("easy")).toMatchObject({ id: "easy", brain: "mcts", overrides: { iterations: 500 } });
    expect(JSON.parse(localStorage.getItem("gomoku.levels") ?? "{}")).toHaveProperty("easy");
    // The export carries the change, for config.json.
    expect(JSON.parse(exportConfig()).levels[0]).toMatchObject({ id: "easy", brain: "mcts" });
    setLevelChange("easy", null);
    expect(levelById("easy")).toEqual(config.levels[0]);
    expect(levelChanges()).toEqual({});
  });

  it("forget a change that ends where config.json is", () => {
    const hard = config.levels.find((l) => l.id === "hard");
    if (!hard) throw new Error("no hard level");
    setLevelChange("hard", { brain: hard.brain, overrides: { depth: 6 } });
    expect(levelChanges()).toHaveProperty("hard");
    setLevelChange("hard", { brain: hard.brain, overrides: { ...hard.overrides } });
    expect(levelChanges()).not.toHaveProperty("hard");
  });

  it("fall back to the default level for an unknown id", () => {
    expect(levelById("gone").id).toBe(config.defaultLevel);
  });
});

describe("levels on several servers", () => {
  const python = { id: "python", label: "Python", base: "/api" };
  const rust = { id: "rust", label: "Rust", base: "/api-rust" };
  const load = (apis: object[]) =>
    loadConfig(
      async () =>
        new Response(
          JSON.stringify({
            apis,
            defaultLevel: "a",
            levels: [
              { id: "a", brain: "alphabeta", overrides: {}, typicalSeconds: 1 },
              { id: "b", api: apis.length > 1 ? "rust" : undefined, brain: "alphabeta", typicalSeconds: 1 },
            ],
          }),
        ),
    );

  beforeAll(() => load([python, rust]));
  beforeEach(() => resetAllLevels());
  afterAll(async () => {
    resetAllLevels();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    await loadConfig(async () => new Response("", { status: 404 })); // back to the bundled one
    warn.mockRestore();
  });

  it("play on their server, the first one unless they name another", () => {
    expect(levels().map((l) => serverOf(l).id)).toEqual(["python", "rust"]);
    setLevelChange("a", { api: "rust", brain: "alphabeta", overrides: {} });
    expect(serverOf(levelById("a"))).toEqual(rust);
    expect(JSON.parse(exportConfig())).toMatchObject({ apis: [python, rust], levels: [{ api: "rust" }, {}] });
  });

  it("count the server when deciding whether a level is changed", () => {
    setLevelChange("a", { api: "rust", brain: "alphabeta", overrides: {} });
    expect(levelChanges()).toHaveProperty("a");
    setLevelChange("a", { api: "python", brain: "alphabeta", overrides: {} });
    expect(levelChanges()).toEqual({});
  });

  it("keep a change saved before there were several servers on the first one", () => {
    setLevelChange("b", { brain: "threat", overrides: {} });
    expect(levelById("b")).toMatchObject({ brain: "threat" });
    expect(serverOf(levelById("b"))).toEqual(python);
  });

  it("ignore a change for a server the configuration no longer has", async () => {
    setLevelChange("a", { api: "rust", brain: "threat", overrides: {} });
    await load([python]);
    expect(levelChanges()).toEqual({});
    expect(levelById("a")).toMatchObject({ brain: "alphabeta" });
    await load([python, rust]);
    expect(levelById("a")).toMatchObject({ api: "rust", brain: "threat" });
  });

  it("survive a reload with their server", async () => {
    setLevelChange("a", { api: "rust", brain: "threat", overrides: {} });
    vi.resetModules();
    const fresh = await import("./levels");
    fresh.setLevelChange("b", { brain: "threat", overrides: {} }); // saves what was read
    expect(JSON.parse(localStorage.getItem("gomoku.levels") ?? "{}")).toMatchObject({ a: { api: "rust" } });
  });
});

describe("settings form", () => {
  const schema = {
    properties: {
      depth: { type: "integer", minimum: 1, maximum: 10, default: 4 },
      lmr: { type: "boolean", default: false },
      evaluator: { type: "string", default: "pattern" },
      threats: { $ref: "#/$defs/Search", description: "Which threats." },
      fallback: { anyOf: [{ $ref: "#/$defs/AB" }, { type: "null" }], default: null },
    },
    $defs: {
      Search: { properties: { own: { $ref: "#/$defs/Attack" } } },
      Attack: { properties: { fours: { type: "boolean", default: true } } },
      AB: { properties: { depth: { type: "integer", default: 4 } } },
    },
  };

  it("lists flat settings and walks into nested groups", () => {
    const groups = groupsOf(schema);
    expect(groups.map((g) => [g.path.join("."), g.fields.map((f) => f.key)])).toEqual([
      ["", ["depth", "lmr", "evaluator"]],
      ["threats", []],
      ["threats.own", ["fours"]],
      ["fallback", ["depth"]],
    ]);
    expect(groups[1]?.description).toBe("Which threats.");
    expect(groups[0]?.fields[0]).toMatchObject({ type: "integer", min: 1, max: 10 });
  });

  it("takes a reference to a string type for a field, not for a group", () => {
    // What the server sends for a named type such as `type EvaluatorName = Annotated[str, ...]`.
    const evaluator = { $ref: "#/$defs/EvaluatorName", default: "pattern", description: "Static evaluation." };
    const named = {
      properties: {
        depth: { type: "integer", default: 4 },
        evaluator,
        move_generator: { $ref: "#/$defs/MoveGeneratorName", default: "radius" },
        fallback: { anyOf: [{ $ref: "#/$defs/AB" }, { type: "null" }], default: null },
      },
      $defs: {
        EvaluatorName: { type: "string", description: "A name, for developers." },
        MoveGeneratorName: { type: "string" },
        AB: { properties: { evaluator }, description: "Settings, for developers." },
      },
    };
    const field = { key: "evaluator", type: "string", description: "Static evaluation." };
    expect(groupsOf(named)).toMatchObject([
      {
        path: [],
        fields: [
          { key: "depth" },
          { ...field, path: ["evaluator"] },
          { key: "move_generator", type: "string", description: undefined },
        ],
      },
      { path: ["fallback"], description: undefined, fields: [{ ...field, path: ["fallback", "evaluator"] }] },
    ]);
    expect(defaultsOf(named)).toEqual({
      depth: 4,
      evaluator: "pattern",
      move_generator: "radius",
      fallback: { evaluator: "pattern" },
    });
  });

  it("builds the schema defaults, nested ones included", () => {
    expect(defaultsOf(schema)).toEqual({
      depth: 4,
      lmr: false,
      evaluator: "pattern",
      threats: { own: { fours: true } },
      fallback: { depth: 4 },
    });
  });

  it("reads and writes paths without touching the original", () => {
    const original = { threats: { own: { fours: true, threes: true } } };
    const changed = setPath(original, ["threats", "own", "fours"], false);
    expect(changed).toEqual({ threats: { own: { fours: false, threes: true } } });
    expect(original.threats.own.fours).toBe(true);
    expect(getPath(changed, ["threats", "own", "threes"])).toBe(true);
    expect(getPath(changed, ["nope", "x"])).toBeUndefined();
  });
});
