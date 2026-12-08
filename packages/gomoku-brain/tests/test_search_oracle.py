"""Tests of the independent reference oracle, without production search."""

import json

import pytest
from search_oracle import _five_at, _positions, _value, case_json, fixed_depth


def _cells(*rows: str) -> tuple[int, ...]:
    return tuple(".XO".index(cell) for row in rows for cell in row)


def _zero(cells: tuple[int, ...], size: int, stone: int) -> float:
    return 0.0


def test_exhaustive_known_endgames():
    win = _cells("XXXX.", "OOXXO", "XXOOX", "OOXXO", "XXOOX")
    draw = _cells("XXOOX", "OOXXO", "XXOOX", "OOXXO", "XXOO.")
    loss = _cells(".OOOO.", "X.X...", "......", "......", "......", "......")
    assert _value(win, 5, 1) == 1
    assert _value(draw, 5, 1) == 0
    assert _value(loss, 6, 1) == -1


def test_fixed_depth_explores_every_legal_move_and_keeps_ties():
    calls = []

    def evaluate(cells: tuple[int, ...], size: int, stone: int) -> float:
        assert stone == 2
        move = divmod(cells.index(1), size)
        calls.append(move)
        return -10.0 if move in {(0, 0), (4, 4)} else 0.0

    score, moves = fixed_depth((0,) * 25, 5, 1, 1, evaluate)
    assert score == 10.0
    assert moves == {(0, 0), (4, 4)}
    assert set(calls) == {divmod(i, 5) for i in range(25)}
    assert len(calls) == 25


def test_fixed_depth_terminal_and_horizon_semantics():
    def unexpected_eval(cells: tuple[int, ...], size: int, stone: int) -> float:
        pytest.fail("terminal result must take precedence over evaluation")

    won = _cells("XXXXXX", "......", "......", "......", "......", "......")
    assert fixed_depth(won, 6, 2, 0, unexpected_eval) == (-1.0, frozenset())
    assert fixed_depth(won, 6, 1, 0, unexpected_eval) == (1.0, frozenset())
    full_draw = _cells("XXOOX", "OOXXO", "XXOOX", "OOXXO", "XXOOX")
    assert fixed_depth(full_draw, 5, 2, 0, unexpected_eval) == (0.0, frozenset())
    assert fixed_depth((0,) * 25, 5, 1, 0, lambda c, n, s: 7.5) == (7.5, frozenset())
    with pytest.raises(ValueError, match="non-negative"):
        fixed_depth((0,) * 25, 5, 1, -1, _zero)


def test_fixed_depth_prefers_earlier_wins_with_depth_bonus():
    cells = _cells(".XXXX.", "......", "......", "......", "......", "......")
    score, moves = fixed_depth(cells, 6, 1, 3, _zero, win_score=lambda remaining: 100_001.0 + remaining)
    assert score == 100_003.0
    assert moves == {(0, 0), (0, 5)}


def test_fixture_serialization_is_stable_and_reproducible():
    cells = _cells("X.O..", ".....", ".....", ".....", ".....")
    config = {"depth": 2, "jit": False}
    fixture = case_json(cells, 5, 1, configuration=config, claimed_move=(0, 1))
    assert fixture == case_json(cells, 5, 1, configuration={"jit": False, "depth": 2}, claimed_move=(0, 1))
    assert json.loads(fixture) == {
        "rows": ["X.O..", ".....", ".....", ".....", "....."],
        "side_to_move": "X",
        "size": 5,
        "configuration": config,
        "claimed_move": [0, 1],
    }


@pytest.mark.parametrize(("size", "cells", "stone"), list(_positions(seed=17, count=100)))
def test_full_horizon_matches_exhaustive_value_and_optimal_moves(size, cells, stone):
    depth = cells.count(0)
    score, moves = fixed_depth(cells, size, stone, depth, _zero)
    expected = _value(cells, size, stone)
    fixture = case_json(cells, size, stone, configuration={"depth": depth, "seed": 17})
    assert score == expected, fixture

    # Check every legal first move independently with the existing exhaustive
    # value solver, including moves tied for the best result.
    optimal = set()
    for i, cell in enumerate(cells):
        if cell:
            continue
        after = (*cells[:i], stone, *cells[i + 1 :])
        move = divmod(i, size)
        value = 1 if _five_at(after, size, *move, stone) else -_value(after, size, 3 - stone)
        if value == expected:
            optimal.add(move)
    assert moves == optimal, f"{fixture}; actual={sorted(moves)}; expected={sorted(optimal)}"
