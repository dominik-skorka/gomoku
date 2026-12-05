import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { progress, seededRng } from "./defrag";
import { TICK_MS, useDefrag, useIdle } from "./useDefrag";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

const press = () => window.dispatchEvent(new Event("pointerdown"));

describe("useIdle", () => {
  it("fires after the wait, and input restarts it", () => {
    const onIdle = vi.fn();
    renderHook(() => useIdle(30_000, true, onIdle));
    vi.advanceTimersByTime(29_000);
    press();
    vi.advanceTimersByTime(29_000);
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));
    vi.advanceTimersByTime(29_000);
    expect(onIdle).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1_000);
    expect(onIdle).toHaveBeenCalledOnce();
  });

  it("does nothing while disabled or with a zero wait, and starts afresh when enabled", () => {
    const onIdle = vi.fn();
    const { rerender } = renderHook(({ on, ms }) => useIdle(ms, on, onIdle), { initialProps: { on: false, ms: 1000 } });
    vi.advanceTimersByTime(5_000);
    rerender({ on: true, ms: 0 });
    vi.advanceTimersByTime(5_000);
    expect(onIdle).not.toHaveBeenCalled();
    rerender({ on: true, ms: 1000 });
    vi.advanceTimersByTime(999);
    expect(onIdle).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(onIdle).toHaveBeenCalledOnce();
  });
});

describe("useDefrag", () => {
  it("steps while running, not while paused, and clears on input once finished", () => {
    const { result } = renderHook(() => useDefrag());
    expect(result.current[0]).toBeNull();
    act(() => result.current[1]({ type: "start", size: 9, rng: seededRng(1) }));
    act(() => vi.advanceTimersByTime(TICK_MS * 10));
    const after10 = result.current[0]?.disk;
    expect(after10?.phase).not.toBe("seek");
    act(() => result.current[1]({ type: "pause" }));
    act(() => vi.advanceTimersByTime(TICK_MS * 10));
    expect(result.current[0]?.disk).toBe(after10);
    act(() => result.current[1]({ type: "resume" }));
    act(() => vi.advanceTimersByTime(TICK_MS * 1000));
    expect(result.current[0]?.status).toBe("done");
    expect(progress(result.current[0]?.disk as never)).toBe(100);
    // While "done" (the OK prompt) input does not clear it.
    act(press);
    expect(result.current[0]?.status).toBe("done");
    act(() => result.current[1]({ type: "ok" }));
    expect(result.current[0]?.status).toBe("finished");
    act(press);
    expect(result.current[0]).toBeNull();
  });
});
