"""VCT reply sets, scan frequency and restoration across attack directions."""

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import evaluate, threat_detect
from gomoku_brain import threat_search as search
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_space import ThreatSpace


@pytest.fixture(params=[False, True], ids=["python", "jit"])
def crossing(request, monkeypatch):
    monkeypatch.setattr(evaluate, "_use_jit", request.param)
    monkeypatch.setattr(threat_detect, "_SCAN_KIT", None)
    board = Board(size=9)
    # E5 completes horizontal and vertical threes, plus a broken diagonal.
    for r, c in [(4, 3), (4, 5), (3, 4), (5, 4), (3, 3), (6, 6)]:
        board = board.place_stone(Move(row=r, col=c), Stone.BLACK)
    for c in (3, 4):
        board = board.place_stone(Move(row=0, col=c), Stone.WHITE)
    return SearchState.from_board(board, Stone.BLACK)


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("block", [False, True])
@pytest.mark.parametrize("counter", [False, True])
def test_intersecting_replies(crossing, split, block, counter):
    space = ThreatSpace(split_threes=split, block_threes=block, counter_fours=counter)
    attack = Move(row=4, col=4)
    expected = []
    if block:
        expected.extend([(4, 2), (4, 6), (2, 4), (6, 4)])
        if split:
            expected.extend([(2, 2), (5, 5), (7, 7)])
    if counter:
        expected.extend([(0, 1), (0, 2), (0, 5), (0, 6)])

    ctx = search._scan_context(crossing)
    replies = search._vct_three_replies(crossing, Stone.BLACK, ctx, space)
    if split:
        assert next(iter(replies)) == attack  # strongest fork first
    for cells in (replies[attack], None):
        moves = search._vct_defence_moves_state(crossing, attack, Stone.BLACK, ctx, space, three_replies=cells)
        assert [(m.row, m.col) for m in moves] == sorted(expected)


def test_one_three_scan_per_expansion(crossing, monkeypatch):
    scans = 0
    original = search._find_three_threats

    def counted(*args, **kwargs):
        nonlocal scans
        scans += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(search, "_find_three_threats", counted)
    space = ThreatSpace(fours=False, counter_fours=False, split_threes=True)
    assert search._vct(crossing, Stone.BLACK, 1, space=space) is None
    assert scans == 1


def test_counter_scan_restores_both_moves_on_error(crossing, monkeypatch):
    initial = crossing.ply, crossing.zobrist, crossing.grid.tobytes()

    def fail(state, *args, **kwargs):
        assert state.ply == initial[0] + 2
        raise RuntimeError("counter scan failed")

    if evaluate._should_use_jit():
        from gomoku_brain import grid_utils

        monkeypatch.setattr(grid_utils, "occupied_coords", fail)
    else:
        monkeypatch.setattr(search, "_find_four_threats", fail)
    with pytest.raises(RuntimeError, match="counter scan failed"):
        search._vct(crossing, Stone.BLACK, 1, space=ThreatSpace(fours=False))
    assert (crossing.ply, crossing.zobrist, crossing.grid.tobytes()) == initial
