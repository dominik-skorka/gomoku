"""VCF and VCT recursive search cores.

Pure search logic — no orchestration, no diagnostics, no logfire.
Drives a mutable :class:`SearchState` via ``make`` / ``unmake`` and
delegates pattern detection to the helpers defined in
:mod:`gomoku_brain.threat` (``_find_four_threats``,
``_find_three_threats``, ``_find_winning_move``).

These functions are re-exported from :mod:`gomoku_brain.threat` for
backward compatibility, since :mod:`gomoku_brain.alphabeta`,
:mod:`gomoku_brain.mcts`, :mod:`gomoku_brain.pns`, and several test
files still import them by name from there.

Public surface:

* :func:`_state_is_win`              — terminal-position check on a
  ``SearchState``.
* :func:`_vcf` / :func:`_vcf_state`  — Victory-by-Continuous-Fours.
  *Attacker* may only play four-threats; *defender* must play the
  forced single-cell block.
* :func:`_vct` / :func:`_vct_state`  — Victory-by-Continuous-Threats.
  Extends VCF with live-three attacks; defender enumerates the three's
  defence cells (see :func:`_find_three_threats`) plus any counter
  four-threat.
* :func:`classify_vcf_breakers`      — partition candidate replies into
  (durable, all) breakers when the opponent has a known VCF.
* :func:`_vct_defence_moves` /
  :func:`_vct_defence_moves_state`   — full defence enumeration for a
  three-threat (the three's defence cells + counter-fours).
"""

from gomoku.board import Board
from gomoku.models import Move, Stone

from gomoku_brain.candidates import get_candidate_moves
from gomoku_brain.directions import DIRECTIONS as _DIRECTIONS
from gomoku_brain.search_budget import UNLIMITED, SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_detect import (
    _find_four_threats,
    _find_three_threats,
    _find_winning_move,
    _scan_context,
    _ScanCtx,
)
from gomoku_brain.threat_space import DEFAULT_THREAT_SPACE, ThreatSpace

# Cache entry: (proven, depth_searched, attack_move)
# * proven=True  -> winning attack found within ``depth_searched`` plies.
#                   Valid whenever the query depth is >= depth_searched.
# * proven=False -> no winning sequence within ``depth_searched`` plies.
#                   Valid whenever the query depth is <= depth_searched.
_CacheEntry = tuple[bool, int, "Move | None"]
# Keyed by (zobrist, attacker, space): the zobrist hash encodes the side to
# move, not the attacker, and one cache is shared by searches for both sides
# within a decision (e.g. the opponent's VCF probed with us to move).  A
# result holds only in the threat space it was computed in, so the space is
# part of the key and one cache may serve several spaces (#167).
_ThreatCache = dict[tuple[int, int, ThreatSpace], _CacheEntry]


# ---------------------------------------------------------------------------
# Terminal check
# ---------------------------------------------------------------------------


def _state_is_win(state: SearchState, row: int, col: int) -> bool:
    """Return True if the stone at ``(row, col)`` completes 5-in-a-row.

    Uses the JIT grid kernel; falls back to a Python loop if JIT is off.
    """
    from gomoku_brain.evaluate import _should_use_jit

    if _should_use_jit():
        from gomoku_brain.evaluate_jit import check_winner_grid, get_dirs

        return bool(check_winner_grid(state.grid, state.size, row, col, 5, get_dirs()))

    stone = state.at(row, col)
    if stone is Stone.EMPTY:
        return False
    size = state.size
    for dr, dc in _DIRECTIONS:
        count = 1
        r, c = row + dr, col + dc
        while 0 <= r < size and 0 <= c < size and state.at(r, c) is stone:
            count += 1
            r += dr
            c += dc
        r, c = row - dr, col - dc
        while 0 <= r < size and 0 <= c < size and state.at(r, c) is stone:
            count += 1
            r -= dr
            c -= dc
        if count >= 5:
            return True
    return False


# ---------------------------------------------------------------------------
# VCF — Victory by Continuous Fours
# ---------------------------------------------------------------------------


