"""Probing candidate moves for the opponent's forced win, on one or more threads.

Both brains end their forced-win defence the same way: candidate replies,
best evaluation first, are each checked with a threat search for the
opponent, and the first one after which the opponent has no forced win
in the searched threat space is played.  That is a scoped negative, not a
proof of safety: a quiet reply outside the threat space can still win
(see ``docs/adr/0001-tactical-search-contracts.md``).  :func:`probe_in_order` runs that loop.

With ``threads`` > 1 the candidates are checked in parallel, each thread
on its own copy of the position (:meth:`SearchState.fork`).  The answer is
the one the serial loop would give from the same probe results: the
*first* scoped negative in evaluation order, not the first to finish, and
the first unproven one before it.  So more threads change the move only
through time: within the same deadline they probe more candidates (and a
probe finishing sooner or later can still change its own result).

Threads pay off on a free-threaded Python (``python3.14t``), where the
searches run truly in parallel.  With the GIL they take turns, so the
probes only interleave and ``threads`` > 1 brings no speed-up, just a
little overhead.
"""

import queue
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from enum import Enum, auto

from gomoku.models import Move, Stone

from gomoku_brain.pns import PNSStatus
from gomoku_brain.search_budget import SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState


class Verdict(Enum):
    """What a probe found out about the opponent's forced win."""

    SAFE = auto()  # none in the searched threat space (scoped, not a safety proof): play this candidate
    NO_WIN_IN_SCOPE = SAFE  # Keep the canonical name and value for existing callers.
    LOST = auto()  # the opponent has one: skip this candidate
    UNPROVEN = auto()  # the probe ran out of budget or was stopped: proves nothing

    @staticmethod
    def from_pns(status: PNSStatus) -> Verdict:
        """Map the opponent's search to a verdict for the defending move."""
        if status is PNSStatus.PROVED:
            return Verdict.LOST
        if status is PNSStatus.DISPROVED:
            return Verdict.NO_WIN_IN_SCOPE
        return Verdict.UNPROVEN


# ``probe(state, stop)`` runs on *state* with the candidate already played
# and returns its verdict.  It should give up (``UNPROVEN``) once *stop* is
# set; ``stop`` is ``None`` on the serial path.
Probe = Callable[[SearchState, threading.Event | None], Verdict]


class ProbeResult:
    """Outcome of :func:`probe_in_order`."""

    __slots__ = ("lost", "no_win_in_scope", "probed", "timed_out", "unproven")

    def __init__(self) -> None:
        self.lost: set[tuple[int, int]] = set()
        self.no_win_in_scope: Move | None = None
        self.unproven: Move | None = None  # first unproven candidate before it
        self.probed = 0  # candidates whose probe started
        self.timed_out = False  # the deadline stopped the loop

    @property
    def safe(self) -> Move | None:
        """Legacy name for the first scoped negative."""
        return self.no_win_in_scope

    @safe.setter
    def safe(self, move: Move | None) -> None:
        self.no_win_in_scope = move


def probe_in_order(
    state: SearchState,
    stone: Stone,
    candidates: Sequence[tuple[float, Move]],
    probe: Probe,
    deadline: float | SearchBudget,
    threads: int = 1,
) -> ProbeResult:
    """Probe *candidates* (``(score, move)``, best first) for *stone*.

    Each candidate is played on *state* for *stone* and handed to *probe*.
    Stops at the first ``NO_WIN_IN_SCOPE`` verdict, or when *deadline*
    (``time.monotonic()``) passes before a probe starts.  *state* is left
    as it was.  See the module docstring for ``threads``.
    """
    budget = deadline if isinstance(deadline, SearchBudget) else SearchBudget(deadline, time.monotonic)

    def checked_probe(after: SearchState, stop: threading.Event | None) -> Verdict:
        try:
            return probe(after, stop)
        except SearchTimeout:
            return Verdict.UNPROVEN

    if threads <= 1 or len(candidates) <= 1:
        return _serial(state, stone, candidates, checked_probe, budget)
    return _parallel(state, stone, candidates, checked_probe, budget, threads)


def _serial(
    state: SearchState,
    stone: Stone,
    candidates: Sequence[tuple[float, Move]],
    probe: Probe,
    budget: SearchBudget,
) -> ProbeResult:
    result = ProbeResult()
    for _score, move in candidates:
        if budget.expired():
            result.timed_out = True
            break
        result.probed += 1
        state.make(move.row, move.col, stone)
        try:
            verdict = probe(state, None)
        finally:
            state.unmake()
        if verdict is Verdict.LOST:
            result.lost.add((move.row, move.col))
        if verdict is Verdict.NO_WIN_IN_SCOPE:
            result.no_win_in_scope = move
            return result
        if verdict is Verdict.UNPROVEN and result.unproven is None:
            result.unproven = move
    result.timed_out = budget.expired()
    return result


def _parallel(
    state: SearchState,
    stone: Stone,
    candidates: Sequence[tuple[float, Move]],
    probe: Probe,
    budget: SearchBudget,
    threads: int,
) -> ProbeResult:
    workers = min(threads, len(candidates))
    # One private copy of the position per worker, handed out per probe.
    states: queue.SimpleQueue[SearchState] = queue.SimpleQueue()
    for _ in range(workers):
        states.put(state.fork())
    stop = threading.Event()

    def run(move: Move) -> Verdict | None:
        # None: not started (deadline passed, or an earlier candidate
        # was already preferred).
        if stop.is_set() or budget.expired():
            return None
        own = states.get()
        try:
            own.make(move.row, move.col, stone)
            try:
                return probe(own, stop)
            finally:
                own.unmake()
        finally:
            states.put(own)

    result = ProbeResult()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="probe") as pool:
        # The pool starts tasks in submission order, so earlier
        # (better-evaluated) candidates are always probed first.
        futures = [pool.submit(run, move) for _score, move in candidates]
        try:
            # Read verdicts in candidate order: a scoped negative counts
            # only once every better one has been ruled out, exactly as
            # in the serial loop.
            for future, (_score, move) in zip(futures, candidates, strict=True):
                verdict = future.result()
                if verdict is None:
                    # Later workers may already have completed a proof.
                    result.timed_out = not stop.is_set()
                    continue
                if verdict is Verdict.LOST:
                    result.lost.add((move.row, move.col))
                result.probed += 1
                if verdict is Verdict.NO_WIN_IN_SCOPE:
                    result.no_win_in_scope = move
                    break
                if verdict is Verdict.UNPROVEN and result.unproven is None:
                    result.unproven = move
        finally:
            # Later probes are no longer needed: cancel the queued ones and
            # tell the running ones to give up.
            stop.set()
            for future in futures:
                future.cancel()
    if result.no_win_in_scope is None:
        result.timed_out = budget.expired()
    return result
