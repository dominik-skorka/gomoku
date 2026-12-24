import { clsx } from "clsx";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { requestMove } from "./api/client";
import { Board, type PaintedStone } from "./components/Board";
import { Controls } from "./components/Controls";
import { DefragPanel } from "./components/DefragPanel";
import { LevelSettingsDialog } from "./components/LevelSettingsDialog";
import { MoveList } from "./components/MoveList";
import { FIRST, MoveNav } from "./components/MoveNav";
import { NewGameDialog } from "./components/NewGameDialog";
import { PlayerBar } from "./components/PlayerBar";
import { ResignDialog } from "./components/ResignDialog";
import { Button, Card } from "./components/ui";
import { COLORS, type DefragAction, kindAt } from "./defrag/defrag";
import { useDefrag, useIdle } from "./defrag/useDefrag";
import { levelById, serverOf } from "./game/levels";
import { readRecording, recordingName, toRecording } from "./game/recording";
import { BLACK, type Cell, WHITE } from "./game/rules";
import {
  canResign,
  canUndo,
  type GameSettings,
  inProgress,
  isHumanTurn,
  migrateSettings,
  replay,
  sideToMove,
} from "./game/state";
import { useGame } from "./game/useGame";
import { config } from "./lib/config";
import { downloadJson } from "./lib/download";
import { t } from "./lib/i18n";
import { loadProblemText, statusText } from "./lib/status";
import { useTheme } from "./lib/theme";

const SETTINGS_KEY = "gomoku.settings";

function loadSettings(): GameSettings {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    return migrateSettings(raw ? JSON.parse(raw) : null);
  } catch {
    // storage blocked or unreadable: fall back to defaults
    return migrateSettings(null);
  }
}

function ThemeIcon({ choice }: { choice: "system" | "light" | "dark" }) {
  const common = {
    className: "size-5",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 2,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
  };
  if (choice === "light")
    return (
      <svg viewBox="0 0 24 24" {...common} aria-hidden="true">
        <circle cx="12" cy="12" r="4" />
        <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
      </svg>
    );
  if (choice === "dark")
    return (
      <svg viewBox="0 0 24 24" {...common} aria-hidden="true">
        <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" />
      </svg>
    );
  return (
    <svg viewBox="0 0 24 24" {...common} aria-hidden="true">
      <rect x="3" y="4" width="18" height="12" rx="2" />
      <path d="M8 20h8M12 16v4" />
    </svg>
  );
}

function GearIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      className="size-5"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M4 7h10M18 7h2M4 17h4M12 17h8" />
      <circle cx="16" cy="7" r="2" />
      <circle cx="10" cy="17" r="2" />
    </svg>
  );
}

/** Focus the visible New game button (phone and desktop layouts each have one). */
function focusNewGame() {
  Array.from(document.querySelectorAll<HTMLElement>("[data-new-game]"))
    .find((el) => el.offsetParent !== null)
    ?.focus();
}

