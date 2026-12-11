"""Candidate values and independent result lists across boards and threads."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain.candidates import _get_candidates_python, get_candidate_moves
from gomoku_brain.search_state import SearchState


@pytest.mark.parametrize("size", [5, 14, 15, 25])
@pytest.mark.parametrize("radius", [1, 2])
def test_candidate_order_legality_and_isolation(size, radius):
    board = Board(size=size)
    assert get_candidate_moves(board, radius) == [Move(row=size // 2, col=size // 2)]
    for row, col, stone in [(0, 0, Stone.BLACK), (size - 1, size - 2, Stone.WHITE), (2, 2, Stone.BLACK)]:
        board = board.place_stone(Move(row=row, col=col), stone)
    expected = [
        Move(row=r, col=c)
        for r in range(size)
        for c in range(size)
        if (r, c) not in board.occupied and any(max(abs(r - x), abs(c - y)) <= radius for x, y in board.occupied)
    ]
    assert _get_candidates_python(board, radius) == expected
    for position in (board, SearchState.from_board(board, Stone.WHITE)):
        moves = get_candidate_moves(position, radius)
        assert moves == expected
        assert all(board.is_valid_move(m) for m in moves)
        moves.clear()
        assert get_candidate_moves(position, radius) == expected


def test_parallel_states_reuse_values_but_not_lists():
    board = Board(size=15).place_stone(Move(row=7, col=7), Stone.BLACK)
    expected = get_candidate_moves(board)

    def generate(_):
        state = SearchState.from_board(board, Stone.WHITE)
        return get_candidate_moves(state)

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(generate, range(32)))
    assert len({id(moves) for moves in results}) == len(results)
    for moves in results:
        assert moves == expected
        assert all(a is b for a, b in zip(moves, expected, strict=True))


def test_external_view_can_extend_beyond_pool():
    # BoardView has no size limit. Exercise the Python path without relying
    # on the separate board-size constraints of the JIT kernels.
    class LargeView:
        size = 26
        occupied = frozenset({(25, 25)})

        def at(self, row: int, col: int) -> Stone:
            return Stone.BLACK if (row, col) in self.occupied else Stone.EMPTY

    assert _get_candidates_python(LargeView(), 1) == [
        Move(row=24, col=24),
        Move(row=24, col=25),
        Move(row=25, col=24),
    ]
