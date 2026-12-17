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
    # All stages use one absolute tactical deadline. Fallback above checks
    # the full parent remainder, including the reserved slice.
    expected = [1 - threat._FALLBACK_RESERVE - i * 0.125 for i in range(4)]
    assert calls == pytest.approx(expected if total else [inf] * 4)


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
    notes = []
    assert ThreatBrain()._vcf_aware_search(board, state, Stone.BLACK, attack, {}, notes=notes) == (defence or attack)
    source = "verified breaker" if confirmed else "attack square"
    assert notes == [f"VCF classification interrupted: {source}"]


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


@pytest.mark.parametrize("history", [_F1, _F2], ids=["F1", "F2"])
@pytest.mark.parametrize("exhaust", [False, True], ids=["control", "deadline"])
def test_f1_defence(clock, monkeypatch, exhaust, history):
    """Simulate PNS consuming its allocation. A completed fallback can play K9."""
    board, stone = _position(history)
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
    diag = MoveDiagnostics(move_number=len(history) + 1, stone=stone)
    move = brain.choose_move(board, stone, BrainSession(diag=diag, _t0=0))
    assert board.is_valid_move(move)
    if exhaust:
        assert diag.decision_path == "threat_reserved_fallback"
        assert "Reserved fallback source: alphabeta" in diag.notes
    assert move == _K9


def test_keep_best_completed_breaker(clock, monkeypatch):
    """Two legal breakers ranked, then the third interrupted before it can score."""
    from gomoku_brain import alphabeta_ordering

    brain = ThreatBrain(time_limit_s=2)
    board = Board(size=9)
    state = SearchState.from_board(board, Stone.BLACK)
    moves = [Move(row=3, col=i) for i in range(3)]
    monkeypatch.setattr(threat, "classify_vcf_breakers", lambda *a, **kw: (moves, moves))
    scores = iter((1, 10))

    def evaluate(*args):
        clock.now += 1
        return next(scores)

    monkeypatch.setattr(alphabeta_ordering, "evaluate_board", evaluate)
    budget = SearchBudget.start(2, lambda: clock.now)
    notes = []
    chosen = brain._vcf_aware_search(board, state, Stone.BLACK, moves[0], {}, budget, notes=notes)
    assert notes == ["VCF ranking interrupted: best scored breaker"]
    assert chosen == moves[1]
    assert state.ply == 0


def test_expired_fallback_has_distinct_source(clock, monkeypatch):
    board, stone = _position(_F1)
    brain = ThreatBrain(time_limit_s=2)

    def expire(*args, budget, **kwargs):
        clock.now += budget.remaining()
        return PNSStatus.UNKNOWN, None

    def incomplete(board, stone, session, budget):
        assert budget.remaining() == pytest.approx(0.2)
        clock.now += budget.remaining()
        budget.checkpoint()

    monkeypatch.setattr(threat, "pns_threat_status", expire)
    monkeypatch.setattr(brain._fallback, "_search_move", incomplete)
    diag = MoveDiagnostics(move_number=22, stone=stone)
    move = brain.choose_move(board, stone, BrainSession(diag=diag, _t0=0))
    assert diag.decision_path == "threat_fallback_timeout"
    assert board.is_valid_move(move) and diag.chosen_move == move
    assert clock.now == 12


@pytest.mark.parametrize("threads", [1, 4])
def test_completed_defence_beats_unrestricted_fallback(clock, monkeypatch, threads):
    board, stone = _position(_F1)
    brain = ThreatBrain(time_limit_s=2, probe_threads=threads)

    def complete(*args):
        clock.now += 2
        return _K9

    monkeypatch.setattr(brain, "_check_opponent_vct", complete)
    monkeypatch.setattr(threat, "_vcf_state", lambda *a, **kw: None)
    monkeypatch.setattr(threat, "pns_threat_status", lambda *a, **kw: (PNSStatus.UNKNOWN, None))
    monkeypatch.setattr(brain, "_fallback_move", lambda *a: pytest.fail("discarded defence"))
    assert brain.get_move(board, stone) == _K9


