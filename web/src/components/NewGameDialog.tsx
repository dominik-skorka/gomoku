import { clsx } from "clsx";
import { useEffect, useRef, useState } from "react";
import { checkEngine, type Fit, type SettingValue } from "../game/fit";
import { type Level, levelById, levelText, serverOf, useLevels } from "../game/levels";
import { BLACK, type Player, WHITE } from "../game/rules";
import type { GameSettings, PlayerKind, RecordedPlayer, SideSettings } from "../game/state";
import { apiServers } from "../lib/config";
import { t } from "../lib/i18n";
import { Button, StoneIcon } from "./ui";

const SIZES = [13, 15, 19] as const;

interface Props {
  open: boolean;
  /** Choose who goes on with a loaded game: its board stays as it is. */
  playOn?: boolean;
  /** The players of the loaded game: with `playOn`, its engines are offered as the file has them. */
  filePlayers?: { readonly black?: RecordedPlayer; readonly white?: RecordedPlayer };
  initial: GameSettings;
  onStart: (settings: GameSettings) => void;
  onClose: () => void;
}

const option = (active: boolean) =>
  clsx(
    "flex cursor-pointer items-center gap-3 rounded-xl border px-3 py-2.5 text-left transition",
    "has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent",
    active ? "border-accent bg-accent/10 ring-1 ring-accent" : "border-line hover:bg-surface",
  );

/** What tells a level apart besides its name: its think time or, if unknown, its engine. */
function levelHint(level: Level): string {
  if (level.typicalSeconds !== undefined) return t.seconds(level.typicalSeconds);
  return apiServers().length > 1 ? `${level.brain} (${serverOf(level).label})` : level.brain;
}

interface FileCheck {
  readonly player: RecordedPlayer;
  /** Null while the servers are asked. */
  readonly fit: Fit | null;
  readonly retry: () => void;
}

/** Asks the servers, while the dialog is open, whether an engine of the file can play on. */
function useFileCheck(open: boolean, player: RecordedPlayer | undefined): FileCheck | null {
  const engine = open && player?.kind === "engine" ? player : null;
  const [fit, setFit] = useState<Fit | null>(null);
  const [attempt, setAttempt] = useState(0);
  // biome-ignore lint/correctness/useExhaustiveDependencies: `attempt` asks again
  useEffect(() => {
    setFit(null);
    if (!engine) return;
    const controller = new AbortController();
    void checkEngine(engine, controller.signal).then((f) => {
      if (!controller.signal.aborted) setFit(f);
    });
    return () => controller.abort();
  }, [engine, attempt]);
  return engine && { player: engine, fit, retry: () => setAttempt((n) => n + 1) };
}

/** The player to start with, or null while there is none: nothing is chosen for the user silently. */
function resolved(value: SideSettings, file: FileCheck | null): SideSettings | null {
  const { kind, preset } = value;
  if (kind === "human" || preset !== "" || !file) return { kind, preset };
  return file.fit?.kind === "fits" ? { kind, preset, file: file.fit.engine } : null;
}

/** How many settings a note lists: a file can hold any number. */
const MAX_LISTED = 6;
const shown = (value: unknown) => {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > 40 ? `${text.slice(0, 40)}…` : text;
};

function listed<T extends SettingValue>(
  settings: readonly T[],
  text = ({ path, value }: T) => `${path}: ${shown(value)}`,
) {
  const items = settings.slice(0, MAX_LISTED).map((s) => (s.value === undefined ? s.path : text(s)));
  const more = settings.length - items.length;
  return items.join(", ") + (more > 0 ? ` ${t.andMore(more)}` : "");
}

/** What the player should know about the engine of the file; empty if it plays just as it did. */
function fitNotes({ player, fit }: FileCheck): string[] {
  switch (fit?.kind) {
    case undefined:
      return [t.fileChecking];
    case "gone":
      return [t.fileGone(`${shown(player.provider)} (${shown(player.engine?.name)})`)];
    case "incomplete":
      return [t.fileIncomplete];
    case "unchecked":
      return [t.fileUnchecked];
    case "refused":
      return [fit.settings.length > 0 ? t.fileRefused(listed(fit.settings)) : t.fileRefusedAll];
    case "fits":
      return [
        ...(fit.changed ? [t.fileChanged] : []),
        ...(fit.added.length > 0 ? [t.fileAdded(listed(fit.added))] : []),
        ...(fit.limited.length > 0
          ? [t.fileLimited(listed(fit.limited, (s) => `${s.path}: ${t.insteadOf(shown(s.value), shown(s.instead))}`))]
          : []),
      ];
  }
}