def _vcf_state(
    state: SearchState,
    stone: Stone,
    depth: int,
    cache: _ThreatCache,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    budget: SearchBudget = UNLIMITED,
) -> Move | None:
    """Recursive VCF worker operating on a mutable :class:`SearchState`.

    *space* chooses the attacker's fours (``fours``, ``split_fours``) and
    whether the defender blocks a four (``block_fours``).  *cache* entries
    are keyed by *space*, so one cache may serve several spaces.

    ``state`` is mutated via make/unmake during the search; on return the
    undo stack is always restored to the ply count at entry.  The public
    :func:`_vcf` wrapper builds a ``SearchState`` once and delegates here.
    """
    budget.checkpoint()
    if depth <= 0 or not space.fours:
        return None

    zh = (state.zobrist, int(stone), space)
    entry = cache.get(zh)
    if entry is not None:
        proven, stored_depth, stored_move = entry
        if proven and stored_depth <= depth:
            return stored_move
        if not proven and stored_depth >= depth:
            return None

    # One scan context per node, shared by the attacker enumeration and
    # the per-attack opponent probes below.  The probes run after *our*
    # stone is placed, but they detect *opponent* threats, so the
    # staleness contract (see :data:`_ScanCtx`) holds.
    ctx = _scan_context(state)
    threats = _find_four_threats(state, stone, ctx, space.split_fours)
    opp = stone.opponent()
    for attack, defence in threats:
        budget.checkpoint()
        state.make(attack.row, attack.col, stone)
        try:
            if _state_is_win(state, attack.row, attack.col):
                cache[zh] = (True, depth, attack)
                return attack

            # Opponent gets to respond — can they win first?
            if _find_winning_move(state, opp, ctx) is not None:
                continue

            # Unblockable, or the defender may not block (block_fours off).
            if defence is None or not space.block_fours:
                cache[zh] = (True, depth, attack)
                return attack

            # Only this block prevents five. Any counter-threat it actually
            # creates is present when we search the attacker's next turn.
            state.make(defence.row, defence.col, opp)
            try:
                if _vcf_state(state, stone, depth - 2, cache=cache, space=space, budget=budget) is not None:
                    cache[zh] = (True, depth, attack)
                    return attack
            finally:
                state.unmake()
        finally:
            state.unmake()

    budget.checkpoint()
    cache[zh] = (False, depth, None)
    return None


def _vcf(
    board: Board | SearchState,
    stone: Stone,
    depth: int,
    cache: _ThreatCache | None = None,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    budget: SearchBudget = UNLIMITED,
) -> Move | None:
    """Recursive VCF search.

    The attacker can only play moves that create four-threats; the
    defender must respond to each four-threat with the forced block.
    Returns the first attacking move of a winning sequence, or ``None``.

    ``cache`` is a transposition table scoped to a single top-level call —
    transposed positions (reached via different attack orderings) are
    resolved once and reused.  Accepts a Pydantic :class:`Board` or an
    existing :class:`SearchState` at the entry point; recursion uses the
    mutable state to avoid per-node allocations.
    """
    if depth <= 0:
        return None
    if cache is None:
        cache = {}
    state = board if isinstance(board, SearchState) else SearchState.from_board(board, stone)
    return _vcf_state(state, stone, depth, cache, space, budget)


# ---------------------------------------------------------------------------
# VCT — Victory by Continuous Threats (VCF + live-threes)
# ---------------------------------------------------------------------------


class BreakerTimeout(SearchTimeout):
    """Carry one confirmed defence without exposing an incomplete candidate set."""

    def __init__(self, defence: Move | None) -> None:
        super().__init__()
        self.defence = defence


def classify_vcf_breakers(
    board: Board | SearchState,
    candidates: list[Move],
    stone: Stone,
    vcf_depth: int,
    cache: _ThreatCache | None = None,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    budget: SearchBudget = UNLIMITED,
) -> tuple[list[Move], list[Move]]:
    """Classify VCF breakers as (durable, all).

    *space* is the opponent's VCF space; ``counter_fours`` enables the
    additional durability check when our move threatens five.

    A *breaker* is any candidate move that makes the opponent's VCF
    disappear when we play it.  A breaker is *durable* when the opponent
    cannot restore the VCF via their forced reply to any counter four-
    threat we happen to create.

    If our move already threatens five, play the forced block, then see
    whether we can keep the VCF broken on our next turn. Without a
    forced block there is no such continuation to check.

    ``cache`` is an optional shared VCF transposition table — when
    multiple VCF calls within one decision visit overlapping
    sub-positions (e.g. our breaker probes after attacker fours), reusing
    proofs across them avoids redundant deep search.

    Shared between :class:`ThreatBrain._vcf_aware_search` and
    :meth:`AlphaBetaBrain._root_vcf` so both enforce the same semantics.
    """
    state = board if isinstance(board, SearchState) else SearchState.from_board(board, stone)
    opp = stone.opponent()
    if cache is None:
        cache = {}
    breakers: list[Move] = []
    durable: list[Move] = []

    try:
        for move in candidates:
            budget.checkpoint()
            state.make(move.row, move.col, stone)
            try:
                if _vcf_state(state, opp, vcf_depth, cache=cache, space=space, budget=budget) is not None:
                    continue
                breakers.append(move)

                block = _find_winning_move(state, stone) if space.counter_fours else None
                if block is None:
                    durable.append(move)
                    continue

                state.make(block.row, block.col, opp)
                try:
                    if state.occ_count == state.size**2 or _find_winning_move(state, stone) is not None:
                        durable.append(move)
                        continue
                    for reply in get_candidate_moves(state):
                        state.make(reply.row, reply.col, stone)
                        try:
                            if _vcf_state(state, opp, vcf_depth, cache=cache, space=space, budget=budget) is None:
                                durable.append(move)
                                break
                        finally:
                            state.unmake()
                finally:
                    state.unmake()
            finally:
                state.unmake()
    except SearchTimeout as exc:
        # A move enters breakers only after its VCF check completes. A later
        # timeout during the counter-four check cannot certify durability.
        confirmed = durable or breakers
        raise BreakerTimeout(confirmed[0] if confirmed else None) from exc

    return durable, breakers


