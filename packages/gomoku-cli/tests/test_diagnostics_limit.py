"""The diagnostics ranking limit a session configures reaches the recorder."""

import pytest
from gomoku.settings import GomokuSettings
from gomoku_cli.brain_spec import resolve_session_brain


def test_configured_limit_reaches_the_brain_settings():
    # Issue #192: top_candidates accepts 1-50, but AlphaBeta recorded 10.
    settings = GomokuSettings(diagnostics={"enabled": True, "top_candidates": 3})
    _, kwargs = resolve_session_brain("alphabeta", {}, settings)
    assert kwargs["top_candidates"] == 3


def test_an_explicit_brain_override_wins_over_the_diagnostics_limit():
    settings = GomokuSettings(diagnostics={"top_candidates": 3})
    _, kwargs = resolve_session_brain("alphabeta", {"top_candidates": 7}, settings)
    assert kwargs["top_candidates"] == 7


def test_mcts_does_not_inherit_the_alphabeta_recording_limit():
    settings = GomokuSettings(diagnostics={"top_candidates": 3})
    _, kwargs = resolve_session_brain("mcts", {}, settings)
    assert "top_candidates" not in kwargs


@pytest.mark.parametrize(
    ("alias", "overrides", "expected"),
    [
        ("", {}, 3),
        ("top_candidates = 10", {}, 10),
        ("top_candidates = 10", {"top_candidates": 7}, 7),
    ],
)
def test_real_worker_inherits_session_limit(tmp_path, alias, overrides, expected):
    from gomoku_cli.match import Engine, EngineSpec

    config = tmp_path / "gomoku.toml"
    config.write_text("[diagnostics]\ntop_candidates = 3\n[brains.test_ab]\ntype = 'alphabeta'\ndepth = 1\n" + alias)
    worker = Engine(EngineSpec(brain="test_ab", config=config, overrides=overrides), None, 15, 60)
    try:
        assert worker.query({"op": "settings"})["settings"]["top_candidates"] == expected
    finally:
        worker.close()


def test_session_limit_in_recorded_json(tmp_path):
    import json
    from pathlib import Path

    from gomoku.board import Board
    from gomoku.diagnostics import DiagnosticsRecorder
    from gomoku.models import GameConfig, Move, Stone
    from gomoku_cli.main import _make_provider

    settings = GomokuSettings(diagnostics={"enabled": True, "top_candidates": 3})
    moves = json.loads((Path(__file__).parents[1] / "src/gomoku_cli/bench_positions.json").read_text())["positions"][3][
        "moves"
    ]
    board = Board(size=15)
    stone = Stone.BLACK
    for row, col in moves:
        board = board.place_stone(Move(row=row, col=col), stone)
        stone = stone.opponent()
    brain = _make_provider("alphabeta", {"depth": 1, "time_limit_s": 0}, settings)
    recorder = DiagnosticsRecorder(GameConfig(), [], tmp_path)
    diag = recorder.begin_move(len(moves) + 1, stone, [])
    try:
        brain.get_move(board, stone)
    finally:
        recorder.end_move(diag)
    assert len(json.loads(recorder.path.read_text().splitlines()[-1])["top_candidates"]) == 3
