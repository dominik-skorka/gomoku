"""Transposition scores depend on the remaining threat extensions."""

from math import inf
from typing import override

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain.alphabeta import AlphaBetaBrain
from gomoku_brain.alphabeta_quiescence import QuiesceCtx
from gomoku_brain.search_state import SearchState
from gomoku_brain.zobrist import BoundType, TranspositionTable

# TT-01. Exhaustive play draws only at A1. Shallow scores are heuristic.
_TT01 = ("02222", "10221", "11221", "20101", "01112")
_FULL = (-inf, inf)
_NARROW = (-16, -15)


class _DisabledTT(TranspositionTable):
    @override
    def store(self, *args, **kwargs):
        pass


class _RootTT(TranspositionTable):
    """Isolate a single hit. Deeper compatible descendants can change the horizon."""

    def __init__(self):
        super().__init__()
        self.root = _state(_TT01).zobrist

    @override
    def store(self, key, *args, **kwargs):
        if key == self.root:
            super().store(key, *args, **kwargs)


def _state(rows):
    board = Board(size=5, grid=[[Stone(int(c)) for c in row] for row in rows])
    return SearchState.from_board(board, Stone.BLACK)


def _search(tt, ext, window=_FULL, depth=2, rows=_TT01):
    # Share only the TT, including when deliberately crossing contexts.
    state = _state(rows)
    brain = AlphaBetaBrain()
    cache = {}
    brain._qs_ctx = QuiesceCtx(qs_vcf_depth=brain.settings.qs_vcf_depth, eval_cache=cache, evaluate=brain._evaluate)
    result = brain._alphabeta(state, depth, *window, Stone.BLACK, {}, tt, {}, cache, ext)
    return result, brain.node_count


@pytest.mark.parametrize("source,target", [(0, 2), (1, 2), (2, 0), (2, 1)])
@pytest.mark.parametrize("window", [_FULL, _NARROW])
def test_incompatible_scores_and_bounds(source, target, window):
    tt = _RootTT()
    (score, move), _ = _search(tt, source, window)
    expected, _ = _search(_DisabledTT(), target, window)
    assert expected == _search(TranspositionTable(), target, window)[0]
    assert move == expected[1] == Move(row=0, col=0)
    if window == _FULL:
        assert score != expected[0]
    elif source == 2:
        assert score >= window[1] and expected[0] <= window[0]
    else:
        assert score <= window[0] and expected[0] >= window[1]
    assert _search(tt, source, window) == ((score, move), 1)
    actual, nodes = _search(tt, target, window)
    assert actual == expected
    assert nodes > 1


def test_equal_total_horizon_does_not_make_extensions_interchangeable():
    rows = ("01222", "21211", "21012", "10201", "10221")
    tt = TranspositionTable()
    deeper, _ = _search(tt, 1, depth=2, rows=rows)
    expected, _ = _search(_DisabledTT(), 2, depth=1, rows=rows)
    assert deeper != expected
    assert _search(tt, 2, depth=1, rows=rows)[0] == expected


def test_deeper_compatible_score_is_still_reused():
    tt = TranspositionTable()
    result, _ = _search(tt, 1, depth=3)
    assert _search(tt, 1, depth=2) == (result, 1)


def test_incompatible_entry_retains_only_the_ordering_hint(monkeypatch):
    tt = TranspositionTable(max_entries=1)
    rows = ("00000", "00000", "01200", "00000", "00000")
    key = _state(rows).zobrist
    hint = Move(row=1, col=1)
    tt.store(key, 3, 123, BoundType.EXACT, hint, ext_left=1)
    tt.store(key ^ 1, 1, 0, BoundType.EXACT, None)  # age into the old generation
    assert tt.probe(key) is None
    entry = tt.probe(key, ext_left=1)
    assert entry is not None
    assert tuple(entry) == (key, 3, 123, BoundType.EXACT, hint)
    assert tt.hits == tt.probes == 2

    first_moves = []
    order = AlphaBetaBrain._prior_order

    def observe(brain, state, *args):
        moves = order(brain, state, *args)
        if state.zobrist == key:
            first_moves.append(moves[0])
        return moves

    monkeypatch.setattr(AlphaBetaBrain, "_prior_order", observe)
    (score, _), nodes = _search(tt, 0, rows=rows)
    assert first_moves == [hint]
    assert nodes > 1 and score != 123
