"""The time limit of ``minimax`` and ``negamax``: depth by depth until the time is up."""

from itertools import count
from types import SimpleNamespace

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import get_brain, minimax, negamax

MODULES = {"minimax": minimax, "negamax": negamax}
POSITIONS = [
    [],
    [(4, 4), (3, 4), (4, 5)],
    [(4, 4), (3, 4), (4, 5), (4, 6), (5, 4), (3, 3), (3, 5)],
    # Black has an open three, White has to answer it.
    [(4, 3), (2, 2), (4, 4), (6, 6), (4, 5)],
]


def _board(moves: list[tuple[int, int]]) -> tuple[Board, Stone]:
    board, stone = Board(size=9), Stone.BLACK
    for r, c in moves:
        board = board.place_stone(Move(row=r, col=c), stone)
        stone = stone.opponent()
    return board, stone


def _ticks(monkeypatch, name: str) -> count:
    """The brain's clock: every look at it takes one second."""
    ticks = count()
    monkeypatch.setattr(MODULES[name], "time", SimpleNamespace(monotonic=lambda: float(next(ticks))))
    return ticks


@pytest.mark.parametrize("name", MODULES)
@pytest.mark.parametrize("moves", POSITIONS)
@pytest.mark.parametrize("depth", [1, 2])
def test_a_limit_that_is_not_reached_changes_no_move(name, moves, depth):
    board, stone = _board(moves)
    free = get_brain(name, depth=depth).get_move(board, stone)
    assert get_brain(name, depth=depth, time_limit_s=600).get_move(board, stone) == free


@pytest.mark.parametrize("name", MODULES)
def test_the_last_finished_depth_is_played(monkeypatch, name):
    board, stone = _board(POSITIONS[2])
    by_depth = {d: get_brain(name, depth=d).get_move(board, stone) for d in (1, 2)}
    assert by_depth[1] != by_depth[2], "the position does not tell the depths apart"

    # Depth 1 looks at the clock never, depth 2 once per position it searches.
    ticks = _ticks(monkeypatch, name)
    assert get_brain(name, depth=2, time_limit_s=600).get_move(board, stone) == by_depth[2]
    needed = next(ticks) - 1

    _ticks(monkeypatch, name)
    assert get_brain(name, depth=10, time_limit_s=needed + 1).get_move(board, stone) == by_depth[2]
    _ticks(monkeypatch, name)
    assert get_brain(name, depth=10, time_limit_s=needed).get_move(board, stone) == by_depth[1]


@pytest.mark.parametrize("name", MODULES)
def test_no_time_at_all_still_gives_a_move(monkeypatch, name):
    board, stone = _board(POSITIONS[1])
    _ticks(monkeypatch, name)
    move = get_brain(name, depth=10, time_limit_s=0.001).get_move(board, stone)
    assert move == get_brain(name, depth=1).get_move(board, stone)
