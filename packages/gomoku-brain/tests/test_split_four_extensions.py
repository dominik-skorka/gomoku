"""Hard must see past both counter-fours after G6 I7 (#234)."""

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.settings import GomokuSettings
from gomoku_brain import evaluate, resolve_brain, threat_detect
from gomoku_brain.alphabeta import AlphaBetaBrain
from gomoku_brain.alphabeta_quiescence import QuiesceCtx
from gomoku_brain.search_state import SearchState
from gomoku_brain.zobrist import BoundType, TranspositionTable

_PREFIX = "H8 G7 I9 H6 F8 I5 I8 J4 K3 G8 G9"


def _move(cell: str) -> Move:
    return Move(row=int(cell[1:]) - 1, col=ord(cell[0]) - ord("A"))


@pytest.mark.parametrize("jit", [True, False])
@pytest.mark.parametrize(("suffix", "cell", "depth"), [("", "G6", 4), (" G6 I7", "G4", 2), (" G6 I7", "G5", 2)])
def test_hard_sees_loss(monkeypatch, jit, suffix, cell, depth):
    monkeypatch.setattr(evaluate, "_use_jit", jit)
    monkeypatch.setattr(threat_detect, "_SCAN_KIT", None)
    board, side = Board(size=15), Stone.BLACK
    for name in (_PREFIX + suffix).split():
        board = board.place_stone(_move(name), side)
        side = side.opponent()

    _, settings = resolve_brain("alphabeta", GomokuSettings().brains)
    brain = AlphaBetaBrain(**settings)
    cache = {}
    brain._qs_ctx = QuiesceCtx(qs_vcf_depth=brain.settings.qs_vcf_depth, eval_cache=cache, evaluate=brain._evaluate)
    state = SearchState.from_board(board, side)
    tt = TranspositionTable()
    # Restrict only the first move. A fresh table and a full window avoid
    # mistaking a scout cutoff for the value of the branch.
    score, _ = brain._alphabeta(
        state,
        depth,
        -float("inf"),
        float("inf"),
        side,
        {},
        tt,
        {},
        cache,
        brain.settings.threat_extensions,
        root_moves=[_move(cell)],
    )
    entry = tt.probe_search(state.zobrist)
    assert entry is not None and entry.flag is BoundType.EXACT
    assert score <= -100_000


def test_double_three_survives_every_reply():
    """Check all White replies independently using only five-cell windows."""
    cells = {row * 15 + col for row in range(15) for col in range(15)}
    windows = [
        {start + i * (dr * 15 + dc) for i in range(5)}
        for start in cells
        for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1))
        if start // 15 + 4 * dr < 15 and 0 <= start % 15 + 4 * dc < 15
    ]

    def index(name):
        return (int(name[1:]) - 1) * 15 + ord(name[0]) - ord("A")

    def wins(own, other):
        return set().union(*(line - own for line in windows if not line & other and len(line - own) == 1))

    def exceptions(history):
        moves = [index(name) for name in history.split()]
        black, white = set(moves[::2]), set(moves[1::2])
        assert len(black | white) == len(moves)
        assert not wins(white, black)
        replies = cells - black - white
        attacks = {index(name) for name in ("J6", "F10", "I10")} & replies
        return {
            reply
            for reply in replies
            if not any(
                not wins(white | {reply}, black | {attack}) and len(wins(black | {attack}, white | {reply})) >= 2
                for attack in attacks - {reply}
            )
        }

    fork = _PREFIX + " G6 I7"
    assert exceptions(fork) == {index("G4"), index("G5")}
    assert not exceptions(fork + " G4 G5")
    assert not exceptions(fork + " G5 G4")


@pytest.mark.parametrize("ordering_depth", [1, 3])
@pytest.mark.parametrize(
    ("stones", "mover", "budget", "expected"),
    [
        ("G6 G7 G8", Stone.WHITE, 2, (2, 1)),  # own split four
        ("G6 G7 G8", Stone.WHITE, 0, (1, 0)),  # exhausted
        ("G6 G7 G8", Stone.BLACK, 2, (1, 2)),  # opposing split four
        ("G5 G6 G7", Stone.WHITE, 2, (2, 1)),  # straight four
        ("G5 G6 G7", Stone.BLACK, 2, (2, 1)),  # defensive extension
        ("E5 H7 I8", Stone.WHITE, 2, (1, 2)),  # quiet
    ],
)
def test_extension_budget(monkeypatch, ordering_depth, stones, mover, budget, expected):
    board = Board(size=15)
    for name in stones.split():
        board = board.place_stone(_move(name), Stone.WHITE)
    state = SearchState.from_board(board, mover)
    brain = AlphaBetaBrain(eval_ordering_depth=ordering_depth, lmr=True)
    search = brain._alphabeta
    children = []

    def record_child(state, depth, alpha, beta, stone, killers, tt, history, eval_cache, ext_left, **kwargs):
        children.append((depth, ext_left))
        return 0.0, None

    monkeypatch.setattr(brain, "_alphabeta", record_child)
    search(state, 2, -1e9, 1e9, mover, {}, TranspositionTable(), {}, {}, budget, root_moves=[_move("G4")])
    assert children == [expected]
