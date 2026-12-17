"""Proof-Number Search (PNS) in threat-space for Gomoku.

Implements the PN1 algorithm (Allis 1994) restricted to threat moves:

- **OR nodes (attacker)**: children are four-threats and live-three threats;
  when enabled for a breaker probe and the defender has a VCF, the root's
  children are the moves that break it instead.  The attacker wins if *any*
  child is proved.
- **AND nodes (defender)**: children are threat-relevant moves -- direct
  blocks and counter-threats.  The attacker wins only if *every* child is
  proved.

Proof numbers guide the search toward the *most-provable* subtree,
disproof numbers toward the *most-disprovable*.  The search terminates
when the root is proved (forced win found), disproved (no forced win),
or the node budget is exhausted.

The search runs on a graph: positions reached through different move
orders share one node (keyed by Zobrist hash), and moves live on the
edges.  Nodes store no positions; a single mutable :class:`SearchState`
retains the common prefix between successive paths and replays
only the changed suffix, so no Pydantic ``Board`` is allocated per
node.  :func:`pns_threat_status` reports whether the root was proved,
disproved, or left unknown when the budget ran out.
"""

import threading
import time
from dataclasses import dataclass, replace
from enum import Enum, auto
from functools import cache

from gomoku.board import Board
from gomoku.models import Move, Stone

from gomoku_brain.candidates import get_candidate_moves
from gomoku_brain.search_budget import UNLIMITED, SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_detect import (
    _find_four_threats,
    _find_three_threats,
    _find_winning_move,
    _has_unblockable_four,
    _scan_context,
    _ScanCtx,
)
from gomoku_brain.threat_search import _state_is_win, _vcf_state, classify_vcf_breakers
from gomoku_brain.threat_space import DEFAULT_THREAT_SPACE, ThreatSpace

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

INF = 1_000_000_000  # Practical infinity for proof/disproof numbers


@cache
def _defender_vcf_space(space: ThreatSpace) -> ThreatSpace:
    """View *space* from the defender's side for an incoming VCF.

    The defender attacks with the counter-four patterns that the PNS
    configuration allows, while the original attacker answers with its own
    four patterns. Other fields do not participate in VCF search.
    """
    return replace(
        space,
        fours=space.counter_fours,
        split_fours=space.split_counter_fours,
        threes=False,
        split_threes=False,
        counter_fours=space.fours,
        split_counter_fours=space.split_fours,
    )


# Position table for one search: zobrist hash -> the node for that
# position.  A position reached through a different move order links to
# the node that already exists, so the search runs on a DAG instead of
# re-searching the same subtree per move order — 30-65% of all
# expansions in unproductive searches used to be such repeats.
#
# Sharing is sound because a node's status is a pure property of its
# position: stones are only ever added (no repetition, so the graph is
# acyclic), and the node/time budget never marks anything solved.  The
# hash encodes the side to move, and attacker/defender strictly
# alternate, so one key never maps to both an OR and an AND node.
_NodeTable = dict[int, "_PNSNode"]


class _NodeType(Enum):
    OR = auto()  # attacker to move
    AND = auto()  # defender to move


# ---------------------------------------------------------------------------
# PNS Node
# ---------------------------------------------------------------------------


Cell = tuple[int, int]  # (row, col): how moves are kept inside the search


class _PNSNode:
    """A single position in the proof-number search graph.

    The position itself is materialised on demand by replaying edge
    moves into the shared :class:`SearchState` owned by
    :func:`pns_threat_search`.  Moves live on the edges (``moves[i]``
    leads to ``children[i]``) because a node can have several parents.
    """

    __slots__ = (
        "best_index",
        "children",
        "disproof",
        "expanded",
        "moves",
        "node_type",
        "proof",
    )

    def __init__(self, node_type: _NodeType) -> None:
        self.node_type = node_type
        self.expanded = False
        self.children: list[_PNSNode] = []
        self.moves: list[Cell] = []
        # Initial proof/disproof: 1/1 for unknown nodes
        self.proof = 1
        self.disproof = 1
        # Index of the most-proving child, cached by ``_update_ancestors``
        # so ``_select_mpn`` walks the graph in O(depth).
        self.best_index = -1


