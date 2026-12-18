"""Contracts for the offline #227 replay. No wall-clock assertions."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from gomoku.board import Board
from gomoku.models import Stone
from gomoku_brain import pns


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts import diagnose_lost_wins

    return diagnose_lost_wins


def test_replay_inputs(runner):
    actual = {}
    for case, threads, moves, claim in runner.observations():
        steps = list(runner.positions(moves, claim))
        assert case not in actual
        assert threads == int(case[0])
        assert all(board.stone_count() == ply - 1 for ply, board, _ in steps)
        assert all(side is (Stone.BLACK if ply % 2 else Stone.WHITE) for ply, _, side in steps)
        actual[case] = [moves[claim - 1 : -1 : 2], moves[claim::2], moves[-1]]
    common = [["F9"], ["F8"], "G9"]
    assert actual == {
        "1T/17/12": common,
        "1T/18/12": common,
        "4T/18/12": common,
        "1T/74/17": [["I8"], ["J7"], "F11"],
        "1T/134/15": [["F7", "B7"], ["G7", "C7"], "C6"],
        "4T/93/16": [["G9", "J10", "F10"], ["F8", "K10", "G10"], "H8"],
        "4T/125/20": [["H10"], ["I11"], "E7"],
    }
    with pytest.raises(ValueError, match="Illegal"):
        list(runner.positions(["A1", "A1"], 1))


def test_only_follow_proved_edges(runner):
    child = SimpleNamespace(proof=0)
    attack = SimpleNamespace(proof=0, moves=[(6, 9)], children=[child])
    root = SimpleNamespace(proof=0, moves=[(7, 8)], children=[attack])
    assert runner.wins(root) == ["I8"]
    assert runner.advance(root, "I8", "J7") == (child, "covered")
    assert runner.advance(root, "I8", "J8") == (None, "reply_not_materialized")
    assert runner.advance(root, "I8", None) == (None, "proved_break_move")
    child.proof = 1
    assert runner.advance(root, "I8", "J7") == (None, "reply_not_proved")
    attack.proof = 1
    assert runner.advance(root, "I8", "J7") == (None, "attack_not_proved")
    assert runner.advance(None, "I8", "J7") == (None, "no_proof")


def test_confirm_one_candidate_and_restore_hooks(runner, monkeypatch):
    board = Board(size=15)
    for cell in ("E8", "F8", "G8"):
        board = board.place_stone(runner.parse(cell), Stone.BLACK)
    hooks = pns._evaluate_leaf, pns._attack_cells
    result, root = runner.search(board, Stone.BLACK, "H8")
    assert result["status"] == "PROVED"
    assert root.moves == [(7, 7)]
    assert runner.wins(root) == ["H8"]
    assert runner.search(board, Stone.BLACK, "A1")[0]["status"] == "NOT_TESTED"
    assert runner.search(board, Stone.BLACK, nodes=1)[0]["reasons"] == ("node_limit",)

    def fail(*args, **kwargs):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(pns, "pns_threat_status", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        runner.search(board, Stone.BLACK, "H8")
    assert (pns._evaluate_leaf, pns._attack_cells) == hooks


def test_hint_timeout_before_root_generation(runner):
    result, root = runner.search(Board(size=15), Stone.BLACK, "H8", seconds=0)
    assert root is None
    assert result["status"] == "UNKNOWN"
    assert result["reasons"] == ("stage_deadline",)
