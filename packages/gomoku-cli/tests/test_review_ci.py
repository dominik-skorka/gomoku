"""Contract tests for the CI profiles and the status sent to Actions."""

import json
from pathlib import Path

import pytest
from gomoku.settings import GomokuSettings
from gomoku_cli import match, review, review_ci
from gomoku_cli.brain_spec import resolve_session_brain


@pytest.mark.parametrize(("profile", "limit"), [("cli", 0), ("api", 2)])
def test_resolved_profile(profile, limit, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("GOMOKU_CONFIG", str(root / "gomoku.toml"))
    spec = review_ci.profile_spec(profile, "HEAD")
    _, settings = resolve_session_brain("threat", spec.overrides, GomokuSettings())
    assert settings["time_limit_s"] == limit
    if profile == "api":
        assert settings["probe_threads"] == 1
        assert settings["fallback"]["time_limit_s"] == settings["pns_time_s"] == 2
        assert json.loads(json.dumps(settings)) == review_ci.api_settings(root)


def test_incompatible_worker(monkeypatch):
    class Worker:
        def __init__(self, *args):
            pass

        def query(self, request):
            return {"settings": {"time_limit_s": 0}}

        def close(self):
            pass

    monkeypatch.setattr(match, "Engine", Worker)
    monkeypatch.setattr(match, "resolve_source", lambda *_: Path(__file__).resolve().parents[3])
    monkeypatch.setattr(review_ci, "api_settings", lambda _: {"time_limit_s": 2})
    with pytest.raises(ValueError, match="worker settings"):
        review_ci.preflight(review_ci.profile_spec("api", "HEAD"))


def game(black=True):
    r = match.GameRecord(
        0,
        black,
        "a",
        "five in a row",
        [(i, i) for i in range(10)],
        [21] if black else [2001, 2003],
        [2001, 2003] if black else [21],
        ["threat_timeout", "threat_reserved_fallback", "threat_fallback_timeout"],
    )
    return review.GameReview(0, r, [], [])


@pytest.mark.parametrize(("black", "side"), [(True, "b"), (False, "a")])
def test_timeout_attribution(black, side):
    data = review_ci.diagnostics([game(black)])
    row = data[side]
    assert row["affected_games"] == 1
    assert row["timeout_count"] == row["moves"] == 2
    assert sum(x["timeout_count"] for x in data.values()) == 2
    assert row["timeouts"][0] == {
        "game": 1,
        "ply": 10,
        "move": (9, 9),
        "history": [(i, i) for i in range(9)],
        "ms": 2003,
    }


@pytest.mark.parametrize("paths", [[], ["a"], ["a", None, "b"]])
def test_missing_diagnostics(paths):
    g = game()
    g.record.paths = paths
    with pytest.raises(ValueError, match="Missing decision"):
        review_ci.diagnostics([g])


@pytest.mark.parametrize(("bugs", "status", "code"), [("", "PASS", 0), ("ab", "WARN", 0), ("b", "FAIL", 1)])
def test_relative_gate_preserves_evidence(bugs, status, code, tmp_path, capsys):
    g = game()
    for side in bugs:
        g.blunders.append(
            review.Blunder(0, 7, side, "white", "losing_move", (7, 7), None, "forced reply", "threat_timeout", 2001)
        )
    spec = review_ci.profile_spec("api", "HEAD")
    assert review_ci.report(spec, spec, [g], tmp_path) == code
    assert json.loads((tmp_path / "review.json").read_text())["verdict"]["status"] == status
    assert json.loads((tmp_path / "diagnostics.json").read_text())["b"]["timeout_count"] == 2
    assert f"Verdict: {status}" in capsys.readouterr().out