# ---------------------------------------------------------------------------
# Fast detection for the search loop
# ---------------------------------------------------------------------------
#
# Inside the search, moves are plain (row, col) tuples and the JIT kernels
# are called directly on the node's scan context: building a validated
# ``Move`` per threat and going through the detector wrappers was a large
# share of PNS's time.  Each helper returns the same cells, in the same
# order, as the wrapper it replaces; without a context (JIT off) it falls
# back to the wrapper.

_KERNELS: tuple | None = None


def _kernels() -> tuple:
    global _KERNELS
    if _KERNELS is None:
        from gomoku_brain.evaluate_jit import (
            check_winner_grid,
            find_four_threats_grid,
            find_three_threats_grid,
            find_winning_move_grid,
        )

        _KERNELS = (find_four_threats_grid, find_three_threats_grid, find_winning_move_grid, check_winner_grid)
    return _KERNELS


def _win_cell(state: SearchState, stone: Stone, ctx: _ScanCtx | None) -> Cell | None:
    """A cell where *stone* completes five now, or None (``_find_winning_move``)."""
    if ctx is None:
        move = _find_winning_move(state, stone, ctx)
        return None if move is None else (move.row, move.col)
    grid, size, candidates, dirs = ctx
    found = _kernels()[2](grid, size, candidates, int(stone), dirs)
    return None if found.shape[0] == 0 else (int(found[0, 0]), int(found[0, 1]))


def _is_five(state: SearchState, row: int, col: int, ctx: _ScanCtx | None) -> bool:
    """Does the stone at (row, col) complete five (``_state_is_win``)?"""
    if ctx is None:
        return _state_is_win(state, row, col)
    return bool(_kernels()[3](state.grid, state.size, row, col, 5, ctx[3]))


def _attack_cells(state: SearchState, attacker: Stone, ctx: _ScanCtx | None, space: ThreatSpace) -> list[Cell]:
    """The attacker's threat moves, fours first (unblockable ones first),
    then threes (most lines first), as ``_find_four_threats`` and
    ``_find_three_threats`` order them; repeats are left to the caller."""
    cells: list[Cell] = []
    if ctx is None:
        if space.fours:
            cells += [(a.row, a.col) for a, _d in _find_four_threats(state, attacker, ctx, space.split_fours)]
        if space.threes:
            cells += [(a.row, a.col) for a, _d in _find_three_threats(state, attacker, ctx, space.split_threes)]
        return cells
    grid, size, candidates, dirs = ctx
    four_kernel, three_kernel, _win, _five = _kernels()
    if space.fours:
        rows = four_kernel(grid, size, candidates, int(attacker), dirs, space.split_fours).tolist()
        cells += [(r[0], r[1]) for r in rows if r[2] < 0]
        cells += [(r[0], r[1]) for r in rows if r[2] >= 0]
    if space.threes:
        rows = three_kernel(grid, size, candidates, int(attacker), dirs, space.split_threes).tolist()
        threes = [(r[0], r[1]) for r in rows]
        degree: dict[Cell, int] = {}
        for cell in threes:
            degree[cell] = degree.get(cell, 0) + 1
        threes.sort(key=lambda cell: -degree[cell])
        cells += threes
    return cells


# ---------------------------------------------------------------------------
# Evaluation of leaf nodes
# ---------------------------------------------------------------------------


def _mark(node: _PNSNode, proved: bool) -> None:
    """Mark ``node`` as solved."""
    if proved:
        node.proof = 0
        node.disproof = INF
    else:
        node.proof = INF
        node.disproof = 0