def test_local_fallback_timeout_under_unlimited_parent(clock, monkeypatch):
    board, stone = _position(_F1)
    brain = ThreatBrain(time_limit_s=0, fallback={"time_limit_s": 0.1})
    monkeypatch.setattr(brain, "_search_move", lambda *args: None)

    def expire(board, stone, session, budget):
        assert budget.remaining() == pytest.approx(0.1)
        clock.now += budget.remaining()
        budget.checkpoint()

    monkeypatch.setattr(brain._fallback, "_search_move", expire)
    diag = MoveDiagnostics(move_number=22, stone=stone)
    move = brain.choose_move(board, stone, BrainSession(diag=diag, _t0=0))
    assert diag.decision_path == "threat_fallback_timeout"
    assert board.is_valid_move(move) and diag.chosen_move == move


def test_unproven_breaker_is_not_reported_as_verified(clock, monkeypatch):
    board = Board(size=9)
    state = SearchState.from_board(board, Stone.BLACK)
    brain = ThreatBrain(time_limit_s=2)
    moves = [Move(row=3, col=i) for i in range(2)]
    monkeypatch.setattr(threat, "classify_vcf_breakers", lambda *a, **kw: (moves, moves))
    budget = SearchBudget.start(2, lambda: clock.now)

    def interrupted(*args, notes):
        clock.now += budget.remaining()
        return None, moves[1]

    monkeypatch.setattr(brain, "_probe_breakers", interrupted)
    notes = []
    assert brain._vcf_aware_search(board, state, Stone.BLACK, moves[0], {}, budget, notes=notes) == moves[1]
    assert notes == ["Breaker probe: unproven candidate"]


@pytest.mark.parametrize("kind", ["vcf", "vct"])
def test_probe_deadline_records_untested_choice(kind, clock, monkeypatch):
    board = Board(size=9)
    state = SearchState.from_board(board, Stone.BLACK)
    brain = ThreatBrain(probe_threads=4, time_limit_s=2)
    attack, best = Move(row=3, col=1), Move(row=3, col=2)
    moves = [attack, best]
    monkeypatch.setattr(threat, "classify_vcf_breakers", lambda *a, **kw: (moves, moves))
    monkeypatch.setattr(threat, "_scored_moves", lambda *args: [(2, best), (1, attack)])
    budget = SearchBudget.start(2, lambda: clock.now)
    clock.now += 1.98
    notes = []
    search = brain._vcf_aware_search if kind == "vcf" else brain._vct_aware_search
    chosen = search(board, state, Stone.BLACK, attack, {}, budget, notes=notes)
    assert chosen == (best if kind == "vcf" else attack)
    assert notes[0] == f"{kind.upper()}-aware search: deadline before first probe"
    assert notes[1] == ("VCF defence: best scored breaker" if kind == "vcf" else "VCT defence: attack square")


@pytest.mark.parametrize("expire", [False, True], ids=["control", "probe-budget-exhausted"])
def test_f2_defence_under_probe_pressure(clock, monkeypatch, expire):
    board, stone = _position(_F2)
    brain = ThreatBrain(
        depth=5, pns_nodes=120_000, time_limit_s=2, pns_time_s=2, probe_threads=1, fallback={"time_limit_s": 2}
    )
    search = threat.pns_threat_status
    probes = []

    def measured(*args, **kwargs):
        result = search(*args, **kwargs)
        if kwargs.get("check_root_counterattacks"):
            probes.append(kwargs["max_nodes"])
            if expire and sum(probes) >= 60_000:
                clock.now = kwargs["budget"].deadline
        return result

    monkeypatch.setattr(threat, "pns_threat_status", measured)
    move = brain.get_move(board, stone)
    assert probes
    status, reply = search(
        board.place_stone(move, stone), stone.opponent(), max_nodes=200_000, max_time_s=inf, space=brain.own_space
    )
    assert status is PNSStatus.DISPROVED, (move, status, reply, probes)


@pytest.mark.parametrize("threads", [1, 4])
def test_screen_deepens_unknown_and_skips_proved_loss(clock, monkeypatch, threads):
    board, stone = _position(_F2)
    state = SearchState.from_board(board, stone)
    entry = state.ply, state.zobrist
    brain = ThreatBrain(pns_nodes=120_000, probe_threads=threads, time_limit_s=2, pns_time_s=2)
    moves = [Move(row=8, col=8), _K9]
    calls = []

    def search(after, *args, max_nodes, **kwargs):
        calls.append((after.zobrist, max_nodes))
        return [PNSStatus.PROVED, PNSStatus.UNKNOWN, PNSStatus.DISPROVED][len(calls) - 1], None

    monkeypatch.setattr(threat, "pns_threat_status", search)
    budget = SearchBudget.start(2, lambda: clock.now)
    chosen, _ = brain._probe_breakers(state, stone, [(2.0, moves[0]), (1.0, moves[1])], {}, "test", budget, screen=True)
    assert chosen == moves[1]
    assert [n for _, n in calls] == [2_000, 2_000, 60_000]
    assert calls[0][0] != calls[1][0] == calls[2][0]
    assert (state.ply, state.zobrist) == entry


