"""AlphaBeta root decisions, diagnostic rankings and per-move counters."""

import json
import tomllib
from pathlib import Path

import pytest
from gomoku.board import Board
from gomoku.diagnostics import MoveDiagnostics, set_move_diagnostics
from gomoku.models import Move, Stone
from gomoku.settings import BrainSettings
from gomoku.strategies import get_evaluator
from gomoku_brain import resolve_brain
from gomoku_brain.alphabeta import AlphaBetaBrain

# Black's open three on row 7 (cols 4-6); White's stones are in the corners.
OPEN_THREE = [(7, 4), (0, 0), (7, 5), (0, 14), (7, 6)]


def _decide(moves: list[tuple[int, int]]) -> tuple[Move, str]:
    board = Board(size=15)
    stone = Stone.BLACK
    for row, col in moves:
        board = board.place_stone(Move(row=row, col=col), stone)
        stone = stone.opponent()
    diag = MoveDiagnostics(move_number=len(moves) + 1, stone=stone)
    set_move_diagnostics(diag)
    try:
        move = AlphaBetaBrain(depth=2, vcf_depth=20).get_move(board, stone)
    finally:
        set_move_diagnostics(None)
    return move, diag.decision_path


@pytest.mark.parametrize(
    ("moves", "path", "cells"),
    [
        # Black to move turns the open three into an open four.
        ([*OPEN_THREE, (14, 0)], "vcf_win", {(7, 3), (7, 7)}),
        # White to move must break Black's VCF: a defence, not a win.
        (OPEN_THREE, "vcf_breaker", {(7, 2), (7, 3), (7, 7), (7, 8)}),
        # Black can complete five.
        ([(7, 3), (0, 0), (7, 4), (0, 2), (7, 5), (0, 4), (7, 6), (0, 6)], "instant_win", {(7, 2), (7, 7)}),
    ],
)
def test_root_vcf_decision_path_is_kept(moves, path, cells):
    move, decision = _decide(moves)
    assert decision == path
    assert (move.row, move.col) in cells


@pytest.fixture
def shipped_brains():
    config = Path(__file__).resolve().parents[3] / "gomoku.toml"
    return BrainSettings.model_validate(tomllib.loads(config.read_text())["brains"])


def test_shipped_breaker_settings(shipped_brains):
    for name, depth in (("alphabeta_depth_6", 6), ("alphabeta", 4)):
        kind, settings = resolve_brain(name, shipped_brains)
        assert kind == "alphabeta"
        assert settings["depth"] == depth
        assert settings["vcf_breaker_pns_nodes"] == 10_000
        assert settings["vcf_breaker_time_s"] == 2.0
        assert settings["probe_threads"] == 1
        assert settings["evaluator"] == "pattern_open3"

    _, threat = resolve_brain("threat", shipped_brains)
    fallback = threat["fallback"]
    assert fallback["depth"] == 5
    assert fallback["vcf_depth"] == fallback["vcf_breaker_pns_nodes"] == 0
    assert fallback["evaluator"] == "pattern_open3"