def _evaluate_leaf(
    node: _PNSNode,
    state: SearchState,
    attacker: Stone,
    ctx: _ScanCtx | None = None,
) -> None:
    """Lightweight leaf evaluation: check immediate wins only.

    ``state`` must already reflect the position at ``node``.  Full
    threat-existence detection is deferred to expansion time — if an OR
    node has no threats, expansion produces no children and the node is
    disproved then.

    ``ctx`` is the expanding parent's scan context.  Leaf evaluation
    always probes the side that did *not* play the move leading to the
    leaf, so the parent's candidate snapshot is still valid for it (see
    the staleness contract on ``_ScanCtx``).
    """
    defender = attacker.opponent()

    if node.node_type is _NodeType.OR:
        if _win_cell(state, attacker, ctx) is not None:
            node.proof = 0
            node.disproof = INF
            return
    else:
        if _win_cell(state, defender, ctx) is not None:
            node.proof = INF
            node.disproof = 0
            return

    node.proof = 1
    node.disproof = 1


# ---------------------------------------------------------------------------
# Smart defence generation for AND nodes
# ---------------------------------------------------------------------------


def _pns_defence_moves(
    state: SearchState,
    attacker: Stone,
    ctx: _ScanCtx | None = None,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
) -> list[Move]:
    """:func:`_pns_defence_cells` as ``Move`` objects."""
    return [Move(row=r, col=c) for r, c in _pns_defence_cells(state, attacker, ctx, space)]


def _pns_defence_cells(
    state: SearchState,
    attacker: Stone,
    ctx: _ScanCtx | None = None,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    budget: SearchBudget = UNLIMITED,
) -> list[Cell]:
    """Compute defender moves for an AND node: blocks + counter-threats.

    Includes, each when its *space* field is on:
    1. Forced blocks of the attacker's fours (``block_fours``).
    2. Cells that stop the attacker's threes (``block_threes``).
    3. The defender's own fours (``counter_fours``, ``split_counter_fours``).
    4. The defender's own threes (``counter_threes``, ``split_counter_threes``).
    5. Every cell that defuses an attacker's unblockable-four threat
       (``unblockable_four_defences``; see :func:`_unblockable_four_defences`).

    The attacker's fours and threes are read with the *space*'s attack
    fields, so every attack the search plays has its blocks here.  Each
    kind left out lets the search prove wins that kind of reply refutes.

    On the JIT path the four detection routines share one scan context —
    ``ctx`` (the expanding node's context, built at the node's own
    position) when provided, else one derived here.
    """
    defender = attacker.opponent()
    cells: set[tuple[int, int]] = set()

    if ctx is None:
        ctx = _scan_context(state)
    if ctx is not None:
        from gomoku_brain.evaluate_jit import find_four_threats_grid, find_three_threats_grid

        grid, size, candidates, dirs = ctx

        atk_int = int(attacker)
        def_int = int(defender)

        # 1) Attacker fours — forced blocks (or attack cell if unblockable).
        if space.block_fours:
            atk_fours = find_four_threats_grid(grid, size, candidates, atk_int, dirs, space.split_fours)
            for i in range(atk_fours.shape[0]):
                ar = int(atk_fours[i, 0])
                ac = int(atk_fours[i, 1])
                dr_end = int(atk_fours[i, 2])
                if dr_end < 0:
                    cells.add((ar, ac))
                else:
                    cells.add((dr_end, int(atk_fours[i, 3])))

        # 2) Attacker threes — the cells that stop every live four they
        #    can become (both ends of a straight three, plus the far cell
        #    when one side is short of room; the gap and both ends of a
        #    split three).
        if space.block_threes:
            atk_threes = find_three_threats_grid(grid, size, candidates, atk_int, dirs, space.split_threes)
            for i in range(atk_threes.shape[0]):
                for j in (2, 4, 6):
                    if atk_threes[i, j] >= 0:
                        cells.add((int(atk_threes[i, j]), int(atk_threes[i, j + 1])))

        # 3) Defender's own four-threats (counter-fours).
        if space.counter_fours:
            def_fours = find_four_threats_grid(grid, size, candidates, def_int, dirs, space.split_counter_fours)
            for i in range(def_fours.shape[0]):
                cells.add((int(def_fours[i, 0]), int(def_fours[i, 1])))

        # 4) Defender's own three-threats (counter-threes).
        if space.counter_threes:
            def_threes = find_three_threats_grid(grid, size, candidates, def_int, dirs, space.split_counter_threes)
            for i in range(def_threes.shape[0]):
                cells.add((int(def_threes[i, 0]), int(def_threes[i, 1])))
    else:
        # 1) Forced blocks of attacker fours
        if space.block_fours:
            for attack, block in _find_four_threats(state, attacker, split=space.split_fours):
                if block is not None:
                    cells.add((block.row, block.col))
                else:
                    cells.add((attack.row, attack.col))

        # 2) Cells that stop the attacker's threes
        if space.block_threes:
            for _attack, defs in _find_three_threats(state, attacker, split=space.split_threes):
                for d in defs:
                    cells.add((d.row, d.col))

        # 3) Defender's own four-threats (counter-fours)
        if space.counter_fours:
            for attack, _block in _find_four_threats(state, defender, split=space.split_counter_fours):
                cells.add((attack.row, attack.col))

        # 4) Defender's own three-threats (counter-threes)
        if space.counter_threes:
            for attack, _defs in _find_three_threats(state, defender, split=space.split_counter_threes):
                cells.add((attack.row, attack.col))

    # 5) Attacker threats of an unblockable four (a live four, or a
    #    double four, next move).  Occupying the attack cell is only one
    #    defence: taking either end of the would-be four, for one, leaves
    #    the attacker a four that can be blocked.  Missing those let the
    #    search "prove" wins the defender can refute.
    if space.unblockable_four_defences:
        budget.checkpoint()
        cells |= _unblockable_four_defences(state, attacker, ctx, space.split_fours, budget)

    return sorted(cell for cell in cells if state.is_empty(*cell))