def test_screen_restores_state_on_error(clock, monkeypatch):
    board, stone = _position(_F2)
    state = SearchState.from_board(board, stone)
    entry = state.ply, state.zobrist
    brain = ThreatBrain(pns_nodes=120_000, time_limit_s=2, probe_threads=1)

    def fail(*args, **kwargs):
        raise RuntimeError("interrupted screen")

    monkeypatch.setattr(threat, "pns_threat_status", fail)
    with pytest.raises(RuntimeError, match="interrupted screen"):
        brain._probe_breakers(
            state, stone, [(1.0, _K9)], {}, "test", SearchBudget.start(2, lambda: clock.now), screen=True
        )
    assert (state.ply, state.zobrist) == entry


@pytest.mark.parametrize("recheck", [False, True])
def test_deep_timeout_keeps_only_unresolved_screen_results(clock, monkeypatch, recheck):
    board, stone = _position(_F2)
    state = SearchState.from_board(board, stone)
    brain = ThreatBrain(pns_nodes=120_000, probe_threads=1, time_limit_s=2, pns_time_s=2)
    first, second, attack = Move(row=8, col=8), _K9, Move(row=9, col=12)
    cells = [(second.row, second.col), (attack.row, attack.col)]
    if recheck:
        cells.append((first.row, first.col))
    monkeypatch.setattr(threat, "_attack_cells", lambda *args: cells)
    quick = iter(([PNSStatus.UNKNOWN] if recheck else []) + [PNSStatus.UNKNOWN, PNSStatus.PROVED])

    def search(*args, max_nodes, budget, **kwargs):
        if max_nodes == 2_000:
            return next(quick), None
        clock.now = budget.deadline
        return PNSStatus.PROVED, None

    monkeypatch.setattr(threat, "pns_threat_status", search)
    budget = SearchBudget.start(2, lambda: clock.now)
    scored = [(3.0, first), (2.0, second), (1.0, attack)]
    assert brain._probe_breakers(state, stone, scored, {}, "test", budget, screen=True) == (None, second)


@pytest.mark.parametrize(
    ("history", "win"),
    [
        (
            [(10, 8), (6, 4), (9, 6), (4, 10), (6, 10), (4, 5), (10, 5), (5, 4), (7, 7), (8, 7), (9, 5)],
            Move(row=4, col=4),
        ),
        (
            [
                (8, 6),
                (9, 10),
                (7, 7),
                (5, 10),
                (4, 10),
                (8, 7),
                (4, 5),
                (6, 7),
                (6, 8),
                (5, 9),
                (7, 8),
                (6, 10),
                (7, 9),
                (7, 6),
                (5, 8),
                (4, 8),
                (7, 11),
                (7, 10),
                (8, 10),
                (5, 7),
            ],
            Move(row=9, col=5),
        ),
        (
            [
                (8, 6),
                (9, 10),
                (7, 7),
                (5, 10),
                (4, 10),
                (8, 7),
                (4, 5),
                (6, 7),
                (6, 8),
                (5, 9),
                (7, 8),
                (7, 6),
                (5, 8),
                (4, 8),
                (9, 8),
                (8, 8),
                (9, 5),
                (10, 4),
                (7, 9),
                (8, 10),
                (6, 10),
                (8, 11),
                (8, 9),
                (6, 11),
                (10, 7),
                (7, 10),
                (7, 12),
                (7, 11),
                (5, 11),
            ],
            Move(row=9, col=11),
        ),
    ],
    ids=["threes-only", "multiple-fours", "continuation"],
)
def test_keep_attack_budget_for_forcing_wins(clock, monkeypatch, history, win):
    """#215 API review. Keep the original proof window for these attacks."""
    board, stone = _position(history)
    brain = ThreatBrain(depth=5, pns_nodes=120_000, time_limit_s=2, pns_time_s=2, probe_threads=1)
    search = threat.pns_threat_status

    def inspect(*args, budget, max_time_s, **kwargs):
        assert min(max_time_s, budget.remaining()) == pytest.approx(1.8)
        return search(*args, budget=budget, max_time_s=max_time_s, **kwargs)

    monkeypatch.setattr(threat, "pns_threat_status", inspect)
    diag = MoveDiagnostics(move_number=len(history) + 1, stone=stone)
    move = brain.choose_move(board, stone, BrainSession(diag=diag, _t0=0))
    assert diag.decision_path == "pns_win"
    assert move == win


