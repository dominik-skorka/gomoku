import { clsx } from "clsx";
import { canPlayOn, type GameState, inProgress, modeOf } from "../game/state";
import { SPEEDS, type Speed } from "../game/useGame";
import { t } from "../lib/i18n";
import { WhiteFlagIcon } from "./icons";
import { Button } from "./ui";

export interface ControlsProps {
  state: GameState;
  canUndo: boolean;
  canHint: boolean;
  canResign: boolean;
  paused: boolean;
  speed: Speed;
  onNewGame: () => void;
  onUndo: () => void;
  onHint: () => void;
  onResign: () => void;
  onTogglePause: () => void;
  onStep: () => void;
  onSpeed: (s: Speed) => void;
  onSave: () => void;
  /** Also called while a game is being played, when loading is not possible, to say so. */
  onLoad: () => void;
  onPlayOn: () => void;
  /** About loading: why it is not possible now, or what is wrong with the file. */
  loadNote: string | null;
  /** Desktop side panel: "New game" on its own row. */
  wide?: boolean;
}

const unfinishedNote = (state: GameState) => (canPlayOn(state) ? t.loadedUnfinished : t.loadedViewOnly);

/**
 * The buttons under (phone) or beside (desktop) the board.  A game with a
 * human has New game / Undo / Hint / Resign; engine vs engine has New game /
 * Pause / Step plus a speed switch, a loaded game New game / Play on.  Save
 * and Load come below.
 */
export function Controls(p: ControlsProps) {
  const selfPlay = modeOf(p.state.settings) === "engine-engine";
  const playing = inProgress(p.state);
  const loaded = p.state.replay !== null;
  const note = p.loadNote ?? (loaded && p.state.outcome === null ? unfinishedNote(p.state) : null);
  return (
    <div className="flex w-full flex-col gap-2">
      <div className={clsx("grid gap-2", p.wide || loaded || !selfPlay ? "grid-cols-2" : "grid-cols-3")}>
        <Button
          variant="primary"
          className={p.wide || (loaded && !canPlayOn(p.state)) ? "col-span-2" : undefined}
          onClick={p.onNewGame}
          data-new-game=""
        >
          {t.newGame}
        </Button>
        {loaded ? (
          canPlayOn(p.state) && (
            <Button className={p.wide ? "col-span-2" : undefined} onClick={p.onPlayOn}>
              {t.playOn}
            </Button>
          )
        ) : selfPlay ? (
          <>
            <Button onClick={p.onTogglePause} disabled={!playing} aria-pressed={p.paused}>
              {p.paused ? t.resume : t.pause}
            </Button>
            <Button onClick={p.onStep} disabled={!playing || !p.paused}>
              {t.step}
            </Button>
          </>
        ) : (
          <>
            <Button onClick={p.onUndo} disabled={!p.canUndo}>
              {t.undo}
            </Button>
            <Button onClick={p.onHint} disabled={!p.canHint}>
              {t.hint}
            </Button>
            <Button
              className={p.wide ? "col-span-2" : "col-start-2 row-start-1"}
              onClick={p.onResign}
              disabled={!p.canResign}
            >
              <WhiteFlagIcon />
              {t.resign}
            </Button>
          </>
        )}
      </div>
      {selfPlay && !loaded && (
        <fieldset className="flex items-center gap-2">
          <legend className="sr-only">{t.speed}</legend>
          <span aria-hidden="true" className="text-sm text-muted">
            {t.speed}
          </span>
          <div className="grid flex-1 grid-cols-3 gap-1 rounded-xl border border-line p-1">
            {SPEEDS.map((s, i) => (
              <label
                key={s}
                className={clsx(
                  "cursor-pointer rounded-lg py-1.5 text-center text-xs font-semibold transition",
                  "has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-accent",
                  p.speed === s ? "bg-accent text-accent-fg" : "hover:bg-surface",
                )}
              >
                <input
                  type="radio"
                  name="speed"
                  className="sr-only"
                  checked={p.speed === s}
                  onChange={() => p.onSpeed(s)}
                />
                {t.speedLabels[i]}
              </label>
            ))}
          </div>
        </fieldset>
      )}
      <div className="grid grid-cols-2 gap-2">
        <Button className="px-2" onClick={p.onSave} disabled={!p.state.started || loaded}>
          {t.saveGame}
        </Button>
        {/* Not `disabled` during a game: a tap then says why it does not load. */}
        <Button
          className={clsx("px-2", playing && "cursor-not-allowed opacity-40")}
          onClick={p.onLoad}
          aria-disabled={playing}
        >
          {t.loadGame}
        </Button>
      </div>
      <p role="status" className={clsx("text-sm text-muted", note === null && "sr-only")}>
        {note}
      </p>
    </div>
  );
}
