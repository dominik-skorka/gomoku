"""Move-classification helpers for ``AlphaBetaBrain``.

Pure pattern-scanning helpers that decide whether a candidate move is
*tactically interesting* — used for move ordering, threat extensions,
and quiescence triggering inside :mod:`gomoku_brain.alphabeta`.

Each function dispatches to a Numba JIT kernel when available and falls
back to a pure-Python scan otherwise.  All helpers accept either a
Pydantic :class:`Board`, a :class:`_GridBoard`, or a
:class:`SearchState` — the line scanners only read cell values, never
mutate state.
"""

import numpy as np
from gomoku.interfaces import BoardView
from gomoku.models import Move, Stone
from gomoku.rules import check_winner

from gomoku_brain.directions import DIRECTIONS as _DIRECTIONS
from gomoku_brain.evaluate import evaluate_board
from gomoku_brain.line_patterns import five_cells_through, three_defences
from gomoku_brain.search_budget import UNLIMITED, SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState


def _check_win(board: BoardView, move: Move) -> bool:
    """Return True if *move* creates a winning line on *board*.

    Dispatches to JIT ``check_winner_grid`` when *board* is a ``_GridBoard``
    or a ``SearchState``, otherwise falls back to ``check_winner``.
    """
    from gomoku_brain.grid_utils import _GridBoard
    from gomoku_brain.search_state import SearchState

    if isinstance(board, _GridBoard | SearchState):
        from gomoku_brain.evaluate_jit import check_winner_grid, get_dirs

        return check_winner_grid(board.grid, board.size, move.row, move.col, 5, get_dirs())
    return check_winner(board, move) is not None


def _count_open_threes_at(board: BoardView, row: int, col: int, stone: Stone) -> int:
    """Count open-three lines through (row, col) if *stone* were placed there.

    An open-three is exactly 3 consecutive stones (including the hypothetical
    one at *row*, *col*) with both ends empty.  Returns 0-4.
    """
    size = board.size
    open_threes = 0
    for dr, dc in _DIRECTIONS:
        count = 1  # the stone we'd place
        # Positive direction
        pr, pc = row + dr, col + dc
        while 0 <= pr < size and 0 <= pc < size and board.at(pr, pc) is stone:
            count += 1
            pr += dr
            pc += dc
        end1_open = 0 <= pr < size and 0 <= pc < size and board.at(pr, pc) is Stone.EMPTY
        # Negative direction
        nr, nc = row - dr, col - dc
        while 0 <= nr < size and 0 <= nc < size and board.at(nr, nc) is stone:
            count += 1
            nr -= dr
            nc -= dc
        end2_open = 0 <= nr < size and 0 <= nc < size and board.at(nr, nc) is Stone.EMPTY
        if count == 3 and end1_open and end2_open:
            open_threes += 1
    return open_threes


def _split_threats(
    board: BoardView,
    moves: list[Move],
    stone: Stone,
    *,
    include_forks: bool = False,
) -> tuple[list[Move], list[Move]]:
    """Partition *moves* into (threat_moves, non_threat_moves).

    A move is a threat if placing *stone* or *opponent* there creates >= 4
    in a row.  When *include_forks* is True, moves that create a double-three
    fork (2+ open threes) for either side are also promoted.
    Dispatches to JIT when enabled.
    """
    from gomoku_brain.evaluate import _should_use_jit

    if _should_use_jit():
        from gomoku_brain.evaluate_jit import get_dirs, is_four_threat
        from gomoku_brain.grid_utils import board_to_grid

        grid = board_to_grid(board)
        size = board.size
        stone_int = int(stone)
        opp_int = int(stone.opponent())
        dirs = get_dirs()
        threat_list: list[Move] = []
        non_threat: list[Move] = []
        for m in moves:
            if (
                is_four_threat(grid, size, m.row, m.col, stone_int, dirs)
                or is_four_threat(grid, size, m.row, m.col, opp_int, dirs)
                or (
                    include_forks
                    and (
                        _count_open_threes_at(board, m.row, m.col, stone) >= 2
                        or _count_open_threes_at(board, m.row, m.col, stone.opponent()) >= 2
                    )
                )
            ):
                threat_list.append(m)
            else:
                non_threat.append(m)
        return threat_list, non_threat

    # Pure-Python fallback
    opponent = stone.opponent()
    size = board.size
    threat_list = []
    non_threat = []
    for move in moves:
        is_threat = False
        for dr, dc in _DIRECTIONS:
            own = 1
            for sign in (1, -1):
                r, c = move.row + dr * sign, move.col + dc * sign
                while 0 <= r < size and 0 <= c < size and board.at(r, c) is stone:
                    own += 1
                    r += dr * sign
                    c += dc * sign
            if own >= 4:
                is_threat = True
                break
        if not is_threat:
            for dr, dc in _DIRECTIONS:
                opp = 1
                for sign in (1, -1):
                    r, c = move.row + dr * sign, move.col + dc * sign
                    while 0 <= r < size and 0 <= c < size and board.at(r, c) is opponent:
                        opp += 1
                        r += dr * sign
                        c += dc * sign
                if opp >= 4:
                    is_threat = True
                    break
        if is_threat or (
            include_forks
            and (
                _count_open_threes_at(board, move.row, move.col, stone) >= 2
                or _count_open_threes_at(board, move.row, move.col, opponent) >= 2
            )
        ):
            threat_list.append(move)
        else:
            non_threat.append(move)
    return threat_list, non_threat


