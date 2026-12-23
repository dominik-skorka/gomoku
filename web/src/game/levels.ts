import { useSyncExternalStore } from "react";
import { type ApiConfig, apiServers, config, type LevelConfig } from "../lib/config";
import { type LevelText, t } from "../lib/i18n";

/**
 * Difficulty levels in use: the configuration's levels (`config.json`) with
 * this browser's changes from the Level settings dialog on top, then the
 * player's own levels.  Both are stored per browser (localStorage), apart:
 * a change replaces a level's server, engine and parameters, and "Restore
 * all" drops the changes but never an own level.
 */
export type Level = LevelConfig;

export interface LevelChange {
  /** The server's id; without it the first one, as in changes saved before there were several. */
  readonly api?: string;
  readonly brain: string;
  readonly overrides: Readonly<Record<string, unknown>>;
}

/** A level the player added: named by them, so the name is not translated. */
export interface OwnLevel extends LevelChange {
  /** Generated and never shown, so a rename keeps saved game settings valid. */
  readonly id: string;
  readonly label: string;
}

const KEY = "gomoku.levels";
const OWN_KEY = "gomoku.ownLevels";
export const MAX_NAME_LENGTH = 24;
type Changes = Readonly<Record<string, LevelChange>>;

function readChanges(): Changes {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? "{}") as unknown;
    if (typeof raw !== "object" || raw === null) return {};
    const out: Record<string, LevelChange> = {};
    for (const [id, c] of Object.entries(raw as Record<string, unknown>)) {
      const change = c as Partial<LevelChange> | null;
      if (change && typeof change.brain === "string" && typeof change.overrides === "object" && change.overrides) {
        out[id] = {
          ...(typeof change.api === "string" && { api: change.api }),
          brain: change.brain,
          overrides: change.overrides,
        };
      }
    }
    return out;
  } catch {
    return {};
  }
}

/** The stored own levels, without unreadable entries; null when storage is blocked. */
function readOwn(): readonly OwnLevel[] | null {
  let text: string | null;
  try {
    text = localStorage.getItem(OWN_KEY);
  } catch {
    return null;
  }
  try {
    const raw = JSON.parse(text ?? "[]") as unknown;
    const out: OwnLevel[] = [];
    for (const l of (Array.isArray(raw) ? raw : []) as (Partial<OwnLevel> | null)[]) {
      if (typeof l?.id !== "string" || !/^[\w-]+$/.test(l.id) || out.some((o) => o.id === l.id)) continue;
      if (typeof l.label !== "string" || l.label.trim() === "") continue;
      if (typeof l.brain !== "string" || l.brain === "") continue;
      if (typeof l.overrides !== "object" || l.overrides === null || Array.isArray(l.overrides)) continue;
      out.push({
        id: l.id,
        label: l.label,
        ...(typeof l.api === "string" && { api: l.api }),
        brain: l.brain,
        overrides: l.overrides,
      });
    }
    return out;
  } catch {
    return [];
  }
}

/** `value` with object keys in order, so equal objects serialise equally. */
function sorted(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sorted);
  if (typeof value !== "object" || value === null) return value;
  return Object.fromEntries(
    Object.entries(value as Record<string, unknown>)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([k, v]) => [k, sorted(v)]),
  );
}

let changes: Changes = readChanges();
let own: readonly OwnLevel[] = readOwn() ?? [];
/** False once a save of the own levels failed: this page's list is then ahead of the stored one. */
let ownStored = true;
/** Counts the updates of `changes` and `own`, for `useLevels`. */
let version = 0;
const listeners = new Set<() => void>();

function notify() {
  version += 1;
  for (const l of listeners) l();
}

// Another tab saved (a null key: it cleared the storage).
if (typeof window !== "undefined")
  window.addEventListener("storage", (e) => {
    if (e.key !== null && e.key !== KEY && e.key !== OWN_KEY) return;
    changes = readChanges();
    if (ownStored) own = readOwn() ?? own;
    notify();
  });

function save(next: Changes) {
  changes = next;
  try {
    if (Object.keys(next).length === 0) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // Storage blocked: the change lasts for this page only.
  }
  notify();
}

/** Update the own levels, starting from the stored list: another tab may have saved since. */
function updateOwn(update: (levels: readonly OwnLevel[]) => readonly OwnLevel[]) {
  own = update((ownStored ? readOwn() : null) ?? own);
  try {
    if (own.length === 0) localStorage.removeItem(OWN_KEY);
    else localStorage.setItem(OWN_KEY, JSON.stringify(own));
    ownStored = true;
  } catch {
    // Storage blocked or full: the own levels last for this page only.
    ownStored = false;
  }
  notify();
}

