import { describe, expect, it } from "vitest";
import {
  createDisk,
  type Defrag,
  type Disk,
  defragReducer,
  FREE,
  kindAt,
  progress,
  seededRng,
  step,
  UNMOVABLE,
} from "./defrag";

function runToEnd(disk: Disk): { disk: Disk; progresses: number[]; ticks: number } {
  const progresses = [progress(disk)];
  let d = disk;
  let ticks = 0;
  while (d.phase !== "done") {
    d = step(d);
    progresses.push(progress(d));
    ticks++;
    if (ticks > 10_000) throw new Error("defrag did not finish");
  }
  return { disk: d, progresses, ticks };
}

describe("createDisk", () => {
  it("covers every cell and holds every rank exactly once", () => {
    for (const size of [9, 15, 19]) {
      const disk = createDisk(size, seededRng(size));
      expect(disk.cells).toHaveLength(size * size);
      const ranks = disk.cells.filter((c) => c >= 0).sort((a, b) => a - b);
      expect(ranks).toEqual(Array.from({ length: disk.dataCount }, (_, i) => i));
      expect(disk.cells.filter((c) => c === UNMOVABLE).length).toBeGreaterThan(0);
      expect(disk.cells.filter((c) => c === FREE).length).toBeGreaterThan(0);
      expect(disk.targets).toHaveLength(disk.cells.filter((c) => c !== UNMOVABLE).length);
    }
  });

  it("is fragmented, and different for different seeds", () => {
    const a = createDisk(15, seededRng(1));
    const b = createDisk(15, seededRng(2));
    expect(a.cells).not.toEqual(b.cells);
    expect(createDisk(15, seededRng(1)).cells).toEqual(a.cells);
    for (const seed of [1, 2, 3, 42]) {
      const d = createDisk(15, seededRng(seed));
      // Most data is away from its final place, and files are split up:
      // many neighbouring ranks are not stored next to each other.
      const misplaced = d.targets.filter((pos, rank) => rank < d.dataCount && d.cells[pos] !== rank).length;
      expect(misplaced).toBeGreaterThan(d.dataCount / 2);
      const at = new Map(d.cells.map((c, i) => [c, i]));
      let breaks = 0;
      for (let r = 1; r < d.dataCount; r++) if ((at.get(r) as number) - (at.get(r - 1) as number) !== 1) breaks++;
      expect(breaks).toBeGreaterThan(d.dataCount / 4);
    }
  });
});

describe("step", () => {
  it.each([1, 2, 3, 42, 1234])("packs every file to the front, free space last (seed %i)", (seed) => {
    const start = createDisk(15, seededRng(seed));
    const { disk, progresses } = runToEnd(start);
    const data = disk.targets.map((i) => disk.cells[i]);
    // Ranks 0 … n-1 on the first n movable cells, then only free space.
    expect(data.slice(0, disk.dataCount)).toEqual(Array.from({ length: disk.dataCount }, (_, i) => i));
    expect(data.slice(disk.dataCount).every((c) => c === FREE)).toBe(true);
    // Unmovable clusters never move.
    start.cells.forEach((c, i) => {
      if (c === UNMOVABLE) expect(disk.cells[i]).toBe(UNMOVABLE);
    });
    // Progress runs 0 → 100 and never goes back.
    expect(progresses[0]).toBe(0);
    expect(progresses.at(-1)).toBe(100);
    for (let i = 1; i < progresses.length; i++)
      expect(progresses[i]).toBeGreaterThanOrEqual(progresses[i - 1] as number);
    expect(disk.cells.every((_, i) => kindAt(disk, i) !== "unoptimized")).toBe(true);
  });

  it("shows a read, then a write, at the right cells", () => {
    let d = createDisk(15, seededRng(7));
    d = step(d);
    expect(d.phase).toBe("read");
    const from = d.reading as number;
    expect(d.cells[from]).toBe(d.cursor);
    expect(kindAt(d, from)).toBe("reading");
    d = step(d);
    expect(d.phase).toBe("write");
    expect(d.writing).toBe(d.targets[d.cursor]);
    expect(kindAt(d, d.writing as number)).toBe("writing");
    expect(d.cells[d.writing as number]).toBe(d.cursor);
  });

  it("leaves a finished disk unchanged", () => {
    const { disk } = runToEnd(createDisk(9, seededRng(5)));
    expect(step(disk)).toBe(disk);
  });
});

describe("defragReducer", () => {
  const started = () => defragReducer(null, { type: "start", size: 9, rng: seededRng(3) }) as Defrag;

  it("pauses, resumes, stops and exits", () => {
    let s = started();
    expect(s.status).toBe("running");
    s = defragReducer(s, { type: "tick" }) as Defrag;
    s = defragReducer(s, { type: "pause" }) as Defrag;
    const paused = s.disk;
    s = defragReducer(s, { type: "tick" }) as Defrag;
    expect(s.disk).toBe(paused);
    s = defragReducer(s, { type: "resume" }) as Defrag;
    expect(s.status).toBe("running");
    s = defragReducer(s, { type: "stop" }) as Defrag;
    expect(s.status).toBe("stopped");
    expect(defragReducer(s, { type: "tick" })).toBe(s);
    expect(defragReducer(s, { type: "resume" })?.status).toBe("running");
    expect(defragReducer(s, { type: "exit" })).toBeNull();
  });

  it("ends in done; OK clears it", () => {
    let s: Defrag | null = started();
    for (let i = 0; i < 10_000 && s?.status === "running"; i++) s = defragReducer(s, { type: "tick" });
    expect(s?.status).toBe("done");
    expect(progress((s as Defrag).disk)).toBe(100);
    expect(defragReducer(s, { type: "ok" })).toBeNull();
    // OK means nothing before the end.
    const running = started();
    expect(defragReducer(running, { type: "ok" })).toBe(running);
    expect(defragReducer(null, { type: "tick" })).toBeNull();
  });
});
