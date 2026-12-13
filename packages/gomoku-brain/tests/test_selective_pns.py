"""White to move at ply 15 in #195. See the independently checked certificate there."""

import tomllib
from pathlib import Path

import pytest
from gomoku.board import Board
from gomoku.diagnostics import MoveDiagnostics, set_move_diagnostics
from gomoku.models import Move, Stone
from gomoku.settings import BrainSettings
from gomoku_brain import resolve_brain
from gomoku_brain.alphabeta import AlphaBetaBrain

PREFIX = "F6 F10 I5 G7 E6 H9 E9 G10 G6 H6 E7 E10 D10 H10 I10"


def _move(label: str, symmetry: int) -> Move:
    row, col = int(label[1:]) - 1, ord(label[0]) - ord("A")
    if symmetry >= 4:
        col = 14 - col
    for _ in range(symmetry % 4):
        row, col = col, 14 - row
    return Move(row=row, col=col)


def _position(prefix: str, symmetry: int = 0) -> Board:
    board = Board(size=15)
    stone = Stone.BLACK
    for label in prefix.split():
        board = board.place_stone(_move(label, symmetry), stone)
        stone = stone.opponent()
    return board


@pytest.fixture
def shipped():
    path = Path(__file__).resolve().parents[3] / "gomoku.toml"
    brains = BrainSettings.model_validate(tomllib.loads(path.read_text())["brains"])
    return AlphaBetaBrain(**resolve_brain("alphabeta", brains)[1])


@pytest.mark.parametrize("symmetry", range(8))
def test_proved_three_beats_the_horizon_move(shipped, symmetry):
    board = _position(PREFIX, symmetry)
    diag = MoveDiagnostics(move_number=16, stone=Stone.WHITE)
    set_move_diagnostics(diag)
    try:
        move = shipped.get_move(board, Stone.WHITE)
    finally:
        set_move_diagnostics(None)
    assert move == _move("I8", symmetry)
    assert diag.decision_path == "pns_win"
    assert diag.chosen_move == move


@pytest.mark.parametrize(("replace", "expected"), [("I5", "E8"), ("I10", "I10")])
def test_immediate_tactics_precede_probe(shipped, monkeypatch, replace, expected):
    # Black threatens E8. Vacating I10 also lets White win immediately.
    def unexpected(*args, **kwargs):
        pytest.fail("immediate tactics must take precedence")

    monkeypatch.setattr("gomoku_brain.alphabeta.selective_pns", unexpected)
    assert shipped.get_move(_position(PREFIX.replace(replace, "E5")), Stone.WHITE) == _move(expected, 0)


@pytest.mark.parametrize("outcome", ["UNKNOWN", "DISPROVED"])
def test_no_proof_preserves_ordinary_search(monkeypatch, outcome):
    from gomoku_brain.pns import PNSStatus

    board = _position(PREFIX)
    expected = AlphaBetaBrain(depth=2, vcf_depth=20).get_move(board, Stone.WHITE)
    calls = []

    def unresolved(position, stone, *, max_nodes, max_time_s, budget):
        assert budget.remaining() <= max_time_s
        calls.append((position, stone, max_nodes, max_time_s))
        return PNSStatus[outcome], None

    monkeypatch.setattr("gomoku_brain.pns.pns_threat_status", unresolved)
    brain = AlphaBetaBrain(depth=2, vcf_depth=20, selective_pns_nodes=42)
    assert brain.get_move(board, Stone.WHITE) == expected
    assert calls == [(board, Stone.WHITE, 42, 5.0)]


@pytest.mark.parametrize("counter, distinct", [(False, True), (True, False)])
def test_gate_requires_counter_four_and_distinct_attacks(monkeypatch, counter, distinct):
    from gomoku_brain.alphabeta_root import selective_pns
    from gomoku_brain.search_budget import UNLIMITED

    def unexpected(*args, **kwargs):
        pytest.fail("gate should reject the probe")

    def threes(*args):
        return [(_move("H8", 0), []), (_move("I8" if distinct else "H8", 0), [])]

    monkeypatch.setattr("gomoku_brain.threat_detect._has_any_four_threat", lambda *args: counter)
    monkeypatch.setattr("gomoku_brain.threat_detect._find_three_threats", threes)
    monkeypatch.setattr("gomoku_brain.pns.pns_threat_status", unexpected)
    assert selective_pns(_position(PREFIX), Stone.WHITE, 42, UNLIMITED) is None
