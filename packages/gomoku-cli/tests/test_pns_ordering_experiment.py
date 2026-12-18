"""Offline crossover contracts. No timing thresholds."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from gomoku.board import Board
from gomoku.models import Stone
from gomoku_brain import pns, threat


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts import compare_pns_ordering

    return compare_pns_ordering


def test_stable_promotion_and_restricted_control(runner):
    a, b, c = (2, 4), (5, 6), (7, 8)
    cells = [a, b, c, b]
    assert runner.order(cells, b, "A") == [a, b, c, b]
    assert runner.order(cells, b, "B") == [b, a, c, b]
    assert runner.order(cells, b, "C") == [b]
    for mode in "ABC":
        assert runner.order(cells, (0, 0), mode) == cells
    assert cells == [a, b, c, b]


def test_uncovered_reply_stops_hint_extraction(runner, monkeypatch):
    attack = SimpleNamespace(proof=0, moves=[(1, 1)], children=[SimpleNamespace(proof=0)])
    root = SimpleNamespace(proof=0, moves=[(0, 0)], children=[attack])
    monkeypatch.setattr(runner, "search", lambda *_: ({"status": "PROVED"}, root))
    _, _, hint, _, edges = runner.reconstruct(["A1", "C2", "D3"], 1)
    assert edges == ["reply_not_materialized"]
    assert hint is None


@pytest.mark.parametrize(("hint", "rank"), [("B1", 2), ("D1", None), ("C1", None), (None, None)])
def test_only_own_root_is_reordered(runner, monkeypatch, hint, rank):
    cells = [(0, 0), (0, 1), (0, 2)]
    board = Board(size=15).place_stone(runner.parse("C1"), Stone.WHITE)
    state = SimpleNamespace(ply=0)

    def generate(*args):
        return cells.copy()

    def solve(current, side, **kwargs):
        expected = [(0, 1), (0, 0), (0, 2)] if rank and kwargs.get("trace") else cells
        assert pns._attack_cells(current) == expected
        current.ply += 1
        assert pns._attack_cells(current) == cells
        current.ply -= 1
        return pns.PNSStatus.UNKNOWN, None

    def decide(*args):
        assert threat.pns_threat_status(state, Stone.BLACK, trace=pns.PNSTrace()) == (pns.PNSStatus.UNKNOWN, None)
        assert pns._attack_cells is generate
        threat.pns_threat_status(state, Stone.WHITE)
        return {}

    monkeypatch.setattr(pns, "_attack_cells", generate)
    monkeypatch.setattr(threat, "pns_threat_status", solve)
    monkeypatch.setattr(runner, "decide", decide)
    assert runner.trial(board, Stone.BLACK, 1, hint, "B")["rank"] == rank
    assert threat.pns_threat_status is solve


def test_hint_does_not_replace_search(runner, monkeypatch):
    board = Board(size=15)
    for cell in ("E8", "F8", "G8"):
        board = board.place_stone(runner.parse(cell), Stone.BLACK)
    hooks = pns._attack_cells, threat.pns_threat_status

    def limited(*args):
        trace = pns.PNSTrace()
        status, move = threat.pns_threat_status(
            pns.SearchState.from_board(board, Stone.BLACK), Stone.BLACK, max_nodes=1, trace=trace
        )
        assert status is pns.PNSStatus.UNKNOWN and move is None
        raise RuntimeError("interrupted")

    monkeypatch.setattr(runner, "decide", limited)
    with pytest.raises(RuntimeError, match="interrupted"):
        runner.trial(board, Stone.BLACK, 1, "H8", "C")
    assert (pns._attack_cells, threat.pns_threat_status) == hooks
