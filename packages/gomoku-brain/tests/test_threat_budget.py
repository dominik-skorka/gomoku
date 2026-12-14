"""One Threat deadline across both perspectives, workers and fallback."""

from math import inf
from types import SimpleNamespace

import pytest
from gomoku.board import Board
from gomoku.diagnostics import MoveDiagnostics
from gomoku.models import Move, Stone
from gomoku_brain import threat
from gomoku_brain.brain_base import BrainSession
from gomoku_brain.pns import PNSStatus
from gomoku_brain.search_budget import SearchBudget
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat import ThreatBrain


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(threat, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


@pytest.mark.parametrize("method", ["pns", "vct"])
@pytest.mark.parametrize(("total", "local", "left"), [(1, 0, 0.5), (1, 2, 0.5), (1, 0.1, 0.1), (0, 0, inf), (0, 2, 2)])
def test_shared_deadline(clock, monkeypatch, method, total, local, left):
    brain = ThreatBrain(threat_search=method, time_limit_s=total, fallback={"time_limit_s": local})
    calls = []

    def record(*args, budget, **kwargs):
        calls.append(budget.remaining())
        clock.now += 0.125

    def search(*args, **kwargs):
        record(*args, **kwargs)
        return (PNSStatus.UNKNOWN, None) if method == "pns" else None

    def fallback(board, stone, session, budget):
        assert budget.remaining() == pytest.approx(left)
        return Move(row=1, col=2)

    monkeypatch.setattr(threat, "_vcf_state", record)
    monkeypatch.setattr(threat, "_has_any_four_threat", lambda *args: True)
    monkeypatch.setattr(threat, "pns_threat_status" if method == "pns" else "_vct", search)
    monkeypatch.setattr(brain._fallback, "_search_move", fallback)
    assert brain.get_move(Board(size=9), Stone.BLACK) == Move(row=1, col=2)
    assert calls == ([1, 0.875, 0.75, 0.625] if total else [inf] * 4)


def test_expired_after_own_pns(clock, monkeypatch):
    brain = ThreatBrain(time_limit_s=1)

    def spend(*args, **kwargs):
        clock.now += 1
        return PNSStatus.UNKNOWN, None

    monkeypatch.setattr(threat, "pns_threat_status", spend)
    monkeypatch.setattr(brain, "_fallback_move", lambda *args: pytest.fail("restarted search"))
    board = Board(size=9).place_stone(Move(row=4, col=4), Stone.WHITE)
    diag = MoveDiagnostics(move_number=2, stone=Stone.BLACK)
    move = brain.choose_move(board, Stone.BLACK, BrainSession(diag=diag, _t0=0))
    assert board.is_valid_move(move)
    assert diag.decision_path == "threat_timeout"
    assert diag.chosen_move == move
    assert "Own PNS: UNKNOWN" in diag.notes


@pytest.mark.parametrize("threads", [1, 4])
def test_probe_inherits_remaining_time(clock, monkeypatch, threads):
    brain = ThreatBrain(probe_threads=threads, pns_time_s=5, time_limit_s=1)
    state = SearchState.from_board(Board(size=9), Stone.BLACK)
    budget = SearchBudget.start(1, lambda: clock.now)
    clock.now += 0.875
    observed = []

    def inspect(*args, budget, max_time_s, **kwargs):
        observed.append((budget.remaining(), max_time_s))
        return PNSStatus.UNKNOWN, None

    monkeypatch.setattr(threat, "pns_threat_status", inspect)
    candidates = [(5 - i, Move(row=i, col=1)) for i in range(4)]
    result = brain._probe_breakers(state, Stone.BLACK, candidates, {}, "test", budget)
    assert result == (None, candidates[0][1])
    expected = 0.125 if threads == 1 else 0.095
    assert len(observed) == 4
    for times in observed:
        assert times == pytest.approx((expected, expected))
    assert budget.remaining() == 0.125


@pytest.mark.parametrize("confirmed", [True, False])
def test_interrupted_classification_keeps_defence(monkeypatch, confirmed):
    board = Board(size=9)
    attack = Move(row=1, col=2)
    defence = Move(row=3, col=2) if confirmed else None

    def interrupt(*args, **kwargs):
        raise threat.BreakerTimeout(defence)

    monkeypatch.setattr(threat, "classify_vcf_breakers", interrupt)
    state = SearchState.from_board(board, Stone.BLACK)
    assert ThreatBrain()._vcf_aware_search(board, state, Stone.BLACK, attack, {}) == (defence or attack)


def test_no_worker_dispatch_inside_reserve(clock, monkeypatch):
    brain = ThreatBrain(probe_threads=4, time_limit_s=1)
    state = SearchState.from_board(Board(size=9), Stone.BLACK)
    budget = SearchBudget.start(1, lambda: clock.now)
    clock.now += 0.98
    candidates = [(5 - i, Move(row=i, col=1)) for i in range(4)]
    monkeypatch.setattr(threat, "probe_in_order", lambda *args: pytest.fail("started an expired probe stage"))
    assert brain._probe_breakers(state, Stone.BLACK, candidates, {}, "test", budget) == (None, None)
    assert not budget.expired()


# #210, zero-based row/column. A scoped miss here is not a proof of safety.
_F1 = [
    (8, 6),
    (9, 10),
    (7, 7),
    (5, 10),
    (4, 10),
    (8, 7),
    (4, 5),
    (7, 8),
    (6, 8),
    (5, 9),
    (9, 5),
    (10, 4),
    (6, 9),
    (6, 7),
    (5, 6),
    (7, 6),
    (5, 8),
    (6, 6),
    (6, 5),
    (7, 10),
    (8, 9),
]
_F2 = [*_F1[:7], (7, 6), (6, 6), (6, 5), (5, 4), (9, 8), (10, 9), (9, 9), (9, 7), (10, 8)]
_K9 = Move(row=8, col=10)


def _position(history):
    board, stone = Board(size=15), Stone.BLACK
    for row, col in history:
        board = board.place_stone(Move(row=row, col=col), stone)
        stone = stone.opponent()
    return board, stone


@pytest.mark.parametrize(
    ("history", "losing"), [(_F1, Move(row=8, col=8)), (_F2, Move(row=6, col=7))], ids=["F1", "F2"]
)
def test_timeout_alternative(history, losing):
    board, stone = _position(history)
    for move, expected in [(losing, PNSStatus.PROVED), (_K9, PNSStatus.DISPROVED)]:
        status, _ = threat.pns_threat_status(
            board.place_stone(move, stone),
            stone.opponent(),
            max_nodes=200_000,
            max_time_s=inf,
            space=ThreatBrain().own_space,
        )
        assert status is expected


class LostDefence(AssertionError):
    """Only this precise F1 regression may be marked as expected."""


@pytest.mark.parametrize(
    "exhaust",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.xfail(
                strict=True, raises=LostDefence, reason="#210: F1 loses K9 after PNS exhausts the move budget"
            ),
        ),
    ],
    ids=["control", "deadline"],
)
def test_f1_defence(clock, monkeypatch, exhaust):
    """Simulate PNS consuming its allocation. A completed fallback can play K9."""
    board, stone = _position(_F1)
    brain = ThreatBrain(time_limit_s=2, pns_time_s=2, probe_threads=1)

    def spend(*args, budget, **kwargs):
        if exhaust:
            clock.now += budget.remaining()
        return PNSStatus.UNKNOWN, None

    def defend(board, stone, session, budget):
        assert budget.remaining() > 0
        return _K9

    monkeypatch.setattr(threat, "pns_threat_status", spend)
    monkeypatch.setattr(brain._fallback, "_search_move", defend)
    diag = MoveDiagnostics(move_number=22, stone=stone)
    move = brain.choose_move(board, stone, BrainSession(diag=diag, _t0=0))
    assert board.is_valid_move(move)
    if move == Move(row=8, col=8) and diag.decision_path == "threat_timeout":
        raise LostDefence("F1: threat_timeout chose I9, allowing H5 instead of reserving time for K9")
    assert move == _K9
