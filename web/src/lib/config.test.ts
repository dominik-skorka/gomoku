import { describe, expect, it, vi } from "vitest";
import bundled from "../../public/config/config.json";
import { apiServers, config, loadConfig, parseConfig } from "./config";

const good = {
  apiBase: "/api",
  defaultLevel: "a",
  levels: [
    { id: "a", brain: "negamax", overrides: { depth: 2 }, typicalSeconds: 0.5 },
    { id: "b", brain: "threat", typicalSeconds: 6 },
  ],
};

describe("parseConfig", () => {
  it("accepts the bundled config.json and a minimal one", () => {
    expect("config" in parseConfig(bundled)).toBe(true);
    const parsed = parseConfig(good);
    expect(parsed).toEqual({
      config: { ...good, levels: [good.levels[0], { ...good.levels[1], overrides: {} }], idleDefragSeconds: 30 },
    });
  });

  it("names every problem", () => {
    const parsed = parseConfig({
      apiBase: "",
      defaultLevel: "zzz",
      levels: [
        { id: "a b", brain: "", typicalSeconds: -1, overrides: [] },
        { id: "x", brain: "b", typicalSeconds: 1 },
        { id: "x", brain: "b", typicalSeconds: 1 },
      ],
    });
    expect("errors" in parsed && parsed.errors).toEqual([
      "apiBase must be a non-empty string",
      "levels[0].id must be letters, digits, _ or -",
      "levels[0].brain must be a non-empty string",
      "levels[0].overrides must be an object",
      "levels[0].typicalSeconds must be a number >= 0",
      'levels[2].id "x" is used twice',
      "defaultLevel must be the id of one of the levels",
    ]);
    expect("errors" in parseConfig([])).toBe(true);
  });

  it("takes a name instead of a translation, and no think time", () => {
    const named = { id: "own-1", label: "Zażółć", brain: "threat", overrides: {} };
    expect(parseConfig({ ...good, levels: [good.levels[0], named] })).toMatchObject({
      config: { levels: [good.levels[0], named] },
    });
    for (const label of ["", "  ", 5])
      expect(parseConfig({ ...good, levels: [{ ...good.levels[0], label }] })).toEqual({
        errors: ["levels[0].label must be a non-empty string"],
      });
  });

  it("reads idleDefragSeconds: 0 turns the defragmenter off, a bad value is an error", () => {
    expect(parseConfig({ ...good, idleDefragSeconds: 0 })).toMatchObject({ config: { idleDefragSeconds: 0 } });
    expect(parseConfig({ ...good, idleDefragSeconds: 5 })).toMatchObject({ config: { idleDefragSeconds: 5 } });
    expect(parseConfig({ ...good, idleDefragSeconds: 86_400 })).toMatchObject({
      config: { idleDefragSeconds: 86_400 },
    });
    for (const bad of [-1, "30", 86_401, Number.POSITIVE_INFINITY])
      expect(parseConfig({ ...good, idleDefragSeconds: bad })).toEqual({
        errors: ["idleDefragSeconds must be a number from 0 to 86400"],
      });
  });
});

describe("several API servers", () => {
  const apis = [
    { id: "python", label: "Python", base: "/api" },
    { id: "rust", label: "Rust", base: "/api-rust" },
  ];
  const { apiBase: _, ...rest } = good;
  const [first, second] = good.levels;

  it("accepts apis instead of apiBase, and a server per level", () => {
    const levels = [first, { ...second, api: "rust", overrides: {} }];
    expect(parseConfig({ ...rest, apis, levels })).toEqual({
      config: { ...rest, apis, levels, idleDefragSeconds: 30 },
    });
  });

  it("names every problem", () => {
    const errorsOf = (raw: object) => {
      const parsed = parseConfig(raw);
      return "errors" in parsed ? parsed.errors : [];
    };
    expect(errorsOf({ ...good, apis })).toEqual(["apiBase and apis cannot be used together"]);
    expect(errorsOf({ ...rest, apis: [] })).toEqual(["apis must be a non-empty array"]);
    expect(errorsOf({ ...rest, apis: [1, { id: "a/b", label: "", base: "" }, apis[0], apis[0]] })).toEqual([
      "apis[0] is not an object",
      "apis[1].id must be letters, digits, _ or -",
      "apis[1].label must be a non-empty string",
      "apis[1].base must be a non-empty string",
      'apis[3].id "python" is used twice',
    ]);
    const unknown = [first, { ...second, api: "java" }];
    expect(errorsOf({ ...rest, apis, levels: unknown })).toEqual(["levels[1].api must be the id of one of the apis"]);
    expect(errorsOf({ ...good, levels: unknown })).toEqual(["levels[1].api must be the id of one of the apis"]);
  });

  it("lists the servers of either form", async () => {
    await loadConfig(async () => new Response(JSON.stringify({ ...rest, apis })));
    expect(apiServers()).toEqual(apis);
    await loadConfig(async () => new Response(JSON.stringify({ ...good, apiBase: "/elsewhere" })));
    expect(apiServers()).toMatchObject([{ base: "/elsewhere" }]);
  });
});

describe("loadConfig", () => {
  it("uses the served file when valid, the bundled copy otherwise", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    await loadConfig(async () => new Response(JSON.stringify(good)));
    expect(config.defaultLevel).toBe("a");
    await loadConfig(async () => new Response(JSON.stringify({ apiBase: "/api" })));
    expect(config.defaultLevel).toBe(bundled.defaultLevel);
    await loadConfig(async () => new Response("", { status: 404 }));
    expect(config.levels).toHaveLength(bundled.levels.length);
    expect(warn).toHaveBeenCalledTimes(2);
    warn.mockRestore();
  });
});
