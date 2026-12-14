"""Experimental defensive search. Tactical status and move choice are separate checks."""

from types import SimpleNamespace

import pytest
from gomoku.board import Board
from gomoku.diagnostics import MoveDiagnostics, set_move_diagnostics
from gomoku.models import Move, Stone
from gomoku_brain import defence
from gomoku_brain.alphabeta import AlphaBetaBrain
from gomoku_brain.pns import PNSStatus, pns_threat_status
from gomoku_brain.search_budget import SearchBudget
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat import ThreatBrain

BLACK, WHITE = Stone.BLACK, Stone.WHITE


@pytest.fixture
def fork():
    # Seed 141, sample 81. VCT depth 1 reaches block_fork instead of a prior PNS proof.
    board = Board(size=15)
    for i, (row, col) in enumerate(
        [(9, 10), (5, 7), (8, 9), (6, 10), (4, 10), (5, 4), (10, 9), (7, 9), (4, 9), (6, 9)]
    ):
        board = board.place_stone(Move(row=row, col=col), BLACK if i % 2 == 0 else WHITE)
    return board


def test_fork_shallow_counterattack_loses(fork):
    after = fork.place_stone(Move(row=7, col=8), BLACK)
    assert pns_threat_status(after, WHITE, max_nodes=60_000, max_time_s=30, check_root_counterattacks=True) == (
        PNSStatus.PROVED,
        Move(row=6, col=7),
    )


@pytest.mark.parametrize(
    ("policy", "depth", "expected"), [("baseline", 2, "I7"), ("constrained", 2, "I7"), ("constrained", 5, "L11")]
)
def test_fork_choice(fork, policy, depth, expected):
    brain = ThreatBrain(
        threat_search="vct",
        vct_depth=1,
        pns_nodes=120_000,
        pns_time_s=30,
        fallback={"depth": depth, "eval_ordering_depth": 11},
        defence_policy=policy,
    )
    diag = MoveDiagnostics(move_number=11, stone=BLACK)
    set_move_diagnostics(diag)
    try:
        move = brain.get_move(fork, BLACK)
    finally:
        set_move_diagnostics(None)
    assert diag.decision_path == "block_fork"
    assert diag.chosen_move == move
    assert diag.alternative_best is None or diag.alternative_best.move != move
    assert str(move) == expected
    if policy == "constrained":
        assert any("Constrained root" in n and "I7" in n and "L11" in n for n in diag.notes)


def test_unknown_and_unvisited_breakers_reach_ranking(monkeypatch):
    state = SearchState.from_board(Board(size=9), BLACK)
    before = state.zobrist
    moves = [Move(row=4, col=i) for i in range(3)]
    clock = SimpleNamespace(now=0.0)
    budget = SearchBudget.start(2, lambda: clock.now)
    seen = []

    def inspect(after, stone, *, budget, max_nodes, **kwargs):
        assert stone == WHITE and after.ply == 1
        assert budget.deadline == pytest.approx(1.2)
        assert max_nodes == 10_000
        seen.append(after.last_move())
        if len(seen) == 1:
            return PNSStatus.PROVED, Move(row=2, col=2)
        clock.now = 1.2
        return PNSStatus.UNKNOWN, None

    def rank(options, stage):
        assert options == [moves[0], moves[2]]
        assert stage.remaining() == pytest.approx(0.8)
        return options[-1]

    monkeypatch.setattr(defence, "pns_threat_status", inspect)
    monkeypatch.setattr(defence, "_scored_moves", lambda *args: [(3 - i, m) for i, m in enumerate(moves)])
    chosen = defence.compare_breakers(state, BLACK, [moves[1]], moves, budget, "constrained", rank, nodes=60_000)
    assert seen == [(4, 1, BLACK), (4, 0, BLACK)]
    assert chosen == moves[2]
    assert state.ply == 0 and state.zobrist == before


def test_constrained_timeout_keeps_first_defence_and_board(monkeypatch):
    brain = AlphaBetaBrain()
    moves = [Move(row=0, col=0), Move(row=8, col=8)]
    b = Board(size=9)
    clock = SimpleNamespace(now=0.0)
    budget = SearchBudget.start(1, lambda: clock.now)

    def expire(*args, root_moves, **kwargs):
        assert root_moves == moves
        clock.now = 1.0
        budget.checkpoint()

    monkeypatch.setattr(brain, "_alphabeta", expire)
    assert brain.search_defence(b, BLACK, moves, budget) == moves[0]
    assert b == Board(size=9)


@pytest.mark.parametrize("brain_cls", [AlphaBetaBrain, ThreatBrain])
@pytest.mark.parametrize("stone", [BLACK, WHITE])
def test_experiment_preserves_immediate_win_and_unique_block(brain_cls, stone):
    b = Board(size=9)
    for col in range(4):
        b = b.place_stone(Move(row=2, col=col), stone)
    brain = brain_cls(defence_policy="constrained", vcf_depth=20)
    assert brain.get_move(b, BLACK) == Move(row=2, col=4)


def test_root_constraint_is_local_and_no_repeated_precheck(monkeypatch):
    brain = AlphaBetaBrain(depth=2, vcf_depth=20)
    calls = []
    original = brain._generate_candidates

    def trace(state, stone, is_early):
        calls.append(state.ply)
        return original(state, stone, is_early)

    monkeypatch.setattr(brain, "_generate_candidates", trace)
    options = [Move(row=0, col=0), Move(row=8, col=8)]
    b = Board(size=9)
    assert brain.search_defence(b, BLACK, options, SearchBudget()) in options
    assert calls and min(calls) > 0
    assert brain.get_move(b, BLACK) == Move(row=4, col=4)
