import createClient from "openapi-fetch";
import { afterEach, describe, expect, it, vi } from "vitest";
import { checkEngine } from "./fit";
import type { RecordedPlayer } from "./state";

// The page's paths are relative and its clients keep the `fetch` they start with: neither works here.
vi.mock("../api/client", () => ({
  apiClient: (base: string) => createClient({ baseUrl: `http://page.test${base}`, fetch: (r) => fetch(r) }),
}));

const COMMIT = "07fdc5be39e2855f9e8bc548c0b9f59c07e18624";
const build = (name = "gomoku", revision = COMMIT) => ({ name, version: "0.9.0", revision });
const settings = { depth: 5, time_limit_s: 10, threats: { own: { fours: true } } };
const player: RecordedPlayer = {
  kind: "engine",
  provider: "threat",
  level: "Master",
  levelId: "master",
  server: "Python",
  settings,
  engine: build(),
};

type Reply = { status?: number; json?: unknown } | "down";
interface Server {
  /** GET: the settings the server plays with. */
  readonly has: Reply;
  /** POST: the check. */
  readonly check?: Reply;
}
const has = (engine: unknown, s: unknown = settings): Reply => ({
  json: { name: "threat", type: "threat", settings: s, engine },
});
const missing: Reply = { status: 404, json: { detail: { error: "unknown_brain" } } };

