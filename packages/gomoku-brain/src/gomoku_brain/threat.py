"""Threat-based brain — VCF (Victory by Continuous Fours) and VCT (Victory by Continuous Threats).

VCF searches only four-threats (forcing single-cell responses), enabling very
deep searches.  VCT extends this to also consider live-three threats, where the
defender has more responses but a forced win can still be proven.

When neither finds a forced win the brain falls back to alpha-beta search.

The detection primitives live in :mod:`gomoku_brain.threat_detect`; the
recursive search workers live in :mod:`gomoku_brain.threat_search`.  Both
sets are re-exported below for backward compatibility — external callers
and tests still import them from this module.
"""

import threading
import time
from contextvars import ContextVar
from dataclasses import replace
from typing import Any, override

import logfire
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.settings import ThreatBrainSettings

from gomoku_brain.alphabeta import AlphaBetaBrain, _emergency_move
from gomoku_brain.alphabeta_ordering import ScoringTimeout, _scored_moves
from gomoku_brain.base import Brain
from gomoku_brain.brain_base import BrainSession, brain_session
from gomoku_brain.candidates import get_candidate_moves
from gomoku_brain.defence import compare_breakers
from gomoku_brain.evaluate import find_fork_cells
from gomoku_brain.pns import PNSStatus, PNSTrace, _attack_cells, pns_threat_status
from gomoku_brain.pns import pns_threat_search as pns_threat_search
from gomoku_brain.probe import Verdict, probe_in_order
from gomoku_brain.search_budget import UNLIMITED, SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_detect import (
    _count_distinct_three_cells,
    _find_four_threats,
    _find_four_threats_python,
    _find_three_threats,
    _find_three_threats_python,
    _find_winning_move,
    _has_any_four_threat,
    _line_cells,
    _scan_context,
    probe_immediate,
)
from gomoku_brain.threat_search import (
    BreakerTimeout,
    _state_is_win,
    _ThreatCache,
    _vcf,
    _vcf_state,
    _vct,
    _vct_defence_moves,
    _vct_defence_moves_state,
    _vct_state,
    classify_vcf_breakers,
)
from gomoku_brain.threat_space import ThreatSpace

# #210: smallest tested slice that allowed fallback on all interrupted development positions.
_FALLBACK_RESERVE = 0.1

__all__ = (
    "ThreatBrain",
    "_find_four_threats",
    "_find_four_threats_python",
    "_find_three_threats",
    "_find_three_threats_python",
    "_find_winning_move",
    "_line_cells",
    "_state_is_win",
    "_vcf",
    "_vcf_state",
    "_vct",
    "_vct_defence_moves",
    "_vct_defence_moves_state",
    "_vct_state",
    "classify_vcf_breakers",
    "probe_immediate",
)

# Per-side fraction of the configured PNS budget used for opponent-perspective
# probes inside :meth:`ThreatBrain._vct_aware_search`.  The original threat
# search has already consumed up to one full ``pns_time_s``; allowing each
# breaker probe a full second budget would let total wall time blow past the
# configured cap, so we halve both the node and time budgets for those probes.
_OPP_PNS_NODE_FRACTION = 0.5
_OPP_PNS_TIME_FRACTION = 0.5

# Radius used for candidate generation throughout the threat brain.
_CANDIDATE_RADIUS = 2


# ---------------------------------------------------------------------------
# ThreatBrain
# ---------------------------------------------------------------------------


# Bind one fresh trace around a single get_move call. Opponent probes never write it.
own_pns_trace: ContextVar[PNSTrace | None] = ContextVar("own_pns_trace", default=None)


