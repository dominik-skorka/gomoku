import { apiClient, type EngineBuild } from "../api/client";
import { type ApiConfig, apiServers } from "../lib/config";
import type { Level } from "./levels";
import type { RecordedPlayer } from "./state";

/**
 * "Play on" with an engine of a saved game: can one of the servers here play
 * with the settings the file holds?  The server that would play decides, by
 * the code that checks a move (`POST /v1/brains/{name}/settings`), so this
 * page needs to know no engine's settings.
 *
 * They are taken as a whole or not at all.  The commit is only compared: it
 * changes with every merge, so requiring the same would leave no old file to
 * play on.
 */

type Settings = Readonly<Record<string, unknown>>;

/** An engine of a file, as a level that is in no list. */
export interface FileEngine extends Level {
  /** The file's description of it, to check it again. */
  readonly source: RecordedPlayer;
}

/** One setting by its dotted path; `value` is undefined if the file has none. */
export interface SettingValue {
  readonly path: string;
  readonly value: unknown;
}

export type Fit =
  | {
      readonly kind: "fits";
      readonly engine: FileEngine;
      /** Played by another commit, or one of them is not known exactly. */
      readonly changed: boolean;
      /** Settings that the file lacks, with the server's values. */
      readonly added: readonly SettingValue[];
      /** Settings the server plays with other values, e.g. its time cap. */
      readonly limited: readonly (SettingValue & { readonly instead: unknown })[];
    }
  /** No server has this engine any more. */
  | { readonly kind: "gone" }
  /** The engine is there, but these settings of the file do not fit it. */
  | { readonly kind: "refused"; readonly settings: readonly SettingValue[] }
  /** The file does not hold every setting. */
  | { readonly kind: "incomplete" }
  /** A server that may have the engine does not answer, or is too old to be asked. */
  | { readonly kind: "unchecked" };

/** A server that does not answer must not keep the player waiting. */
const TIMEOUT_MS = 5_000;

/** `request` with a signal that ends it after `TIMEOUT_MS`, or when `outer` does. */
async function limited<T>(outer: AbortSignal | undefined, request: (signal: AbortSignal) => Promise<T>): Promise<T> {
  outer?.throwIfAborted();
  const controller = new AbortController();
  const stop = () => controller.abort();
  const timer = setTimeout(stop, TIMEOUT_MS);
  outer?.addEventListener("abort", stop);
  try {
    return await request(controller.signal);
  } finally {
    clearTimeout(timer);
    outer?.removeEventListener("abort", stop);
  }
}

const isGroup = (v: unknown): v is Settings => typeof v === "object" && v !== null && !Array.isArray(v);

/**
 * `file` with what its groups lack taken from `server`.  A move's overrides
 * replace a group whole, so what is left out of one would get the engine's
 * default instead of the server's value.
 */
function filled(file: Settings, server: Settings): Settings {
  const group = (own: Settings, base: Settings): Settings => {
    const missing = Object.entries(base).filter(([key]) => !Object.hasOwn(own, key));
    return { ...inner(own, base), ...Object.fromEntries(missing) };
  };
  const inner = (own: Settings, base: Settings): Settings =>
    Object.fromEntries(
      Object.entries(own).map(([key, v]) => {
        const b = Object.hasOwn(base, key) ? base[key] : undefined;
        return [key, isGroup(v) && isGroup(b) ? group(v, b) : v];
      }),
    );
  return inner(file, server);
}

/** What `played` adds to the settings of the file, and what it changes. */
function differences(file: Settings, played: Settings) {
  const added: SettingValue[] = [];
  const limited: (SettingValue & { instead: unknown })[] = [];
  const walk = (own: Settings, now: Settings, prefix: string) => {
    for (const [key, value] of Object.entries(now)) {
      const path = prefix + key;
      if (!Object.hasOwn(own, key)) added.push({ path, value });
      else if (isGroup(value) && isGroup(own[key])) walk(own[key], value, `${path}.`);
      else if (JSON.stringify(value) !== JSON.stringify(own[key])) limited.push({ path, value, instead: own[key] });
    }
  };
  walk(file, played, "");
  return { added, limited };
}

