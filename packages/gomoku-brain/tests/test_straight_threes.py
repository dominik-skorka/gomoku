"""Straight threes (``split_threes = false``) must be exact (#137).

A three is a move after which one more stone makes a *live* four
(``_XXXX_``).  The straight-three detector used to accept any unbroken run
of three with two empty ends, so it

* reported ``O_XXX_O`` (no live four can follow) as a forcing three, and
* gave only the two ends as defences of ``O_XXX__``, missing the far cell
  that also stops the only live four.

VCT then "proved" wins in which the defender simply ignores the pseudo
three.  The references below are brute force over the line, independent
of ``line_patterns`` and the JIT kernels; the solver check uses the
exhaustive oracle in ``search_oracle``.
"""

import random

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import evaluate, threat_detect
from gomoku_brain.pns import PNSStatus, pns_threat_status
from gomoku_brain.threat_detect import _find_three_threats
from gomoku_brain.threat_search import _vct
from search_oracle import _five_at, _value, case_json

_DIRS = ((0, 1), (1, 0), (1, 1), (1, -1))


@pytest.fixture(params=[True, False], ids=["jit", "python"])
def use_jit(request, monkeypatch):
    monkeypatch.setattr(evaluate, "_use_jit", request.param)
    monkeypatch.setattr(threat_detect, "_SCAN_KIT", None)
    return request.param


def _board_from_rows(rows: list[str]) -> Board:
    size = len(rows)
    stone = {".": Stone.EMPTY, "X": Stone.BLACK, "O": Stone.WHITE}
    return Board(size=size, grid=[[stone[ch] for ch in row] for row in rows])


def _row_board(line: str, row: int = 4, size: int = 9) -> Board:
    """*line* placed on *row* from column 0; the rest of the board empty."""
    rows = ["." * size] * size
    rows[row] = line.ljust(size, ".")
    return _board_from_rows(rows)


def _straight_threes_at(board: Board, cell: tuple[int, int]) -> list[set[tuple[int, int]]]:
    found = _find_three_threats(board, Stone.BLACK, split=False)
    return [{(d.row, d.col) for d in defs} for atk, defs in found if (atk.row, atk.col) == cell]


# -- Detector fixtures ------------------------------------------------------------


def test_far_cell_defends_a_one_sided_three(use_jit):
    # O.XX(X).. on row 4: the only live four is O.XXXX. ; it is stopped at
    # col 1 (dead four), col 5 (occupied) or col 6 (dead four).
    board = _row_board(".O.XX....")
    assert _straight_threes_at(board, (4, 4 + 1)) == [{(4, 2), (4, 6), (4, 7)}]


def test_pseudo_three_is_not_a_three(use_jit):
    # O.XX(X).O: no move makes a live four, so the defender may ignore it.
    board = _row_board(".O.XX..O.")
    assert _straight_threes_at(board, (4, 5)) == []


def test_open_three_keeps_its_two_ends(use_jit):
    board = _row_board("...XX....")
    assert _straight_threes_at(board, (4, 5)) == [{(4, 2), (4, 6)}]


@pytest.mark.parametrize(
    ("line", "cell", "expected"),
    [
        ("XX.......", (4, 2), []),  # board edge: XXX_ can never be a live four
        (".XX......", (4, 3), [{(4, 0), (4, 4), (4, 5)}]),  # edge on the left: far cell on the right
        ("......XX.", (4, 5), [{(4, 3), (4, 4), (4, 8)}]),  # mirrored
    ],
)
def test_edges(use_jit, line, cell, expected):
    assert _straight_threes_at(_row_board(line), cell) == expected


@pytest.mark.parametrize("transform", ["row", "column", "diagonal", "anti-diagonal"])
def test_pseudo_three_and_far_cell_in_every_direction(use_jit, transform):
    size = 9

    def at(k: int) -> tuple[int, int]:
        return {
            "row": (4, k),
            "column": (k, 4),
            "diagonal": (k, k),
            "anti-diagonal": (k, size - 1 - k),
        }[transform]

    def board_for(line: str) -> Board:
        b = Board(size=size)
        for k, ch in enumerate(line):
            if ch != ".":
                r, c = at(k)
                b = b.place_stone(Move(row=r, col=c), Stone.BLACK if ch == "X" else Stone.WHITE)
        return b

    assert _straight_threes_at(board_for(".O.XX..O."), at(5)) == []
    assert _straight_threes_at(board_for(".O.XX...."), at(5)) == [{at(2), at(6), at(7)}]


# -- Brute-force reference on random boards -------------------------------------


