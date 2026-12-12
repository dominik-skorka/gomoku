"""Recorded rankings and recorded candidate limits (issue #192)."""

import json
import tomllib
from pathlib import Path

import pytest
from gomoku.board import Board
from gomoku.diagnostics import MoveDiagnostics, set_move_diagnostics
from gomoku.models import Move, Stone
from gomoku_brain.alphabeta import AlphaBetaBrain


def _position(moves):
    board = Board(size=15)
    stone = Stone.BLACK
    for row, col in moves:
        board = board.place_stone(Move(row=row, col=col), stone)
        stone = stone.opponent()
    return board, stone


def _record(brain, board, stone):
    diag = MoveDiagnostics(move_number=len(board.occupied) + 1, stone=stone)
    set_move_diagnostics(diag)
    try:
        move = brain.get_move(board, stone)
    finally:
        set_move_diagnostics(None)
    assert diag.chosen_move == move
    return diag


def _fixture_three():
    root = Path(__file__).resolve().parents[3]
    corpus = root / "packages/gomoku-cli/src/gomoku_cli/bench_positions.json"
    return _position(json.loads(corpus.read_text())["positions"][3]["moves"])


def _brain(**overrides):
    root = Path(__file__).resolve().parents[3]
    settings = tomllib.loads((root / "gomoku.toml").read_text())["brains"]["alphabeta"]
    settings.pop("type")
    settings["time_limit_s"] = 0
    settings.update(overrides)
    return AlphaBetaBrain(**settings)


@pytest.mark.parametrize("limit", [1, 3, 10, 20, 50])
def test_recorded_ranking_follows_the_configured_limit(limit):
    board, stone = _fixture_three()
    brain = _brain(top_candidates=limit)
    chosen = brain.get_move(board, stone)
    diag = _record(brain, board, stone)

    assert diag.chosen_move == chosen
    assert len(diag.top_candidates) == limit
    # The same move is chosen with the limit on: only recording changed.
    assert brain.get_move(board, stone) == chosen


def test_a_limit_above_the_available_candidates_records_them_all():
    # A corner stone has three neighbours, two equivalent by reflection.
    diag = _record(AlphaBetaBrain(depth=1, early_game_radius=1, top_candidates=20), *_position([(0, 0)]))
    assert len(diag.top_candidates) == 2
    assert {item.move.position for item in diag.top_candidates} == {"B1", "B2"}


def test_the_default_limit_is_ten_and_alternative_best_is_unchanged():
    board, stone = _fixture_three()
    brain = _brain()
    chosen = brain.get_move(board, stone)
    diag = _record(brain, board, stone)
    assert brain.settings.top_candidates == 10
    assert len(diag.top_candidates) == 10
    assert diag.alternative_best == (diag.top_candidates[0] if chosen != diag.top_candidates[0].move else None)


def test_two_sessions_do_not_leak_the_limit():
    board, stone = _fixture_three()
    three = _record(_brain(top_candidates=3), board, stone)
    fifty = _record(_brain(top_candidates=50), board, stone)
    assert (len(three.top_candidates), len(fifty.top_candidates)) == (3, 50)
