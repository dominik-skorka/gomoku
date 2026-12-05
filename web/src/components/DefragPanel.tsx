import type { ButtonHTMLAttributes, ReactNode } from "react";
import { useState } from "react";
import { COLORS, type Defrag, type DefragAction, LEGEND, progress } from "../defrag/defrag";
import { t } from "../lib/i18n";

/*
 * The idle defragmenter's window (#120), styled after the Windows 95/98
 * utility with plain CSS: grey bevelled panel, navy title bar, block
 * progress bar.  No Microsoft assets.  It keeps its own look in light and
 * dark theme, as the original did.
 */

const FONT = { fontFamily: 'Tahoma, "Segoe UI", Verdana, sans-serif' };
/** Raised bevel: light top-left, dark bottom-right. */
const RAISED = "shadow-[inset_-1px_-1px_#0a0a0a,inset_1px_1px_#ffffff,inset_-2px_-2px_#808080,inset_2px_2px_#dfdfdf]";
/** Sunken bevel, for the progress bar. */
const SUNKEN = "shadow-[inset_-1px_-1px_#ffffff,inset_1px_1px_#808080,inset_-2px_-2px_#dfdfdf,inset_2px_2px_#0a0a0a]";

function W98Button({ className, ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      className={`min-w-[5.5rem] bg-[#c0c0c0] px-3 py-1 text-xs text-black ${RAISED} focus-visible:outline-1 focus-visible:outline-offset-[-5px] focus-visible:outline-dotted focus-visible:outline-black active:shadow-[inset_1px_1px_#0a0a0a,inset_-1px_-1px_#ffffff,inset_2px_2px_#808080,inset_-2px_-2px_#dfdfdf] ${className ?? ""}`}
      {...props}
    />
  );
}

function Row({ children }: { children: ReactNode }) {
  return <div className="flex flex-wrap justify-end gap-2">{children}</div>;
}

export function DefragPanel({ defrag, dispatch }: { defrag: Defrag; dispatch: (a: DefragAction) => void }) {
  const [legend, setLegend] = useState(false);
  const pct = progress(defrag.disk);
  const { status } = defrag;

  return (
    <section
      aria-label={t.defragTitle}
      data-testid="defrag-panel"
      data-status={status}
      className={`w-full bg-[#c0c0c0] p-[3px] text-black ${RAISED}`}
      style={FONT}
    >
      <div className="flex h-6 items-center bg-gradient-to-r from-[#000080] to-[#1084d0] px-1.5 text-xs font-bold text-white">
        {t.defragTitle}
      </div>
      <div className="flex flex-col gap-2 p-2 text-xs">
        {status === "stopped" || status === "done" ? (
          <>
            {/* Announced, and focus moves to the prompt's first button, as in a dialog. */}
            <p role="status">{status === "stopped" ? t.defragStopped : t.defragDone}</p>
            <Row>
              {status === "stopped" ? (
                <>
                  <W98Button autoFocus onClick={() => dispatch({ type: "resume" })}>
                    {t.resume}
                  </W98Button>
                  <W98Button onClick={() => dispatch({ type: "exit" })}>{t.defragExit}</W98Button>
                </>
              ) : (
                <W98Button autoFocus onClick={() => dispatch({ type: "ok" })}>
                  {t.defragOk}
                </W98Button>
              )}
            </Row>
          </>
        ) : (
          <>
            <div
              role="progressbar"
              aria-label={t.defragTitle}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={pct}
              className={`h-5 bg-white p-[3px] ${SUNKEN}`}
            >
              <div
                className="h-full bg-[repeating-linear-gradient(90deg,#000080_0_8px,transparent_8px_10px)]"
                style={{ width: `${pct}%` }}
              />
            </div>
            <div className="flex items-center justify-between gap-2">
              <span data-testid="defrag-progress">{t.defragProgress(pct)}</span>
              {status === "paused" && <span className="font-bold">{t.paused}</span>}
            </div>
            <Row>
              <W98Button onClick={() => dispatch({ type: "stop" })}>{t.defragStop}</W98Button>
              <W98Button onClick={() => dispatch({ type: status === "paused" ? "resume" : "pause" })}>
                {status === "paused" ? t.resume : t.pause}
              </W98Button>
              <W98Button onClick={() => setLegend((v) => !v)} aria-expanded={legend}>
                {t.defragLegend}
              </W98Button>
            </Row>
          </>
        )}
        {legend && (
          <ul className="grid gap-x-4 gap-y-1 sm:grid-cols-2" aria-label={t.defragLegend}>
            {LEGEND.map((kind) => (
              <li key={kind} className="flex items-center gap-2">
                <span
                  aria-hidden="true"
                  className="grid size-3.5 shrink-0 place-items-center border border-black"
                  style={{ background: COLORS[kind] }}
                >
                  {kind === "unmovable" && <span className="size-1.5 rounded-full bg-black" />}
                </span>
                {t.defragKinds[kind]}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
