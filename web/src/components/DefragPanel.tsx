import { Fragment, useEffect, useRef, useState } from "react";
import { COLORS, type Defrag, type DefragAction, LEGEND, progress } from "../defrag/defrag";
import { t } from "../lib/i18n";
import { Button, Card } from "./ui";

/*
 * The idle defragmenter's window (#120), inspired by the Windows 95/98
 * defragmenter but drawn in the site's own style (#122): a card with the
 * page's buttons, font and accent colour, in light and dark theme, so it
 * never looks like a system message.  The legend keeps the board's colours.
 *
 * Accessibility (#126): one live region stays mounted for the whole run, so
 * the "stopped" and "complete" messages are announced when they appear.
 * Focus follows the buttons a prompt swaps in and out (Stop → Resume,
 * Resume → Pause, 100% → OK), but the window never takes focus when it
 * starts by itself.
 */

export function DefragPanel({ defrag, dispatch }: { defrag: Defrag; dispatch: (a: DefragAction) => void }) {
  const [legend, setLegend] = useState(false);
  const pct = progress(defrag.disk);
  const { status } = defrag;
  const prompt = status === "stopped" || status === "done";

  // Resume in the stopped prompt removes the focused button: hand focus to
  // Pause, which takes its place.  Only on that change, never on the first
  // start (the window must not steal focus from an idle page).
  const pauseRef = useRef<HTMLButtonElement>(null);
  const previous = useRef(status);
  useEffect(() => {
    if (previous.current === "stopped" && status === "running") pauseRef.current?.focus();
    previous.current = status;
  }, [status]);

  return (
    <section aria-label={t.defragTitle} data-testid="defrag-panel" data-status={status} className="w-full">
      <Card className="flex flex-col gap-3">
        <div className="flex items-baseline justify-between gap-3">
          <h2 className="text-sm font-semibold">{t.defragTitle}</h2>
          {!prompt && (
            <span className="text-xs whitespace-nowrap text-muted tabular-nums" data-testid="defrag-progress">
              {status === "paused" ? `${t.paused} · ` : ""}
              {t.defragProgress(pct)}
            </span>
          )}
        </div>

        {/*
          The live region: always mounted and empty while running, so the
          message is a change a screen reader announces.  In a prompt it is
          also the visible text (read once).
        */}
        <p role="status" className={prompt ? "text-sm" : "sr-only"}>
          {status === "stopped" ? t.defragStopped : status === "done" ? t.defragDone : ""}
        </p>

        {/* Keys: the prompt's buttons must be new elements, or autoFocus does not run. */}
        {prompt ? (
          <Fragment key="prompt">
            <div className="flex flex-wrap justify-end gap-2">
              {status === "stopped" ? (
                <>
                  <Button variant="primary" autoFocus onClick={() => dispatch({ type: "resume" })}>
                    {t.resume}
                  </Button>
                  <Button onClick={() => dispatch({ type: "exit" })}>{t.defragExit}</Button>
                </>
              ) : (
                <Button variant="primary" autoFocus onClick={() => dispatch({ type: "ok" })}>
                  {t.defragOk}
                </Button>
              )}
            </div>
          </Fragment>
        ) : (
          <Fragment key="progress">
            <div
              role="progressbar"
              aria-label={t.defragTitle}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={pct}
              className="h-2.5 overflow-hidden rounded-full bg-line"
            >
              <div
                className="h-full rounded-full bg-accent transition-[width] duration-300"
                style={{ width: `${pct}%` }}
              />
            </div>
            <div className="grid grid-cols-3 gap-2">
              <Button onClick={() => dispatch({ type: "stop" })}>{t.defragStop}</Button>
              <Button ref={pauseRef} onClick={() => dispatch({ type: status === "paused" ? "resume" : "pause" })}>
                {status === "paused" ? t.resume : t.pause}
              </Button>
              <Button onClick={() => setLegend((v) => !v)} aria-expanded={legend}>
                {t.defragLegend}
              </Button>
            </div>
          </Fragment>
        )}

        {/* Hidden under a prompt, which has no Legend button; it comes back after Resume. */}
        {legend && !prompt && (
          <ul className="grid gap-x-4 gap-y-1.5 text-xs text-muted sm:grid-cols-2" aria-label={t.defragLegend}>
            {LEGEND.map((kind) => (
              <li key={kind} className="flex items-center gap-2">
                {/* A small stone, as drawn on the board. */}
                <span
                  aria-hidden="true"
                  className="grid size-3.5 shrink-0 place-items-center rounded-full shadow ring-1 ring-fg/30"
                  style={{ background: COLORS[kind] }}
                >
                  {kind === "unmovable" && <span className="size-1 rounded-full bg-[#111318]" />}
                </span>
                {t.defragKinds[kind]}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </section>
  );
}