def _reference_straight_threes(cells: list[list[int]], size: int, stone: int) -> list[tuple]:
    """(attack, frozenset(defences)) per direction, by trying every cell."""

    def get(r: int, c: int) -> int | None:
        return cells[r][c] if 0 <= r < size and 0 <= c < size else None

    def live_four_cells(r: int, c: int, dr: int, dc: int) -> list[int]:
        """Offsets e such that a stone at e makes a live four through (r, c)."""
        out = []
        for e in range(-4, 5):
            if e == 0 or get(r + e * dr, c + e * dc) != 0:
                continue
            for k in range(-3, 1):  # window offsets k..k+3 containing 0
                window = range(k, k + 4)
                if e not in window:
                    continue
                if all(off in (0, e) or get(r + off * dr, c + off * dc) == stone for off in window) and all(
                    get(r + off * dr, c + off * dc) == 0 for off in (k - 1, k + 4)
                ):
                    out.append(e)
                    break
        return out

    result = []
    for r in range(size):
        for c in range(size):
            if cells[r][c] != 0:
                continue
            cells[r][c] = stone
            for dr, dc in _DIRS:
                run = 1
                for sign in (1, -1):
                    k = 1
                    while get(r + sign * k * dr, c + sign * k * dc) == stone:
                        run += 1
                        k += 1
                if run != 3 or not live_four_cells(r, c, dr, dc):
                    continue
                defences = set()
                for q in range(-5, 6):
                    rq, cq = r + q * dr, c + q * dc
                    if q == 0 or get(rq, cq) != 0:
                        continue
                    cells[rq][cq] = 3 - stone
                    if not live_four_cells(r, c, dr, dc):
                        defences.add((rq, cq))
                    cells[rq][cq] = 0
                result.append(((r, c), frozenset(defences)))
            cells[r][c] = 0
    return sorted(result)


@pytest.mark.parametrize("seed", range(40))
def test_straight_threes_match_brute_force(use_jit, seed):
    rng = random.Random(seed)
    size = 9
    cells = [[0] * size for _ in range(size)]
    for _ in range(rng.randint(8, 24)):
        cells[rng.randrange(size)][rng.randrange(size)] = rng.choice((1, 2))
    board = Board(size=size, grid=[[Stone(v) for v in row] for row in cells])
    for stone in (Stone.BLACK, Stone.WHITE):
        found = sorted(
            ((a.row, a.col), frozenset((d.row, d.col) for d in defs))
            for a, defs in _find_three_threats(board, stone, split=False)
        )
        assert found == _reference_straight_threes(cells, size, int(stone)), f"seed={seed} stone={stone.name}"


# -- Solver soundness against the exhaustive oracle -----------------------------

# Line patterns where the attacker X completes a straight three; '.' empty.
_PATTERNS = ("O.XX..O", "O.XX...", "..XX.O.", "O..XX..", "O.X.X.O")


def _pattern_positions(seed: int, count: int):
    """Small 7x7 / 8x8 boards with at most 10 empties: one seeded line
    pattern plus random filling without five."""
    rng = random.Random(seed)
    while count:
        size = rng.choice((7, 8))
        n = size * size
        dr, dc = rng.choice(_DIRS)
        r0, c0 = rng.randrange(size), rng.randrange(size)
        line = [(r0 + k * dr) * size + (c0 + k * dc) for k in range(7)]
        if not all(0 <= r0 + k * dr < size and 0 <= c0 + k * dc < size for k in range(7)):
            continue
        attacker = rng.choice((1, 2))
        grid: list[int | None] = [None] * n
        for i, ch in zip(line, rng.choice(_PATTERNS), strict=True):
            grid[i] = {"X": attacker, "O": 3 - attacker, ".": 0}[ch]
        for i in rng.sample([i for i in range(n) if grid[i] is None], rng.randint(0, 3)):
            grid[i] = 0
        rest = [i for i in range(n) if grid[i] is None]
        stones = n - grid.count(0)
        black, white = (stones + 1) // 2, stones // 2
        need_black = black - grid.count(1)
        need_white = white - grid.count(2)
        if need_black < 0 or need_white < 0 or need_black + need_white != len(rest):
            continue
        fill = [1] * need_black + [2] * need_white
        rng.shuffle(fill)
        for i, v in zip(rest, fill, strict=True):
            grid[i] = v
        cells = tuple(int(v or 0) for v in grid)
        if cells.count(0) > 10:
            continue
        if any(cells[i] and _five_at(cells, size, i // size, i % size, cells[i]) for i in range(n)):
            continue
        count -= 1
        yield size, cells, 1 if black == white else 2


def _claim_is_a_win(cells: tuple[int, ...], size: int, stone: int, move: Move) -> bool:
    i = move.row * size + move.col
    after = (*cells[:i], stone, *cells[i + 1 :])
    return _five_at(after, size, move.row, move.col, stone) or _value(after, size, 3 - stone) == -1


@pytest.mark.parametrize("solver", ["vct", "pns"])
def test_every_threat_proof_is_a_real_win(use_jit, solver):
    proofs = 0
    false_proofs = []
    for size, cells, to_move in _pattern_positions(seed=1, count=3000):
        board = Board(size=size, grid=[[Stone(cells[r * size + c]) for c in range(size)] for r in range(size)])
        if solver == "vct":
            move = _vct(board, Stone(to_move), 12)
        else:
            status, move = pns_threat_status(board, Stone(to_move), max_nodes=20_000, max_time_s=10.0)
            move = move if status is PNSStatus.PROVED else None
        if move is None:
            continue
        proofs += 1
        if not _claim_is_a_win(cells, size, to_move, move):
            configuration = {"seed": 1, "solver": solver, "use_jit": use_jit}
            false_proofs.append(
                case_json(cells, size, to_move, configuration=configuration, claimed_move=(move.row, move.col))
            )
    assert proofs >= 1000  # the corpus must exercise proofs
    assert not false_proofs, f"{len(false_proofs)} false proofs of {proofs}, e.g.\n" + "\n".join(false_proofs[:3])