def _unblockable_four_defences(
    state: SearchState, attacker: Stone, ctx: _ScanCtx | None, split: bool = True, budget: SearchBudget = UNLIMITED
) -> set[tuple[int, int]]:
    """Cells after which the attacker no longer has an unblockable four.

    Empty when the attacker has no such threat.  Tried over the node's
    candidate cells: any cell that can affect a four lies within the
    candidate radius of the attacker's stones.  On the JIT path
    :func:`~gomoku_brain.evaluate_jit.unblockable_four_defences_grid` only
    tries the candidates on the lines of the attacker's unblockable cells
    and only re-checks those cells — the same answer, a fraction of the
    work.  It reuses *ctx*, which stays valid because only the defender
    moves (see the staleness contract on ``_ScanCtx``).
    """
    defender = attacker.opponent()
    if ctx is not None:
        from gomoku_brain.evaluate_jit import unblockable_four_defences_grid

        grid, size, candidates, dirs = ctx
        found = unblockable_four_defences_grid(grid, size, candidates, int(attacker), int(defender), dirs, split)
        return {(int(found[i, 0]), int(found[i, 1])) for i in range(found.shape[0])}

    if not _has_unblockable_four(state, attacker, ctx, split):
        return set()
    cells = [(m.row, m.col) for m in get_candidate_moves(state)]
    defences: set[tuple[int, int]] = set()
    for r, c in cells:
        budget.checkpoint()
        if not state.is_empty(r, c):
            continue
        state.make(r, c, defender)
        try:
            if not _has_unblockable_four(state, attacker, ctx, split):
                defences.add((r, c))
        finally:
            state.unmake()
    return defences


# ---------------------------------------------------------------------------
# Expansion
# ---------------------------------------------------------------------------


def _child_at(state: SearchState, node_type: _NodeType, table: _NodeTable) -> tuple[_PNSNode, bool]:
    """Return ``(node, is_new)`` for the position ``state`` is currently at."""
    key = state.zobrist
    child = table.get(key)
    if child is not None:
        return child, False
    child = _PNSNode(node_type)
    table[key] = child
    return child, True


def _link(node: _PNSNode, child: _PNSNode, move: Cell) -> None:
    node.children.append(child)
    node.moves.append(move)


