"""Smoke checks for the #225 diagnostic runner without timing thresholds."""

import runpy
from pathlib import Path

from gomoku.models import Stone
from gomoku_brain.threat import own_pns_trace


def test_replay_matrix():
    script = Path(__file__).resolve().parents[3] / "scripts/diagnose_missed_wins.py"
    runner = runpy.run_path(str(script))
    cases = list(runner["positions"]())
    assert len({c[0] for c in cases}) == 10
    assert len(set(runner["schedule"]())) == 12
    name, board, side, played, win = cases[2]
    assert (name, side, played, win) == ("1T/52/11", Stone.BLACK, "L7", "I7")
    before = own_pns_trace.get()
    result = runner["decide"](board, side, 1, 1000, True)
    assert own_pns_trace.get() is before
    assert result["trace"]["status"] == "UNKNOWN"
    assert "node_limit" in result["trace"]["reasons"]
    assert 0 <= result["trace"]["defence_seconds"] <= result["trace"]["remaining"]