function valueAt(settings: Settings, path: string): unknown {
  return path
    .split(".")
    .reduce<unknown>((v, key) => (isGroup(v) && Object.hasOwn(v, key) ? v[key] : undefined), settings);
}

/** The same commit.  Anything else a server may say (`unknown`, `<commit>-dirty`, a path) can name different builds. */
const isSame = (a: EngineBuild, b: EngineBuild) => a.revision === b.revision && /^[0-9a-f]{40}$/.test(a.revision);

/** What one server says about an engine's name. */
type Found = {
  readonly server: ApiConfig;
  readonly kind: "has";
  readonly settings: Settings;
  readonly engine: EngineBuild;
};
type Answer = Found | { readonly server: ApiConfig; readonly kind: "lacks" | "silent" };

async function ask(server: ApiConfig, name: string, outer: AbortSignal | undefined): Promise<Answer> {
  try {
    const { data, response } = await limited(outer, (signal) =>
      apiClient(server.base).GET("/v1/brains/{name}/settings", { params: { path: { name } }, signal }),
    );
    if (response.status === 404) return { server, kind: "lacks" };
    // A server from before #256 names no engine.
    if (!isGroup(data?.settings) || !isGroup(data.engine)) return { server, kind: "silent" };
    return { server, kind: "has", settings: data.settings, engine: data.engine };
  } catch {
    return { server, kind: "silent" };
  }
}

/** Whether the engine `player` of a file can go on playing, and with what. */
export async function checkEngine(player: RecordedPlayer, signal?: AbortSignal): Promise<Fit> {
  const { engine: build, settings, provider } = player;
  if (build === null) return { kind: "incomplete" };
  // The same name can be another program's engine, with other settings.
  const has = (a: Answer): a is Found => a.kind === "has" && a.engine.name === build.name;
  const named = (a: Answer) => a.server.label === player.server;
  const best = (a: Answer): a is Found => has(a) && isSame(a.engine, build) && named(a);

  const asked = apiServers().map((s) => ask(s, provider, signal));
  // No answer can be better than the best one: do not wait for a slow server then.
  const early = new Promise<Answer[]>((resolve) => {
    for (const answer of asked) void answer.then((a) => best(a) && resolve([a]));
  });
  const answers = await Promise.race([early, Promise.all(asked)]);
  const same = answers.filter(has);
  const found = same.find(best) ?? same.find((a) => isSame(a.engine, build)) ?? same.find(named) ?? same[0];
  if (!found) return { kind: answers.some((a) => a.kind === "silent") ? "unchecked" : "gone" };

  const { server } = found;
  try {
    const { data, error, response } = await limited(signal, (s) =>
      apiClient(server.base).POST("/v1/brains/{name}/settings", {
        params: { path: { name: provider } },
        body: { brain_overrides: filled(settings, found.settings) },
        signal: s,
      }),
    );
    if (response.status === 422) {
      const fields = (error as { detail?: { fields?: unknown } } | undefined)?.detail?.fields;
      const paths = Array.isArray(fields) ? fields.filter((f) => typeof f === "string") : [];
      return { kind: "refused", settings: paths.map((path) => ({ path, value: valueAt(settings, path) })) };
    }
    if (!isGroup(data?.settings) || !isGroup(data.engine)) return { kind: "unchecked" };
    return {
      kind: "fits",
      engine: {
        id: player.levelId ?? "",
        label: player.level ?? provider,
        api: server.id,
        brain: provider,
        overrides: data.settings,
        source: player,
      },
      changed: !isSame(data.engine, build),
      ...differences(settings, data.settings),
    };
  } catch {
    return { kind: "unchecked" };
  }
}