_H5 = [
    (5, 5),
    (9, 5),
    (4, 8),
    (6, 6),
    (5, 4),
    (8, 7),
    (8, 4),
    (7, 7),
    (5, 6),
    (5, 7),
    (5, 3),
    (5, 2),
    (6, 7),
    (8, 6),
    (6, 8),
    (9, 9),
    (8, 8),
    (7, 8),
    (6, 4),
    (10, 4),
    (11, 3),
    (7, 4),
    (9, 6),
    (6, 3),
    (4, 1),
    (10, 5),
    (8, 5),
    (9, 7),
    (10, 7),
    (10, 8),
    (7, 5),
    (11, 9),
    (12, 10),
    (6, 5),
]


@pytest.mark.parametrize("pressure", [False, True], ids=["control", "late-proof"])
def test_h5_late_opponent_proof(monkeypatch, pressure):
    board, stone = _position(_H5)
    brain = ThreatBrain(
        depth=5,
        pns_nodes=120_000,
        time_limit_s=2,
        pns_time_s=2,
        probe_threads=1,
        fallback={
            "time_limit_s": 2,
            "depth": 5,
            "max_candidates": 12,
            "eval_ordering_depth": 11,
            "evaluator": "pattern_open3",
        },
    )
    search = threat.pns_threat_status
    now = 0.0
    tick = 0.0
    proofs = []

    def clock():
        nonlocal now
        now += tick
        return now

    def measured(state, side, **kwargs):
        nonlocal now, tick
        result = search(state, side, **kwargs)
        if side == stone.opponent() and not kwargs.get("check_root_counterattacks") and result[0] is PNSStatus.PROVED:
            proofs.append(result[1])
            if pressure:
                # Model a late proof. Subsequent budget checks cost ten virtual microseconds each.
                now = kwargs["budget"].deadline - 0.100
                tick = 0.000010
        return result

    monkeypatch.setattr(threat, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(threat, "pns_threat_status", measured)
    diag = MoveDiagnostics(move_number=35, stone=stone)
    move = brain.choose_move(board, stone, BrainSession(diag=diag, _t0=0))
    assert proofs == [Move(row=10, col=9)]
    assert board.is_valid_move(move)
    status, reply = search(
        board.place_stone(move, stone), stone.opponent(), max_nodes=200_000, max_time_s=inf, space=brain.opponent_space
    )
    assert status is PNSStatus.DISPROVED, (move, status, reply, diag.notes)


@pytest.mark.parametrize("threads", [1, 4])
@pytest.mark.parametrize("outcome", ["complete", "interrupted", "scoped", "expired"])
def test_reserved_defence_shortlist(clock, monkeypatch, threads, outcome):
    board, stone = _position(_H5)
    state = SearchState.from_board(board, stone)
    brain = ThreatBrain(time_limit_s=2, pns_time_s=2, pns_nodes=120_000, probe_threads=threads)
    parent = SearchBudget.start(2, lambda: clock.now)
    tactics = parent.child(1.8)
    attack, lost, first, other = [Move(row=r, col=c) for r, c in [(10, 9), (4, 3), (4, 7), (7, 6)]]
    scored = [(4.0, attack), (3.0, lost), (2.0, first), (1.0, other)]
    monkeypatch.setattr(threat, "_scored_moves", lambda *args: scored)
    monkeypatch.setattr(threat, "_attack_cells", lambda *args: [(attack.row, attack.col)])
    monkeypatch.setattr(threat, "_vcf_state", lambda *args, **kwargs: None)

    def evaluate(after, *args, max_nodes, **kwargs):
        if not after.is_empty(attack.row, attack.col):
            assert max_nodes == 2_000
            return PNSStatus.PROVED, None
        if not after.is_empty(lost.row, lost.col):
            return PNSStatus.PROVED, None
        if outcome == "scoped" and not after.is_empty(other.row, other.col):
            return PNSStatus.DISPROVED, None
        return PNSStatus.UNKNOWN, None

    original = threat.probe_in_order

    def stop_after_probes(*args):
        result = original(*args)
        clock.now = parent.deadline if outcome == "expired" else tactics.deadline
        result.timed_out = True
        return result

    calls = []

    def search(board, stone, session, budget, moves):
        calls.append(moves)
        assert moves == [first, other]
        assert budget.deadline == parent.deadline
        if outcome == "interrupted":
            raise threat.SearchTimeout
        return other

    monkeypatch.setattr(threat, "pns_threat_status", evaluate)
    monkeypatch.setattr(threat, "probe_in_order", stop_after_probes)
    monkeypatch.setattr(brain._fallback, "_iterative_search", search)
    chosen = brain._vct_aware_search(board, state, stone, attack, {}, tactics, parent)
    assert chosen == (other if outcome in {"complete", "scoped"} else first)
    assert len(calls) == int(outcome in {"complete", "interrupted"})


@pytest.mark.parametrize("exchange", [False, True])
def test_reserved_defence_before_unrestricted_search(clock, monkeypatch, exchange):
    # #218, position 39 after 35 stones. The independent fork replay excludes
    # every reply outside these sets (including the two observed fallback moves).
    prefix = [
        109,
        70,
        130,
        143,
        141,
        142,
        69,
        158,
        127,
        157,
        113,
        99,
        129,
        128,
        156,
        173,
        188,
        172,
        174,
        186,
        144,
        200,
        214,
        159,
        187,
        160,
        161,
        145,
        131,
        171,
        170,
        201,
        185,
        202,
        199,
    ]
    history = [divmod(i, 15) for i in prefix + ([204, 203] if exchange else []) + [189, 146, 176]]
    board, stone = _position(history)
    before = board.model_copy(deep=True)
    brain = ThreatBrain(time_limit_s=2, pns_time_s=2, probe_threads=1)
    losing = Move(row=7, col=9) if exchange else Move(row=12, col=4)
    replies = {"E12", "F11", "I15", "K12", "K13", "K14", "L15", "L7", "L8", "M11", "M9", "N10", "N9"}
    if not exchange:
        replies.update(("I14", "J14"))

    def spend(*args, budget, **kwargs):
        clock.now += budget.remaining()
        return PNSStatus.UNKNOWN, None

    monkeypatch.setattr(threat, "pns_threat_status", spend)
    monkeypatch.setattr(brain, "_fallback_move", lambda *args: losing)
    diag = MoveDiagnostics(move_number=len(history) + 1, stone=stone)
    move = brain.choose_move(board, stone, BrainSession(diag=diag, _t0=0))
    assert str(move) in replies
    assert board == before and board.is_valid_move(move)
    assert diag.chosen_move == move and diag.decision_path == "vcf_aware_search"


@pytest.mark.parametrize("limit", [1, 4])
@pytest.mark.parametrize("outcome", ["absent", "timeout", "empty", "partial", "confirmed", "durable"])
def test_reserved_defence_budget(clock, monkeypatch, limit, outcome):
    board, stone = _position(_F1)
    brain = ThreatBrain(time_limit_s=limit)
    parent_end = clock.now + limit
    attack, verified, fallback = (Move(row=0, col=i) for i in range(3))

    def interrupt(*args):
        clock.now = args[-2].deadline
        raise threat.SearchTimeout

    def detect(*args, budget, **kwargs):
        assert budget.remaining() == pytest.approx(min(limit * 0.05, 0.1))
        if outcome == "timeout":
            clock.now = budget.deadline
            budget.checkpoint()
        return None if outcome == "absent" else attack

    def classify(*args, budget, **kwargs):
        assert outcome not in ("absent", "timeout")
        if outcome == "empty":
            return [], []
        if outcome == "durable":
            return [verified], [attack, verified]
        clock.now = budget.deadline
        raise threat.BreakerTimeout(verified if outcome == "confirmed" else None)

    def positional(board, stone, budget):
        assert budget.deadline == parent_end and budget.remaining() > 0
        assert outcome not in ("confirmed", "durable")
        return fallback

    monkeypatch.setattr(brain, "_search_move", interrupt)
    monkeypatch.setattr(threat, "_vcf", detect)
    monkeypatch.setattr(threat, "classify_vcf_breakers", classify)
    monkeypatch.setattr(brain, "_fallback_move", positional)
    move = brain.choose_move(board, stone, BrainSession(diag=None, _t0=0))
    assert move == (verified if outcome in ("confirmed", "durable") else fallback)