export function App() {
  const [initial] = useState(loadSettings);
  const {
    state,
    engine,
    play,
    newGame,
    load,
    playOn,
    changePlayers,
    undo,
    resign,
    retry,
    paused,
    togglePause,
    step,
    speed,
    setSpeed,
  } = useGame(initial);
  const [resignOpen, setResignOpen] = useState(false);
  // Position on view: null follows the game; a number shows the board after
  // that many moves without changing the game (D6: view only).
  const [viewPly, setViewPly] = useState<number | null>(null);
  const total = state.moves.length;
  const shownPly = viewPly === null ? total : Math.min(viewPly, total);
  const viewing = shownPly < total;
  const goTo = useCallback((ply: number) => setViewPly(ply >= total ? null : Math.max(0, ply)), [total]);
  const { choice, cycle } = useTheme();
  const [dialog, setDialog] = useState<"new" | "playOn" | null>(null);
  const dialogOpen = dialog !== null;
  // What New game offers: the last game started there, not one loaded since.
  const [chosen, setChosen] = useState(initial);
  const fileInput = useRef<HTMLInputElement>(null);
  const [loadNote, setLoadNote] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [hint, setHint] = useState<Cell | null>(null);
  const [hintLoading, setHintLoading] = useState(false);

  // Easter egg (#120): left idle on the start screen, the board becomes a
  // disk being defragmented.  An open dialog counts as activity; a new game
  // ends it for good.  It never touches the game state.
  const [defrag, dispatchDefrag] = useDefrag();
  useIdle(config.idleDefragSeconds * 1000, !state.started && defrag === null && !dialogOpen && !settingsOpen, () =>
    dispatchDefrag({ type: "start", size: state.settings.size }),
  );
  // Exit and OK remove the window with the focused button: hand focus to the
  // New game button.
  const defragAction = useCallback(
    (action: DefragAction) => {
      dispatchDefrag(action);
      if (action.type === "exit" || action.type === "ok") focusNewGame();
    },
    [dispatchDefrag],
  );
  const paint = useMemo<PaintedStone[] | null>(() => {
    if (!defrag) return null;
    return defrag.disk.cells.map((_, i) => {
      const kind = kindAt(defrag.disk, i);
      return { fill: COLORS[kind], kind, mark: kind === "unmovable" };
    });
  }, [defrag]);

  const humanTurn = isHumanTurn(state);
  const side = sideToMove(state);
  const shownGrid = useMemo(
    () => (viewing ? replay(state.settings, state.moves.slice(0, shownPly)) : state.grid),
    [viewing, state.settings, state.moves, shownPly, state.grid],
  );
  const last = state.moves[shownPly - 1] ?? null;
  // A loaded game keeps its result for the last move.
  const barState = state.replay !== null && viewing ? { ...state, outcome: null } : state;
  const bar = { state: barState, engine, onRetry: retry, onChangePlayers: () => setDialog("playOn") };
  const winLine = !viewing && state.outcome?.kind === "win" ? state.outcome.line : null;

  // A new game (or going on with a loaded one) returns to the live position;
  // a loaded game opens at its first move.
  const loaded = state.replay !== null;
  // Set while rendering, not in an effect: that would first show (and read
  // out) the end of a loaded game.
  const [viewedGame, setViewedGame] = useState(state.gameId);
  if (viewedGame !== state.gameId) {
    setViewedGame(state.gameId);
    setViewPly(loaded ? FIRST : null);
  }
  // Playing on removes the button that opened its dialog, so the closed dialog
  // cannot give the focus back.
  const playedOn = useRef(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: once the game goes on
  useEffect(() => {
    if (playedOn.current) focusNewGame();
    playedOn.current = false;
  }, [state.gameId]);
  // What was said about loading holds until a game starts, ends or is loaded.
  const playing = inProgress(state);
  // biome-ignore lint/correctness/useExhaustiveDependencies: reset on these changes only
  useEffect(() => {
    setLoadNote(null);
  }, [state.gameId, playing]);
  // Undo is offered only on the live position (from several moves back it is
  // unclear where it leads), and it always returns there: a view position
  // left behind would come back as the game catches up with it (#130).
  const undoLive = useCallback(() => {
    setViewPly(null);
    undo();
  }, [undo]);

  // Home / ← / → / End anywhere but on the board (whose arrows move its cursor)
  // or in a dialog.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
      const target = e.target as Element | null;
      if (target?.closest("[role=application], dialog, input, textarea, select")) return;
      const to = { Home: FIRST, ArrowLeft: shownPly - 1, ArrowRight: shownPly + 1, End: total }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      goTo(to);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [shownPly, total, goTo]);

  // A hint is only valid for the position it was asked for.
  // biome-ignore lint/correctness/useExhaustiveDependencies: reset whenever the position changes
  useEffect(() => {
    setHint(null);
  }, [state.moves.length, state.gameId]);

  const startGame = useCallback(
    (settings: GameSettings) => {
      try {
        localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
      } catch {
        // storage blocked: settings last for this page only
      }
      dispatchDefrag({ type: "exit" });
      setChosen(settings);
      newGame(settings);
      setDialog(null);
    },
    [newGame, dispatchDefrag],
  );

  const loadFile = useCallback(
    async (file: File) => {
      const read = await readRecording(file);
      if ("problem" in read) {
        setLoadNote(loadProblemText(read.problem));
        return;
      }
      setLoadNote(null);
      dispatchDefrag({ type: "exit" });
      load(read.game);
    },
    [load, dispatchDefrag],
  );

  const askHint = useCallback(async () => {
    setHintLoading(true);
    try {
      const preset = levelById(config.defaultLevel);
      const move = await requestMove({
        apiBase: serverOf(preset).base,
        grid: state.grid,
        sideToMove: side,
        brain: preset.brain,
        overrides: preset.overrides,
      });
      setHint(move.cell);
    } catch {
      // A failed hint is not worth an error banner.
    } finally {
      setHintLoading(false);
    }
  }, [state.grid, side]);

  const controls = {
    state,
    canUndo: canUndo(state) && !viewing,
    canHint: humanTurn && !hintLoading && !viewing,
    canResign: canResign(state),
    paused,
    speed,
    onNewGame: () => setDialog("new"),
    onUndo: undoLive,
    onHint: askHint,
    onResign: () => setResignOpen(true),
    onTogglePause: togglePause,
    onStep: step,
    onSpeed: setSpeed,
    onSave: () => downloadJson(recordingName(state.startedAt), toRecording(state)),
    onLoad: () => (playing ? setLoadNote(t.loadBusy) : fileInput.current?.click()),
    onPlayOn: () => setDialog("playOn"),
    loadNote,
  };
  const themeLabel = { system: t.themeSystem, light: t.themeLight, dark: t.themeDark }[choice];

  return (
    <div className="flex min-h-dvh flex-col pb-[env(safe-area-inset-bottom)]">
      <header className="mx-auto flex w-full max-w-6xl items-center justify-between px-4 pt-4 sm:pt-6">
        <div className="flex items-baseline gap-3">
          <h1 className="text-2xl font-extrabold tracking-tight">Gomoku</h1>
          <span className="hidden text-sm text-muted sm:inline">{t.tagline}</span>
        </div>
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            icon
            onClick={() => setSettingsOpen(true)}
            title={t.levelSettings}
            aria-label={t.levelSettings}
          >
            <GearIcon />
          </Button>
          <Button
            variant="ghost"
            icon
            onClick={cycle}
            title={`${t.theme}: ${themeLabel}`}
            aria-label={`${t.theme}: ${themeLabel}`}
          >
            <ThemeIcon choice={choice} />
          </Button>
        </div>
      </header>

      <main className="mx-auto grid w-full max-w-6xl flex-1 gap-4 px-4 py-4 sm:gap-6 sm:py-6 lg:grid-cols-[minmax(0,1fr)_20rem] lg:items-start">
        <section className="flex min-w-0 flex-col items-center gap-3">
          {/* What happens next, for screen readers; the player bars show it visually. */}
          <p className="sr-only" aria-live="polite" data-testid="game-status">
            {statusText(barState, engine)}
          </p>
          {/* Chess-style: White's bar above the board, Black's below, each with its clock. */}
          <div className="flex w-full max-w-[min(100%,calc(100dvh-17rem))] flex-col gap-2 lg:max-w-[min(100%,calc(100dvh-19rem))]">
            <PlayerBar {...bar} player={WHITE} />
            <div className="relative aspect-square w-full rounded-[1.25rem] shadow-[var(--shadow)]">
              <Board
                // A loaded board can be smaller than the last: do not keep a cursor outside it.
                key={shownGrid.length}
                grid={shownGrid}
                turn={humanTurn && !viewing ? side : null}
                last={last}
                winLine={winLine}
                hint={viewing ? null : hint}
                onPlay={play}
                paint={paint}
              />
            </div>
            {defrag ? <DefragPanel defrag={defrag} dispatch={defragAction} /> : <PlayerBar {...bar} player={BLACK} />}
          </div>
          {/* Phone/tablet: navigation right under the board; desktop: above the move list. */}
          <div className="w-full lg:hidden">
            <MoveNav ply={shownPly} total={total} onGo={goTo} />
          </div>
          <div className="w-full lg:hidden">
            <Controls {...controls} />
          </div>
        </section>

        <aside className="flex flex-col gap-4">
          <Card className="hidden flex-col gap-4 lg:flex">
            <Controls {...controls} wide />
          </Card>
          {/* Phones: the card holds only the move list, so hide it while empty. */}
          <Card className={clsx("flex-col gap-3", total > 0 ? "flex" : "hidden lg:flex")}>
            <div className="hidden lg:block">
              <MoveNav ply={shownPly} total={total} onGo={goTo} />
            </div>
            <MoveList moves={state.moves} viewPly={shownPly} onGo={goTo} />
          </Card>
        </aside>
      </main>

      <footer className="mx-auto w-full max-w-6xl px-4 pb-4 text-xs text-muted">
        {t.version} {__APP_VERSION__} ({__GIT_SHA__})
      </footer>

      <ResignDialog
        open={resignOpen}
        onResign={() => {
          resign();
          setResignOpen(false);
        }}
        onClose={() => setResignOpen(false)}
      />

      <LevelSettingsDialog open={settingsOpen} onClose={() => setSettingsOpen(false)} />

      <NewGameDialog
        open={dialogOpen}
        playOn={dialog === "playOn"}
        filePlayers={{
          black: state.replay?.black ?? state.settings.black.file?.source,
          white: state.replay?.white ?? state.settings.white.file?.source,
        }}
        initial={dialog === "playOn" ? state.settings : chosen}
        onStart={(settings) => {
          if (dialog !== "playOn") return startGame(settings);
          playedOn.current = true;
          (loaded ? playOn : changePlayers)(settings.black, settings.white);
          setDialog(null);
        }}
        onClose={() => setDialog(null)}
      />

      <input
        ref={fileInput}
        type="file"
        accept=".json,application/json"
        hidden
        data-testid="game-file"
        onChange={(e) => {
          const file = e.target.files?.[0];
          // Cleared, so choosing the same file again counts as a change.
          e.target.value = "";
          if (file) void loadFile(file);
        }}
      />
    </div>
  );
}
