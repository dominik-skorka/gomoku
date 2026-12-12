"""The diagnostics ranking limit a session configures reaches the recorder."""

from gomoku.settings import GomokuSettings

from gomoku_cli.main import _resolve


def test_configured_limit_reaches_the_brain_settings():
    # Issue #192: top_candidates accepts 1-50, but AlphaBeta recorded 10.
    settings = GomokuSettings(diagnostics={"enabled": True, "top_candidates": 3})
    _, kwargs = _resolve("alphabeta", {}, settings)
    assert kwargs["top_candidates"] == 3


def test_an_explicit_brain_override_wins_over_the_diagnostics_limit():
    settings = GomokuSettings(diagnostics={"top_candidates": 3})
    _, kwargs = _resolve("alphabeta", {"top_candidates": 7}, settings)
    assert kwargs["top_candidates"] == 7


def test_a_brain_without_a_ranking_gets_no_top_candidates_key():
    settings = GomokuSettings(diagnostics={"top_candidates": 3})
    _, kwargs = _resolve("mcts", {}, settings)
    assert "top_candidates" not in kwargs
