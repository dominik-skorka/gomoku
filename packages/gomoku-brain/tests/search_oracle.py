"""Independent, test-only reference search for freestyle Gomoku.

Cells are immutable row-major tuples (0 empty, 1 black, 2 white).
No production board, move generation, win detection or search is used.
"""

import json
import random
from collections.abc import Callable
from functools import cache

_DIRS = ((0, 1), (1, 0), (1, 1), (1, -1))


def _five_at(cells: tuple[int, ...], size: int, row: int, col: int, stone: int) -> bool:
    """Does the stone at (row, col) complete five or more (freestyle)?"""
    for dr, dc in _DIRS:
        run = 1
        for sign in (1, -1):
            r, c = row + sign * dr, col + sign * dc
            while 0 <= r < size and 0 <= c < size and cells[r * size + c] == stone:
                run += 1
                r += sign * dr
                c += sign * dc
        if run >= 5:
            return True
    return False


@cache
def _value(cells: tuple[int, ...], size: int, stone: int) -> int:
    """Exhaustive value for *stone* to move: 1 win, 0 draw, -1 loss."""
    best = -1
    has_move = False
    for i, cell in enumerate(cells):
        if cell:
            continue
        has_move = True
        after = (*cells[:i], stone, *cells[i + 1 :])
        if _five_at(after, size, i // size, i % size, stone):
            return 1
        best = max(best, -_value(after, size, 3 - stone))
        if best == 1:
            return 1
    return best if has_move else 0


def _positions(seed: int, count: int):
    """Random 5×5 / 6×6 positions with 3–8 empty cells and no five yet."""
    rng = random.Random(seed)
    while count:
        size = rng.choice((5, 6))
        empties = rng.randint(3, 8 if size == 5 else 7)
        stones = size * size - empties
        black = (stones + 1) // 2
        cells = [1] * black + [2] * (stones - black) + [0] * empties
        rng.shuffle(cells)
        cells = tuple(cells)
        if any(cells[i] and _five_at(cells, size, i // size, i % size, cells[i]) for i in range(len(cells))):
            continue
        to_move = 1 if black == stones - black else 2
        count -= 1
        yield size, cells, to_move


def _unit_win_score(remaining_depth: int) -> float:
    return 1.0


def fixed_depth(
    cells: tuple[int, ...],
    size: int,
    stone: int,
    depth: int,
    evaluate: Callable[[tuple[int, ...], int, int], float],
    *,
    win_score: Callable[[int], float] = _unit_win_score,
) -> tuple[float, frozenset[tuple[int, int]]]:
    """Full-width negamax (minimax), returning score and all tied root moves.

    Legal positions only; depth is the number of moves remaining. Terminal
    wins/losses score +/- win_score(remaining_depth); draws score zero.
    Non-terminal depth-zero positions use evaluate(cells, size, side_to_move).
    The evaluator must be zero-sum. For plain alpha-beta's 100000 + depth
    immediate-win convention, use win_score=lambda remaining: 100001 + remaining.
    Quiescence, extensions and selective pruning are not modelled.
    """
    if depth < 0:
        raise ValueError("depth must be non-negative")

    def search(
        position: tuple[int, ...], side: int, remaining: int, last: int | None
    ) -> tuple[float, frozenset[tuple[int, int]]]:
        # At the root, recognise already-terminal positions. Below it only
        # the previous move can have completed a new winning line.
        if last is None:
            for i, cell in enumerate(position):
                if cell and _five_at(position, size, i // size, i % size, cell):
                    score = win_score(remaining)
                    return (score if cell == side else -score), frozenset()
        elif _five_at(position, size, last // size, last % size, 3 - side):
            return -win_score(remaining), frozenset()

        if 0 not in position:
            return 0.0, frozenset()
        if remaining == 0:
            return evaluate(position, size, side), frozenset()

        best = float("-inf")
        moves: set[tuple[int, int]] = set()
        for i, cell in enumerate(position):
            if cell:
                continue
            after = (*position[:i], side, *position[i + 1 :])
            score, _ = search(after, 3 - side, remaining - 1, i)
            score = -score
            if score > best:
                best = score
                moves.clear()
            if score == best:
                moves.add(divmod(i, size))
        return best, frozenset(moves)

    return search(cells, stone, depth, None)


def case_json(
    cells: tuple[int, ...],
    size: int,
    stone: int,
    *,
    configuration: dict[str, int | str | bool],
    claimed_move: tuple[int, int] | None = None,
) -> str:
    """Stable, copyable failure fixture with zero-based move coordinates."""
    return json.dumps(
        {
            "rows": ["".join(".XO"[c] for c in cells[r * size : (r + 1) * size]) for r in range(size)],
            "side_to_move": "XO"[stone - 1],
            "size": size,
            "configuration": configuration,
            "claimed_move": claimed_move,
        },
        sort_keys=True,
    )
