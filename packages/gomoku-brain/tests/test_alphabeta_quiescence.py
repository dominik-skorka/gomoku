"""Tests for ``alphabeta_quiescence``.

The quiescence search core was lifted out of ``AlphaBetaBrain._quiesce``
(class method) into a free :func:`quiesce` function in
:mod:`gomoku_brain.alphabeta_quiescence`.  The brain now keeps a thin
wrapper that bundles the bits of instance state quiescence touches —
``qs_vcf_depth`` and the running ``qs_node_count`` counter — into a
:class:`QuiesceCtx` and delegates.

These tests pin three things:

1. The free function is importable, the context dataclass round-trips,
   and ``ctx.nodes`` is incremented per call (so the brain's running
   counter stays accurate).
2. Stand-pat behaviour: on an empty board with no threats, the search
   returns the static evaluation directly.
3. End-to-end: ``AlphaBetaBrain.get_move`` still routes through the
   extracted function and finds the same instant winning move it would
   have found with the in-line implementation.
"""

import math

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import evaluate, threat_detect
from gomoku_brain.alphabeta import AlphaBetaBrain
from gomoku_brain.alphabeta_quiescence import QuiesceCtx, get_threat_moves, quiesce
from gomoku_brain.evaluate import evaluate_board
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_space import DEFAULT_THREAT_SPACE
from search_oracle import _five_at, _positions, _value, case_json


def _state(board: Board, side_to_move: Stone) -> SearchState:
    return SearchState.from_board(board, side_to_move)


class TestQuiesceCtx:
    def test_dataclass_round_trip(self):
        ctx = QuiesceCtx(qs_vcf_depth=4, eval_cache={}, nodes=0)
        assert ctx.qs_vcf_depth == 4
        assert ctx.nodes == 0
        ctx.nodes += 7
        assert ctx.nodes == 7


class TestQuiesceDirect:
    def test_increments_node_counter(self):
        b = Board(size=9)
        state = _state(b, Stone.BLACK)
        ctx = QuiesceCtx(qs_vcf_depth=0, eval_cache={}, nodes=0)
        quiesce(state, alpha=-1e9, beta=1e9, stone=Stone.BLACK, ctx=ctx, qs_depth=2)
        assert ctx.nodes >= 1

    def test_returns_stand_pat_on_quiet_position(self):
        # Empty board — no threats, so quiescence has nothing to extend
        # and must return the static evaluation directly.
        b = Board(size=9)
        state = _state(b, Stone.BLACK)
        ctx = QuiesceCtx(qs_vcf_depth=0, eval_cache={}, nodes=0)
        score = quiesce(state, alpha=-1e9, beta=1e9, stone=Stone.BLACK, ctx=ctx, qs_depth=2)
        expected = evaluate_board(state, Stone.BLACK)
        assert math.isclose(score, expected)

    def test_eval_cache_is_populated(self):
        # The cache is shared across calls — quiescence should write the
        # stand-pat result so the next probe of the same position skips
        # the re-evaluation.
        b = Board(size=9)
        state = _state(b, Stone.BLACK)
        cache: dict[int, float] = {}
        ctx = QuiesceCtx(qs_vcf_depth=0, eval_cache=cache, nodes=0)
        quiesce(state, alpha=-1e9, beta=1e9, stone=Stone.BLACK, ctx=ctx, qs_depth=2)
        assert state.zobrist in cache

    def test_finds_winning_threat_at_depth_one(self):
        # Black has 4-in-a-row on row 4 cols 2-5; placing at (4, 1) or (4, 6)
        # completes 5.  The quiescence threat loop should return ≥ 100_000.
        b = Board(size=9)
        for c in range(2, 6):
            b = b.place_stone(Move(row=4, col=c), Stone.BLACK)
        state = _state(b, Stone.BLACK)
        ctx = QuiesceCtx(qs_vcf_depth=0, eval_cache={}, nodes=0)
        score = quiesce(state, alpha=-1e9, beta=1e9, stone=Stone.BLACK, ctx=ctx, qs_depth=2)
        assert score >= 100_000

    def test_get_threat_moves_finds_block(self):
        # White has 4-in-a-row, Black to move — the only sensible
        # threats are blocking moves at (4, 1) or (4, 6).
        b = Board(size=9)
        for c in range(2, 6):
            b = b.place_stone(Move(row=4, col=c), Stone.WHITE)
        state = _state(b, Stone.BLACK)
        threats = get_threat_moves(state, Stone.BLACK)
        threat_cells = {(t.row, t.col) for t in threats}
        assert {(4, 1), (4, 6)} <= threat_cells