def _is_four_threat_move(
    board: BoardView,
    move: Move,
    stone: Stone,
) -> bool:
    """Return True if *move* creates a four-threat for *stone* or blocks one for opponent.

    A four-threat here is an unbroken run of four or more through the move,
    made or blocked; split fours and forks are not counted.  Both backends
    implement this one rule (#142).

    *board* may be either the pre- or post-move view: the line scanners only
    look at cells strictly adjacent to (``move.row``, ``move.col``), never at
    the centre itself, so both views give the same answer.
    """
    from gomoku_brain.evaluate import _should_use_jit

    if _should_use_jit():
        from gomoku_brain.evaluate_jit import get_dirs, is_four_threat
        from gomoku_brain.grid_utils import board_to_grid

        dirs = get_dirs()
        grid = board_to_grid(board)
        size = board.size
        if is_four_threat(grid, size, move.row, move.col, int(stone), dirs):
            return True
        return is_four_threat(grid, size, move.row, move.col, int(stone.opponent()), dirs)

    # Pure-Python fallback
    size = board.size
    for dr, dc in _DIRECTIONS:
        cnt = 1
        for sign in (1, -1):
            r, c = move.row + dr * sign, move.col + dc * sign
            while 0 <= r < size and 0 <= c < size and board.at(r, c) is stone:
                cnt += 1
                r += dr * sign
                c += dc * sign
        if cnt >= 4:
            return True
    opp = stone.opponent()
    for dr, dc in _DIRECTIONS:
        cnt = 1
        for sign in (1, -1):
            r, c = move.row + dr * sign, move.col + dc * sign
            while 0 <= r < size and 0 <= c < size and board.at(r, c) is opp:
                cnt += 1
                r += dr * sign
                c += dc * sign
        if cnt >= 4:
            return True
    return False


def _makes_four_threat_move(board: BoardView, move: Move, stone: Stone) -> bool:
    """Return True if *move* threatens five for *stone* on its next move.

    A five already, or a four with an empty completion cell, straight or
    split (``XXX_X``, ``XX_XX``): the detection VCF and PNS use.  Unlike
    :func:`_is_four_threat_move` it sees split fours, and only *stone*'s.
    *board* is the pre-move view.
    """
    from gomoku_brain.evaluate import _should_use_jit

    if _should_use_jit():
        from gomoku_brain.evaluate_jit import get_dirs, makes_four_threat
        from gomoku_brain.grid_utils import board_to_grid

        return bool(makes_four_threat(board_to_grid(board), board.size, move.row, move.col, int(stone), get_dirs()))

    for dr, dc in _DIRECTIONS:
        run, cells = five_cells_through(board, move.row, move.col, dr, dc, stone)
        if run >= 5 or cells:
            return True
    return False


def _own_four_moves(board: BoardView, moves: list[Move], stone: Stone) -> set[tuple[int, int]]:
    """Return the cells of *moves* that make a four for *stone*.

    The same test as :func:`_makes_four_threat_move` (a five, or a four
    straight or split), done for the whole list in one kernel call on the
    JIT path.  *board* is the pre-move view.
    """
    if not moves:
        return set()

    from gomoku_brain.evaluate import _should_use_jit

    if _should_use_jit():
        from gomoku_brain.evaluate_jit import find_four_threats_grid, get_dirs
        from gomoku_brain.grid_utils import board_to_grid

        cells = np.array([(m.row, m.col) for m in moves], dtype=np.int32)
        found = find_four_threats_grid(board_to_grid(board), board.size, cells, int(stone), get_dirs())
        return {(int(r), int(c)) for r, c in found[:, :2]}

    return {(m.row, m.col) for m in moves if _makes_four_threat_move(board, m, stone)}


def _is_three_threat_move(board: BoardView, move: Move, stone: Stone) -> bool:
    """Return True if *move* makes an exact three for *stone*.

    Same attack space and recognition as the threat solvers' default
    (:func:`gomoku_brain.threat_detect._find_three_threats` without split
    threes): the move completes an unbroken run of three that one more
    stone can turn into a live four.  *board* is the pre-move view.
    """
    from gomoku_brain.evaluate import _should_use_jit

    if _should_use_jit():
        from gomoku_brain.evaluate_jit import find_three_threats_grid, get_dirs
        from gomoku_brain.grid_utils import board_to_grid

        candidate = np.array([[move.row, move.col]], dtype=np.int32)
        return find_three_threats_grid(board_to_grid(board), board.size, candidate, int(stone), get_dirs()).shape[0] > 0

    from gomoku_brain.threat_detect import _line_cells

    for dr, dc in _DIRECTIONS:
        count, _open_ends, _ends = _line_cells(board, move.row, move.col, dr, dc, stone)
        if count + 1 == 3 and three_defences(board, move.row, move.col, dr, dc, stone):
            return True
    return False


class ScoringTimeout(SearchTimeout):
    """The best fully scored move, without claiming the ranking is complete."""

    def __init__(self, best: Move | None) -> None:
        super().__init__()
        self.best = best


def _scored_moves(
    state: SearchState, moves: list[Move], stone: Stone, budget: SearchBudget = UNLIMITED
) -> list[tuple[float, Move]]:
    """Score each move with a static eval after playing it, best first.

    Static eval is cheap on the JIT path (<~50us per call).  ``state`` is
    returned to its entry ply.
    """
    scored: list[tuple[float, Move]] = []
    try:
        for move in moves:
            budget.checkpoint()
            state.make(move.row, move.col, stone)
            try:
                score = evaluate_board(state, stone)
            finally:
                state.unmake()
            scored.append((score, move))
    except SearchTimeout as exc:
        best = max(scored, key=lambda item: item[0])[1] if scored else None
        raise ScoringTimeout(best) from exc
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored
