"""Compare PNS claims with exhaustive legal play on small endgames."""

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.rules import check_winner
from gomoku_brain import evaluate, threat_detect
from gomoku_brain.pns import PNSStatus, pns_threat_status


def _move_value(board: Board, move: Move, stone: Stone) -> int:
    """Value for the mover: win (1), draw (0), or loss (-1)."""
    after = board.place_stone(move, stone)
    if check_winner(after, move):
        return 1
    replies = after.get_valid_moves()
    return -max((_move_value(after, reply, stone.opponent()) for reply in replies), default=0)


@pytest.mark.parametrize("use_jit", [False, True])
@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        pytest.param(("XXOXO", "XX..O", "OXXXO", "O..OO", "O.XOX"), 0, id="quiet-defence"),
        pytest.param(("OOXOO", "XXXOO", "XOXOO", "OXOX.", "XXXXO"), 0, id="last-cell-block"),
        pytest.param(("XXOXO", "XXO.O", "OXXXO", "O..OO", "OXXOX"), 1, id="winning-endgame"),
    ],
)
def test_proved_move_wins_against_every_reply(rows, expected, use_jit, monkeypatch):
    monkeypatch.setattr(evaluate, "_use_jit", use_jit)
    monkeypatch.setattr(threat_detect, "_SCAN_KIT", None)
    stones = {"X": Stone.BLACK, "O": Stone.WHITE, ".": Stone.EMPTY}
    board = Board(size=5, grid=[[stones[c] for c in row] for row in rows])
    values = {move: _move_value(board, move, Stone.BLACK) for move in board.get_valid_moves()}
    assert max(values.values()) == expected

    status, move = pns_threat_status(board, Stone.BLACK)
    if expected == 1:
        assert status is PNSStatus.PROVED
    if status is PNSStatus.PROVED:
        assert values[move] == 1
    else:
        assert status is PNSStatus.DISPROVED


@pytest.mark.parametrize("use_jit", [False, True])
def test_forced_blocks_leave_unresolved_replies_at_the_node_limit(use_jit, monkeypatch):
    """Either extension of XXX.. forces the other cell, then the line is dead."""
    from gomoku_brain.search_state import SearchState

    monkeypatch.setattr(evaluate, "_use_jit", use_jit)
    monkeypatch.setattr(threat_detect, "_SCAN_KIT", None)
    board = Board(size=5)
    for row, col, stone in (
        (2, 0, Stone.BLACK),
        (0, 0, Stone.WHITE),
        (2, 1, Stone.BLACK),
        (0, 4, Stone.WHITE),
        (2, 2, Stone.BLACK),
    ):
        board = board.place_stone(Move(row=row, col=col), stone)
    state = SearchState.from_board(board, Stone.BLACK)
    initial = state.ply, state.zobrist, state.grid.tobytes()

    # Root, two extensions and two forced blocks. Neither block alone
    # proves or disproves the attack until the continuation is searched.
    for budget, expected in ((5, PNSStatus.UNKNOWN), (6, PNSStatus.DISPROVED)):
        assert pns_threat_status(state, Stone.BLACK, max_nodes=budget) == (expected, None)
        assert (state.ply, state.zobrist, state.grid.tobytes()) == initial
