"""Path reuse must preserve the board owned by the caller."""

import threading

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import pns
from gomoku_brain.search_state import SearchState


def _snapshot(state):
    return (
        state.ply,
        state.zobrist,
        state.grid.tobytes(),
        tuple(state.black),
        tuple(state.white),
        state.occ_count,
        state._occ_arr[: state.occ_count].tobytes(),
    )


@pytest.mark.parametrize("exit_mode", ["stop", "error", "nodes"])
def test_pns_restores_nonempty_path(monkeypatch, exit_mode):
    board = Board(size=9)
    for col in (3, 4):
        board = board.place_stone(Move(row=4, col=col), Stone.BLACK)
    state = SearchState.from_board(board, Stone.WHITE)
    state.make(0, 0, Stone.WHITE)
    before = _snapshot(state)
    stop = threading.Event()
    expand = pns._expand
    deepest = 0

    def observe(node, current, *args, **kwargs):
        nonlocal deepest
        deepest = max(deepest, current.ply)
        if current.ply >= 3:
            if exit_mode == "stop":
                stop.set()
            elif exit_mode == "error":
                raise RuntimeError("interrupted below the first edge")
        return expand(node, current, *args, **kwargs)

    monkeypatch.setattr(pns, "_expand", observe)
    if exit_mode == "error":
        with pytest.raises(RuntimeError, match="interrupted below"):
            pns.pns_threat_status(state, Stone.BLACK, stop=stop)
    else:
        status, move = pns.pns_threat_status(state, Stone.BLACK, max_nodes=100, stop=stop)
        if exit_mode == "stop":
            assert (status, move) == (pns.PNSStatus.UNKNOWN, None)
    assert deepest >= 3
    assert _snapshot(state) == before


def test_sibling_paths_share_the_first_move(monkeypatch):
    state = SearchState.from_board(Board(size=9), Stone.BLACK)
    before = _snapshot(state)
    shared = (4, 4)
    replies = [(4, 3), (3, 4)]
    expected = []
    for reply in replies:
        other = state.fork()
        other.make(*shared, Stone.BLACK)
        other.make(*reply, Stone.WHITE)
        expected.append(_snapshot(other))

    parent = pns._PNSNode(pns._NodeType.AND)
    choices = iter(replies)
    actual = []
    played = []
    make = SearchState.make

    def track(self, row, col, stone):
        played.append((row, col))
        make(self, row, col, stone)

    def select(root):
        leaf = pns._PNSNode(pns._NodeType.OR)
        return leaf, [root, parent, leaf], [shared, next(choices)]

    def observe(node, current, *args):
        actual.append(_snapshot(current))
        return 1

    monkeypatch.setattr(SearchState, "make", track)
    monkeypatch.setattr(pns, "_select_mpn", select)
    monkeypatch.setattr(pns, "_expand", observe)
    assert pns.pns_threat_status(state, Stone.BLACK, max_nodes=3) == (pns.PNSStatus.UNKNOWN, None)
    assert actual == expected
    assert played == [shared, *replies]
    assert _snapshot(state) == before
