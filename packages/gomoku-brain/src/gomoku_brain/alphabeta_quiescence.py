"""Quiescence search for ``AlphaBetaBrain``.

At leaf nodes (``depth ≤ 1``) the alpha-beta brain extends the search
along *forcing* lines — four-threats and immediate wins — so it does
not return a static evaluation in the middle of a tactical sequence.
The recursion is bounded by ``_MAX_QS_DEPTH`` plies of forcing moves
plus at most ``_MAX_QS_FORCED_PLIES`` mandatory blocks per line, and
uses a stand-pat lower bound (``evaluate_board(state, stone)``) — only
where no immediate defence is mandatory — so each level can cut off as
soon as the position is already good enough.

This module owns the recursion; the brain keeps a thin
``AlphaBetaBrain._quiesce`` wrapper that bundles instance state
(``qs_vcf_depth`` and the running ``qs_node_count`` counter) into a
:class:`QuiesceCtx` and delegates to :func:`quiesce`.

Why a context-object rather than ``self``: extracting a recursive
search out of a class means it can no longer reach instance state
directly.  Bundling the few bits it needs — the VCF probe depth and a
mutable node counter — into one tiny dataclass keeps the call
signatures clean and lets the search stay a pure free function.
"""

from dataclasses import dataclass, field

from gomoku.interfaces import Evaluator
from gomoku.models import Move, Stone

from gomoku_brain.alphabeta_ordering import _check_win, _split_threats
from gomoku_brain.candidates import get_candidate_moves
from gomoku_brain.evaluate import evaluate_board
from gomoku_brain.search_budget import UNLIMITED, SearchBudget
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_detect import _find_winning_move, _has_any_four_threat, _scan_context
from gomoku_brain.threat_search import _ThreatCache, _vcf_state

EvalCache = dict[int, float]

# Entry cap for the per-search VCF proof cache; cleared wholesale when hit
# so a long time-limited search cannot grow it without bound.
_VCF_CACHE_MAX = 500_000

# Win score returned by quiescence (the search's win/loss magnitude).
_WIN = 100_000.0

# Mandatory blocks are searched even at ``qs_depth <= 0``; this caps how
# many of them one quiescence line may play (block-makes-four chains), so
# the extension stays bounded.
_MAX_QS_FORCED_PLIES = 8


@dataclass
class QuiesceCtx:
    """Per-search context bundling the mutable state quiescence touches.

    * ``qs_vcf_depth`` — read-only configuration; if non-zero, leaf
      positions trigger a VCF probe to detect multi-move forced wins
      that the one-ply threat loop would miss.
    * ``eval_cache`` — shared Zobrist-hash → static-eval cache.  Values
      are always from the perspective of the side to move in the cached
      position (the hash encodes it), for every reader and writer.  The
      function reads and writes this cache so successive calls don't
      re-evaluate identical positions.
    * ``nodes`` — incremented once per :func:`quiesce` invocation; the
      brain reads it back into ``self.qs_node_count`` after the search
      so the running total survives across the multiple entry points
      in :meth:`AlphaBetaBrain._alphabeta`.
    * ``vcf_cache`` — VCF proof cache shared by every leaf probe of one
      search.  Entries are keyed by zobrist hash (which encodes the side
      to move, i.e. the attacker) and carry the depth they were proven
      at, so a hit returns exactly what a fresh probe would.
    * ``evaluate`` — the brain's static evaluation (its ``evaluator``
      setting) for the stand-pat score.  The threat moves searched are
      found by threat detection, not by the brain's move generator.
    """

    qs_vcf_depth: int
    eval_cache: EvalCache
    nodes: int = 0
    vcf_cache: _ThreatCache = field(default_factory=dict)
    evaluate: Evaluator[SearchState] = evaluate_board
    budget: SearchBudget = UNLIMITED


def get_threat_moves(state: SearchState, stone: Stone) -> list[Move]:
    """Return moves that create a four-in-a-row for *stone* or block one
    for the opponent.

    Only considers candidates within radius 2 of occupied stones — this
    is a lightweight detector for quiescence, not an exhaustive threat
    enumeration.

    On the JIT path the whole scan happens array-side via
    ``get_threat_moves_grid``: ``Move`` objects are constructed only for
    the handful of threat cells, not for every candidate.  (Building a
    pydantic ``Move`` per candidate per quiescence node used to dominate
    the entire alpha-beta search cost on quiet positions.)
    """
    ctx = _scan_context(state)
    if ctx is not None:
        from gomoku_brain.evaluate_jit import get_threat_moves_grid

        grid, size, candidates, dirs = ctx
        result = get_threat_moves_grid(grid, size, candidates, int(stone), int(stone.opponent()), dirs)
        return [Move(row=int(result[i, 0]), col=int(result[i, 1])) for i in range(result.shape[0])]

    candidates = get_candidate_moves(state)
    threats, _ = _split_threats(state, candidates, stone)
    return threats


