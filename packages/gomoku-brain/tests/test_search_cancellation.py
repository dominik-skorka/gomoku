"""Cancellation must not turn a partial tactical search into evidence."""

import threading
from types import SimpleNamespace

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import pns, probe, threat, threat_search
from gomoku_brain.search_budget import SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState


def position(cols=(3, 4)):
    board = Board(size=9)
    for col in cols:
        board = board.place_stone(Move(row=4, col=col), Stone.BLACK)
    return SearchState.from_board(board, Stone.BLACK)


def snapshot(state):
    return state.zobrist, state.ply, state.occ_count, state.grid.tobytes()


@pytest.mark.parametrize("kind", ["OR", "AND"])
@pytest.mark.parametrize("cancel", ["clock", "stop"])
def test_cut_expansion_before_backpropagation(monkeypatch, kind, cancel):
    state = position()
    before = snapshot(state)
    stop = threading.Event()
    clock = SimpleNamespace(now=1.0)
    budget = SearchBudget(2.0, lambda: clock.now)
    links = []
    propagated = []
    link = pns._link
    backprop = pns._backpropagate_path

    def interrupt(node, child, move):
        link(node, child, move)
        if node.node_type.name == kind:
            links.append(move)
            if cancel == "clock":
                clock.now = 2.0
            else:
                stop.set()

    def record(path):
        propagated.append(path[-1].node_type.name)
        backprop(path)

    monkeypatch.setattr(pns, "_link", interrupt)
    monkeypatch.setattr(pns, "_backpropagate_path", record)
    result = pns.pns_threat_status(state, Stone.BLACK, budget=budget, stop=stop)
    assert result == (pns.PNSStatus.UNKNOWN, None)
    assert snapshot(state) == before
    assert len(links) == 1
    assert kind not in propagated


@pytest.mark.parametrize("threads", [1, 4])
@pytest.mark.parametrize("mode", ["pns", "vct"])
def test_expired_breaker_is_unproven(monkeypatch, threads, mode):
    state = position()
    before = snapshot(state)
    clock = SimpleNamespace(now=10.0)
    for mod in (threat, probe):
        monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=lambda: clock.now))

    # All probes must be in flight before expiry. Otherwise a later
    # candidate can legitimately complete before the first worker starts.
    barrier = threading.Barrier(threads, action=lambda: setattr(clock, "now", 11.0), timeout=5)

    def expire(*args, **kwargs):
        barrier.wait()

    monkeypatch.setattr(threat, "_vcf_state", expire)
    brain = threat.ThreatBrain(threat_search=mode, probe_threads=threads, pns_time_s=1)
    moves = [(0.0, Move(row=2, col=i)) for i in range(4)]
    result = brain._probe_breakers(state, Stone.BLACK, moves, {}, "test")
    assert snapshot(state) == before
    assert result == (None, moves[0][1])


def test_vct_cancellation_inside_reply_restores_board_and_cache(monkeypatch):
    state = position()
    before = snapshot(state)
    stop = threading.Event()
    budget = SearchBudget().with_stop(stop)
    cache = {}
    original = threat_search._vct_state

    def stop_inside_reply(state, *args, **kwargs):
        if state.ply == 2:
            stop.set()
        return original(state, *args, **kwargs)

    monkeypatch.setattr(threat_search, "_vct_state", stop_inside_reply)
    with pytest.raises(SearchTimeout):
        threat_search._vct(state, Stone.BLACK, 6, vct_cache=cache, budget=budget)
    assert stop.is_set()
    assert not cache
    assert snapshot(state) == before


def test_pns_forwards_stop_to_defender_vcf(monkeypatch):
    state = position((2, 3, 4))
    before = snapshot(state)
    stop = threading.Event()
    real = pns._vcf_state

    def interrupt(*args, **kwargs):
        stop.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(pns, "_vcf_state", interrupt)
    result = pns.pns_threat_status(state, Stone.BLACK, check_root_counterattacks=True, stop=stop)
    assert stop.is_set()
    assert result == (pns.PNSStatus.UNKNOWN, None)
    assert snapshot(state) == before


@pytest.mark.parametrize("mode", ["pns", "vct"])
def test_worker_stops_in_nested_probe_and_is_joined(monkeypatch, mode):
    state = position()
    before = snapshot(state)
    started = threading.Event()
    stopped = threading.Event()
    workers = []
    moves = [(0.0, Move(row=2, col=i)) for i in range(2)]

    def check(after, *args, budget, **kwargs):
        workers.append(after)
        if after.last_move()[1] == 0:
            assert started.wait(5)
            if mode == "pns":
                return pns.PNSStatus.DISPROVED, None
            return None
        started.set()
        assert budget.stops[-1].wait(5)
        if budget.expired():
            stopped.set()
        budget.checkpoint()
        pytest.fail("worker missed cancellation")

    monkeypatch.setattr(threat, "_vcf_state", lambda *a, **k: None)
    monkeypatch.setattr(threat, "pns_threat_status" if mode == "pns" else "_vct_state", check)
    brain = threat.ThreatBrain(threat_search=mode, probe_threads=2, pns_time_s=30)
    assert brain._probe_breakers(state, Stone.BLACK, moves, {}, "test") == (moves[0][1], None)
    assert stopped.is_set()
    assert len(workers) == 2
    assert all(w is not state and snapshot(w) == before for w in workers)
    assert snapshot(state) == before


def test_nearly_spent_stage_does_not_grant_an_extra_50_ms(monkeypatch):
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(threat, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def charge(*args, **kwargs):
        clock.now += 0.999

    limits = []

    def record(*args, max_time_s, **kwargs):
        limits.append(max_time_s)
        return pns.PNSStatus.UNKNOWN, None

    monkeypatch.setattr(threat, "_vcf_state", charge)
    monkeypatch.setattr(threat, "pns_threat_status", record)
    brain = threat.ThreatBrain(pns_time_s=1)
    brain._probe_breakers(position(), Stone.BLACK, [(0.0, Move(row=2, col=1))], {}, "test")
    assert limits == pytest.approx([0.001])


def test_vcf_stop_during_scan_does_not_cache_a_miss(monkeypatch):
    state = position()
    state.make(0, 0, Stone.WHITE)
    before = snapshot(state)
    stop = threading.Event()
    cache = {}

    def cancel(*args):
        stop.set()
        return []

    monkeypatch.setattr(threat_search, "_find_four_threats", cancel)
    parent = SearchBudget.start(0)
    child = parent.with_stop(stop).child(30)
    with pytest.raises(SearchTimeout):
        threat_search._vcf_state(state, Stone.BLACK, 8, cache, budget=child)
    assert not cache and snapshot(state) == before
    assert child.remaining() == 0 and not parent.expired()


def test_cancel_after_final_link_discards_incomplete_proof(monkeypatch):
    state = position((2, 3, 4))
    before = snapshot(state)
    stop = threading.Event()
    expand = pns._expand

    def interrupt(node, *args, **kwargs):
        count = expand(node, *args, **kwargs)
        if node.proof == 0:
            stop.set()
        return count

    with monkeypatch.context() as patch:
        patch.setattr(pns, "_expand", interrupt)
        assert pns.pns_threat_status(state, Stone.BLACK, stop=stop) == (pns.PNSStatus.UNKNOWN, None)
    assert stop.is_set() and snapshot(state) == before
    assert pns.pns_threat_status(state, Stone.BLACK)[0] is pns.PNSStatus.PROVED