def _expand(
    node: _PNSNode,
    state: SearchState,
    attacker: Stone,
    table: _NodeTable,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    vcf_depth: int = 20,
    check_root_counterattacks: bool = False,
    budget: SearchBudget = UNLIMITED,
) -> int:
    """Generate children for ``node``; return how many new nodes were created.

    Precondition: ``state`` is at ``node``'s position.  Postcondition:
    ``state`` is restored to ``node``'s position (intermediate
    make/unmake cycles are balanced by ``try`` / ``finally`` blocks).

    A child whose position already has a node (reached earlier through
    another move order) is linked rather than created, and keeps
    whatever that node has already learned.

    One scan context is built per expansion and shared across every
    detection call — node-level enumeration runs at the context's own
    position, and all post-make probes target the side that did not
    just move, so the staleness contract on ``_ScanCtx`` holds.
    """
    node.expanded = True
    defender = attacker.opponent()
    ctx = _scan_context(state)
    created = 0

    if node.node_type is _NodeType.OR:
        # Attacker moves: four-threats and three-threats only.

        # Immediate win — the node is proved without materialising a child.
        if _win_cell(state, attacker, ctx) is not None:
            _mark(node, True)
            return 0

        # If defender has an immediate win, attacker must block it.
        def_win = _win_cell(state, defender, ctx)
        if def_win is not None:
            if state.is_empty(*def_win):
                state.make(def_win[0], def_win[1], attacker)
                try:
                    child, is_new = _child_at(state, _NodeType.AND, table)
                    if is_new:
                        created += 1
                        _evaluate_leaf(child, state, attacker, ctx)
                    _link(node, child, def_win)
                finally:
                    state.unmake()
            else:
                _mark(node, False)
            _update_ancestors(node)
            return created

        # A defender VCF constrains the attacker to moves that break it. Such
        # a move may be quiet in the attacker's threat space, yet start a
        # forced win after neutralising the incoming sequence.
        defender_vcf = None
        defender_vcf_cache = None
        defender_space = None
        if check_root_counterattacks and vcf_depth > 0:
            defender_space = _defender_vcf_space(space)
            if defender_space.fours:
                defender_vcf_cache = {}
                defender_vcf = _vcf_state(
                    state,
                    defender,
                    vcf_depth,
                    cache=defender_vcf_cache,
                    space=defender_space,
                    budget=budget,
                )
        if defender_vcf is not None:
            assert defender_space is not None
            assert defender_vcf_cache is not None
            _, breakers = classify_vcf_breakers(
                state,
                get_candidate_moves(state),
                attacker,
                vcf_depth,
                cache=defender_vcf_cache,
                space=defender_space,
                budget=budget,
            )
            ranked_breakers: list[tuple[int, Cell]] = []
            for move in breakers:
                budget.checkpoint()
                state.make(move.row, move.col, attacker)
                try:
                    # Prefer the breaker that creates the richest attacking
                    # continuation. PNS resolves an OR node as soon as one
                    # child is proved, so this ordering avoids spending the
                    # budget disproving a passive block first.
                    priority = len(_attack_cells(state, attacker, _scan_context(state), space))
                    ranked_breakers.append((-priority, (move.row, move.col)))
                finally:
                    state.unmake()
            ranked_breakers.sort()
            attack_cells = [cell for _priority, cell in ranked_breakers]
        else:
            # Four-threats first (stronger), then live-three threats.
            attack_cells = _attack_cells(state, attacker, ctx, space)

        # A cell that occurs through several patterns is tried once.
        seen_moves: set[Cell] = set()
        for attack in attack_cells:
            budget.checkpoint()
            if attack in seen_moves:
                continue
            seen_moves.add(attack)
            row, col = attack

            state.make(row, col, attacker)
            try:
                if _is_five(state, row, col, ctx):
                    child, is_new = _child_at(state, _NodeType.AND, table)
                    created += is_new
                    _mark(child, True)
                    _link(node, child, attack)
                    _update_ancestors(node)
                    return created

                # The defender cannot win first: this node has no defender
                # five (``def_win`` above), and an attacker's stone cannot
                # make one.  That check is all ``_evaluate_leaf`` would do
                # for an AND child, so a new node keeps its 1/1 defaults.
                child, is_new = _child_at(state, _NodeType.AND, table)
                created += is_new
                _link(node, child, attack)
            finally:
                state.unmake()

        if not node.children:
            # No viable attack moves -> disproved
            _mark(node, False)

    else:
        # AND node: defender responds with blocks + counter-threats.

        # If attacker can win immediately, defender MUST block at that cell.
        # If attacker has multiple winning cells (e.g. live four), the
        # node is effectively proved — defender can only block one.
        atk_win = _win_cell(state, attacker, ctx)
        if atk_win is not None:
            state.make(atk_win[0], atk_win[1], defender)
            try:
                if _win_cell(state, attacker, ctx) is not None:
                    # Multiple winning cells — defender can't block all → proved
                    _mark(node, True)
                    return 0
                child, is_new = _child_at(state, _NodeType.OR, table)
                created += is_new
                if _is_five(state, atk_win[0], atk_win[1], ctx):
                    # Defender's block itself completes five for defender
                    # (rare but possible: defender had own 4-in-a-row through
                    # the block cell).  Disprove this OR-child.
                    _mark(child, False)
                # The post-block scan already ruled out an attacker win.
                # New OR children start at 1/1, transpositions keep their values.
                _link(node, child, atk_win)
                _update_ancestors(node)
                return created
            finally:
                state.unmake()

        defences = _pns_defence_cells(state, attacker, ctx, space, budget)

        if not defences:
            # A quiet reply can still refute the attack. With no tactical
            # candidates, try every legal reply before claiming a proof.
            defences = [(r, c) for r in range(state.size) for c in range(state.size) if state.is_empty(r, c)]
            if not defences:
                _mark(node, False)  # Full board without five: draw.
                return 0

        for cand in defences:
            budget.checkpoint()
            state.make(cand[0], cand[1], defender)
            try:
                child, is_new = _child_at(state, _NodeType.OR, table)
                created += is_new
                if _is_five(state, cand[0], cand[1], ctx):
                    _mark(child, False)
                    _link(node, child, cand)
                    _update_ancestors(node)
                    return created
                # No attacker win existed before this reply. Adding a defender
                # stone cannot create one, so a new OR child stays at 1/1.
                _link(node, child, cand)
            finally:
                state.unmake()

    _update_ancestors(node)
    return created