def _stand_pat(state: SearchState, stone: Stone, ctx: QuiesceCtx) -> float:
    """Static evaluation for *stone* to move, memoised in ``ctx.eval_cache``."""
    zh = state.zobrist
    if zh in ctx.eval_cache:
        return ctx.eval_cache[zh]
    value = ctx.evaluate(state, stone)
    ctx.eval_cache[zh] = value
    return value


def quiesce(
    state: SearchState,
    alpha: float,
    beta: float,
    stone: Stone,
    ctx: QuiesceCtx,
    qs_depth: int,
    forced_left: int = _MAX_QS_FORCED_PLIES,
) -> float:
    """Quiescence search: extend leaves for forcing (four-threat) moves.

    Mutates ``ctx.nodes`` (per-call increment) and ``ctx.eval_cache``
    (memoised stand-pat evaluations).  ``state`` is mutated via
    ``make`` / ``unmake`` and restored before each return.  Returns the
    score from *stone*'s perspective; the caller negates as usual for
    the recursive negamax framing.

    Immediate threats are resolved before stand-pat, at every
    ``qs_depth`` including zero: an own winning cell wins; otherwise a
    side facing an opponent winning cell has no legal pass, so it must
    block — two distinct opponent winning cells are a forced loss, and a
    single one is answered by searching the block alone.  The block
    consumes ``qs_depth`` like any other ply (it may go below zero: the
    child still resolves its own immediate threats, then stands pat);
    *forced_left* caps the number of blocks along one line, and when it
    runs out the node returns a static evaluation (a heuristic, never a
    terminal score).  A full board without five is a draw.
    """
    ctx.budget.checkpoint()
    ctx.nodes += 1
    scan = _scan_context(state)

    # -- Mandatory defence: own win first, then the opponent's.
    if _find_winning_move(state, stone, scan) is not None:
        return _WIN
    opponent = stone.opponent()
    threat = _find_winning_move(state, opponent, scan)
    if threat is not None:
        state.make(threat.row, threat.col, stone)
        try:
            if _find_winning_move(state, opponent) is not None:
                return -_WIN  # a second winning cell: no single block stops both
            if forced_left <= 0:
                return -_stand_pat(state, opponent, ctx)
            return -quiesce(state, -beta, -alpha, opponent, ctx, qs_depth - 1, forced_left - 1)
        finally:
            state.unmake()
    if state.occ_count == state.size * state.size:
        return 0.0

    # -- VCF probe: detect multi-move forced wins that the one-ply
    #    threat loop would miss.  The opponent has no winning cell here
    #    (resolved above), so starting our own VCF is legitimate.  A VCF
    #    needs a four-threat to start, so the cheap boolean scan goes
    #    first: about half of all leaf positions have none.  _vcf_state
    #    leaves the state at the entry ply (make/unmake balanced).
    if ctx.qs_vcf_depth > 0 and _has_any_four_threat(state, stone, scan):
        vcf_cache = ctx.vcf_cache
        if len(vcf_cache) > _VCF_CACHE_MAX:
            vcf_cache.clear()
        if _vcf_state(state, stone, ctx.qs_vcf_depth, cache=vcf_cache, budget=ctx.budget) is not None:
            return _WIN

    # Standing pat — static evaluation as a lower bound.  Legal here: no
    # immediate defence is mandatory.
    stand_pat = _stand_pat(state, stone, ctx)
    if stand_pat >= beta:
        return stand_pat
    if stand_pat > alpha:
        alpha = stand_pat

    if qs_depth <= 0:
        return stand_pat

    # Only search forcing moves.
    threats = get_threat_moves(state, stone)
    if not threats:
        return stand_pat

    for move in threats:
        state.make(move.row, move.col, stone)
        try:
            if _check_win(state, move):
                return _WIN

            score = -quiesce(state, -beta, -alpha, opponent, ctx, qs_depth - 1, forced_left)
        finally:
            state.unmake()

        if score >= beta:
            return score
        if score > alpha:
            alpha = score

    return alpha
