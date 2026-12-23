import bundled from "../../public/config/config.json";

/**
 * Client configuration, owned by the web UI (the API stays generic): where
 * the API servers are, and the difficulty levels with the server, engine and
 * parameters each one sends to `POST /v1/move`.
 *
 * It lives in `public/config/config.json`, served at `/config/config.json` and read at
 * start-up, so a deployment can change it (Docker: the file is mounted, see
 * compose.yaml) without rebuilding.  The copy bundled at build time is the
 * fallback when the served file is missing or invalid.
 */
/** One server with the Gomoku REST API, e.g. the Python or the Rust one. */
export interface ApiConfig {
  /** Stable key: levels and saved settings name their server by it. */
  readonly id: string;
  /** Name shown to the player; a proper name, so not translated. */
  readonly label: string;
  /** Base URL, e.g. `/api`. */
  readonly base: string;
}

export interface LevelConfig {
  /** Stable key: saved settings and translations (`levels.<id>` in locales) use it. */
  readonly id: string;
  /** Name shown in every language; without it the locale's text for the id. */
  readonly label?: string;
  /** The server that plays, by `apis[].id`; without it the first one. */
  readonly api?: string;
  /** Engine name sent as `brain` (a registry name or a server alias). */
  readonly brain: string;
  /** Sent as `brain_overrides`, merged over the server's settings for that brain. */
  readonly overrides: Readonly<Record<string, unknown>>;
  /** Typical think time shown in the New game dialog; without it the dialog names the engine. */
  readonly typicalSeconds?: number;
}

export interface AppConfig {
  /** The only server's base URL.  A file has either this or `apis`. */
  readonly apiBase?: string;
  readonly apis?: readonly ApiConfig[];
  readonly defaultLevel: string;
  readonly levels: readonly LevelConfig[];
  /**
   * Seconds without input on the start screen before the disk defragmenter
   * easter egg starts (#120); 0 turns it off.  Optional, default 30.
   */
  readonly idleDefragSeconds: number;
}

export const DEFAULT_IDLE_DEFRAG_SECONDS = 30;
/** One day: well under the ~24.8 days a browser timer can wait. */
export const MAX_IDLE_DEFRAG_SECONDS = 86_400;

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

function parseApis(raw: unknown, errors: string[]): ApiConfig[] {
  if (!Array.isArray(raw) || raw.length === 0) {
    errors.push("apis must be a non-empty array");
    return [];
  }
  const apis: ApiConfig[] = [];
  raw.forEach((a: unknown, i) => {
    const where = `apis[${i}]`;
    if (!isRecord(a)) {
      errors.push(`${where} is not an object`);
      return;
    }
    if (typeof a.id !== "string" || !/^[\w-]+$/.test(a.id)) errors.push(`${where}.id must be letters, digits, _ or -`);
    if (typeof a.label !== "string" || a.label === "") errors.push(`${where}.label must be a non-empty string`);
    if (typeof a.base !== "string" || a.base === "") errors.push(`${where}.base must be a non-empty string`);
    if (apis.some((o) => o.id === a.id)) errors.push(`${where}.id "${String(a.id)}" is used twice`);
    apis.push({ id: String(a.id), label: String(a.label), base: String(a.base) });
  });
  return apis;
}

/** A valid configuration, or the reasons it is not. */
export function parseConfig(raw: unknown): { config: AppConfig } | { errors: string[] } {
  const errors: string[] = [];
  if (!isRecord(raw)) return { errors: ["config is not a JSON object"] };
  const { apiBase } = raw;
  const apis = raw.apis === undefined ? undefined : parseApis(raw.apis, errors);
  if (apis === undefined) {
    if (typeof apiBase !== "string" || apiBase === "") errors.push("apiBase must be a non-empty string");
  } else if (apiBase !== undefined) {
    errors.push("apiBase and apis cannot be used together");
  }
  const levels: LevelConfig[] = [];
  if (!Array.isArray(raw.levels) || raw.levels.length === 0) {
    errors.push("levels must be a non-empty array");
  } else {
    raw.levels.forEach((l: unknown, i) => {
      const where = `levels[${i}]`;
      if (!isRecord(l)) {
        errors.push(`${where} is not an object`);
        return;
      }
      if (typeof l.id !== "string" || !/^[\w-]+$/.test(l.id))
        errors.push(`${where}.id must be letters, digits, _ or -`);
      if (l.label !== undefined && (typeof l.label !== "string" || l.label.trim() === ""))
        errors.push(`${where}.label must be a non-empty string`);
      if (l.api !== undefined && !apis?.some((a) => a.id === l.api))
        errors.push(`${where}.api must be the id of one of the apis`);
      if (typeof l.brain !== "string" || l.brain === "") errors.push(`${where}.brain must be a non-empty string`);
      if (l.overrides !== undefined && !isRecord(l.overrides)) errors.push(`${where}.overrides must be an object`);
      if (l.typicalSeconds !== undefined && (typeof l.typicalSeconds !== "number" || l.typicalSeconds < 0))
        errors.push(`${where}.typicalSeconds must be a number >= 0`);
      if (levels.some((o) => o.id === l.id)) errors.push(`${where}.id "${String(l.id)}" is used twice`);
      levels.push({
        id: String(l.id),
        ...(l.label !== undefined && { label: String(l.label) }),
        ...(l.api !== undefined && { api: String(l.api) }),
        brain: String(l.brain),
        overrides: isRecord(l.overrides) ? l.overrides : {},
        ...(l.typicalSeconds !== undefined && { typicalSeconds: Number(l.typicalSeconds) }),
      });
    });
  }
  const defaultLevel = raw.defaultLevel;
  if (typeof defaultLevel !== "string" || !levels.some((l) => l.id === defaultLevel))
    errors.push("defaultLevel must be the id of one of the levels");
  const idle = raw.idleDefragSeconds ?? DEFAULT_IDLE_DEFRAG_SECONDS;
  if (typeof idle !== "number" || !Number.isFinite(idle) || idle < 0 || idle > MAX_IDLE_DEFRAG_SECONDS)
    errors.push(`idleDefragSeconds must be a number from 0 to ${MAX_IDLE_DEFRAG_SECONDS}`);
  if (errors.length > 0) return { errors };
  return {
    config: {
      ...(apis ? { apis } : { apiBase: apiBase as string }),
      defaultLevel: defaultLevel as string,
      levels,
      idleDefragSeconds: idle as number,
    },
  };
}

const parsedBundle = parseConfig(bundled);
if ("errors" in parsedBundle) throw new Error(`bundled config.json is invalid: ${parsedBundle.errors.join("; ")}`);
const bundledConfig: AppConfig = parsedBundle.config;

/** The configuration in use.  The bundled one until `loadConfig` has run. */
export let config: AppConfig = bundledConfig;

/** The API servers, the default one first.  `apiBase` stands for a single server without a name. */
export function apiServers(): readonly ApiConfig[] {
  return config.apis ?? [{ id: "default", label: "", base: config.apiBase ?? "/api" }];
}

/** Read `/config.json`; if it is missing or invalid, say why and keep the bundled copy. */
export async function loadConfig(fetcher: typeof fetch = fetch): Promise<void> {
  try {
    const response = await fetcher("/config/config.json", { cache: "no-cache" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const parsed = parseConfig(await response.json());
    if ("errors" in parsed) throw new Error(parsed.errors.join("; "));
    config = parsed.config;
  } catch (err) {
    console.warn("gomoku: /config/config.json not used, falling back to the built-in configuration:", err);
    config = bundledConfig;
  }
}
