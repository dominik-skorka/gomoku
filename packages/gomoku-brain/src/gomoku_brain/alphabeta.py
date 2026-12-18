"""Alpha-beta brain — negamax with alpha-beta pruning, move ordering, and killer heuristic.

Move-classification helpers (``_check_win``, ``_count_open_threes_at``,
``_split_threats``, ``_is_four_threat_move``) live in
:mod:`gomoku_brain.alphabeta_ordering` so the search engine itself is
not interleaved with pattern scanners.
"""

import time
from typing import Any, override

import logfire
import numpy as np
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.settings import AlphaBetaBrainSettings
from gomoku.strategies import get_evaluator, get_move_generator

from gomoku_brain.alphabeta_ordering import (
    _check_win,
    _is_four_threat_move,
    _is_three_threat_move,
    _makes_four_threat_move,
    _own_four_moves,
    _split_threats,
)
from gomoku_brain.alphabeta_quiescence import EvalCache, QuiesceCtx, quiesce
from gomoku_brain.alphabeta_root import root_vcf, selective_pns
from gomoku_brain.base import Brain
from gomoku_brain.brain_base import BrainSession, brain_session
from gomoku_brain.opening import deduplicate_by_symmetry, lookup_opening_book
from gomoku_brain.priors import compute_priors
from gomoku_brain.search_budget import UNLIMITED, SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState
from gomoku_brain.zobrist import (
    SIDE_KEY,
    BoundType,
    TranspositionTable,
)

# Number of killer-move slots per depth level.
_KILLER_SLOTS = 2

# Maximum number of candidate moves to search at each node.
_MAX_CANDIDATES = 20

# Maximum extra plies for quiescence search at leaves.
_MAX_QS_DEPTH = 4

# Type alias for the history heuristic table: (stone, row, col) -> cumulative score.
HistoryTable = dict[tuple[int, int, int], int]

# Half-width of the aspiration window around the previous iteration's score.
_ASPIRATION_WINDOW = 50


def _emergency_move(board: Board, stone: Stone, session: BrainSession, path: str) -> Move:
    """Preserve an immediate win or mandatory defence even before depth one."""
    from gomoku_brain.threat_detect import probe_immediate

    move, _ = probe_immediate(board, stone)
    if move is None:
        center = board.size // 2
        move = min(board.get_valid_moves(), key=lambda m: (m.row - center) ** 2 + (m.col - center) ** 2)
    if session.diag is not None:
        session.diag.decision_path = path
        session.diag.chosen_move = move
        session.diag.notes.append("Deadline before a completed search result; emergency move")
    return move


# Futility pruning margin: if static eval + margin < alpha at a frontier node,
# the move is unlikely to raise alpha.
_FUTILITY_MARGIN = 1500

# Candidate radius after the early game (``early_game_radius`` before it).
_MIDGAME_RADIUS = 2