def _vct_three_replies(
    state: SearchState, stone: Stone, ctx: _ScanCtx | None, space: ThreatSpace
) -> dict[Move, set[tuple[int, int]]]:
    """Group directions by attack, preserving the detector's strongest-first order."""
    replies: dict[Move, set[tuple[int, int]]] = {}
    for attack, defences in _find_three_threats(state, stone, ctx, space.split_threes):
        cells = replies.setdefault(attack, set())
        if space.block_threes:
            cells.update((move.row, move.col) for move in defences)
    return replies


def _vct_defence_moves_state(
    state: SearchState,
    attack_move: Move,
    stone: Stone,
    ctx: _ScanCtx | None = None,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    *,
    three_replies: set[tuple[int, int]] | None = None,
    budget: SearchBudget = UNLIMITED,
) -> list[Move]:
    """Compute the full defence set for a three-threat played by *stone*.

    The three's own defences with ``space.block_threes``; cells where the
    defender makes a four with ``space.counter_fours``.

    Mirrors :func:`_vct_defence_moves` but operates on a mutable
    :class:`SearchState` — ``state`` is expected to be the pre-attack
    position and is returned to the same ply on exit.  ``ctx`` is an
    optional scan context for that pre-attack position.

    On the JIT path the per-candidate counter-four probe uses
    ``has_any_four_threat_grid`` (short-circuits on first hit) over
    a candidate list regenerated after each defender placement, replacing
    the previous full ``_find_four_threats`` enumeration.
    """
    from gomoku_brain.evaluate import _should_use_jit

    opp = stone.opponent()

    # An empty set is an already computed result, including when blocks are off.
    if three_replies is None and space.block_threes:
        three_replies = _vct_three_replies(state, stone, ctx, space).get(attack_move)
    end_cells = set(three_replies) if three_replies and space.block_threes else set()
    if not space.counter_fours:
        return [Move(row=r, col=c) for r, c in sorted(end_cells)]

    state.make(attack_move.row, attack_move.col, stone)
    try:
        if _should_use_jit():
            from gomoku_brain.evaluate_jit import (
                get_candidates_grid,
                get_dirs,
                has_any_four_threat_grid,
            )
            from gomoku_brain.grid_utils import occupied_coords

            dirs = get_dirs()
            opp_int = int(opp)
            size = state.size
            grid = state.grid  # mutable mirror updated by make/unmake

            for candidate in get_candidate_moves(state, radius=2):
                budget.checkpoint()
                if (candidate.row, candidate.col) in end_cells:
                    continue
                state.make(candidate.row, candidate.col, opp)
                try:
                    occ = occupied_coords(state)
                    cands = get_candidates_grid(grid, size, occ, 2)
                    if has_any_four_threat_grid(grid, size, cands, opp_int, dirs, space.split_counter_fours):
                        end_cells.add((candidate.row, candidate.col))
                finally:
                    state.unmake()
        else:
            for candidate in get_candidate_moves(state, radius=2):
                budget.checkpoint()
                if (candidate.row, candidate.col) in end_cells:
                    continue
                state.make(candidate.row, candidate.col, opp)
                try:
                    if _find_four_threats(state, opp, split=space.split_counter_fours):
                        end_cells.add((candidate.row, candidate.col))
                finally:
                    state.unmake()
    finally:
        state.unmake()

    return [Move(row=r, col=c) for r, c in sorted(end_cells)]