# ---------------------------------------------------------------------------
# Proof/disproof number update
# ---------------------------------------------------------------------------


def _update_ancestors(node: _PNSNode) -> None:
    """Recompute proof/disproof from children (non-recursive; called bottom-up).

    Also caches the index of the most-proving / most-disproving child in
    ``node.best_index`` so :func:`_select_mpn` can walk the graph in
    O(depth) rather than O(depth × branching).
    """
    children = node.children
    if not children:
        return

    best_index = 0
    if node.node_type is _NodeType.OR:
        best_proof = children[0].proof
        dp_sum = 0
        for i, c in enumerate(children):
            if c.proof < best_proof:
                best_index = i
                best_proof = c.proof
            dp_sum += c.disproof
        node.proof = best_proof
        node.disproof = min(dp_sum, INF)
    else:
        best_disproof = children[0].disproof
        pn_sum = 0
        for i, c in enumerate(children):
            if c.disproof < best_disproof:
                best_index = i
                best_disproof = c.disproof
            pn_sum += c.proof
        node.proof = min(pn_sum, INF)
        node.disproof = best_disproof
    node.best_index = best_index


# ---------------------------------------------------------------------------
# MPN selection with path tracking
# ---------------------------------------------------------------------------


def _select_mpn(node: _PNSNode) -> tuple[_PNSNode, list[_PNSNode], list[Cell]]:
    """Walk from root to the most-proving leaf.

    Returns ``(leaf, path, moves)`` where ``moves[i]`` is the edge from
    ``path[i]`` to ``path[i + 1]``.  Uses the ``best_index`` cached by
    :func:`_update_ancestors`.  With shared nodes a cached index can be
    stale (the child was updated through another parent); the walk then
    ends on an already-solved node and the caller's backpropagation
    refreshes the whole path, so the next walk is exact.
    """
    path = [node]
    moves: list[Cell] = []
    current = node
    while current.expanded and current.children:
        i = current.best_index
        moves.append(current.moves[i])
        current = current.children[i]
        path.append(current)
    return current, path, moves