class ThreatBrain(Brain[ThreatBrainSettings], name="threat"):
    """Player using VCF / VCT or PNS with alpha-beta fallback.

    *threat_search* selects the algorithm used after VCF:
    - ``"pns"`` (default): Proof-Number Search — proofs depend on the configured defender replies.
    - ``"vct"`` : depth-limited VCT — faster but weaker (expanded defence set).
    """

    def __init__(self, settings: ThreatBrainSettings | None = None, /, **overrides: Any) -> None:
        super().__init__(settings, **overrides)
        s = self.settings
        # Threat spaces of our own forced-win search and of the opponent's
        # (``[brains.threat.threats]``): ``own`` / ``opponent`` hold the
        # attacker's threats, ``defence`` the defender's replies in both,
        # ``forks`` the fork-cell rule.  See gomoku_brain.threat_space.
        threats = s.threats.model_dump()
        defence = threats.get("defence") or {}
        self.own_space = ThreatSpace(**{**(threats.get("own") or {}), **defence})
        self.opponent_space = ThreatSpace(**{**(threats.get("opponent") or {}), **defence})
        self.split_forks = bool((threats.get("forks") or {}).get("split", False))
        # ``fallback`` carries AlphaBetaBrain tuning (qs_vcf_depth, LMR,
        # null-move, time limit, ...) for the no-forced-win path —
        # without it the fallback ran with bare defaults while the
        # standalone [brains.alphabeta] alias was fully tuned.  Keys in
        # ``fallback`` win over the top-level ``depth``.  ``vcf_depth``
        # is deliberately not defaulted here: the threat brain has
        # its own VCF checks. An interrupted tactical stage is inconclusive,
        # so the reserve may also cover a bounded opponent VCF check.
        # Only the fallback keys actually given count (as before, when they
        # came as a partial dict), so an unset fallback depth stays ``depth``.
        fallback = s.fallback.model_dump(exclude_unset=True) if s.fallback is not None else {}
        self._fallback = AlphaBetaBrain(**{"depth": s.depth, **fallback})

    @override
    def choose_move(self, board: Board, stone: Stone, session: BrainSession) -> Move:
        limit = self.settings.time_limit_s
        parent = SearchBudget.start(limit, time.monotonic)
        tactics = replace(parent, deadline=parent.deadline - limit * _FALLBACK_RESERVE) if limit else parent
        diag = session.diag
        try:
            move = self._search_move(board, stone, session, tactics, parent)
        except SearchTimeout:
            move = None
        if move is not None:
            # Even at expiry, a completed tactical decision outranks unrestricted search.
            if diag is not None and tactics.expired():
                diag.notes.append(f"Tactical deadline: retained {diag.decision_path} {move}")
            return move

        interrupted = tactics.expired()
        if diag is not None and interrupted:
            diag.notes.append("Tactical deadline before a completed decision")
        if parent.expired():
            return _emergency_move(board, stone, session, "threat_timeout")
        if interrupted and self.settings.vcf_depth > 0:
            # Own PNS can exhaust tactics before the opponent VCF check.
            guard = parent.child(min(0.1, parent.remaining() / 2))
            defence = self._reserved_defence(board, stone, guard)
            if defence is not None:
                if diag is not None:
                    diag.notes.append("Reserved VCF defence: verified breaker")
                    diag.chosen_move = defence
                    diag.decision_path = "vcf_aware_search"
                return defence
        if diag is not None:
            diag.notes.append("Falling back to alpha-beta")
        try:
            move = self._fallback_move(board, stone, parent)
        except SearchTimeout:
            return _emergency_move(board, stone, session, "threat_fallback_timeout")
        if diag is not None:
            diag.chosen_move = move
            diag.decision_path = diag.decision_path or "alphabeta"
            if interrupted:
                diag.notes.append(f"Reserved fallback source: {diag.decision_path}")
                diag.decision_path = "threat_reserved_fallback"
        return move

    def _reserved_defence(self, board: Board, stone: Stone, budget: SearchBudget) -> Move | None:
        """Keep only a completed VCF defence within the fallback reserve."""
        depth = self.settings.vcf_depth
        cache: _ThreatCache = {}
        try:
            budget.checkpoint()
            if _vcf(board, stone.opponent(), depth, cache=cache, space=self.opponent_space, budget=budget) is None:
                return None
            budget.checkpoint()
            state = SearchState.from_board(board, stone)
            durable, breakers = classify_vcf_breakers(
                state,
                get_candidate_moves(state, radius=_CANDIDATE_RADIUS),
                stone,
                depth,
                cache=cache,
                space=self.opponent_space,
                budget=budget,
            )
        except BreakerTimeout as exc:
            return exc.defence
        except SearchTimeout:
            return None
        return next(iter(durable or breakers), None)

    def _fallback_move(self, board: Board, stone: Stone, budget: SearchBudget) -> Move:
        budget.checkpoint()
        with brain_session(self._fallback.name, stone=str(stone), **self._fallback.span_attributes()) as session:
            return self._fallback.choose_move(board, stone, session, parent_budget=budget)

    def _search_move(
        self,
        board: Board,
        stone: Stone,
        session: BrainSession,
        budget: SearchBudget,
        parent: SearchBudget | None = None,
    ) -> Move | None:
        from gomoku.diagnostics import ThreatInfo

        diag = session.diag
        opp = stone.opponent()

        # One mutable state per perspective for the whole decision —
        # every detection helper and search worker accepts a
        # ``SearchState``, so the Pydantic board is converted exactly
        # twice instead of once per detection call.  Two perspectives
        # because the VCF/VCT caches key on zobrist hashes that encode
        # the side to move.
        state = SearchState.from_board(board, stone)
        opp_state = SearchState.from_board(board, opp)

        # 0/1) Immediate win, else forced block of the opponent's win.
        # Runs before the diagnostics block so the shortcut paths skip
        # the four full pattern scans they don't need.
        probe_move, probe_tag = probe_immediate(state, stone)
        if probe_move is not None:
            if probe_tag == "instant_win":
                tag = "immediate_win"
                logfire.info("Immediate win: {move}", move=str(probe_move))
            else:
                tag = "block_immediate_win"
                logfire.info("Blocking opponent immediate win at: {move}", move=str(probe_move))
            if diag is not None:
                diag.decision_path = tag
                diag.chosen_move = probe_move
            return probe_move

        # Collect threat landscape for diagnostics on the search-bound
        # paths (VCF / PNS / VCT / fork / fallback).  The instant-win
        # and instant-block shortcuts above return without it.
        budget.checkpoint()
        if diag is not None:
            ctx = _scan_context(state)
            our_fours = _find_four_threats(state, stone, ctx)
            our_threes = _find_three_threats(state, stone, ctx)
            opp_fours = _find_four_threats(state, opp, ctx)
            opp_threes = _find_three_threats(state, opp, ctx)
            diag.our_threats = ThreatInfo(
                four_threats=len(our_fours),
                three_threats=len(our_threes),
            )
            diag.opp_threats = ThreatInfo(
                four_threats=len(opp_fours),
                three_threats=len(opp_threes),
            )

        # Single VCF transposition cache shared across this decision —
        # our VCF, opponent VCF, and breaker probes all visit
        # overlapping sub-positions; reusing proofs cuts redundant
        # deep search.
        vcf_cache: _ThreatCache = {}

        # 2) Try VCF — very fast, deep search
        move = _vcf_state(state, stone, self.settings.vcf_depth, cache=vcf_cache, space=self.own_space, budget=budget)
        if move is not None:
            logfire.info("VCF found winning move: {move}", move=str(move))
            if diag is not None:
                diag.decision_path = "vcf_win"
                diag.chosen_move = move
                diag.our_threats = diag.our_threats.model_copy(update={"vcf_result": "win"})
            return move

        if diag is not None:
            diag.notes.append(f"Own VCF: {self._vcf_miss(self.own_space)}")

        # 3) Try broader threat search (PNS or VCT)
        if self.settings.threat_search == "pns":
            trace = own_pns_trace.get()
            status, move = pns_threat_status(
                state,
                stone,
                max_nodes=self.settings.pns_nodes,
                max_time_s=self._own_pns_time(state, stone),
                budget=budget,
                space=self.own_space,
                trace=trace,
            )
            if trace is not None and budget.deadline != float("inf"):
                # Include board restoration and release of the search graph.
                trace.defence_seconds = budget.remaining()
            if diag is not None:
                diag.notes.append(f"Own PNS: {status.name}")
            if status is PNSStatus.PROVED and move is not None:
                logfire.info("PNS found winning move: {move}", move=str(move))
                if diag is not None:
                    diag.decision_path = "pns_win"
                    diag.chosen_move = move
                return move
        else:
            move = _vct(state, stone, self.settings.vct_depth, vcf_cache=vcf_cache, space=self.own_space, budget=budget)
            if move is not None:
                logfire.info("VCT found winning move: {move}", move=str(move))
                if diag is not None:
                    diag.decision_path = "vct_win"
                    diag.chosen_move = move
                    diag.our_threats = diag.our_threats.model_copy(update={"vct_result": "win"})
                return move

            if diag is not None:
                diag.notes.append(f"Own VCT: no win found through depth {self.settings.vct_depth}")

        # 4) Check if opponent has a VCF threat
        budget.checkpoint()
        opp_vcf = _vcf_state(
            opp_state, opp, self.settings.vcf_depth, cache=vcf_cache, space=self.opponent_space, budget=budget
        )
        if opp_vcf is not None:
            if diag is not None:
                diag.opp_threats = diag.opp_threats.model_copy(update={"vcf_result": "win"})
                diag.notes.append(f"Opponent has VCF at {opp_vcf}")
            result = self._vcf_aware_search(
                board, state, stone, opp_vcf, vcf_cache, budget, notes=diag.notes if diag is not None else None
            )
            if diag is not None:
                diag.decision_path = diag.decision_path or "vcf_aware_search"
                diag.chosen_move = result
            return result

        if diag is not None:
            diag.notes.append(f"Opponent VCF: {self._vcf_miss(self.opponent_space)}")

        # 5) Check if opponent has a VCT / PNS threat
        opp_vct_move = self._check_opponent_vct(board, state, opp_state, stone, vcf_cache, session, budget, parent)
        if opp_vct_move is not None:
            if diag is not None:
                diag.decision_path = "vct_aware_search"
                diag.chosen_move = opp_vct_move
            return opp_vct_move

        # 6) Check for opponent fork points (converging threat lines)
        budget.checkpoint()
        forks = find_fork_cells(state, opp, split=self.split_forks)
        fork_move = self._block_fork(state, stone, budget, forks)
        if fork_move is not None:
            if self.settings.defence_policy == "constrained" and not budget.expired():
                try:
                    fork_move = self._rank_fork(
                        board, state, stone, forks, fork_move, budget.child(self.settings.pns_time_s), session
                    )
                except SearchTimeout:
                    # An unfinished alternative cannot displace the completed block.
                    if diag is not None:
                        diag.notes.append("Fork ranking interrupted: retained block")
            if diag is not None:
                diag.decision_path = "block_fork"
                diag.chosen_move = fork_move
            return fork_move

        # No tactical decision. The caller still owns all remaining parent time.
        return None

    def _own_pns_time(self, state: SearchState, stone: Stone) -> float:
        """Reserve defensive time under combined pressure, unless we have multiple forcing pairs."""
        limit = self.settings.pns_time_s
        total = self.settings.time_limit_s
        space = self.opponent_space
        if not total or not (space.fours and space.threes):
            return limit
        opp = stone.opponent()
        ctx = _scan_context(state)
        if not _has_any_four_threat(state, opp, ctx, space.split_fours):
            return limit
        if _count_distinct_three_cells(state, opp, 2, ctx, space.split_threes) < 2:
            return limit
        if self.own_space.fours:
            # Playing either end of the same line can yield the same pair
            # in reverse order. Count that as a single forcing option.
            pairs = set()
            for attack, block in _find_four_threats(state, stone, ctx, self.own_space.split_fours):
                if block is None:
                    return limit
                pairs.add(frozenset(((attack.row, attack.col), (block.row, block.col))))
                if len(pairs) > 1:
                    return limit
        return min(limit, total * 0.4)

    def _vcf_miss(self, space: ThreatSpace) -> str:
        """VCF skips the search entirely when the attacker cannot use fours."""
        return f"no win found through depth {self.settings.vcf_depth}" if space.fours else "disabled"

    # -- Opponent VCT detection ---------------------------------------------

    def _check_opponent_vct(
        self,
        board: Board,
        state: SearchState,
        opp_state: SearchState,
        stone: Stone,
        vcf_cache: _ThreatCache,
        session: BrainSession,
        budget: SearchBudget,
        parent: SearchBudget | None = None,
    ) -> Move | None:
        """Check if the opponent has a forced VCT win and try to break it.

        Runs the same threat search (PNS or VCT) from the opponent's
        perspective.  If a forced win is found, restrict candidates to
        moves that break it and pick the best positionally.

        Gated by a cheap material heuristic: PNS/VCT only has a realistic
        chance of proving a combination win when the opponent already has
        enough tactical material on the board (≥ 1 dead-four, since any
        single forcing sequence starts there, or ≥ 2 live-threes, since
        a double-three is a known fork seed).  When neither is present we
        skip the full search — this is the dominant case in quiet
        positions and each PNS call costs up to ``pns_time_s`` seconds.

        The earlier ``_vcf_state`` check in :meth:`get_move` has already
        ruled out unblockable fours, so any four-threat seen here is a
        dead-four.
        """
        opp = stone.opponent()

        # Cheap predicates short-circuit on the first hit — building full
        # threat lists just to ask "any?" / "≥ 2?" used to dominate the
        # quiet-position cost of every threat-brain ``get_move``.
        ctx = _scan_context(state)
        space = self.opponent_space
        has_four = space.fours and _has_any_four_threat(state, opp, ctx, space.split_fours)
        threes = _count_distinct_three_cells(state, opp, 2, ctx, space.split_threes) if space.threes else 0
        diag = session.diag
        if not has_four and threes < 2:
            if diag is not None:
                diag.notes.append(f"Opponent {self.settings.threat_search.upper()}: skipped")
            return None

        if self.settings.threat_search == "pns":
            status, opp_threat = pns_threat_status(
                opp_state,
                opp,
                max_nodes=self.settings.pns_nodes,
                max_time_s=self.settings.pns_time_s,
                budget=budget,
                space=self.opponent_space,
            )
            if diag is not None:
                diag.notes.append(f"Opponent PNS: {status.name}")
            # Only a positive result triggers defence. An unfinished search
            # continues to the same fork/fallback policy as a scoped miss.
            if status is not PNSStatus.PROVED:
                return None
        else:
            opp_threat = _vct(
                opp_state, opp, self.settings.vct_depth, vcf_cache=vcf_cache, space=self.opponent_space, budget=budget
            )

            if diag is not None:
                result = "win" if opp_threat is not None else "no win found"
                diag.notes.append(f"Opponent VCT: {result} through depth {self.settings.vct_depth}")
        if opp_threat is None:
            return None

        logfire.info(
            "Opponent threat found in {search} at {move}",
            search=self.settings.threat_search,
            move=str(opp_threat),
        )
        return self._vct_aware_search(
            board, state, stone, opp_threat, vcf_cache, budget, parent, notes=diag.notes if diag is not None else None
        )

    def _vct_aware_search(
        self,
        board: Board,
        state: SearchState,
        stone: Stone,
        opp_threat_move: Move,
        vcf_cache: _ThreatCache,
        budget: SearchBudget = UNLIMITED,
        parent: SearchBudget | None = None,
        *,
        notes: list[str] | None = None,
    ) -> Move:
        """Pick the best move when the opponent has a VCT/PNS forced win.

        Finite PNS first screens attack squares. Within each phase, use
        the first scoped negative in static order. With no scoped negative,
        prefer an unproven reply to blocking the initial attack square.
        """
        candidates = get_candidate_moves(state, radius=_CANDIDATE_RADIUS)
        try:
            scored = _scored_moves(state, candidates, stone, budget)
        except SearchTimeout:
            if notes is not None:
                notes.append("VCT ranking interrupted: attack square")
            if board.is_valid_move(opp_threat_move):
                return opp_threat_move
            raise
        eligible: list[Move] = []
        scoped, unproven = self._probe_breakers(
            state, stone, scored, vcf_cache, "VCT-aware search", budget, notes=notes, screen=True, eligible=eligible
        )
        if scoped is not None:
            if notes is not None:
                notes.append("Breaker probe: no win in scope")
            return scoped
        if eligible and unproven is None and opp_threat_move not in eligible:
            # Even the attack square was refuted. Keep an untested alternative.
            unproven = eligible[0]
        if unproven is not None:
            if notes is not None:
                notes.append("Breaker probe: unproven candidate")
            if eligible and parent is not None and not parent.expired():
                # Keep the provisional reply first: search_defence returns
                # it if no complete iteration fits in the remaining time.
                moves = [unproven, *(m for m in eligible if m != unproven)]
                chosen = self._fallback.search_defence(
                    board, stone, moves[: self._fallback.settings.max_candidates], parent
                )
                if notes is not None:
                    notes.append(f"Reserved defence: {unproven} -> {chosen}")
                return chosen
            return unproven

        logfire.info(
            "No VCT breaker found, blocking opponent threat at: {move}",
            move=str(opp_threat_move),
        )
        if board.is_valid_move(opp_threat_move):
            if notes is not None:
                notes.append("VCT defence: attack square")
            return opp_threat_move
        return self._fallback_move(board, stone, budget)

    def _probe_breakers(
        self,
        state: SearchState,
        stone: Stone,
        scored: list[tuple[float, Move]],
        vcf_cache: _ThreatCache,
        label: str,
        budget: SearchBudget | None = None,
        *,
        screen: bool = False,
        eligible: list[Move] | None = None,
        notes: list[str] | None = None,
    ) -> tuple[Move | None, Move | None]:
        """Probe candidate replies, best evaluation first, for the opponent's forced win.

        Returns ``(scoped, unproven)``: the first candidate after which the
        opponent has no forced win in its threat space (VCF, then PNS or
        VCT; a scoped negative, not a safety proof), and
        the best candidate whose probe ran out of budget.  Either may be
        ``None``.  A probe that runs out of budget proves nothing, so the
        search keeps looking for a proven candidate instead of trusting
        it.

        A global wall-clock cap (``self.settings.pns_time_s``) bounds the whole
        loop, and each PNS probe gets at most half the configured budget
        and no more than the time remaining.  ``self.settings.probe_threads``
        probes candidates in parallel (see :mod:`gomoku_brain.probe`).
        """
        opp = stone.opponent()
        # Probe caches shared across candidates — the positions reached
        # after different first moves transpose heavily.  With several
        # probe threads they are shared between threads too (dict reads
        # and writes are thread-safe); a result one thread stores is
        # simply reused by the others.
        vct_probe_cache: _ThreatCache = {}
        parent = budget if budget is not None else SearchBudget(clock=time.monotonic)
        if self.settings.probe_threads > 1 and len(scored) > 1 and self.settings.time_limit_s:
            # Warm parallel PNS on 3.14t saw GC pauses up to 72 ms near
            # expiry (#140). Leave room for non-interruptible work and
            # worker shutdown without shortening an earlier stage cap.
            reserve = min(0.030, self.settings.time_limit_s * 0.1)
            parent = replace(parent, deadline=parent.deadline - reserve)
        stage = parent.child(self.settings.pns_time_s)
        if stage.expired():
            if notes is not None:
                notes.append(f"{label}: deadline before first probe")
            return None, None

        nodes = int(self.settings.pns_nodes * _OPP_PNS_NODE_FRACTION)

        def probe(
            after: SearchState, stop: threading.Event | None, *, worker: SearchBudget = stage, limit: int = nodes
        ) -> Verdict:
            worker = worker.with_stop(stop)
            # Fast VCF probe first.
            if (
                _vcf_state(
                    after, opp, self.settings.vcf_depth, cache=vcf_cache, space=self.opponent_space, budget=worker
                )
                is not None
            ):
                return Verdict.LOST
            worker.checkpoint()
            # Expensive threat probe — bounded by remaining global budget.
            if self.settings.threat_search == "pns":
                remaining = worker.remaining()
                status, _ = pns_threat_status(
                    after,
                    opp,
                    max_nodes=limit,
                    max_time_s=min(self.settings.pns_time_s * _OPP_PNS_TIME_FRACTION, remaining),
                    space=self.opponent_space,
                    budget=worker,
                    vcf_depth=self.settings.vcf_depth,
                    check_root_counterattacks=True,
                )
                return Verdict.from_pns(status)
            found = _vct_state(
                after,
                opp,
                self.settings.vct_depth,
                vct_cache=vct_probe_cache,
                budget=worker,
                vcf_cache=vcf_cache,
                space=self.opponent_space,
            )
            return Verdict.LOST if found is not None else Verdict.NO_WIN_IN_SCOPE

        # Screen opponent attack squares before one deep reply can consume
        # the entire stage. Keep unresolved replies eligible for deep probes.
        pending: set[tuple[int, int]] = set()
        if screen and self.settings.time_limit_s and self.settings.threat_search == "pns" and nodes > 2_000:
            quick = stage.child(stage.remaining() / 2)
            cells = set(_attack_cells(state, opp, _scan_context(state), self.opponent_space))
            lost = set()
            for _, move in scored:
                if quick.expired():
                    break
                if (move.row, move.col) not in cells:
                    continue
                state.make(move.row, move.col, stone)
                try:
                    verdict = probe(state, None, worker=quick, limit=2_000)
                except SearchTimeout:
                    break
                finally:
                    state.unmake()
                if verdict is Verdict.NO_WIN_IN_SCOPE:
                    if notes is not None:
                        notes.append(f"{label}: short probe found {move}")
                    return move, None
                if verdict is Verdict.LOST:
                    lost.add((move.row, move.col))
                else:
                    pending.add((move.row, move.col))
            scored = [(score, m) for score, m in scored if (m.row, m.col) not in lost]

        result = probe_in_order(state, stone, scored, probe, stage, self.settings.probe_threads)
        if notes is not None:
            notes.append(f"{label}: probed={result.probed}, timed_out={result.timed_out}")
        if result.timed_out:
            logfire.info("{label}: time budget exhausted after {n} candidates", label=label, n=result.probed)
        if result.no_win_in_scope is not None:
            logfire.info(
                "{label}: no win in {search} scope after {move} ({n} probes)",
                search=self.settings.threat_search,
                label=label,
                move=str(result.no_win_in_scope),
                n=result.probed,
            )
            return result.no_win_in_scope, result.unproven
        if eligible is not None and result.timed_out and self.settings.time_limit_s:
            # Screen losses were removed above. Also exclude deep losses.
            eligible.extend(m for _, m in scored if (m.row, m.col) not in result.lost)
        if result.unproven is not None:
            logfire.info("{label}: no scoped negative, best unproven {move}", label=label, move=str(result.unproven))
        # An interrupted worker can leave gaps in the completed probes.
        # Drop a short UNKNOWN only when its own deep probe established a loss.
        if result.unproven is None and pending:
            for _, move in scored:
                if (move.row, move.col) in pending and (move.row, move.col) not in result.lost:
                    return None, move
        return None, result.unproven

    # -- Fork detection -----------------------------------------------------

    def _rank_fork(
        self,
        board: Board,
        state: SearchState,
        stone: Stone,
        forks: list[Move],
        block: Move,
        budget: SearchBudget,
        session: BrainSession,
    ) -> Move:
        """A shallow counterattack can leave a forced loss. Verify before abandoning the block."""
        fours = _find_four_threats(state, stone, split=True)
        threes = _find_three_threats(state, stone, split=True)
        options = list(dict.fromkeys([block, *forks, *(m for m, _ in fours), *(m for m, _ in threes)]))
        candidate = self._fallback.search_defence(board, stone, options, budget.child(0.6 * budget.remaining()))
        if candidate == block:
            return block
        status = PNSStatus.UNKNOWN
        if not budget.expired():
            status, _ = pns_threat_status(
                board.place_stone(candidate, stone),
                stone.opponent(),
                max_nodes=min(60_000, self.settings.pns_nodes),
                max_time_s=budget.remaining(),
                space=self.opponent_space,
                budget=budget,
                vcf_depth=self.settings.vcf_depth,
                check_root_counterattacks=True,
            )
        diag = session.diag
        if diag is not None:
            diag.notes.append(f"Fork alternative {candidate}, opponent PNS: {status.name}")
        if status is PNSStatus.DISPROVED:
            return candidate
        if diag is not None:
            # The search diagnostics describe a rejected candidate, not the final block.
            diag.eval_after = None
            top = diag.top_candidates
            diag.alternative_best = top[0] if top and top[0].move != block else None
        return block

    def _block_fork(
        self,
        state: SearchState,
        stone: Stone,
        budget: SearchBudget,
        forks: list[Move],
    ) -> Move | None:
        """Block opponent fork points — cells where >= 2 threat lines converge.

        If the opponent has a fork cell, blocking it is urgent.  Among
        multiple fork cells, pick the one that scores best for us.
        """
        if not forks:
            return None

        logfire.info(
            "Opponent fork cells detected: {n} cells",
            n=len(forks),
        )

        if len(forks) == 1:
            return forks[0]

        # Multiple fork cells — block the most dangerous one
        # (the one giving opponent the highest eval after placing there)
        try:
            return _scored_moves(state, forks, stone, budget)[0][1]
        except ScoringTimeout as exc:
            return exc.best or forks[0]

    # -- VCF-aware search ---------------------------------------------------

    def _vcf_aware_search(
        self,
        board: Board,
        state: SearchState,
        stone: Stone,
        opp_vcf_move: Move,
        vcf_cache: _ThreatCache,
        budget: SearchBudget = UNLIMITED,
        *,
        notes: list[str] | None = None,
    ) -> Move:
        """Pick the best move when the opponent has a VCF.

        Classify candidates into durable breakers (VCF stays broken
        after any forced reply) and merely-temporary breakers (opp
        restores the VCF via the forced block of one of our counter-
        threats).  Prefer durable breakers when any exist; fall back
        to all breakers otherwise — matching the semantics of
        :meth:`AlphaBetaBrain._root_vcf`.

        Breaking the VCF is not enough if the opponent keeps a forced win
        that also uses three-threats, so the chosen set is probed like
        :meth:`_vct_aware_search` does (best evaluation first): a breaker
        that leaves no forced win in the threat space, else one whose probe ran out
        of budget, else the positionally best.
        """
        candidates = get_candidate_moves(state, radius=_CANDIDATE_RADIUS)
        try:
            durable, breakers = classify_vcf_breakers(
                state,
                candidates,
                stone,
                self.settings.vcf_depth,
                cache=vcf_cache,
                space=self.opponent_space,
                budget=budget,
            )
        except BreakerTimeout as exc:
            if notes is not None:
                source = "verified breaker" if exc.defence is not None else "attack square"
                notes.append(f"VCF classification interrupted: {source}")
            return exc.defence or opp_vcf_move

        if not breakers:
            logfire.info(
                "No VCF breaker found, blocking opponent VCF at: {move}",
                move=str(opp_vcf_move),
            )
            if board.is_valid_move(opp_vcf_move):
                return opp_vcf_move
            return self._fallback_move(board, stone, budget)

        if self.settings.defence_policy != "baseline" and len(breakers) > 1 and self.settings.threat_search == "pns":
            return compare_breakers(
                state,
                stone,
                durable,
                breakers,
                budget.child(self.settings.pns_time_s),
                self.settings.defence_policy,
                lambda moves, stage: self._fallback.search_defence(board, stone, moves, stage),
                nodes=int(self.settings.pns_nodes * _OPP_PNS_NODE_FRACTION),
                space=self.opponent_space,
                vcf_depth=self.settings.vcf_depth,
                counterattacks=True,
            )

        effective = durable if durable else breakers
        logfire.info(
            "VCF breakers: {total} total, {durable} durable, using {n}",
            total=len(breakers),
            durable=len(durable),
            n=len(effective),
        )

        if len(effective) == 1:
            return effective[0]

        try:
            scored = _scored_moves(state, effective, stone, budget)
        except ScoringTimeout as exc:
            if notes is not None:
                source = "best scored breaker" if exc.best is not None else "first eligible breaker"
                notes.append(f"VCF ranking interrupted: {source}")
            return exc.best or effective[0]
        scoped, unproven = self._probe_breakers(
            state, stone, scored, vcf_cache, "VCF-aware search", budget, notes=notes
        )
        if scoped is not None:
            if notes is not None:
                notes.append("Breaker probe: no win in scope")
            return scoped
        if unproven is not None:
            if notes is not None:
                notes.append("Breaker probe: unproven candidate")
            return unproven
        if notes is not None:
            notes.append("VCF defence: best scored breaker")
        return scored[0][1]
