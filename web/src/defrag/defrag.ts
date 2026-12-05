/**
 * The idle "disk defragmenter" shown on the start screen (#120): a pure,
 * seedable simulation, kept apart from the game state so it can never reach
 * the grid, the move list or the engine.
 *
 * The board is the disk, one cluster per intersection in row-major order.
 * A data cluster is stored as its *rank*: where it belongs in the defragmented
 * layout (files one after another from the start of the disk).  Each step
 * reads the cluster that belongs at the next position (green), then writes
 * it there (red), swapping whatever was there into the place it came from,
 * as the Windows 95/98 defragmenter did.  Unmovable clusters stay put.
 */

export const FREE = -1;
export const UNMOVABLE = -2;

/** A cluster: a rank (>= 0) for data, or FREE / UNMOVABLE. */
export type Cluster = number;

export type Phase = "seek" | "read" | "write" | "done";

export interface Disk {
  /** One cluster per board cell, row-major. */
  readonly cells: readonly Cluster[];
  /** The positions data may occupy, in order (every cell but the unmovable ones). */
  readonly targets: readonly number[];
  /** Number of data clusters; ranks are 0 … dataCount - 1. */
  readonly dataCount: number;
  /** Ranks below this are in their final place. */
  readonly cursor: number;
  readonly phase: Phase;
  /** Cell being read (green), if any. */
  readonly reading: number | null;
  /** Cell being written (red), if any. */
  readonly writing: number | null;
}

/** What a cell looks like; the legend names these. */
export type ClusterKind = "unoptimized" | "optimized" | "unmovable" | "free" | "reading" | "writing";

/** A random number in [0, 1). */
export type Rng = () => number;

/** Small seedable RNG (mulberry32), so tests can repeat a layout. */
export function seededRng(seed: number): Rng {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const randInt = (rng: Rng, lo: number, hi: number) => lo + Math.floor(rng() * (hi - lo + 1));

function shuffle<T>(items: T[], rng: Rng): T[] {
  for (let i = items.length - 1; i > 0; i--) {
    const j = Math.floor(rng() * (i + 1));
    [items[i], items[j]] = [items[j] as T, items[i] as T];
  }
  return items;
}

/**
 * A random, fragmented disk for a `size` × `size` board: about 55–80 % of
 * the movable space is data in files of 1–12 clusters, each split into
 * fragments of 1–4 clusters scattered among free space; 2–4 % of the cells
 * are unmovable.
 */
export function createDisk(size: number, rng: Rng = Math.random): Disk {
  const total = size * size;
  const unmovable = Math.round(total * (0.02 + rng() * 0.02));
  const movable = total - unmovable;
  const dataCount = Math.round(movable * (0.55 + rng() * 0.25));

  // Files are consecutive rank ranges; fragments are pieces of them.
  const tokens: Cluster[][] = [];
  let rank = 0;
  while (rank < dataCount) {
    const file = Math.min(randInt(rng, 1, 12), dataCount - rank);
    let done = 0;
    while (done < file) {
      const piece = Math.min(randInt(rng, 1, 4), file - done);
      tokens.push(Array.from({ length: piece }, (_, i) => rank + done + i));
      done += piece;
    }
    rank += file;
  }
  for (let i = dataCount; i < movable; i++) tokens.push([FREE]);
  const cells = shuffle(tokens, rng).flat();

  // Unmovable clusters at random places among the rest.
  for (let i = 0; i < unmovable; i++) cells.splice(randInt(rng, 0, cells.length), 0, UNMOVABLE);

  const targets: number[] = [];
  cells.forEach((c, i) => {
    if (c !== UNMOVABLE) targets.push(i);
  });
  return { cells, targets, dataCount, cursor: 0, phase: "seek", reading: null, writing: null };
}

/** One tick of the defragmenter.  A finished disk is returned unchanged. */
export function step(disk: Disk): Disk {
  switch (disk.phase) {
    case "done":
      return disk;
    case "seek": {
      // Skip clusters already in place, then read the next one to move.
      let cursor = disk.cursor;
      while (cursor < disk.dataCount && disk.cells[disk.targets[cursor] as number] === cursor) cursor++;
      if (cursor >= disk.dataCount) return { ...disk, cursor, phase: "done", reading: null, writing: null };
      return { ...disk, cursor, phase: "read", reading: disk.cells.indexOf(cursor), writing: null };
    }
    case "read": {
      const from = disk.reading as number;
      const to = disk.targets[disk.cursor] as number;
      const cells = [...disk.cells];
      [cells[from], cells[to]] = [cells[to] as Cluster, cells[from] as Cluster];
      return { ...disk, cells, phase: "write", reading: null, writing: to };
    }
    case "write":
      return { ...disk, cursor: disk.cursor + 1, phase: "seek", writing: null };
  }
}

/** Percent of the data already in place, 0–100. */
export function progress(disk: Disk): number {
  if (disk.dataCount === 0 || disk.phase === "done") return 100;
  return Math.floor((100 * disk.cursor) / disk.dataCount);
}

export function kindAt(disk: Disk, i: number): ClusterKind {
  if (i === disk.reading) return "reading";
  if (i === disk.writing) return "writing";
  const c = disk.cells[i] as Cluster;
  if (c === FREE) return "free";
  if (c === UNMOVABLE) return "unmovable";
  return c < disk.cursor || disk.phase === "done" ? "optimized" : "unoptimized";
}

/** Colours of the Windows 98 legend. */
export const COLORS: Record<ClusterKind, string> = {
  unoptimized: "#6ae5fb",
  optimized: "#0208aa",
  unmovable: "#ffffff",
  free: "#ffffff",
  reading: "#64d940",
  writing: "#ea3a2e",
};

/** The legend, in the order the original lists it. */
export const LEGEND: readonly ClusterKind[] = ["unoptimized", "optimized", "unmovable", "free", "reading", "writing"];

/** The defragmenter window's state; null while it is not shown. */
export type DefragStatus = "running" | "paused" | "stopped" | "done" | "finished";

export interface Defrag {
  readonly disk: Disk;
  /**
   * running / paused: the window with progress; stopped: "Resume or Exit?";
   * done: "complete, OK"; finished: the window is gone and the sorted disk
   * stays until the next action.
   */
  readonly status: DefragStatus;
}

export type DefragAction =
  | { type: "start"; size: number; rng?: Rng }
  | { type: "tick" }
  | { type: "pause" }
  | { type: "resume" }
  | { type: "stop" }
  | { type: "exit" }
  | { type: "ok" };

export function defragReducer(state: Defrag | null, action: DefragAction): Defrag | null {
  if (action.type === "start") return { disk: createDisk(action.size, action.rng), status: "running" };
  if (state === null) return null;
  switch (action.type) {
    case "tick": {
      if (state.status !== "running") return state;
      const disk = step(state.disk);
      return { disk, status: disk.phase === "done" ? "done" : "running" };
    }
    case "pause":
      return state.status === "running" ? { ...state, status: "paused" } : state;
    case "resume":
      return state.status === "paused" || state.status === "stopped" ? { ...state, status: "running" } : state;
    case "stop":
      return state.status === "running" || state.status === "paused" ? { ...state, status: "stopped" } : state;
    case "exit":
      return null;
    case "ok":
      return state.status === "done" ? { ...state, status: "finished" } : state;
  }
}
