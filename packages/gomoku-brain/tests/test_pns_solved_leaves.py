"""Regression tests for stale selection of solved PNS leaves (#221)."""

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.rules import check_winner
from gomoku_brain import pns
from gomoku_brain.search_state import SearchState

_PREFIX = "H6 K9 K6 H7 E8 H10 I9 J10 L8 I10 K10 H11 H9 J9 G12 I11 I6"
_TAILS = ("H12 G13 G10 F10", "G10 F10 H12 G13")


def _replay(cells):
    board = Board(size=15)
    stone = Stone.BLACK
    result = None
    for cell in cells:
        assert result is None
        move = Move(row=int(cell[1:]) - 1, col=ord(cell[0]) - ord("A"))
        board = board.place_stone(move, stone)
        result = check_winner(board, move)
        stone = stone.opponent()
    return board, result


@pytest.mark.parametrize("tail", _TAILS)
@pytest.mark.parametrize("ply", [19, 21])
def test_forced_reply_does_not_invalidate_proof(tail, ply):
    cells = _PREFIX.split() + tail.split()
    board, result = _replay(cells[:ply])
    assert result is None
    outcome = pns.pns_threat_status(board, Stone.WHITE, max_nodes=200_000, max_time_s=30)
    assert outcome == (pns.PNSStatus.DISPROVED, None)


def test_no_expansion_after_black_completes_five(monkeypatch):
    cells = _PREFIX.split() + _TAILS[0].split()
    final, result = _replay([*cells, "L7", "K8", "H13", "H14", "J11", "J6", "G6", "L6"])
    assert result is not None and result.winner == Stone.BLACK
    terminal = SearchState.from_board(final, Stone.WHITE).zobrist
    expand = pns._expand

    def observe(node, state, *args):
        assert state.zobrist != terminal, "Black has already won on H6–L6"
        return expand(node, state, *args)

    monkeypatch.setattr(pns, "_expand", observe)
    board, _ = _replay(cells[:19])
    status, _ = pns.pns_threat_status(board, Stone.WHITE, max_nodes=200_000, max_time_s=30)
    assert status is pns.PNSStatus.DISPROVED


@pytest.mark.parametrize("proved", [False, True])
def test_stale_parent_refreshes_without_reopening_shared_leaf(monkeypatch, proved):
    leaf = pns._PNSNode(pns._NodeType.OR)
    stale = pns._PNSNode(pns._NodeType.AND)
    fresh = pns._PNSNode(pns._NodeType.AND)

    def build_graph(root, *args):
        assert root.node_type is pns._NodeType.OR and root is not leaf
        root.expanded = True
        for col, parent in enumerate((stale, fresh)):
            parent.expanded = True
            pns._link(root, parent, (0, col))
            pns._link(parent, leaf, (1, 0))
            pns._update_ancestors(parent)
        return 3

    select = pns._select_mpn

    def select_after_transposition(root):
        if root.expanded:
            # Simulate another path solving the leaf after the root cached its choice.
            pns._mark(leaf, proved)
            pns._update_ancestors(fresh)
        return select(root)

    monkeypatch.setattr(pns, "_select_mpn", select_after_transposition)
    monkeypatch.setattr(pns, "_expand", build_graph)
    status, _ = pns.pns_threat_status(Board(size=9), Stone.BLACK, max_nodes=5)
    assert status is (pns.PNSStatus.PROVED if proved else pns.PNSStatus.DISPROVED)
    assert not leaf.expanded
    assert (stale.proof, stale.disproof) == (fresh.proof, fresh.disproof)
