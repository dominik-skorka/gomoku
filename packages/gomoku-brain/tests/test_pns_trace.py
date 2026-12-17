"""Observing a solver call must not change its result."""

from threading import Event

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import pns
from gomoku_brain.search_budget import SearchBudget, SearchTimeout


@pytest.mark.parametrize(
    ("parent", "stage", "cancel", "expected"),
    [
        (0, 1, False, ("parent_deadline",)),
        (1, 0, False, ("stage_deadline",)),
        (0, 0, True, ("cancelled", "parent_deadline", "stage_deadline")),
        (5, 1, True, ("cancelled",)),
    ],
)
def test_early_exit(parent, stage, cancel, expected):
    event = Event()
    if cancel:
        event.set()
    sample = pns.PNSTrace()
    result = pns.pns_threat_status(
        Board(size=9), Stone.BLACK, max_time_s=stage, budget=SearchBudget(parent, lambda: 0), stop=event, trace=sample
    )
    assert result == (pns.PNSStatus.UNKNOWN, None)
    assert sample.reasons == expected
    assert (sample.nodes, sample.iterations) == (0, 0)


@pytest.mark.parametrize(
    ("limit", "stones", "why"), [(1, 0, "node_limit"), (50, 0, "solved"), (50, 3, "solved"), (50, 4, "solved")]
)
def test_fixed_work(limit, stones, why):
    board = Board(size=9)
    for col in range(2, 2 + stones):
        board = board.place_stone(Move(row=4, col=col), Stone.BLACK)
    budget = SearchBudget(5, lambda: 1)
    sample = pns.PNSTrace()
    expected = pns.pns_threat_status(board, Stone.BLACK, limit, budget=budget)
    status, move = pns.pns_threat_status(board, Stone.BLACK, limit, budget=budget, trace=sample)
    assert (status, move) == expected
    assert sample.status == status.name and sample.reasons == (why,)
    assert sample.nodes >= 1 and sample.remaining == 4
    if move:
        assert str(move) in sample.wins
    else:
        assert not sample.wins


def test_iteration_guard(monkeypatch):
    monkeypatch.setattr(pns, "_expand", lambda *_: 0)
    sample = pns.PNSTrace()
    pns.pns_threat_status(Board(size=9), Stone.BLACK, 2, trace=sample)
    assert (sample.reasons, sample.nodes, sample.iterations) == (("iteration_guard",), 1, 8)


def test_partial_expansion(monkeypatch):
    now = 0

    def interrupt(state_node, state, attacker, table, *args):
        nonlocal now
        table[123] = state_node
        now = 2
        raise SearchTimeout

    monkeypatch.setattr(pns, "_expand", interrupt)
    sample = pns.PNSTrace()
    pns.pns_threat_status(Board(size=9), Stone.BLACK, max_time_s=2, budget=SearchBudget(4, lambda: now), trace=sample)
    assert sample.reasons == ("stage_deadline",)
    assert (sample.nodes, sample.iterations, sample.elapsed, sample.remaining) == (2, 1, 2, 2)