class TestVcfBreakerProbe:
    """From `gomoku review` of the alpha-beta brain: White must break
    Black's VCF.  The best-evaluated breaker still lets Black win with
    three-threats; probing the breakers with PNS finds one that holds."""

    MOVES = (
        (6, 10), (5, 6), (7, 8), (9, 10), (4, 7), (4, 8), (8, 10), (6, 6), (5, 7),
        (4, 6), (3, 6), (5, 8), (3, 7), (6, 7), (7, 6), (3, 8), (6, 8),
    )  # fmt: skip

    def _board(self) -> Board:
        board = Board(size=15)
        stone = Stone.BLACK
        for r, c in self.MOVES:
            board = board.place_stone(Move(row=r, col=c), stone)
            stone = stone.opponent()
        return board

    def _move(self, nodes: int) -> Move:
        # A generous time cap keeps the test independent of machine speed.
        brain = AlphaBetaBrain(depth=4, vcf_depth=20, vcf_breaker_pns_nodes=nodes, vcf_breaker_time_s=60.0)
        return brain.get_move(self._board(), Stone.WHITE)

    def test_depth_six_alias_breaks_the_follow_up(self, shipped_brains):
        from gomoku_brain.pns import PNSStatus, pns_threat_status

        _, settings = resolve_brain("alphabeta_depth_6", shipped_brains)
        # Keep the shipped node budget but allow for cold JIT on slower runners.
        settings["vcf_breaker_time_s"] = 60.0
        board = self._board()
        move = AlphaBetaBrain(**settings).get_move(board, Stone.WHITE)
        status, _ = pns_threat_status(
            board.place_stone(move, Stone.WHITE), Stone.BLACK, max_nodes=200_000, max_time_s=30.0
        )
        assert (str(move), status) == ("J8", PNSStatus.DISPROVED)

    def test_without_the_probe_the_evaluation_picks_a_losing_breaker(self):
        from gomoku_brain.pns import PNSStatus, pns_threat_status

        move = self._move(0)
        status, _ = pns_threat_status(self._board().place_stone(move, Stone.WHITE), Stone.BLACK, max_nodes=200_000)
        assert status is PNSStatus.PROVED

    def test_the_probe_picks_a_breaker_that_holds(self):
        from gomoku_brain.pns import PNSStatus, pns_threat_status

        move = self._move(10_000)
        status, _ = pns_threat_status(self._board().place_stone(move, Stone.WHITE), Stone.BLACK, max_nodes=200_000)
        assert status is PNSStatus.DISPROVED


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


@pytest.mark.parametrize("limit", [1, 3, 10, 20, 50])
def test_rank_all_root_candidates_before_truncating(limit):
    root = Path(__file__).resolve().parents[3]
    corpus = root / "packages/gomoku-cli/src/gomoku_cli/bench_positions.json"
    board, stone = _position(json.loads(corpus.read_text())["positions"][3]["moves"])
    settings = tomllib.loads((root / "gomoku.toml").read_text())["brains"]["alphabeta"]
    settings.pop("type")
    settings["time_limit_s"] = 0
    brain = AlphaBetaBrain(top_candidates=limit, **settings)
    chosen = brain.get_move(board, stone)
    diag = _record(brain, board, stone)
    assert diag.chosen_move == chosen

    # Enumerate the radius-two neighbourhood independently, in row-major order.
    evaluate = get_evaluator(settings["evaluator"])
    scores = []
    for row in range(board.size):
        for col in range(board.size):
            move = Move(row=row, col=col)
            if board.is_valid_move(move) and any(max(abs(row - r), abs(col - c)) <= 2 for r, c in board.occupied):
                scores.append((move, evaluate(board.place_stone(move, stone), stone)))
    scores.sort(key=lambda pair: pair[1], reverse=True)
    assert len(scores) == 102
    assert scores[0] == (Move(row=11, col=4), 3050)
    assert [(entry.move, entry.score) for entry in diag.top_candidates] == scores[:limit]
    assert diag.alternative_best == (diag.top_candidates[0] if chosen != scores[0][0] else None)


def test_early_ranking_uses_radius_one_and_symmetry_even_for_small_sets():
    # A corner stone has three neighbours, two equivalent by reflection.
    board, stone = _position([(0, 0)])
    diag = _record(AlphaBetaBrain(depth=1, early_game_radius=1), board, stone)
    assert {item.move.position for item in diag.top_candidates} == {"B1", "B2"}


@pytest.mark.parametrize("shortcut", ["opening_book", "instant_win"])
def test_shortcuts_reset_both_node_counts(shortcut):
    brain = AlphaBetaBrain(depth=1, vcf_depth=20)
    brain.get_move(*_position([(0, 0)]))
    assert brain.node_count > 0 and brain.qs_node_count > 0
    moves = [(7, 7)] if shortcut == "opening_book" else [(7, 3), (7, 2), (7, 4), (1, 1), (7, 5), (2, 2), (7, 6), (3, 3)]
    diag = _record(brain, *_position(moves))
    assert diag.decision_path == shortcut
    assert (brain.node_count, brain.qs_node_count) == (0, 0)