# ---------------------------------------------------------------------------
# Path-based backpropagation
# ---------------------------------------------------------------------------


def _backpropagate_path(path: list[_PNSNode]) -> None:
    """Update proof/disproof numbers along the selection path only (bottom-up).

    O(path_length) per call instead of O(graph_size).
    """
    for node in reversed(path):
        if node.expanded and node.children:
            _update_ancestors(node)


# ---------------------------------------------------------------------------
# Main PNS entry point
# ---------------------------------------------------------------------------


class PNSStatus(Enum):
    """Outcome of a threat-space proof-number search."""

    PROVED = auto()  # the attacker has a forced win
    DISPROVED = auto()  # no forced win in the searched threat space (not game-theoretic safety)
    UNKNOWN = auto()  # no resolution before budget exhaustion or cancellation


@dataclass(slots=True)
class PNSTrace:
    """One optional per-call sample. Limits and times are seconds relative to PNS entry."""

    status: str = "SKIPPED"
    reasons: tuple[str, ...] = ()
    nodes: int = 0
    iterations: int = 0
    elapsed: float = 0.0
    stage_limit: float = 0.0
    parent_limit: float | None = None
    remaining: float | None = None
    defence_seconds: float | None = None
    wins: tuple[str, ...] = ()


def pns_threat_status(
    board: Board | SearchState,
    stone: Stone,
    max_nodes: int = 10_000,
    max_time_s: float = 5.0,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    stop: threading.Event | None = None,
    vcf_depth: int = 20,
    check_root_counterattacks: bool = False,
    budget: SearchBudget | None = None,
    *,
    trace: PNSTrace | None = None,
) -> tuple[PNSStatus, Move | None]:
    """Run Proof-Number Search in threat-space and report how it ended.

    Returns ``(PROVED, first winning move)``, ``(DISPROVED, None)`` when
    the search established that *stone* has no forced win by threats,
    or ``(UNKNOWN, None)`` when the budget ran out first.  Telling the
    last two apart matters to callers that use "no forced win" to pick a
    defence.  ``DISPROVED`` is scoped to the threat space: quiet moves are
    outside it (see ``docs/adr/0001-tactical-search-contracts.md``).

    *space* chooses the attacker's threats and the defender's replies (see
    :class:`gomoku_brain.threat_space.ThreatSpace`); the default is the
    brain's measured configuration.

    Setting *stop* (from another thread) ends the search like a spent
    budget: it returns ``UNKNOWN`` unless it has already finished.

    With *check_root_counterattacks*, the root first checks whether the
    defender has a VCF (*vcf_depth* bounds it).  If so, the attacker must
    answer it, and the moves that break it become the root's children: such
    a move may be quiet in the attacker's threat space yet start its win.
    This opt-in check is used when deciding whether a candidate is safe;
    normal PNS calls avoid its cost.

    ``max_nodes`` counts distinct positions.  Accepts an existing
    :class:`SearchState` to skip the per-call Pydantic→bitboard
    round-trip; the search restores the state to its starting ply on
    every exit, so the caller's state is unchanged on
    return.
    """
    attacker = stone
    defender = attacker.opponent()

    state = board if isinstance(board, SearchState) else SearchState.from_board(board, stone)
    parent = budget if budget is not None else SearchBudget(clock=time.monotonic)
    start = parent.clock()
    stage = replace(parent.with_stop(stop), deadline=min(parent.deadline, start + max_time_s))
    table: _NodeTable = {}
    # Guard against repeated stale path repairs without new nodes.
    iterations_left = max_nodes * 4

    def finish(status: PNSStatus, move: Move | None = None) -> tuple[PNSStatus, Move | None]:
        if trace is not None:
            end = stage.clock()
            trace.status = status.name
            trace.nodes = len(table)  # includes partial expansions on timeout
            trace.iterations = max_nodes * 4 - iterations_left
            trace.elapsed = end - start
            trace.stage_limit = max_time_s
            trace.wins = ()
            trace.parent_limit = trace.remaining = None
            if parent.deadline != float("inf"):
                trace.parent_limit = max(0.0, parent.deadline - start)
                trace.remaining = max(0.0, parent.deadline - end)
            reasons = []
            if status is PNSStatus.UNKNOWN:
                if any(event.is_set() for event in stage.stops):
                    reasons.append("cancelled")
                if end >= stage.deadline:
                    if stage.deadline == parent.deadline:
                        reasons.append("parent_deadline")
                    if stage.deadline < parent.deadline or start + max_time_s <= parent.deadline:
                        reasons.append("stage_deadline")
                if table and len(table) >= max_nodes:
                    reasons.append("node_limit")
                if table and iterations_left == 0:
                    reasons.append("iteration_guard")
            else:
                reasons.append("solved")
            trace.reasons = tuple(reasons) or ("unresolved",)
            if move is not None:
                trace.wins = tuple(
                    str(Move(row=r, col=c))
                    for child, (r, c) in zip(root.children, root.moves, strict=True)
                    if child.proof == 0
                ) or (str(move),)
        return status, move

    if stage.expired():
        return finish(PNSStatus.UNKNOWN)
    root = _PNSNode(_NodeType.OR)
    table[state.zobrist] = root
    _evaluate_leaf(root, state, attacker)
    if stage.expired():
        return finish(PNSStatus.UNKNOWN)

    if root.proof == 0:
        return finish(PNSStatus.PROVED, _find_winning_move(state, stone))
    if root.disproof == 0:
        return finish(PNSStatus.DISPROVED)
    nodes_created = 1

    entry_ply = state.ply
    previous: list[Cell] = []
    try:
        while root.proof != 0 and root.disproof != 0 and nodes_created < max_nodes and iterations_left > 0:
            iterations_left -= 1
            if stage.expired():
                break

            # 1) Select the most-proving node.
            mpn, path, moves = _select_mpn(root)

            # 2) Sibling selections often share most of their edges. Keep that
            # prefix in the caller's state; transpositions alone do not imply
            # that the two move sequences were identical.
            common = 0
            for old, new in zip(previous, moves, strict=False):
                if old != new:
                    break
                common += 1
            for _ in range(len(previous) - common):
                state.unmake()
            for depth in range(common, len(moves)):
                row, col = moves[depth]
                state.make(row, col, defender if depth & 1 else attacker)
            previous = moves

            try:
                # A stale path can reach a solved leaf that was never expanded.
                # Preserve its result and refresh the ancestors below.
                if not mpn.expanded and mpn.proof != 0 and mpn.disproof != 0:
                    nodes_created += _expand(
                        mpn,
                        state,
                        attacker,
                        table,
                        space,
                        vcf_depth,
                        check_root_counterattacks and mpn is root,
                        stage,
                    )

                # 4) Backpropagate along the selection path only.
                stage.checkpoint()
                _backpropagate_path(path)
            except SearchTimeout:
                # The DAG is private to this call. Never propagate an incomplete
                # AND/OR node or interpret the partial table as a solved root.
                return finish(PNSStatus.UNKNOWN)
    finally:
        while state.ply > entry_ply:
            state.unmake()

    if root.proof == 0:
        # Root is OR -> return the move to a proved child.
        for child, move in zip(root.children, root.moves, strict=True):
            if child.proof == 0:
                return finish(PNSStatus.PROVED, Move(row=move[0], col=move[1]))
    if root.disproof == 0:
        return finish(PNSStatus.DISPROVED)
    return finish(PNSStatus.UNKNOWN)


def pns_threat_search(
    board: Board | SearchState,
    stone: Stone,
    max_nodes: int = 10_000,
    max_time_s: float = 5.0,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
) -> Move | None:
    """Return the first move of a forced win for *stone*, or ``None``.

    ``None`` covers both "no forced win" and "budget ran out"; use
    :func:`pns_threat_status` when the difference matters.
    """
    status, move = pns_threat_status(board, stone, max_nodes, max_time_s, space)
    return move if status is PNSStatus.PROVED else None