class AlphaBetaBrain(Brain[AlphaBetaBrainSettings], name="alphabeta"):
    """Player using alpha-beta pruning on top of negamax."""

    def __init__(self, settings: AlphaBetaBrainSettings | None = None, /, **overrides: Any) -> None:
        super().__init__(settings, **overrides)
        s = self.settings
        # Benchmark instrumentation — reset on each get_move, updated inside
        # _alphabeta / _quiesce.  Read by bench_alphabeta.py.  Zero overhead
        # when ignored (one int increment per node).
        self.node_count = 0
        self.qs_node_count = 0
        # Per-search quiescence context — created once per get_move so the
        # leaf entry points don't allocate a fresh ctx each call.
        self._qs_ctx: QuiesceCtx | None = None
        # Strategies, resolved once (the search calls them at every node).
        # The generator is made for both radii the search uses.
        self._evaluate = get_evaluator(s.evaluator)
        self._candidates = get_move_generator(s.move_generator, _MIDGAME_RADIUS)
        self._early_candidates = get_move_generator(s.move_generator, s.early_game_radius)
        self._file_book = None
        if s.opening_book:
            from pathlib import Path

            from gomoku_brain.opening_book import OpeningBookFile

            book_path = Path(s.opening_book)
            if book_path.exists():
                self._file_book = OpeningBookFile.load(book_path)
                logfire.info(
                    "Loaded opening book: {path} ({n} positions)", path=str(book_path), n=len(self._file_book.positions)
                )

    @override
    def choose_move(
        self, board: Board, stone: Stone, session: BrainSession, *, parent_budget: SearchBudget | None = None
    ) -> Move:
        limit = self.settings.time_limit_s
        if parent_budget is None:
            budget = SearchBudget.start(limit, time.monotonic)
        else:
            budget = parent_budget.child(limit) if limit else parent_budget
        try:
            return self._search_move(board, stone, session, budget)
        except SearchTimeout:
            if parent_budget is not None and budget.deadline != float("inf"):
                # The owner of a timed move selects and labels its own last resort.
                raise
            return _emergency_move(board, stone, session, "alphabeta")

    def _search_move(self, board: Board, stone: Stone, session: BrainSession, budget: SearchBudget) -> Move:
        # Reset per-move node counters for benchmarks / diagnostics.
        self.node_count = 0
        self.qs_node_count = 0
        diag = session.diag

        # -- Opening book (file-based, then hardcoded) -------------------
        book_move = None
        if self._file_book is not None:
            from gomoku_brain.opening_book import lookup_file_book

            book_move = lookup_file_book(self._file_book, board, stone)
            if book_move is not None:
                from gomoku_brain.threat_detect import _find_winning_move, probe_immediate

                tactic, tag = probe_immediate(board, stone)
                # With two winning cells no single block saves the game.
                # Preserve the book choice unless the defence is forced.
                if (
                    tactic is not None
                    and tag is not None
                    and (
                        tag == "instant_win"
                        or _find_winning_move(board.place_stone(tactic, stone), stone.opponent()) is None
                    )
                ):
                    if diag is not None:
                        diag.decision_path = tag
                        diag.chosen_move = tactic
                    return tactic
                logfire.info("File opening book: {move}", move=str(book_move))
        if book_move is None:
            book_move = lookup_opening_book(board, stone)
        if book_move is not None:
            logfire.info("Opening book: {move}", move=str(book_move))
            if diag is not None:
                diag.decision_path = "opening_book"
                diag.chosen_move = book_move
            return book_move

        budget.checkpoint()
        # -- Root-level VCF pre-check ------------------------------------
        if self.settings.vcf_depth > 0:
            vcf_move = root_vcf(
                board,
                stone,
                self.settings.vcf_depth,
                self.settings.vcf_breaker_pns_nodes,
                self.settings.vcf_breaker_time_s,
                self.settings.probe_threads,
                budget,
                policy=self.settings.defence_policy,
                rank=lambda moves, stage: self.search_defence(board, stone, moves, stage),
            )
            if vcf_move is not None:
                if diag is not None:
                    # root_vcf names the case (instant_win, vcf_win,
                    # vcf_breaker, vcf_block_no_breaker); keep it.
                    diag.decision_path = diag.decision_path or "vcf_precheck"
                    diag.chosen_move = vcf_move
                    diag.notes.append(f"VCF found at depth {self.settings.vcf_depth}")
                return vcf_move

        budget.checkpoint()
        if self.settings.vcf_depth > 0 and self.settings.selective_pns_nodes:
            attack = selective_pns(board, stone, self.settings.selective_pns_nodes, budget)
            if attack is not None:
                if diag is not None:
                    diag.decision_path = "pns_win"
                    diag.chosen_move = attack
                return attack

        budget.checkpoint()
        return self._iterative_search(board, stone, session, budget)

    def search_defence(self, board: Board, stone: Stone, moves: list[Move], budget: SearchBudget) -> Move:
        """Search a nonempty defensive shortlist without re-running root prechecks."""
        if len(moves) == 1 or budget.expired():
            return moves[0]
        if self.settings.time_limit_s:
            budget = budget.child(self.settings.time_limit_s)
        self.node_count = self.qs_node_count = 0
        with brain_session("defence", stone=str(stone)) as session:
            if session.diag is not None:
                session.diag.notes.append(f"Constrained root: {', '.join(map(str, moves))}")
            try:
                return self._iterative_search(board, stone, session, budget, moves)
            except SearchTimeout:
                return moves[0]

    def _iterative_search(
        self,
        board: Board,
        stone: Stone,
        session: BrainSession,
        budget: SearchBudget,
        root_moves: list[Move] | None = None,
    ) -> Move:
        diag = session.diag
        # -- Build the mutable SearchState used throughout the search ---
        # make/unmake on this single object replaces per-node Board /
        # _GridBoard allocations.  All helpers duck-type it via
        # ``grid_utils``.
        state = SearchState.from_board(board, stone)

        tt = TranspositionTable()
        best_move: Move | None = None
        # History table shared across all ID iterations so it accumulates.
        history: HistoryTable = {}
        eval_cache: EvalCache = {}
        self._qs_ctx = QuiesceCtx(
            qs_vcf_depth=self.settings.qs_vcf_depth, eval_cache=eval_cache, evaluate=self._evaluate, budget=budget
        )
        prev_score: float | None = None
        aspiration_resets = 0

        # Static eval before the move (for diagnostics).
        if diag is not None:
            diag.eval_before = self._evaluate(board, stone)

        # Iterative deepening: search at increasing depths so that each
        # pass seeds the TT with best-move info for the next, deeper pass.
        depth_reached = 0
        for d in range(1, self.settings.depth + 1):
            # Fresh killers each iteration — they are depth-relative.
            killers: dict[int, list[Move]] = {}

            try:
                # Aspiration window: after the first iteration, search with a
                # narrow window around the previous score.  Widen on failure.
                if prev_score is not None and abs(prev_score) < 90_000:
                    a = prev_score - _ASPIRATION_WINDOW
                    b = prev_score + _ASPIRATION_WINDOW
                    score, move = self._alphabeta(
                        state,
                        d,
                        a,
                        b,
                        stone,
                        killers,
                        tt,
                        history,
                        eval_cache,
                        self.settings.threat_extensions,
                        budget=budget,
                        root_moves=root_moves,
                    )
                    # Re-search on fail-low or fail-high.
                    if score <= a or score >= b:
                        aspiration_resets += 1
                        score, move = self._alphabeta(
                            state,
                            d,
                            float("-inf"),
                            float("inf"),
                            stone,
                            killers,
                            tt,
                            history,
                            eval_cache,
                            self.settings.threat_extensions,
                            budget=budget,
                            root_moves=root_moves,
                        )
                else:
                    score, move = self._alphabeta(
                        state,
                        d,
                        float("-inf"),
                        float("inf"),
                        stone,
                        killers,
                        tt,
                        history,
                        eval_cache,
                        self.settings.threat_extensions,
                        budget=budget,
                        root_moves=root_moves,
                    )
            except SearchTimeout:
                logfire.info(
                    "ID depth {d}/{max_d}: time limit reached, using best from depth {prev_d}",
                    d=d,
                    max_d=self.settings.depth,
                    prev_d=d - 1,
                )
                break

            prev_score = score
            depth_reached = d
            if move is not None:
                best_move = move
            if diag is not None:
                diag.notes.append(f"ID d={d}/{self.settings.depth}: score={score}, move={move}, tt={len(tt)}")
            logfire.info(
                "ID depth {d}/{max_d}: score={score}, move={move}, tt_size={tt_size}",
                d=d,
                max_d=self.settings.depth,
                score=score,
                move=str(move),
                tt_size=len(tt),
            )
            # Early exit on proven win.
            if score >= 100_000:
                break

        self.qs_node_count = self._qs_ctx.nodes
        if best_move is None:
            raise SearchTimeout

        if diag is not None:
            from gomoku.diagnostics import CandidateInfo, SearchStats, ThreatInfo

            from gomoku_brain.threat_detect import _find_four_threats, _find_three_threats

            search_ms = session.elapsed_ms()
            if root_moves is None:
                diag.decision_path = diag.decision_path or "alphabeta"
            diag.chosen_move = best_move
            diag.search_stats = SearchStats(
                depth_reached=depth_reached,
                nodes_searched=self.node_count,
                qs_nodes_searched=self.qs_node_count,
                tt_size=len(tt),
                tt_hits=tt.hits,
                tt_probes=tt.probes,
                time_ms=search_ms,
                aspiration_resets=aspiration_resets,
            )
            if budget.expired():
                return best_move
            # Rank all root candidates before search ordering and branching caps.
            scored_cands: list[tuple[float, Move]] = []
            is_early = state.occ_count <= self.settings.early_game_threshold
            for m in root_moves or self._generate_candidates(state, stone, is_early):
                if budget.expired():
                    return best_move
                trial = board.place_stone(m, stone)
                sc = self._evaluate(trial, stone)
                scored_cands.append((sc, m))
            scored_cands.sort(key=lambda x: x[0], reverse=True)
            # The recorded ranking follows the configured limit (`diagnostics.top_candidates`
            # carried into the brain settings); issue #192.
            diag.top_candidates = [
                CandidateInfo(move=m, score=sc, score_type="eval")
                for sc, m in scored_cands[: self.settings.top_candidates]
            ]
            # Alternative-best: the top-ranked candidate when it differs
            # from the move we actually chose.  Analyzers flag this as a
            # potential blunder when the gap is large.
            if diag.top_candidates and diag.top_candidates[0].move != best_move:
                diag.alternative_best = diag.top_candidates[0]
            # Threat landscape before the move — populate only when a
            # downstream layer (threat.py) didn't already.
            opp = Stone.BLACK if stone is Stone.WHITE else Stone.WHITE
            if diag.our_threats == ThreatInfo():
                diag.our_threats = ThreatInfo(
                    four_threats=len(_find_four_threats(board, stone)),
                    three_threats=len(_find_three_threats(board, stone)),
                )
            if diag.opp_threats == ThreatInfo():
                diag.opp_threats = ThreatInfo(
                    four_threats=len(_find_four_threats(board, opp)),
                    three_threats=len(_find_three_threats(board, opp)),
                )
            # Eval after the chosen move.
            after_board = board.place_stone(best_move, stone)
            diag.eval_after = self._evaluate(after_board, stone)

        return best_move

    # -- Instant-win / forced-block pre-check --------------------------------

    @staticmethod
    def _find_urgent_move(
        state: SearchState,
        candidates: list[Move],
        stone: Stone,
    ) -> Move | None:
        """Return an immediate winning move for *stone*, or a move that blocks
        the opponent's immediate win.  Returns ``None`` if no urgent move.

        On the JIT path the node's candidate list is packed into one array
        and probed with two ``find_winning_move_grid`` calls — the kernel
        scans line neighbours in place, so no make/unmake is needed (this
        used to cost two make/win-check/unmake cycles per candidate per
        interior node).  The pure-Python fallback keeps the probe loop.
        """
        from gomoku_brain.evaluate import _should_use_jit

        opponent = stone.opponent()

        if _should_use_jit():
            from gomoku_brain.evaluate_jit import find_winning_move_grid, get_dirs

            cand_arr = np.empty((len(candidates), 2), dtype=np.int32)
            for i, m in enumerate(candidates):
                cand_arr[i, 0] = m.row
                cand_arr[i, 1] = m.col
            dirs = get_dirs()
            result = find_winning_move_grid(state.grid, state.size, cand_arr, int(stone), dirs)
            if result.shape[0] > 0:
                return Move(row=int(result[0, 0]), col=int(result[0, 1]))
            result = find_winning_move_grid(state.grid, state.size, cand_arr, int(opponent), dirs)
            if result.shape[0] > 0:
                return Move(row=int(result[0, 0]), col=int(result[0, 1]))
            return None

        block: Move | None = None
        for move in candidates:
            # Check our win
            state.make(move.row, move.col, stone)
            try:
                if _check_win(state, move):
                    return move
            finally:
                state.unmake()
            # Check opponent's win (only need to find first one)
            if block is None:
                state.make(move.row, move.col, opponent)
                try:
                    if _check_win(state, move):
                        block = move
                finally:
                    state.unmake()
        return block

    # -- Move ordering -------------------------------------------------------

    def _prior_order(
        self,
        state: SearchState,
        candidates: list[Move],
        stone: Stone,
        depth: int,
        killers: dict[int, list[Move]],
        tt_move: Move | None,
        fours: set[tuple[int, int]] | None = None,
    ) -> list[Move]:
        """Rank candidates by pattern priors; TT move and killers first,
        then the mover's *fours* (cells), then the rest.

        The priors count consecutive stones only, so they rank a split four
        (``XXX_X``) low; promoting fours keeps them ahead of the cut.
        """
        coords = {(m.row, m.col) for m in candidates}
        promoted: list[Move] = []
        skip: set[tuple[int, int]] = set()
        for m in ([tt_move] if tt_move is not None else []) + killers.get(depth, []):
            key = (m.row, m.col)
            if key in coords and key not in skip:
                promoted.append(m)
                skip.add(key)
        rest = [m for m in candidates if (m.row, m.col) not in skip]
        if not rest:
            return promoted
        prior = compute_priors(state, [(m.row, m.col) for m in rest], int(stone), int(stone.opponent()))
        promote = fours or set()
        order = sorted(range(len(rest)), key=lambda i: ((rest[i].row, rest[i].col) not in promote, -prior[i]))
        return promoted + [rest[i] for i in order]

    def _order_moves(
        self,
        state: SearchState,
        candidates: list[Move],
        stone: Stone,
        depth: int,
        killers: dict[int, list[Move]],
        tt_move: Move | None = None,
        history: HistoryTable | None = None,
        eval_cache: EvalCache | None = None,
        budget: SearchBudget = UNLIMITED,
    ) -> list[Move]:
        """Sort candidates by shallow evaluation for better pruning.

        TT best-move is promoted first, then killer moves (moves that recently
        caused a beta-cutoff at this depth), then evaluation-sorted remainder.
        History heuristic scores are added to the evaluation to boost moves
        that have historically caused cutoffs.
        """
        skip: set[tuple[int, int]] = set()
        promoted: list[Move] = []
        cand_coords = {(m.row, m.col) for m in candidates}

        # 1. TT best-move first
        if tt_move is not None and (tt_move.row, tt_move.col) in cand_coords:
            promoted.append(tt_move)
            skip.add((tt_move.row, tt_move.col))

        # 2. Killer moves
        if depth in killers:
            for km in killers[depth]:
                if (km.row, km.col) not in skip and (km.row, km.col) in cand_coords:
                    promoted.append(km)
                    skip.add((km.row, km.col))

        rest = [m for m in candidates if (m.row, m.col) not in skip]

        # 3. Threat-tier (optional): moves that create a four or five for us,
        #    or block one for the opponent.  Cheap inline scan.
        if self.settings.threat_ordering:
            threat_moves, non_threat = _split_threats(state, rest, stone, include_forks=True)
        else:
            threat_moves = []
            non_threat = rest

        # 4. Eval + history sorted remainder.  Score threats and non-threats
        #    the same way, but keep them in separate tiers so the threat tier
        #    always precedes non-threats.  Within each tier we sort by score
        #    so strong threats (create-five, block-four) come before weaker
        #    ones (fork) and strong positional moves before weak ones.
        stone_int = int(stone)

        opponent = stone.opponent()
        evaluate = self._evaluate

        def _score_move(move: Move) -> float:
            budget.checkpoint()
            state.make(move.row, move.col, stone)
            try:
                # The cache holds evaluations from the perspective of the
                # side to move in the cached position — here the opponent —
                # because futility pruning, null-move pruning and
                # quiescence read the same entries that way.  Evaluation
                # is antisymmetric, so negating gives the mover's score.
                zh = state.zobrist
                if eval_cache is not None and zh in eval_cache:
                    score = -eval_cache[zh]
                else:
                    to_move_eval = evaluate(state, opponent)
                    if eval_cache is not None:
                        eval_cache[zh] = to_move_eval
                    score = -to_move_eval
            finally:
                state.unmake()
            if history:
                score += history.get((stone_int, move.row, move.col), 0)
            return score

        scored_threats = [(_score_move(m), m) for m in threat_moves]
        scored_threats.sort(key=lambda x: x[0], reverse=True)
        scored_rest = [(_score_move(m), m) for m in non_threat]
        scored_rest.sort(key=lambda x: x[0], reverse=True)

        return promoted + [m for _, m in scored_threats] + [m for _, m in scored_rest]

    # -- Quiescence search ---------------------------------------------------

    def _quiesce(
        self,
        state: SearchState,
        alpha: float,
        beta: float,
        stone: Stone,
        qs_depth: int,
    ) -> float:
        """Quiescence search — thin wrapper around
        :func:`gomoku_brain.alphabeta_quiescence.quiesce`.

        Delegates to the free function with the per-search
        :class:`QuiesceCtx` created in :meth:`get_move`; the node
        counter is synced back into ``self.qs_node_count`` once after
        the iterative-deepening loop.
        """
        assert self._qs_ctx is not None
        return quiesce(state, alpha, beta, stone, self._qs_ctx, qs_depth)

    # -- Core search ---------------------------------------------------------

    @staticmethod
    def _record_killer(killers: dict[int, list[Move]], depth: int, move: Move) -> None:
        """Store *move* as a killer at *depth* (LRU with _KILLER_SLOTS slots)."""
        slots = killers.setdefault(depth, [])
        if move in slots:
            return
        slots.insert(0, move)
        if len(slots) > _KILLER_SLOTS:
            slots.pop()

    def _generate_candidates(self, state: SearchState, stone: Stone, is_early: bool) -> list[Move]:
        """Apply the same generator and symmetry rules in search and diagnostics."""
        generate = self._early_candidates if is_early else self._candidates
        generated = generate(state, stone)
        candidates = generated if isinstance(generated, list) else list(generated)
        if candidates and state.occ_count <= 8:
            return deduplicate_by_symmetry(state, candidates)
        return candidates

    def _alphabeta(
        self,
        state: SearchState,
        depth: int,
        alpha: float,
        beta: float,
        stone: Stone,
        killers: dict[int, list[Move]],
        tt: TranspositionTable,
        history: HistoryTable,
        eval_cache: EvalCache,
        ext_left: int = 0,
        allow_null: bool = True,
        budget: SearchBudget = UNLIMITED,
        root_moves: list[Move] | None = None,
    ) -> tuple[float, Move | None]:
        self.node_count += 1
        budget.checkpoint()

        zh = state.zobrist

        # -- Transposition-table probe ---------------------------------------
        alpha_orig = alpha
        tt_entry = tt.probe_search(zh)
        # A different allowance can change even the direction of a cutoff.
        tt_move = tt_entry.best_move if tt_entry is not None else None
        if tt_entry is not None and tt_entry.depth >= depth and tt_entry.ext_left == ext_left:
            if tt_entry.flag is BoundType.EXACT:
                return tt_entry.score, tt_entry.best_move
            if tt_entry.flag is BoundType.LOWER:
                alpha = max(alpha, tt_entry.score)
            elif tt_entry.flag is BoundType.UPPER:
                beta = min(beta, tt_entry.score)
            if alpha >= beta:
                return tt_entry.score, tt_entry.best_move

        # -- Null Move Pruning -----------------------------------------------
        # If the side to move is likely far ahead, pass the turn and search at
        # reduced depth.  If the opponent still can't beat beta even with a
        # free move, prune this branch.
        # Guards: enabled, not consecutive (allow_null), sufficient depth,
        # non-PV node (zero-window), and board has enough pieces.
        if (
            self.settings.null_move_pruning
            and allow_null
            and depth >= 3
            and (beta - alpha) == 1
            and state.occ_count >= 4
        ):
            # Use cached static eval when available.
            if zh in eval_cache:
                null_eval = eval_cache[zh]
            else:
                null_eval = self._evaluate(state, stone)
                eval_cache[zh] = null_eval

            if null_eval >= beta:
                r = self.settings.null_move_reduction
                null_depth = max(depth - 1 - r, 0)
                # Pass the turn: flip the Zobrist side-to-move bit only.
                # We toggle it on the state in place and restore it after
                # the recursive call so the child sees the correct hash.
                state.zobrist ^= SIDE_KEY
                try:
                    if null_depth <= 0:
                        null_score = -self._quiesce(
                            state,
                            -beta,
                            -beta + 1,
                            stone.opponent(),
                            _MAX_QS_DEPTH,
                        )
                    else:
                        null_score, _ = self._alphabeta(
                            state,
                            null_depth,
                            -beta,
                            -beta + 1,
                            stone.opponent(),
                            killers,
                            tt,
                            history,
                            eval_cache,
                            ext_left,
                            allow_null=False,
                            budget=budget,
                        )
                        null_score = -null_score
                finally:
                    state.zobrist ^= SIDE_KEY
                if null_score >= beta:
                    return beta, None

        # -- Candidate generation --------------------------------------------
        is_early = state.occ_count <= self.settings.early_game_threshold
        candidates = root_moves.copy() if root_moves is not None else self._generate_candidates(state, stone, is_early)
        if not candidates:
            return 0.0, None

        # Resolve early-game adaptive parameters once.
        futility_margin = self.settings.early_game_futility_margin if is_early else self.settings.futility_margin
        lmr_threshold = self.settings.early_game_lmr_threshold if is_early else self.settings.lmr_threshold
        lmr_min_depth = 2 if is_early else self.settings.lmr_min_depth

        # Fast path: check for an instant win or a forced block before the
        # expensive evaluation-based sort.  When urgent is found, play it
        # immediately (winning) or promote it (blocking).
        urgent = self._find_urgent_move(state, candidates, stone)
        fours: set[tuple[int, int]] = set()
        ranked_shallow = urgent is None and depth < self.settings.eval_ordering_depth
        if urgent is not None:
            state.make(urgent.row, urgent.col, stone)
            try:
                is_win = _check_win(state, urgent)
            finally:
                state.unmake()
            if is_win:
                return 100_000.0 + depth, urgent
            # It's a block — promote it to head but still search alternatives
            candidates = [urgent, *(m for m in candidates if m != urgent)]
        elif depth >= self.settings.eval_ordering_depth:
            candidates = self._order_moves(
                state, candidates, stone, depth, killers, tt_move, history, eval_cache, budget
            )
        else:
            # Shallow nodes are the bulk of the tree, so they get a cheap
            # one-kernel ranking instead of an evaluation per candidate.
            # They must be ranked before the cap below: the candidate list
            # is in board order, and cutting it unranked kept whichever
            # cells came first on the board.  The mover's fours, straight
            # or split, go first after the TT move and killers (#160).
            fours = _own_four_moves(state, candidates, stone)
            candidates = self._prior_order(state, candidates, stone, depth, killers, tt_move, fours)

        # Cap branching factor to avoid combinatorial explosion.  At shallow
        # nodes the mover's fours are never cut: a four can win outright, and
        # a node that drops its only winning four returns a false upper bound
        # (#160).  Deep nodes (evaluation ordering) and urgent-block nodes
        # leave ``fours`` empty, so the cap can still cut a four there.
        cap = self.settings.early_game_max_candidates if is_early else self.settings.max_candidates
        if root_moves is None and len(candidates) > cap:
            kept = candidates[:cap]
            if fours:
                kept += [m for m in candidates[cap:] if (m.row, m.col) in fours]
            candidates = kept

        best_score = float("-inf")
        best_move: Move | None = None

        # Lazy static eval for futility pruning (computed at most once).
        futility_eval: float | None = None

        for i, move in enumerate(candidates):
            # -- Futility pruning at frontier (depth 2) ----------------------
            # If the position's static eval + margin can't reach alpha,
            # skip non-first quiet moves (the first move is always searched
            # fully for safety).  Evaluated on the pre-move position.
            # Forcing moves are never skipped: a four, straight or split
            # (or the block of an unbroken one), or an exact three can win
            # outright, far beyond any margin (#136, #158).  They are
            # classified only when the move would be cut.
            four_threat: bool | None = None
            if root_moves is None and depth == 2 and i > 0:
                if futility_eval is None:
                    futility_eval = eval_cache.get(zh)
                    if futility_eval is None:
                        futility_eval = self._evaluate(state, stone)
                        eval_cache[zh] = futility_eval
                if futility_eval + futility_margin <= alpha:
                    four_threat = _is_four_threat_move(state, move, stone)
                    if not (
                        four_threat
                        or _makes_four_threat_move(state, move, stone)
                        or _is_three_threat_move(state, move, stone)
                    ):
                        continue

            # Extend own split fours without changing which moves skip LMR (#234).
            # Only shallow ordering has already scanned the entire candidate list.
            own_four = (
                depth >= 2
                and ext_left > 0
                and ((move.row, move.col) in fours if ranked_shallow else _makes_four_threat_move(state, move, stone))
            )
            state.make(move.row, move.col, stone)
            try:
                if _check_win(state, move):
                    score = 100_000.0 + depth
                    # Terminal — store exact and return.
                    tt.store(zh, depth, score, BoundType.EXACT, move, ext_left=ext_left)
                    return score, move

                # -- Threat extension: extend by 1 ply on forcing moves ------
                child_depth = depth - 1
                child_ext = ext_left
                is_threat = False
                if (ext_left > 0 or self.settings.lmr) and depth >= 2:
                    is_threat = four_threat if four_threat is not None else _is_four_threat_move(state, move, stone)
                    if (is_threat or own_four) and ext_left > 0:
                        child_depth = depth  # extend: don't decrement
                        child_ext = ext_left - 1

                # -- Determine if this move is a known good move (skip LMR) --
                is_tactical = is_threat or move == tt_move or (depth in killers and move in killers[depth])

                if depth <= 1:
                    score = -self._quiesce(
                        state,
                        -beta,
                        -alpha,
                        stone.opponent(),
                        _MAX_QS_DEPTH,
                    )
                elif i == 0:
                    # First move (expected best): search with full window.
                    opp_score, _ = self._alphabeta(
                        state,
                        child_depth,
                        -beta,
                        -alpha,
                        stone.opponent(),
                        killers,
                        tt,
                        history,
                        eval_cache,
                        child_ext,
                        budget=budget,
                    )
                    score = -opp_score
                else:
                    # -- Late Move Reduction (LMR) ---------------------------
                    # Later moves that aren't tactical get searched at reduced
                    # depth first.  If the reduced search beats alpha, re-search
                    # at full depth via the normal PVS fail-high path below.
                    lmr_reduced = False
                    scout_depth = child_depth
                    if self.settings.lmr and depth >= lmr_min_depth and i >= lmr_threshold and not is_tactical:
                        scout_depth = max(child_depth - 1, 1)
                        lmr_reduced = True

                    # PVS zero-window scout (possibly at reduced depth).
                    opp_score, _ = self._alphabeta(
                        state,
                        scout_depth,
                        -alpha - 1,
                        -alpha,
                        stone.opponent(),
                        killers,
                        tt,
                        history,
                        eval_cache,
                        child_ext,
                        budget=budget,
                    )
                    score = -opp_score

                    # Re-search at full depth if LMR scout fails high.
                    if lmr_reduced and score > alpha:
                        opp_score, _ = self._alphabeta(
                            state,
                            child_depth,
                            -alpha - 1,
                            -alpha,
                            stone.opponent(),
                            killers,
                            tt,
                            history,
                            eval_cache,
                            child_ext,
                            budget=budget,
                        )
                        score = -opp_score

                    # Re-search with full window if scout fails high.
                    if alpha < score < beta:
                        opp_score, _ = self._alphabeta(
                            state,
                            child_depth,
                            -beta,
                            -score,
                            stone.opponent(),
                            killers,
                            tt,
                            history,
                            eval_cache,
                            child_ext,
                            budget=budget,
                        )
                        score = -opp_score
            finally:
                state.unmake()

            if score > best_score:
                best_score = score
                best_move = move

            alpha = max(alpha, score)
            if alpha >= beta:
                self._record_killer(killers, depth, move)
                # History heuristic: reward this move for causing a cutoff.
                key = (int(stone), move.row, move.col)
                history[key] = history.get(key, 0) + depth * depth
                break

        # -- Store in TT -----------------------------------------------------
        if best_score <= alpha_orig:
            flag = BoundType.UPPER
        elif best_score >= beta:
            flag = BoundType.LOWER
        else:
            flag = BoundType.EXACT
        tt.store(zh, depth, best_score, flag, best_move, ext_left=ext_left)

        return best_score, best_move
