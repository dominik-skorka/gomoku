"""Public AlphaBeta file-book behaviour and canonical coordinate checks."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from gomoku.board import Board
from gomoku.diagnostics import MoveDiagnostics, set_move_diagnostics
from gomoku.models import Move, Stone
from gomoku_brain.alphabeta import AlphaBetaBrain
from gomoku_brain.opening_book import BookEntry, OpeningBookFile, lookup_file_book


def _book(tmp_path: Path, key: str, cell: tuple[int, int]) -> str:
    path = tmp_path / "book.json"
    OpeningBookFile(positions={key: BookEntry(move=cell, score=0)}).save(path)
    return str(path)


# An off-axis stone has eight distinct orientations. Expected cells are
# derived independently of the production transform and its inverse.
@pytest.mark.parametrize(
    ("occupied", "expected"),
    [
        ((1, 2), (4, 5)),
        ((2, 13), (5, 10)),
        ((13, 12), (10, 9)),
        ((12, 1), (9, 4)),
        ((1, 12), (4, 9)),
        ((13, 2), (10, 5)),
        ((2, 1), (5, 4)),
        ((12, 13), (9, 10)),
    ],
)
def test_file_book_coordinates(tmp_path, occupied, expected):
    board = Board(size=15).place_stone(Move(row=occupied[0], col=occupied[1]), Stone.BLACK)
    key = "[[1, 1, 2]]"
    for cell in ((1, 2), (-1, 3), (3, -1), (15, 3), (3, 15)):
        book = OpeningBookFile.load(Path(_book(tmp_path, key, cell)))
        assert lookup_file_book(book, board, Stone.WHITE) is None
    move = AlphaBetaBrain(opening_book=_book(tmp_path, key, (4, 5))).get_move(board, Stone.WHITE)
    assert move == Move(row=expected[0], col=expected[1])
    assert board.is_valid_move(move)


def test_p16_is_ignored_on_empty_board(tmp_path):
    board = Board(size=15)
    brain = AlphaBetaBrain(depth=1, opening_book=_book(tmp_path, "[]", (15, 15)))
    assert board.is_valid_move(brain.get_move(board, Stone.BLACK))


@pytest.mark.parametrize(
    ("sequence", "canonical", "path"),
    [
        (
            "D8 C8 E8 B2 F8 C3 G8 D4",
            [[1, 3, 7], [1, 4, 7], [1, 5, 7], [1, 6, 7], [2, 1, 1], [2, 2, 2], [2, 2, 7], [2, 3, 3]],
            "instant_win",
        ),
        (
            "C8 D8 B2 E8 C3 F8 D4 G8",
            [[1, 1, 1], [1, 2, 2], [1, 2, 7], [1, 3, 3], [2, 3, 7], [2, 4, 7], [2, 5, 7], [2, 6, 7]],
            "instant_block",
        ),
    ],
)
def test_tactic_overrides_file_hit(tmp_path, sequence, canonical, path):
    board = Board(size=15)
    stone = Stone.BLACK
    for name in sequence.split():
        board = board.place_stone(Move(row=int(name[1:]) - 1, col=ord(name[0]) - 65), stone)
        stone = stone.opponent()
    book = _book(tmp_path, json.dumps(canonical), (0, 0))
    assert lookup_file_book(OpeningBookFile.load(Path(book)), board, stone) == Move(row=0, col=0)
    diag = MoveDiagnostics(move_number=9, stone=stone)
    set_move_diagnostics(diag)
    try:
        assert AlphaBetaBrain(opening_book=book).get_move(board, stone) == Move(row=7, col=7)
        assert diag.decision_path == path
    finally:
        set_move_diagnostics(None)


@pytest.mark.parametrize("file_miss", [False, True])
def test_builtin_hit_needs_no_tactical_scan(tmp_path, file_miss):
    board = Board(size=15).place_stone(Move(row=7, col=7), Stone.BLACK)
    book = _book(tmp_path, "[]", (1, 1)) if file_miss else ""
    with patch("gomoku_brain.threat_detect._find_winning_move") as scan:
        assert AlphaBetaBrain(opening_book=book).get_move(board, Stone.WHITE) == Move(row=6, col=6)
        scan.assert_not_called()


def test_two_opponent_winning_cells_leave_book_choice_intact(tmp_path):
    # White has an open four. Neither end is a unique defence.
    board = Board(size=15)
    for col in range(3, 7):
        board = board.place_stone(Move(row=2 * col - 5, col=1), Stone.BLACK)
        board = board.place_stone(Move(row=7, col=col), Stone.WHITE)
    key = json.dumps([[1, 1, col] for col in range(1, 8, 2)] + [[2, col, 7] for col in range(3, 7)])
    brain = AlphaBetaBrain(depth=1, opening_book=_book(tmp_path, key, (0, 0)))
    assert brain.get_move(board, Stone.BLACK) == Move(row=0, col=0)