def _vct_defence_moves(board: Board, attack_move: Move, stone: Stone) -> list[Move]:
    """Board-accepting wrapper over :func:`_vct_defence_moves_state`.

    Production callers (``_vct_state``) operate on a ``SearchState`` and
    invoke ``_vct_defence_moves_state`` directly; this wrapper exists for
    tests that pass a Pydantic ``Board``.
    """
    state = SearchState.from_board(board, stone)
    return _vct_defence_moves_state(state, attack_move, stone)


def _vct_state(
    state: SearchState,
    stone: Stone,
    depth: int,
    vct_cache: _ThreatCache,
    vcf_cache: _ThreatCache,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    budget: SearchBudget = UNLIMITED,
) -> Move | None:
    """Recursive VCT worker operating on a mutable :class:`SearchState`.

    *space* chooses the threats and replies (see :class:`ThreatSpace`);
    ``vct_cache`` and ``vcf_cache`` entries are keyed by *space*, so each
    cache may serve several spaces.
    """
    budget.checkpoint()
    if depth <= 0:
        return None

    zh = (state.zobrist, int(stone), space)
    entry = vct_cache.get(zh)
    if entry is not None:
        proven, stored_depth, stored_move = entry
        if proven and stored_depth <= depth:
            return stored_move
        if not proven and stored_depth >= depth:
            return None

    # 1) Try VCF first (four-threats are stronger)
    vcf_result = _vcf_state(state, stone, depth, cache=vcf_cache, space=space, budget=budget)
    if vcf_result is not None:
        vct_cache[zh] = (True, depth, vcf_result)
        return vcf_result

    # 2) Try three-threats.  One scan context for this node, shared by the
    # attacker enumeration, per-attack defence sets (computed pre-attack),
    # and the post-attack opponent win probes (opponent hasn't moved).
    ctx = _scan_context(state)
    replies = _vct_three_replies(state, stone, ctx, space) if space.threes else {}
    opp = stone.opponent()
    for attack, cells in replies.items():
        budget.checkpoint()
        defence_moves = _vct_defence_moves_state(state, attack, stone, ctx, space, three_replies=cells, budget=budget)

        state.make(attack.row, attack.col, stone)
        try:
            if _state_is_win(state, attack.row, attack.col):
                vct_cache[zh] = (True, depth, attack)
                return attack

            if _find_winning_move(state, opp, ctx) is not None:
                continue

            # No reply at all proves the attack only when the space takes
            # the three's own defences away (block_threes off).
            all_refuted = bool(defence_moves) or not space.block_threes
            for defence in defence_moves:
                budget.checkpoint()
                if not state.is_empty(defence.row, defence.col):
                    continue
                state.make(defence.row, defence.col, opp)
                try:
                    if _vct_state(state, stone, depth - 2, vct_cache, vcf_cache, space, budget) is None:
                        all_refuted = False
                        break
                finally:
                    state.unmake()

            if all_refuted:
                vct_cache[zh] = (True, depth, attack)
                return attack
        finally:
            state.unmake()

    budget.checkpoint()
    vct_cache[zh] = (False, depth, None)
    return None


def _vct(
    board: Board | SearchState,
    stone: Stone,
    depth: int,
    vct_cache: _ThreatCache | None = None,
    vcf_cache: _ThreatCache | None = None,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    budget: SearchBudget = UNLIMITED,
) -> Move | None:
    """Recursive VCT search.

    The attacker plays four-threats *and* live-three threats.  The
    defender tries all reasonable defence moves: every cell that stops
    the three from becoming a live four (the ends, plus the far cell when
    one side is short of room; for a split three also the gap) **and**
    any move that creates a counter four-threat.

    ``vct_cache`` memoises VCT results across transpositions in the current
    top-level call.  ``vcf_cache`` is a separate table shared with the inner
    ``_vcf`` probes — VCT and VCF prove different properties, so their
    entries cannot be mixed, but within a single VCT search the same VCF
    sub-positions are re-visited repeatedly and benefit from caching.
    """
    if depth <= 0:
        return None
    if vct_cache is None:
        vct_cache = {}
    if vcf_cache is None:
        vcf_cache = {}
    state = board if isinstance(board, SearchState) else SearchState.from_board(board, stone)
    return _vct_state(state, stone, depth, vct_cache, vcf_cache, space, budget)