class TestAlphaBetaWrapperIntegration:
    """End-to-end check that ``AlphaBetaBrain.get_move`` still routes
    through the extracted ``quiesce`` correctly — the brain plays the
    instant winning move that quiescence detection underwrites."""

    def test_brain_finds_winning_move_via_quiescence(self):
        b = Board(size=9)
        for c in range(2, 6):
            b = b.place_stone(Move(row=4, col=c), Stone.BLACK)
        # depth=1 means the brain falls into quiescence at the leaf.
        brain = AlphaBetaBrain(depth=1)
        move = brain.get_move(b, Stone.BLACK)
        assert (move.row, move.col) in {(4, 1), (4, 6)}

    def test_qs_node_counter_advances(self):
        """The wrapper must thread the ctx counter back into
        ``self.qs_node_count`` — otherwise diagnostics report zero."""
        b = Board(size=9)
        b = b.place_stone(Move(row=4, col=4), Stone.BLACK)
        b = b.place_stone(Move(row=3, col=3), Stone.WHITE)
        brain = AlphaBetaBrain(depth=1)
        brain.get_move(b, Stone.BLACK)
        assert brain.qs_node_count > 0


class TestQuiesceVcfProbe:
    """The leaf VCF probe is gated on a four-threat and shares one proof cache."""

    @staticmethod
    def _state(black: list[tuple[int, int]], white: list[tuple[int, int]]) -> SearchState:
        board = Board(size=15)
        for r, c in black:
            board = board.place_stone(Move(row=r, col=c), Stone.BLACK)
        for r, c in white:
            board = board.place_stone(Move(row=r, col=c), Stone.WHITE)
        return SearchState.from_board(board, Stone.BLACK)

    def test_no_four_threat_skips_the_probe(self):
        state = self._state([(7, 7), (7, 8)], [(3, 3), (11, 11)])
        ctx = QuiesceCtx(qs_vcf_depth=12, eval_cache={})
        quiesce(state, float("-inf"), float("inf"), Stone.BLACK, ctx, 0)
        assert ctx.vcf_cache == {}

    def test_probe_result_is_cached_and_reused(self):
        # Two open threes for Black: a forced win by continuous fours.
        state = self._state(
            [(4, 2), (4, 3), (4, 4), (6, 2), (6, 3), (6, 4)],
            [(0, 0), (0, 14), (14, 0), (14, 14), (2, 0), (2, 14)],
        )
        ctx = QuiesceCtx(qs_vcf_depth=12, eval_cache={})
        first = quiesce(state, float("-inf"), float("inf"), Stone.BLACK, ctx, 0)
        assert first == 100_000.0
        # Keyed by position, attacker and threat space (#167).
        assert (state.zobrist, int(Stone.BLACK), DEFAULT_THREAT_SPACE) in ctx.vcf_cache
        size = len(ctx.vcf_cache)
        assert quiesce(state, float("-inf"), float("inf"), Stone.BLACK, ctx, 0) == first
        assert len(ctx.vcf_cache) == size


# -- Mandatory defence (#135) ---------------------------------------------------

_WIN = 100_000.0
_FULL = (float("-inf"), float("inf"))


@pytest.fixture(params=[True, False], ids=["jit", "python"])
def use_jit(request, monkeypatch):
    monkeypatch.setattr(evaluate, "_use_jit", request.param)
    monkeypatch.setattr(threat_detect, "_SCAN_KIT", None)
    return request.param


def _board(stones: list[tuple[tuple[int, int], Stone]], size: int = 9) -> Board:
    b = Board(size=size)
    for (r, c), s in stones:
        b = b.place_stone(Move(row=r, col=c), s)
    return b


def _snapshot(state: SearchState) -> tuple[int, int, tuple[tuple[int, ...], ...]]:
    grid = tuple(tuple(int(state.at(r, c)) for c in range(state.size)) for r in range(state.size))
    return state.zobrist, state.occ_count, grid


def _quiesce_checked(
    board: Board, stone: Stone, window: tuple[float, float], qs_depth: int, qs_vcf_depth: int = 0
) -> float:
    """Run ``quiesce`` and assert the state is restored on return."""
    state = SearchState.from_board(board, stone)
    before = _snapshot(state)
    ctx = QuiesceCtx(qs_vcf_depth=qs_vcf_depth, eval_cache={})
    score = quiesce(state, window[0], window[1], stone, ctx, qs_depth)
    assert _snapshot(state) == before
    return score


# Black open four on row 4: White cannot stop both (4, 1) and (4, 6).
_OPEN_FOUR = [((4, c), Stone.BLACK) for c in range(2, 6)]


