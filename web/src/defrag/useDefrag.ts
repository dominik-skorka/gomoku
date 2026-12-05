import { useEffect, useReducer, useRef } from "react";
import { defragReducer } from "./defrag";

/** One step of the simulation every TICK_MS (about a minute for 15×15). */
export const TICK_MS = 120;

/** What counts as the player doing something. */
const ACTIVITY = ["pointerdown", "keydown", "wheel"] as const;

/**
 * Calls `onIdle` once after `ms` without any input on the page.  Any input
 * restarts the wait; while `enabled` is false (or `ms` <= 0) nothing runs,
 * and turning it back on starts a fresh wait.
 */
export function useIdle(ms: number, enabled: boolean, onIdle: () => void): void {
  const callback = useRef(onIdle);
  callback.current = onIdle;
  useEffect(() => {
    if (!enabled || ms <= 0) return;
    let timer = window.setTimeout(() => callback.current(), ms);
    const reset = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => callback.current(), ms);
    };
    for (const e of ACTIVITY) window.addEventListener(e, reset, { capture: true, passive: true });
    return () => {
      window.clearTimeout(timer);
      for (const e of ACTIVITY) window.removeEventListener(e, reset, { capture: true });
    };
  }, [ms, enabled]);
}

/**
 * The defragmenter's state and its clock: steps while running (not while the
 * tab is hidden), and once finished, the next input clears it.
 */
export function useDefrag() {
  const [defrag, dispatch] = useReducer(defragReducer, null);
  const status = defrag?.status ?? null;

  useEffect(() => {
    if (status !== "running") return;
    const id = window.setInterval(() => {
      if (!document.hidden) dispatch({ type: "tick" });
    }, TICK_MS);
    return () => window.clearInterval(id);
  }, [status]);

  useEffect(() => {
    if (status !== "finished") return;
    const clear = () => dispatch({ type: "exit" });
    for (const e of ACTIVITY) window.addEventListener(e, clear, { capture: true, passive: true });
    return () => {
      for (const e of ACTIVITY) window.removeEventListener(e, clear, { capture: true });
    };
  }, [status]);

  return [defrag, dispatch] as const;
}