/** Answers for `/api` (Python) and `/api-rust` (Rust), the servers of config.json; returns what was checked. */
function serve(python: Server, rust: Server = { has: missing }) {
  const checked: { url: string; overrides: unknown }[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    const server = url.pathname.startsWith("/api-rust/") ? rust : python;
    if (request.method === "POST")
      checked.push({ url: url.pathname, overrides: (await request.json()).brain_overrides });
    const reply = request.method === "POST" ? (server.check ?? "down") : server.has;
    if (reply === "down") throw new TypeError("Failed to fetch");
    return Response.json(reply.json ?? {}, { status: reply.status ?? 200 });
  });
  return checked;
}
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("an engine of a file", () => {
  it("fits without a note when the same commit takes its settings", async () => {
    const checked = serve({ has: has(build()), check: has(build()) });
    expect(await checkEngine(player)).toEqual({
      kind: "fits",
      engine: { id: "master", label: "Master", api: "python", brain: "threat", overrides: settings, source: player },
      changed: false,
      added: [],
      limited: [],
    });
    expect(checked).toEqual([{ url: "/api/v1/brains/threat/settings", overrides: settings }]);
  });

  it.each([
    ["another commit", COMMIT, "f".repeat(40)],
    ["a commit that is not known", "unknown", "unknown"],
    ["changed files", `${COMMIT}-dirty`, `${COMMIT}-dirty`],
    ["a local checkout", "../gomoku-rs", "../gomoku-rs"],
  ])("may have changed: %s", async (_, then, now) => {
    serve({ has: has(build("gomoku", now)), check: has(build("gomoku", now)) });
    expect(await checkEngine({ ...player, engine: build("gomoku", then) })).toMatchObject({
      kind: "fits",
      changed: true,
    });
  });

  it("takes settings added since from the server, also inside a group", async () => {
    const now = { ...settings, lmr: true, threats: { own: { fours: true, threes: false }, forks: { split: true } } };
    const checked = serve({ has: has(build(), now), check: has(build(), now) });
    expect(await checkEngine(player)).toMatchObject({
      engine: { overrides: now },
      added: [
        { path: "threats.own.threes", value: false },
        { path: "threats.forks", value: { split: true } },
        { path: "lmr", value: true },
      ],
      limited: [],
    });
    // A group is replaced whole, so it has to be complete; the rest the server fills in itself.
    expect(checked[0]?.overrides).toEqual({ ...settings, threats: now.threats });
  });

  it("says what the server plays otherwise", async () => {
    serve({ has: has(build()), check: has(build(), { ...settings, time_limit_s: 2 }) });
    expect(await checkEngine(player)).toMatchObject({
      kind: "fits",
      engine: { overrides: { time_limit_s: 2 } },
      added: [],
      limited: [{ path: "time_limit_s", value: 2, instead: 10 }],
    });
  });

  it("does not fit when a setting is gone or not allowed, and names it", async () => {
    const detail = {
      error: "invalid_brain_overrides",
      message: "",
      fields: ["depth", "threats.own.fours", "constructor"],
    };
    serve({ has: has(build()), check: { status: 422, json: { detail } } });
    expect(await checkEngine(player)).toEqual({
      kind: "refused",
      settings: [
        { path: "depth", value: 5 },
        { path: "threats.own.fours", value: true },
        { path: "constructor", value: undefined },
      ],
    });
    serve({ has: has(build()), check: { status: 422, json: { detail: "no list" } } });
    expect(await checkEngine(player)).toEqual({ kind: "refused", settings: [] });
  });

  it("is gone when no server has it, or only another program does", async () => {
    serve({ has: missing }, { has: missing });
    expect(await checkEngine(player)).toEqual({ kind: "gone" });
    const checked = serve({ has: missing }, { has: has(build("gomoku-rs")), check: has(build("gomoku-rs")) });
    expect(await checkEngine(player)).toEqual({ kind: "gone" });
    expect(checked).toEqual([]);
  });

  it("is not asked about when the file lacks its settings", async () => {
    const asked = vi.fn();
    vi.stubGlobal("fetch", asked);
    expect(await checkEngine({ ...player, engine: null })).toEqual({ kind: "incomplete" });
    expect(asked).not.toHaveBeenCalled();
  });

  it.each<[string, Server]>([
    ["is down", { has: "down" }],
    ["fails", { has: { status: 502 } }],
    ["names no engine", { has: has(undefined) }],
    ["is too old to check", { has: has(build()), check: { status: 405, json: { detail: "Method Not Allowed" } } }],
    ["goes down before the check", { has: has(build()), check: "down" }],
    ["limits requests", { has: has(build()), check: { status: 429 } }],
  ])("cannot be checked when its server %s", async (_, server) => {
    serve(server);
    expect(await checkEngine(player)).toEqual({ kind: "unchecked" });
  });

  it("cannot be checked when no server answers in time", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      (request: Request) =>
        new Promise((_, reject) => request.signal.addEventListener("abort", () => reject(request.signal.reason))),
    );
    const fit = checkEngine(player);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await fit).toEqual({ kind: "unchecked" });
  });

  it("does not wait for another server that hangs, or only for a while", async () => {
    vi.useFakeTimers();
    const serveWithHanging = (python: Reply) => {
      serve({ has: python, check: python });
      const answer = globalThis.fetch;
      vi.stubGlobal("fetch", (request: Request) =>
        request.url.includes("/api-rust/")
          ? new Promise((_, reject) => request.signal.addEventListener("abort", () => reject(request.signal.reason)))
          : answer(request),
      );
    };
    serveWithHanging(has(build()));
    expect(await checkEngine(player)).toMatchObject({ kind: "fits", changed: false });
    // The hanging server may have the file's commit: ask it, then take what there is.
    serveWithHanging(has(build("gomoku", "f".repeat(40))));
    const fit = checkEngine(player);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await fit).toMatchObject({ kind: "fits", changed: true });
  });

  it("sends nothing more after it was cancelled", async () => {
    const other = has(build("gomoku", "f".repeat(40)));
    serve({ has: other, check: other });
    const answer = globalThis.fetch;
    const methods: string[] = [];
    vi.stubGlobal("fetch", (request: Request) => {
      methods.push(request.method);
      return request.url.includes("/api-rust/")
        ? new Promise((_, reject) => request.signal.addEventListener("abort", () => reject(request.signal.reason)))
        : answer(request);
    });
    const dialog = new AbortController();
    const fit = checkEngine(player, dialog.signal);
    await vi.waitFor(() => expect(methods).toEqual(["GET", "GET"]));
    // The first server has answered by then, the other one hangs.
    await new Promise((resolve) => setTimeout(resolve, 20));
    dialog.abort();
    expect(await fit).toEqual({ kind: "unchecked" });
    expect(methods).toEqual(["GET", "GET"]);
  });

  it("plays on the server with its commit, else the one of the file, else the first of its program", async () => {
    const other = "f".repeat(40);
    const on = async (python: string, rust: string, server: string) => {
      serve(
        { has: has(build("gomoku", python)), check: has(build("gomoku", python)) },
        { has: has(build("gomoku", rust)), check: has(build("gomoku", rust)) },
      );
      const fit = await checkEngine({ ...player, server });
      return fit.kind === "fits" && fit.engine.api;
    };
    expect(await on(other, COMMIT, "Python")).toBe("rust");
    expect(await on(other, other, "Rust")).toBe("rust");
    expect(await on(other, other, "Renamed")).toBe("python");
    expect(await on(COMMIT, COMMIT, "Rust")).toBe("rust");
    expect(await on("unknown", other, "Rust")).toBe("rust");
  });
});