class TestMandatoryDefence:
    """A side facing an immediate win has no legal pass: stand-pat is not a
    lower bound there, an own immediate win takes precedence, and two
    distinct winning cells for the opponent are a forced loss."""

    @pytest.mark.parametrize("qs_vcf_depth", [0, 4])
    @pytest.mark.parametrize("qs_depth", [4, 0])
    @pytest.mark.parametrize("window", [_FULL, (-5001.0, -5000.0)], ids=["full", "null"])
    def test_two_opponent_winning_cells_is_a_forced_loss(self, use_jit, window, qs_depth, qs_vcf_depth):
        extra = [((1, 1), Stone.WHITE), ((1, 2), Stone.WHITE), ((7, 7), Stone.WHITE)]
        score = _quiesce_checked(_board(_OPEN_FOUR + extra), Stone.WHITE, window, qs_depth, qs_vcf_depth)
        assert score <= -_WIN

    @pytest.mark.parametrize("qs_depth", [4, 0])
    @pytest.mark.parametrize("window", [_FULL, (-1e6, -1e6 + 1)], ids=["full", "null-below-stand-pat"])
    def test_single_winning_cell_forces_the_block(self, use_jit, window, qs_depth):
        # (4, 1) is White, so (4, 6) is Black's only winning cell.
        board = _board([*_OPEN_FOUR, ((4, 1), Stone.WHITE), ((1, 1), Stone.WHITE)])
        score = _quiesce_checked(board, Stone.WHITE, window, qs_depth)
        # After the forced block Black has no four and no threat moves on
        # this board at the horizon, so its stand-pat is the exact value.
        after = SearchState.from_board(board.place_stone(Move(row=4, col=6), Stone.WHITE), Stone.BLACK)
        if qs_depth == 0:
            assert score == -evaluate_board(after, Stone.BLACK)
        assert abs(score) < _WIN
        assert score != evaluate_board(SearchState.from_board(board, Stone.WHITE), Stone.WHITE)

    @pytest.mark.parametrize("qs_depth", [4, 0])
    def test_own_immediate_win_beats_the_opponent_four(self, use_jit, qs_depth):
        own_four = [((0, c), Stone.WHITE) for c in range(4)]
        score = _quiesce_checked(_board(_OPEN_FOUR + own_four), Stone.WHITE, _FULL, qs_depth)
        assert score >= _WIN

    def test_full_board_without_five_is_a_draw(self, use_jit):
        # 5x5 board filled with a pattern that contains no five.
        rows = ["XXOOX", "OOXXO", "XXOOX", "OOXXO", "XXOOX"]
        stones = [
            ((r, c), Stone.BLACK if ch == "X" else Stone.WHITE)
            for r, row in enumerate(rows)
            for c, ch in enumerate(row)
        ]
        assert _quiesce_checked(_board(stones, size=5), Stone.BLACK, _FULL, 4) == 0.0

    def test_forced_ply_cap_returns_a_heuristic_not_a_terminal_score(self, use_jit):
        board = _board([*_OPEN_FOUR, ((4, 1), Stone.WHITE), ((1, 1), Stone.WHITE)])
        state = SearchState.from_board(board, Stone.WHITE)
        ctx = QuiesceCtx(qs_vcf_depth=0, eval_cache={})
        score = quiesce(state, *_FULL, Stone.WHITE, ctx, 4, forced_left=0)
        after = SearchState.from_board(board.place_stone(Move(row=4, col=6), Stone.WHITE), Stone.BLACK)
        assert score == -evaluate_board(after, Stone.BLACK)
        assert abs(score) < _WIN

    def test_forced_ply_cap_still_reports_two_winning_cells(self, use_jit):
        state = SearchState.from_board(_board(_OPEN_FOUR), Stone.WHITE)
        ctx = QuiesceCtx(qs_vcf_depth=0, eval_cache={})
        assert quiesce(state, *_FULL, Stone.WHITE, ctx, 0, forced_left=0) <= -_WIN


class TestQuiesceTerminalClaimsAgainstOracle:
    """Every terminal score from quiescence must be a real forced result,
    and a side facing two opponent winning cells (with no own win) must be
    scored as lost.  Checked against the independent exhaustive oracle."""

    @pytest.mark.parametrize("qs_vcf_depth", [0, 4])
    def test_terminal_scores_match_exhaustive_value(self, use_jit, qs_vcf_depth):
        mismatches = []
        forced_losses = 0
        for size, cells, to_move in _positions(seed=23, count=400):
            board = Board(size=size, grid=[[Stone(cells[r * size + c]) for c in range(size)] for r in range(size)])
            score = _quiesce_checked(board, Stone(to_move), _FULL, 4, qs_vcf_depth)
            value = _value(cells, size, to_move)
            own = _winning_cells(cells, size, to_move)
            opp = _winning_cells(cells, size, 3 - to_move)
            must_lose = not own and len(opp) >= 2
            forced_losses += must_lose
            wrong = (
                (score >= _WIN and value != 1)
                or (score <= -_WIN and value != -1)
                or (must_lose and score > -_WIN)
                or (bool(own) and score < _WIN)
            )
            if wrong:
                fixture = case_json(
                    cells, size, to_move, configuration={"seed": 23, "qs_depth": 4, "qs_vcf_depth": qs_vcf_depth}
                )
                mismatches.append(f"{fixture} score={score} exhaustive={value}")
        assert forced_losses >= 10  # the corpus must exercise the forced-loss rule
        assert not mismatches, f"{len(mismatches)} mismatches, e.g.\n" + "\n".join(mismatches[:3])


def _winning_cells(cells: tuple[int, ...], size: int, stone: int) -> list[int]:
    return [
        i
        for i, cell in enumerate(cells)
        if cell == 0 and _five_at((*cells[:i], stone, *cells[i + 1 :]), size, i // size, i % size, stone)
    ]