/** The server a level plays on. */
export function serverOf(level: { readonly api?: string }): ApiConfig {
  const servers = apiServers();
  return servers.find((s) => s.id === level.api) ?? (servers[0] as ApiConfig);
}

const onKnownServer = (l: LevelChange) => l.api === undefined || apiServers().some((s) => s.id === l.api);

/**
 * This browser's changes.  Those that name a server the configuration no
 * longer has are left out: the level plays as config.json says, not on
 * another server unnoticed.
 */
export function levelChanges(): Changes {
  return Object.fromEntries(Object.entries(changes).filter(([, c]) => onKnownServer(c)));
}

export function setLevelChange(id: string, change: LevelChange | null): void {
  const next = { ...changes };
  const base = config.levels.find((l) => l.id === id);
  // A change that ends where config.json is is no change: nothing to keep.
  const same =
    change !== null &&
    base !== undefined &&
    serverOf(change).id === serverOf(base).id &&
    change.brain === base.brain &&
    JSON.stringify(sorted(change.overrides)) === JSON.stringify(sorted(base.overrides));
  if (change === null || same) delete next[id];
  else next[id] = change;
  save(next);
}

export function resetAllLevels(): void {
  save({});
}

/**
 * The own levels in use.  One on a server the configuration no longer has is
 * left out but kept, as for changes; so is one whose id the configuration has
 * (an exported file was deployed): the configuration's level stands for it.
 */
export function ownLevels(): readonly OwnLevel[] {
  return own.filter((l) => onKnownServer(l) && !config.levels.some((c) => c.id === l.id));
}

/** Add an own level that plays like `from`, and return it. */
export function addOwnLevel(from: Level): OwnLevel {
  const names = levels().map((l) => levelText(l).label.toLowerCase());
  let label = t.newLevelName;
  for (let n = 2; names.includes(label.toLowerCase()); n++) label = `${t.newLevelName} ${n}`;
  const level: OwnLevel = {
    // Not crypto.randomUUID: it is missing on a page served without HTTPS.
    id: `own-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`,
    label,
    ...(config.apis && { api: serverOf(from).id }),
    brain: from.brain,
    overrides: from.overrides,
  };
  updateOwn((all) => [...all, level]);
  return level;
}

export function changeOwnLevel(id: string, change: LevelChange): void {
  updateOwn((all) => all.map((l) => (l.id === id ? { id, label: l.label, ...change } : l)));
}

/** Rename an own level.  The caller has checked the name (`nameProblem`). */
export function renameOwnLevel(id: string, name: string): void {
  updateOwn((all) => all.map((l) => (l.id === id ? { ...l, label: name.trim() } : l)));
}

export function deleteOwnLevel(id: string): void {
  updateOwn((all) => all.filter((l) => l.id !== id));
}

/** Why `name` cannot be the name of level `id`; null if it can. */
export function nameProblem(id: string, name: string): "empty" | "long" | "taken" | null {
  const trimmed = name.trim();
  if (trimmed === "") return "empty";
  if ([...trimmed].length > MAX_NAME_LENGTH) return "long";
  const same = (l: Level) => l.id !== id && levelText(l).label.toLowerCase() === trimmed.toLowerCase();
  return levels().some(same) ? "taken" : null;
}

/** A level's name and description: its own name, or the locale's text for its id. */
export function levelText(level: Level): LevelText {
  return level.label === undefined ? t.level(level.id) : { label: level.label, description: "" };
}

/** The levels in use: the configuration's in its order, then the own ones. */
export function levels(): readonly Level[] {
  const changed = levelChanges();
  const shipped = config.levels.map((l) => {
    const c = changed[l.id];
    if (!c) return l;
    const { api: _, ...rest } = l;
    return { ...rest, ...c };
  });
  return [...shipped, ...ownLevels()];
}

/** A level by id; the default level for an id the configuration no longer has. */
export function levelById(id: string): Level {
  const all = levels();
  return all.find((l) => l.id === id) ?? all.find((l) => l.id === config.defaultLevel) ?? (all[0] as Level);
}

/** Re-renders when this browser's level changes do. */
export function useLevels(): readonly Level[] {
  useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => version,
  );
  return levels();
}

/** The levels in use as a `config.json`, to make them the default for everyone. */
export function exportConfig(): string {
  return `${JSON.stringify({ ...config, levels: levels() }, null, 2)}\n`;
}
