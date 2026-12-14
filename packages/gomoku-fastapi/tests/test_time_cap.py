"""API-side cap on per-request search time (``api.max_time_limit_s``)."""

from gomoku.settings import GomokuSettings
from gomoku_fastapi.deps import _cap_time_budget, build_brain


def _settings(cap: float) -> GomokuSettings:
    return GomokuSettings(api={"max_time_limit_s": cap})


class TestCapTimeBudget:
    def test_unlimited_alphabeta_gets_cap(self):
        assert _cap_time_budget("alphabeta", {"time_limit_s": 0.0}, 5.0)["time_limit_s"] == 5.0

    def test_long_alphabeta_limit_is_clamped(self):
        assert _cap_time_budget("alphabeta", {"time_limit_s": 120.0}, 5.0)["time_limit_s"] == 5.0

    def test_short_alphabeta_limit_is_kept(self):
        assert _cap_time_budget("alphabeta", {"time_limit_s": 2.0}, 5.0)["time_limit_s"] == 2.0

    def test_threat_without_fallback_gets_capped_fallback_and_pns(self):
        out = _cap_time_budget("threat", {"depth": 6, "pns_time_s": 30.0, "fallback": None}, 5.0)
        assert out["fallback"] == {"time_limit_s": 5.0}  # no depth key: keeps top-level depth
        assert out["pns_time_s"] == 5.0

    def test_threat_existing_fallback_is_clamped(self):
        out = _cap_time_budget("threat", {"pns_time_s": 1.0, "fallback": {"depth": 3, "time_limit_s": 99.0}}, 5.0)
        assert out["fallback"] == {"depth": 3, "time_limit_s": 5.0}
        assert out["pns_time_s"] == 1.0

    def test_unlimited_mcts_gets_cap(self):
        out = _cap_time_budget("mcts", {"iterations": 100, "time_limit_s": 0.0}, 5.0)
        assert out == {"iterations": 100, "time_limit_s": 5.0}

    def test_short_mcts_limit_is_kept(self):
        assert _cap_time_budget("mcts", {"time_limit_s": 2.0}, 5.0)["time_limit_s"] == 2.0

    def test_other_brains_untouched(self):
        kwargs = {"depth": 3}
        assert _cap_time_budget("minimax", kwargs, 5.0) == kwargs

    def test_input_not_mutated(self):
        kwargs = {"time_limit_s": 0.0}
        _cap_time_budget("alphabeta", kwargs, 5.0)
        assert kwargs == {"time_limit_s": 0.0}


class TestBuildBrain:
    def test_alphabeta_is_capped(self):
        brain = build_brain("alphabeta", None, _settings(3.0))
        assert brain.settings.time_limit_s == 3.0

    def test_override_cannot_exceed_cap(self):
        brain = build_brain("alphabeta", {"time_limit_s": 500.0}, _settings(3.0))
        assert brain.settings.time_limit_s == 3.0

    def test_threat_fallback_is_capped_and_keeps_depth(self):
        brain = build_brain("threat", None, _settings(3.0))
        assert brain._fallback.settings.time_limit_s == 3.0
        assert brain._fallback.settings.depth == brain.settings.depth

    def test_zero_disables_cap(self):
        brain = build_brain("alphabeta", {"time_limit_s": 100.0}, _settings(0.0))
        assert brain.settings.time_limit_s == 100.0


def test_selective_pns_shares_server_deadline(monkeypatch):
    from types import SimpleNamespace

    import pytest
    from gomoku.board import Board
    from gomoku.models import Move, Stone
    from gomoku_brain import alphabeta
    from gomoku_brain.pns import PNSStatus

    brain = build_brain("alphabeta", {"vcf_depth": 20, "selective_pns_nodes": 200000}, _settings(0.1))
    clock = SimpleNamespace(now=10.0)
    timer = SimpleNamespace(monotonic=lambda: clock.now)
    monkeypatch.setattr(alphabeta, "time", timer)
    monkeypatch.setattr(alphabeta, "lookup_opening_book", lambda *_: None)

    def no_vcf(*args, policy, rank):
        assert policy == "baseline"
        assert callable(rank)
        return None

    monkeypatch.setattr(alphabeta, "root_vcf", no_vcf)
    monkeypatch.setattr("gomoku_brain.threat_detect._has_any_four_threat", lambda *_: True)
    moves = [Move(row=7, col=c) for c in (7, 8)]
    monkeypatch.setattr("gomoku_brain.threat_detect._find_three_threats", lambda *_: [(m, []) for m in moves])
    budgets = []

    def unresolved(*args, max_time_s, **kwargs):
        budgets.append(max_time_s)
        clock.now += max_time_s
        return PNSStatus.UNKNOWN, None

    def search(*args, budget, **kwargs):
        assert budget.deadline == pytest.approx(10.1)
        return 100000.0, moves[0]

    monkeypatch.setattr("gomoku_brain.pns.pns_threat_status", unresolved)
    monkeypatch.setattr(alphabeta.AlphaBetaBrain, "_alphabeta", search)
    assert brain.get_move(Board(size=15), Stone.BLACK) == moves[0]
    assert budgets == pytest.approx([0.05])


def test_threat_fallback_inherits_elapsed_time(monkeypatch):
    from types import SimpleNamespace

    import pytest
    from gomoku.board import Board
    from gomoku.models import Move, Stone
    from gomoku_brain import alphabeta, threat
    from gomoku_brain.pns import PNSStatus

    brain = build_brain("threat", None, _settings(1.0))
    clock = SimpleNamespace(now=10.0)
    for module in (threat, alphabeta):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def spend(*args, **kwargs):
        clock.now += 0.75
        return PNSStatus.UNKNOWN, None

    def search(board, stone, session, budget):
        assert budget.remaining() == pytest.approx(0.25)
        return Move(row=4, col=4)

    monkeypatch.setattr(threat, "pns_threat_status", spend)
    monkeypatch.setattr(brain._fallback, "_search_move", search)
    assert brain.get_move(Board(size=9), Stone.BLACK) == Move(row=4, col=4)


def test_threat_sub_100ms_api_cap():
    from gomoku_fastapi.deps import effective_brain_settings

    settings = _settings(0.01)
    brain = build_brain("threat", {"pns_time_s": 1.0}, settings)
    assert brain.settings.time_limit_s == 0.01
    assert effective_brain_settings("threat", settings)[1]["time_limit_s"] == 0.01


def test_threat_move_limit_preserves_shorter_requests_and_disabled_cap():
    for cap, requested, expected in [(1, 0, 1), (1, 2, 1), (1, 0.5, 0.5), (0, 2, 2), (0, 0, 0)]:
        brain = build_brain("threat", {"time_limit_s": requested}, _settings(cap))
        assert brain.settings.time_limit_s == expected