/** One colour: human or engine, and the engine's difficulty. */
function SidePicker({
  player,
  value,
  file,
  onChange,
}: {
  player: Player;
  value: SideSettings;
  /** The engine that played this colour in the loaded game. */
  file: FileCheck | null;
  onChange: (v: SideSettings) => void;
}) {
  const name = player === BLACK ? "black" : "white";
  const levels = useLevels();
  const list = useRef<HTMLSelectElement>(null);
  // The default level if the chosen one no longer exists.
  const chosen = levelById(value.preset);
  const asInFile = file !== null && value.preset === "";
  const usable = file?.fit === null || file?.fit?.kind === "fits";
  const notes = asInFile ? fitNotes(file) : [];
  return (
    <fieldset className="flex min-w-0 flex-col gap-2 rounded-2xl border border-line p-3">
      <legend className="flex items-center gap-2 px-1 text-sm font-semibold">
        <StoneIcon stone={player} />
        {player === BLACK ? t.black : t.white}
        {player === BLACK && <span className="font-normal text-muted">· {t.blackFirst}</span>}
      </legend>
      <div className="grid grid-cols-2 gap-2">
        {(["human", "engine"] as PlayerKind[]).map((kind) => (
          <label key={kind} className={clsx(option(value.kind === kind), "justify-center py-2")}>
            <input
              type="radio"
              name={`${name}-kind`}
              className="sr-only"
              checked={value.kind === kind}
              onChange={() => onChange({ ...value, kind })}
            />
            <span className="font-semibold">{kind === "human" ? t.human : t.engineKind}</span>
          </label>
        ))}
      </div>
      {value.kind === "engine" && (
        // A list stays one line high however many levels the player adds.
        <div className="flex items-center gap-3 px-1">
          <label htmlFor={`${name}-level`} className="text-sm font-semibold text-muted">
            {t.difficulty}
          </label>
          <select
            ref={list}
            id={`${name}-level`}
            // 16 px text: Safari on iPhone zooms the page into a smaller field.
            className="h-11 min-w-0 flex-1 truncate rounded-xl border border-line bg-surface-strong px-3 text-base font-semibold"
            aria-describedby={notes.length > 0 ? `${name}-file` : undefined}
            value={asInFile ? "" : chosen.id}
            title={asInFile ? undefined : levelText(chosen).description}
            onChange={(e) => onChange({ ...value, preset: e.target.value })}
          >
            {file && (
              <option value="" disabled={!usable && file.fit?.kind !== "unchecked"}>
                {usable ? `${t.asInFile} · ${file.player.level ?? file.player.provider}` : t.chooseLevel}
              </option>
            )}
            {levels.map((l) => (
              <option key={l.id} value={l.id}>
                {`${levelText(l).label} · ${levelHint(l)}`}
              </option>
            ))}
          </select>
        </div>
      )}
      {value.kind === "engine" && file && (
        // Always there, so that a screen reader reads what appears in it; empty, it takes no room.
        <div id={`${name}-file`} role="status" className="flex flex-col gap-1 px-1 text-sm text-muted empty:-mt-2">
          {notes.map((note) => (
            <p key={note} className="break-words">
              {note}
            </p>
          ))}
          {asInFile && file.fit?.kind === "unchecked" && (
            <Button
              className="h-9 self-start"
              onClick={() => {
                // This button goes while the servers are asked.
                list.current?.focus();
                file.retry();
              }}
            >
              {t.retry}
            </Button>
          )}
        </div>
      )}
    </fieldset>
  );
}

/** Native <dialog>: focus trap, Esc and backdrop for free, works on every mobile browser. */
export function NewGameDialog({ open, playOn = false, filePlayers, initial, onStart, onClose }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const [settings, setSettings] = useState(initial);
  const blackFile = useFileCheck(open && playOn, filePlayers?.black);
  const whiteFile = useFileCheck(open && playOn, filePlayers?.white);
  const black = resolved(settings.black, blackFile);
  const white = resolved(settings.white, whiteFile);

  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      setSettings(initial);
      d.showModal();
    } else if (!open && d.open) d.close();
  }, [open, initial]);

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onClick={(e) => e.target === ref.current && onClose()}
      onKeyDown={(e) => e.key === "Escape" && onClose()}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[min(100vw-2rem,30rem)] rounded-3xl border border-line bg-surface-strong p-0 text-fg shadow-2xl"
    >
      <form
        method="dialog"
        className="flex flex-col gap-4 p-5 sm:p-6"
        onSubmit={(e) => {
          e.preventDefault();
          if (black && white) onStart({ ...settings, black, white });
        }}
      >
        <h2 className="text-xl font-bold tracking-tight">{playOn ? t.playOn : t.newGame}</h2>

        <div className="flex flex-col gap-3">
          <span className="text-sm font-semibold text-muted">{t.players}</span>
          <SidePicker
            player={BLACK}
            value={settings.black}
            file={blackFile}
            onChange={(black) => setSettings((s) => ({ ...s, black }))}
          />
          <SidePicker
            player={WHITE}
            value={settings.white}
            file={whiteFile}
            onChange={(white) => setSettings((s) => ({ ...s, white }))}
          />
        </div>

        {!playOn && (
          <fieldset>
            <legend className="mb-2 text-sm font-semibold text-muted">{t.boardSize}</legend>
            <div className="grid grid-cols-3 gap-2">
              {SIZES.map((n) => (
                <label key={n} className={clsx(option(settings.size === n), "justify-center")}>
                  <input
                    type="radio"
                    name="size"
                    className="sr-only"
                    checked={settings.size === n}
                    onChange={() => setSettings((s) => ({ ...s, size: n }))}
                  />
                  <span className="font-semibold tabular-nums">
                    {n}×{n}
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
        )}

        <div className="flex justify-end gap-2 pt-1">
          <Button variant="ghost" onClick={onClose}>
            {t.cancel}
          </Button>
          <Button variant="primary" type="submit" autoFocus disabled={!black || !white}>
            {t.start}
          </Button>
        </div>
      </form>
    </dialog>
  );
}
