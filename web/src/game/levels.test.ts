import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultsOf, getPath, groupsOf, setPath } from "../components/LevelSettingsDialog";
import { config, loadConfig, parseConfig } from "../lib/config";
import {
  addOwnLevel,
  changeOwnLevel,
  deleteOwnLevel,
  exportConfig,
  levelById,
  levelChanges,
  levels,
  levelText,
  nameProblem,
  ownLevels,
  renameOwnLevel,
  resetAllLevels,
  serverOf,
  setLevelChange,
} from "./levels";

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

describe("own levels", () => {
  const OWN = "gomoku.ownLevels";
  const stored = () => JSON.parse(localStorage.getItem(OWN) ?? "[]") as { id: string; label: string }[];
  /** Another tab saved `value`. */
  const otherTab = (value: unknown) => {
    localStorage.setItem(OWN, JSON.stringify(value));
    window.dispatchEvent(new StorageEvent("storage", { key: OWN }));
  };
  const servers = (...ids: string[]) =>
    loadConfig(
      async () =>
        new Response(
          JSON.stringify({
            apis: ids.map((id) => ({ id, label: id, base: `/${id}` })),
            defaultLevel: "a",
            levels: [{ id: "a", brain: "alphabeta", overrides: { depth: 2 }, typicalSeconds: 1 }],
          }),
        ),
    );

  beforeEach(async () => {
    await servers("python", "rust");
    resetAllLevels();
    otherTab([]);
  });
  afterAll(async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    await loadConfig(async () => new Response("", { status: 404 })); // back to the bundled one
    warn.mockRestore();
  });

  it("start as a copy, after the configuration's levels, each with a name of its own", () => {
    setLevelChange("a", { api: "rust", brain: "threat", overrides: { pns: 1 } });
    const first = addOwnLevel(levelById("a"));
    const second = addOwnLevel(first);
    expect(levels().map((l) => l.id)).toEqual(["a", first.id, second.id]);
    expect(first).toMatchObject({ label: "New level", api: "rust", brain: "threat", overrides: { pns: 1 } });
    expect(second).toMatchObject({ label: "New level 2", api: "rust" });
    expect(levelText(first)).toEqual({ label: "New level", description: "" });
    expect(stored()).toEqual([first, second]);
  });

  it("are changed, renamed and deleted by id, and never restored or reset", () => {
    const { id } = addOwnLevel(levelById("a"));
    renameOwnLevel(id, "  Blitz ");
    changeOwnLevel(id, { api: "rust", brain: "threat", overrides: {} });
    resetAllLevels();
    expect(levelById(id)).toEqual({ id, label: "Blitz", api: "rust", brain: "threat", overrides: {} });
    expect(levelChanges()).toEqual({});
    deleteOwnLevel(id);
    expect(levelById(id).id).toBe("a");
    expect(localStorage.getItem(OWN)).toBeNull();
  });

  it("need a name that is not empty, too long or taken", () => {
    const { id } = addOwnLevel(levelById("a"));
    const other = addOwnLevel(levelById("a"));
    renameOwnLevel(other.id, "Blitz");
    expect(nameProblem(id, " ")).toBe("empty");
    expect(nameProblem(id, "x".repeat(25))).toBe("long");
    expect(nameProblem(id, ` ${"ż".repeat(24)} `)).toBeNull();
    expect(nameProblem(id, "🙂".repeat(24))).toBeNull(); // characters, not UTF-16 units
    expect(nameProblem(id, " bLITZ")).toBe("taken");
    expect(nameProblem(other.id, "blitz")).toBeNull();
    expect(nameProblem(id, "A")).toBe("taken"); // the configuration's level, shown by its id
  });

  it("are exported with their names, as a valid config.json", async () => {
    const { id } = addOwnLevel(levelById("a"));
    renameOwnLevel(id, "Blitz");
    const exported = JSON.parse(exportConfig());
    const parsed = parseConfig(exported);
    expect(parsed).toMatchObject({
      config: {
        levels: [
          { id: "a", typicalSeconds: 1 },
          { id, label: "Blitz" },
        ],
      },
    });

    // Deployed for everyone, it is not listed twice here, and it can be edited as any other.
    exported.levels[1].label = "Blitz for all";
    await loadConfig(async () => new Response(JSON.stringify(exported)));
    expect(levels().map((l) => levelText(l).label)).toEqual(["a", "Blitz for all"]);
    expect(ownLevels()).toEqual([]);
    setLevelChange(id, { api: "rust", brain: "threat", overrides: {} });
    expect(levelById(id)).toMatchObject({ label: "Blitz for all", brain: "threat" });
  });

  it("are hidden while their server is not in the configuration", async () => {
    const { id } = addOwnLevel(levelById("a"));
    changeOwnLevel(id, { api: "rust", brain: "threat", overrides: {} });
    await servers("python");
    expect(levels().map((l) => l.id)).toEqual(["a"]);
    const { id: added } = addOwnLevel(levelById("a")); // a save keeps the hidden one
    await servers("python", "rust");
    expect(levels().map((l) => l.id)).toEqual(["a", id, added]);
    expect(serverOf(levelById(id)).id).toBe("rust");
  });

  it("keep what another tab saved", () => {
    const mine = addOwnLevel(levelById("a"));
    const theirs = { ...mine, id: "own-theirs", label: "Theirs" };
    localStorage.setItem(OWN, JSON.stringify([mine, theirs])); // no event yet
    renameOwnLevel(mine.id, "Mine");
    expect(stored().map((l) => l.label)).toEqual(["Mine", "Theirs"]);
    otherTab([theirs]);
    expect(ownLevels()).toEqual([theirs]);
  });

  it("skip stored entries that cannot be read", () => {
    const good = { id: "own-1", label: "Good", brain: "threat", overrides: {} };
    otherTab([
      null,
      5,
      { ...good, id: "a/b" },
      { ...good, label: " " },
      { ...good, brain: 1 },
      { ...good, overrides: [] },
      good,
      good,
    ]);
    expect(ownLevels()).toEqual([good]);
    localStorage.setItem(OWN, "{");
    window.dispatchEvent(new StorageEvent("storage", { key: OWN }));
    expect(ownLevels()).toEqual([]);
  });

  it("last for the page when storage is full", () => {
    const set = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("full");
    });
    const first = addOwnLevel(levelById("a"));
    addOwnLevel(levelById("a"));
    set.mockRestore();
    expect(ownLevels()).toHaveLength(2);
    const theirs = { ...first, id: "own-theirs", label: "Theirs" };
    otherTab([theirs]);
    expect(ownLevels().map((l) => l.label)).toEqual(["Theirs", "New level", "New level 2"]);
    renameOwnLevel(first.id, "Saved"); // storage works again: everything is kept
    expect(stored().map((l) => l.label)).toEqual(["Theirs", "Saved", "New level 2"]);
  });

  it("do not take a name from a level hidden with its server", async () => {
    const { id } = addOwnLevel(levelById("a"));
    changeOwnLevel(id, { api: "rust", brain: "threat", overrides: {} });
    await servers("python");
    const added = addOwnLevel(levelById("a"));
    expect(added.label).toBe("New level 2");
    expect(nameProblem(added.id, "new level")).toBe("taken");
  });

  it("leave a change to a shipped level that could not be saved in place", () => {
    const set = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("full");
    });
    setLevelChange("a", { api: "rust", brain: "threat", overrides: {} });
    set.mockRestore();
    otherTab([]);
    window.dispatchEvent(new StorageEvent("storage", { key: "gomoku.levels" }));
    expect(levelById("a")).toMatchObject({ api: "rust", brain: "threat" });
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
