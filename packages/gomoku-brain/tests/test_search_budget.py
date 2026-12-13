"""One AlphaBeta decision owns the time spent by root probes and search."""

from types import SimpleNamespace

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import alphabeta, alphabeta_root, pns, probe
from gomoku_brain.alphabeta import AlphaBetaBrain


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=10.0)
    timer = SimpleNamespace(monotonic=lambda: clock.now)
    for module in (alphabeta, probe, pns):
        monkeypatch.setattr(module, "time", timer)
    return clock


@pytest.fixture
def position_19():
    # bench_positions.json[19], Black to move. Keep the real VCF and ranking.
    board = Board(size=15)
    for i, (row, col) in enumerate(
        [
            (8, 10),
            (4, 6),
            (8, 4),
            (10, 4),
            (5, 5),
            (7, 8),
            (10, 8),
            (9, 9),
            (7, 9),
            (9, 11),
            (9, 8),
            (10, 10),
            (8, 8),
            (8, 12),
            (11, 9),
            (9, 7),
            (9, 5),
            (8, 9),
            (11, 8),
            (12, 8),
            (7, 3),
            (10, 6),
            (11, 10),
            (11, 7),
            (11, 11),
            (11, 12),
        ]
    ):
        board = board.place_stone(Move(row=row, col=col), Stone.BLACK if i % 2 == 0 else Stone.WHITE)

    return board


def test_position_19_keeps_a_completed_defence(position_19, clock, monkeypatch):
    from gomoku_brain.threat_search import _vcf

    generate = alphabeta_root.get_candidate_moves

    def expire_before_last(*args, **kwargs):
        candidates = generate(*args, **kwargs)
        yield from candidates[:-1]
        clock.now += 1
        yield candidates[-1]

    monkeypatch.setattr(alphabeta_root, "get_candidate_moves", expire_before_last)
    brain = AlphaBetaBrain(vcf_depth=20, time_limit_s=1)
    move = brain.get_move(position_19, Stone.BLACK)
    assert clock.now == 11
    # B6 is the first fully classified durable breaker in board order.
    assert move == Move(row=5, col=1)
    # Blocking O7 alone leaves a forced win at K10.
    assert _vcf(position_19.place_stone(move, Stone.BLACK), Stone.WHITE, 20) is None


def test_position_19_breakers_share_the_move_deadline(position_19, clock, monkeypatch):
    board = position_19
    rank = alphabeta_root._scored_moves

    def elapsed(*args, **kwargs):
        result = rank(*args, **kwargs)
        clock.now += 0.075
        return result

    limits = []

    def unresolved(*args, max_time_s, **kwargs):
        limits.append(max_time_s)
        clock.now += 0.026
        return pns.PNSStatus.UNKNOWN, None

    monkeypatch.setattr(alphabeta_root, "_scored_moves", elapsed)
    monkeypatch.setattr(pns, "pns_threat_status", unresolved)
    brain = AlphaBetaBrain(vcf_depth=20, vcf_breaker_pns_nodes=10000, time_limit_s=0.1)
    assert board.is_valid_move(brain.get_move(board, Stone.BLACK))
    assert limits == pytest.approx([0.025])


def test_stage_cannot_extend_parent_or_restart_at_zero(clock):
    from gomoku_brain.search_budget import SearchBudget, SearchTimeout

    parent = SearchBudget.start(1, lambda: clock.now)
    local = parent.child(0.25)
    clock.now += 0.25
    with pytest.raises(SearchTimeout):
        local.checkpoint()
    assert parent.remaining() == 0.75
    assert parent.child(5).deadline == parent.deadline
    unlimited = SearchBudget.start(0, lambda: clock.now)
    assert not unlimited.expired()
    assert unlimited.child(0).expired()
    assert unlimited.child(2).remaining() == 2


@pytest.mark.parametrize("side", [Stone.BLACK, Stone.WHITE])
def test_timeout_before_first_iteration_preserves_immediate_tactic(clock, monkeypatch, side):
    board = Board(size=9)
    for col in range(1, 5):
        board = board.place_stone(Move(row=2, col=col), Stone.BLACK)
    board = board.place_stone(Move(row=2, col=0), Stone.WHITE)

    def slow_book(*args):
        clock.now += 1

    monkeypatch.setattr(alphabeta, "lookup_opening_book", slow_book)
    assert AlphaBetaBrain(time_limit_s=1).get_move(board, side) == Move(row=2, col=5)


def test_keep_completed_iteration(clock, monkeypatch):
    monkeypatch.setattr(alphabeta, "lookup_opening_book", lambda *_: None)
    brain = AlphaBetaBrain(depth=3, time_limit_s=1, vcf_depth=0)
    expected = Move(row=1, col=2)
    depths = []

    def search(state, depth, *args, budget, **kwargs):
        depths.append(depth)
        if depth == 2:
            clock.now += 1
            budget.checkpoint()
        return 0, expected

    monkeypatch.setattr(brain, "_alphabeta", search)
    assert brain.get_move(Board(size=9), Stone.BLACK) == expected
    assert depths == [1, 2]


def test_qs_timeout_restores_parent_and_skips_tt_write(clock, monkeypatch):
    from gomoku_brain.alphabeta_quiescence import QuiesceCtx
    from gomoku_brain.search_budget import SearchBudget, SearchTimeout
    from gomoku_brain.search_state import SearchState
    from gomoku_brain.zobrist import TranspositionTable

    board = Board(size=9).place_stone(Move(row=4, col=4), Stone.WHITE)
    state = SearchState.from_board(board, Stone.BLACK)
    root = state.zobrist
    brain = AlphaBetaBrain()
    budget = SearchBudget.start(1, lambda: clock.now)
    brain._qs_ctx = QuiesceCtx(0, {}, budget=budget)
    tt = TranspositionTable()
    real_qs = alphabeta.quiesce

    def expire(*args, **kwargs):
        assert state.ply == 1
        clock.now += 1
        return real_qs(*args, **kwargs)

    monkeypatch.setattr(alphabeta, "quiesce", expire)
    with pytest.raises(SearchTimeout):
        brain._alphabeta(state, 1, float("-inf"), float("inf"), Stone.BLACK, {}, tt, {}, {}, budget=budget)
    assert state.ply == 0 and state.zobrist == root and state.occ_count == 1
    assert tt.probe_search(root) is None


def test_vcf_cancellation_is_not_a_negative_cache_entry(monkeypatch, clock):
    from gomoku_brain import threat_search
    from gomoku_brain.search_budget import SearchBudget, SearchTimeout
    from gomoku_brain.search_state import SearchState

    board = Board(size=9)
    for col in range(2, 5):
        board = board.place_stone(Move(row=4, col=col), Stone.BLACK)
    state = SearchState.from_board(board, Stone.BLACK)
    root = state.zobrist
    cache = {}
    budget = SearchBudget.start(1, lambda: clock.now)
    original = threat_search._find_four_threats

    def expire(*args):
        threats = original(*args)
        assert threats
        clock.now += 1
        return threats

    monkeypatch.setattr(threat_search, "_find_four_threats", expire)
    with pytest.raises(SearchTimeout):
        threat_search._vcf_state(state, Stone.BLACK, 8, cache, budget=budget)
    assert not cache and state.ply == 0 and state.zobrist == root
