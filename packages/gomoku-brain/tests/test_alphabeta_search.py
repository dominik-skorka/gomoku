"""Tests for invariants of the alpha-beta search itself."""

import random

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import evaluate, threat_detect
from gomoku_brain.alphabeta import AlphaBetaBrain
from gomoku_brain.alphabeta_ordering import _is_four_threat_move
from gomoku_brain.alphabeta_quiescence import QuiesceCtx
from gomoku_brain.candidates import get_candidate_moves
from gomoku_brain.evaluate import evaluate_board
from gomoku_brain.search_state import SearchState
from gomoku_brain.zobrist import TranspositionTable
from search_oracle import _five_at, _value, case_json, fixed_depth


def _midgame_state() -> SearchState:
    moves = [(7, 7), (7, 8), (8, 7), (6, 8), (9, 6), (8, 8), (6, 6), (5, 5), (9, 9), (6, 9)]
    board = Board(size=15)
    stone = Stone.BLACK
    for r, c in moves:
        board = board.place_stone(Move(row=r, col=c), stone)
        stone = stone.opponent()
    return SearchState.from_board(board, stone)


class TestEvalCachePerspective:
    """Every eval-cache entry is from the perspective of the side to move.

    Futility pruning, null-move pruning and quiescence read the cache that
    way.  Move ordering used to store the mover's perspective instead, so
    those readers got sign-flipped evaluations for ordered positions.
    """

    def test_ordering_stores_side_to_move_evaluations(self):
        state = _midgame_state()
        stone = Stone.BLACK
        cache: dict[int, float] = {}
        candidates = get_candidate_moves(state, radius=2)
        AlphaBetaBrain(depth=4)._order_moves(state, candidates, stone, 3, {}, eval_cache=cache)
        assert cache
        for move in candidates:
            state.make(move.row, move.col, stone)
            try:
                assert cache[state.zobrist] == evaluate_board(state, stone.opponent())
            finally:
                state.unmake()

    def test_ordering_ranks_by_the_movers_evaluation(self):
        state = _midgame_state()
        stone = Stone.BLACK
        cache: dict[int, float] = {}
        candidates = get_candidate_moves(state, radius=2)
        brain = AlphaBetaBrain(depth=4, threat_ordering=False)
        first = brain._order_moves(state, candidates, stone, 3, {}, eval_cache=cache)
        # A second pass reads every score back from the cache; the order
        # must not change.
        assert brain._order_moves(state, candidates, stone, 3, {}, eval_cache=cache) == first
        best = max(candidates, key=lambda m: _eval_after(state, m, stone))
        assert first[0] == best


def _eval_after(state: SearchState, move: Move, stone: Stone) -> float:
    state.make(move.row, move.col, stone)
    try:
        return evaluate_board(state, stone)
    finally:
        state.unmake()


class TestShallowCandidateRanking:
    """Shallow nodes rank candidates before the branching cap.

    Candidates arrive in board order and nodes keep at most 20.  Shallow
    nodes used to cut the list unranked, so a strong move far down the
    board (here, bottom right) was never searched.
    """

    @staticmethod
    def _position() -> Board:
        board = Board(size=15)
        # Scattered stones in the top rows give 20+ candidates that come
        # first in board order.
        for r, c in [(1, 1), (1, 6), (2, 3), (3, 9), (1, 12)]:
            board = board.place_stone(Move(row=r, col=c), Stone.BLACK)
        for r, c in [(2, 1), (1, 8), (3, 5), (2, 11), (3, 13)]:
            board = board.place_stone(Move(row=r, col=c), Stone.WHITE)
        # Black's open three, far down the board.
        for c in (8, 9, 10):
            board = board.place_stone(Move(row=12, col=c), Stone.BLACK)
        board = board.place_stone(Move(row=10, col=3), Stone.WHITE)
        return board

    def test_strong_move_late_in_board_order_is_searched(self):
        board = self._position()
        state = SearchState.from_board(board, Stone.BLACK)
        candidates = get_candidate_moves(state, radius=2)
        first_twenty = {(m.row, m.col) for m in candidates[:20]}
        assert (12, 7) not in first_twenty and (12, 11) not in first_twenty

        move = AlphaBetaBrain(depth=2).get_move(board, Stone.BLACK)
        assert (move.row, move.col) in {(12, 7), (12, 11)}

    def test_prior_order_promotes_tt_move_and_killers(self):
        state = SearchState.from_board(self._position(), Stone.BLACK)
        candidates = get_candidate_moves(state, radius=2)
        tt, killer = candidates[-1], candidates[-2]
        ranked = AlphaBetaBrain()._prior_order(state, candidates, Stone.BLACK, 2, {2: [killer]}, tt)
        assert ranked[:2] == [tt, killer]
        assert sorted((m.row, m.col) for m in ranked) == sorted((m.row, m.col) for m in candidates)
        assert {(m.row, m.col) for m in ranked[2:4]} == {(12, 7), (12, 11)}


# -- Futility pruning keeps forcing moves (#136) --------------------------------


@pytest.fixture(params=[True, False], ids=["jit", "python"])
def use_jit(request, monkeypatch):
    monkeypatch.setattr(evaluate, "_use_jit", request.param)
    monkeypatch.setattr(threat_detect, "_SCAN_KIT", None)
    return request.param


_SEARCH_SETTINGS = [
    pytest.param({}, id="plain"),
    pytest.param({"threat_extensions": 2}, id="extensions"),
    pytest.param({"lmr": True}, id="lmr"),
    pytest.param({"threat_extensions": 2, "lmr": True}, id="extensions+lmr"),
]


def _nine(stones: list[tuple[tuple[int, int], Stone]]) -> Board:
    board = Board(size=9)
    for (r, c), s in stones:
        board = board.place_stone(Move(row=r, col=c), s)
    return board


def _frontier_node(
    board: Board, quiet: Move, alpha_above_futility: float, stone: Stone = Stone.BLACK, **settings
) -> tuple[float, Move | None, set[tuple[int, int]]]:
    """Search *stone*'s depth-2 node with *quiet* ordered first and alpha
    just above or below the futility threshold.

    Returns the score, the best move and the root moves that reached a
    child search.  Null move is off so only futility decides what is
    skipped.
    """
    state = SearchState.from_board(board, stone)
    root_ply = state.ply
    brain = AlphaBetaBrain(depth=2, **settings)
    cache: dict[int, float] = {}
    brain._qs_ctx = QuiesceCtx(qs_vcf_depth=brain.settings.qs_vcf_depth, eval_cache=cache, evaluate=brain._evaluate)

    def quiet_first(order):
        def ranked(st, candidates, stone, *args, **kwargs):
            out = order(st, candidates, stone, *args, **kwargs)
            if st.ply == root_ply:
                out = [quiet, *(m for m in out if m != quiet)]
            return out

        return ranked

    brain._order_moves = quiet_first(brain._order_moves)
    brain._prior_order = quiet_first(brain._prior_order)

    searched: set[tuple[int, int]] = set()

    def spy(search):
        def recorded(st, *args, **kwargs):
            if st.ply == root_ply + 1:
                last = st.last_move()
                assert last is not None
                searched.add((last[0], last[1]))
            return search(st, *args, **kwargs)

        return recorded

    search = brain._alphabeta
    brain._alphabeta = spy(search)
    brain._quiesce = spy(brain._quiesce)

    early = state.occ_count <= brain.settings.early_game_threshold
    margin = brain.settings.early_game_futility_margin if early else brain.settings.futility_margin
    alpha = brain._evaluate(state, stone) + margin + alpha_above_futility
    before = (state.zobrist, state.occ_count, state.grid.copy())
    score, move = search(
        state, 2, alpha, 1e9, stone, {}, TranspositionTable(), {}, cache,
        brain.settings.threat_extensions, allow_null=False,
    )  # fmt: skip
    assert (state.zobrist, state.occ_count) == before[:2] and (state.grid == before[2]).all()
    return score, move, searched


_W = Stone.WHITE
_B = Stone.BLACK
# Black's open three on row 4: B5 or F5 makes an open four, a forced win.
_OPEN_THREE = [((4, 2), _B), ((4, 3), _B), ((4, 4), _B), ((2, 6), _W), ((6, 2), _W), ((1, 1), _W)]
# Black's two twos crossing at F5: F5 makes two open threes, a forced win.
_DOUBLE_THREE = [
    ((4, 3), _B),
    ((4, 4), _B),
    ((2, 5), _B),
    ((3, 5), _B),
    ((8, 8), _W),
    ((8, 0), _W),
    ((0, 8), _W),
    ((0, 1), _W),
]
# Black's open two on row 4: C5 or F5 makes an exact (open) three.
_OPEN_TWO = [((4, 3), _B), ((4, 4), _B), ((2, 6), _W), ((6, 2), _W)]
# Black's split fours crossing at E5: E5 makes XX_XX on both row 4 and
# column 4, two fives threatened at once (#158).
_DOUBLE_SPLIT_FOUR = [
    ((4, 0), _B), ((4, 1), _B), ((4, 3), _B), ((0, 4), _B), ((1, 4), _B), ((3, 4), _B),
    ((8, 8), _W), ((8, 0), _W), ((0, 8), _W), ((7, 6), _W), ((6, 7), _W), ((8, 6), _W),
]  # fmt: skip
# Black's three on row 4, blocked on the left: G5 makes the split four XXX_X.
# Past the early game (more than 6 stones), so G5 is a candidate.
_SPLIT_FOUR = [
    ((4, 2), _B), ((4, 3), _B), ((4, 4), _B), ((1, 1), _B), ((7, 7), _B),
    ((4, 1), _W), ((8, 8), _W), ((0, 8), _W), ((1, 7), _W), ((7, 1), _W),
]  # fmt: skip
# Black has nothing forcing: scattered stones only.
_QUIET = [((1, 1), _B), ((4, 7), _B), ((7, 3), _B), ((1, 5), _W), ((5, 1), _W), ((7, 7), _W)]


class TestFutilityKeepsForcingMoves:
    """Futility pruning at depth 2 used to skip every non-first move once
    ``static + margin <= alpha``, before any threat classification, so a
    winning attack ordered second was never searched and the node failed
    low with a false upper bound (#136)."""

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_open_four_is_searched_above_the_futility_threshold(self, use_jit, settings):
        score, move, searched = _frontier_node(_nine(_OPEN_THREE), Move(row=0, col=8), 1.0, **settings)
        assert score >= 100_000
        assert move is not None and (move.row, move.col) in {(4, 1), (4, 5)}
        assert searched & {(4, 1), (4, 5)}

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_double_three_is_searched_above_the_futility_threshold(self, use_jit, settings):
        score, move, searched = _frontier_node(_nine(_DOUBLE_THREE), Move(row=8, col=4), 1.0, **settings)
        assert score >= 100_000
        assert move == Move(row=4, col=5)
        assert (4, 5) in searched

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_exact_three_is_searched_above_the_futility_threshold(self, use_jit, settings):
        _score, _move, searched = _frontier_node(_nine(_OPEN_TWO), Move(row=0, col=0), 1.0, **settings)
        assert {(4, 2), (4, 5)} <= searched
        # A split three is outside the default attack space.
        assert not searched & {(4, 1), (4, 6)}

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    @pytest.mark.parametrize("alpha_above_futility", [1.0, -1e7], ids=["above-threshold", "wide-window"])
    def test_double_split_four_is_searched(self, use_jit, settings, alpha_above_futility):
        """With a wide window an earlier move lifts alpha above the
        threshold, so the split four was cut there too (#158)."""
        score, move, searched = _frontier_node(
            _nine(_DOUBLE_SPLIT_FOUR), Move(row=8, col=4), alpha_above_futility, **settings
        )
        assert score >= 100_000
        assert move == Move(row=4, col=4)
        assert (4, 4) in searched

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_split_four_is_searched_above_the_futility_threshold(self, use_jit, settings):
        # Prior ordering alone ranks G5 55th of 65; before #160 the default
        # cap of 20 dropped it, so this test lifts the cap to test futility
        # alone (TestBranchingCapKeepsFours covers the default cap).
        _score, _move, searched = _frontier_node(
            _nine(_SPLIT_FOUR), Move(row=0, col=0), 1.0, max_candidates=60, **settings
        )
        assert (4, 6) in searched

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_quiet_moves_are_still_pruned(self, use_jit, settings):
        _score, _move, searched = _frontier_node(_nine(_QUIET), Move(row=0, col=0), 1.0, **settings)
        assert searched == {(0, 0)}

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_below_the_threshold_quiet_moves_are_searched(self, use_jit, settings):
        _score, _move, searched = _frontier_node(_nine(_QUIET), Move(row=0, col=0), -1.0, **settings)
        assert len(searched) > 1


# -- The branching cap keeps the mover's fours (#160) ---------------------------

# Black's split fours crossing at E5 (XXX_X on row 4 and column 4); White
# has nothing.  E5 is Black's only move that wins within three plies, and
# shallow-node prior ordering ranks it 60th of 63 (found with a seeded
# search; the oracle test below checks the claim).
_CAPPED_DOUBLE_SPLIT_FOUR = [
    ((4, 0), _B), ((4, 1), _B), ((4, 2), _B), ((0, 4), _B), ((1, 4), _B), ((2, 4), _B), ((8, 7), _B), ((6, 4), _B),
    ((7, 3), _W), ((1, 3), _W), ((8, 1), _W), ((5, 7), _W), ((2, 7), _W), ((6, 6), _W), ((7, 8), _W), ((5, 0), _W),
]  # fmt: skip
# Black's three threes on rows 1, 4 and 7, each blocked on the left: six
# moves make a four (XXXX or XXX_X), none of them two at once.
_SIX_FOURS = [
    ((1, 1), _B), ((1, 2), _B), ((1, 3), _B), ((4, 1), _B), ((4, 2), _B), ((4, 3), _B),
    ((7, 1), _B), ((7, 2), _B), ((7, 3), _B),
    ((1, 0), _W), ((4, 0), _W), ((7, 0), _W), ((0, 8), _W), ((2, 8), _W), ((5, 8), _W),
    ((8, 8), _W), ((3, 6), _W), ((6, 6), _W),
]  # fmt: skip


def _cells(stones: list[tuple[tuple[int, int], Stone]], size: int = 9) -> tuple[int, ...]:
    grid = [0] * (size * size)
    for (r, c), s in stones:
        grid[r * size + c] = int(s)
    return tuple(grid)


def _four_moves(cells: tuple[int, ...], size: int, stone: int) -> set[tuple[int, int]]:
    """Moves after which *stone* has an empty cell completing five."""
    fours = set()
    for i, cell in enumerate(cells):
        if cell:
            continue
        after = (*cells[:i], stone, *cells[i + 1 :])
        if _immediate_fives(after, size, stone):
            fours.add(divmod(i, size))
    return fours


class TestBranchingCapKeepsFours:
    """Shallow nodes rank candidates by pattern priors, which count
    consecutive stones only, then keep the first 20.  A split four ranked
    past the cap was never searched, so a node whose only win was that
    four returned a false upper bound (#160)."""

    def test_capped_double_split_four_is_the_only_short_win(self):
        cells = _cells(_CAPPED_DOUBLE_SPLIT_FOUR)
        assert not _immediate_fives(cells, 9, 1) and not _immediate_fives(cells, 9, 2)
        assert _wins_within_three_plies(cells, 9, 1) == {(4, 4)}

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_split_four_ranked_past_the_cap_is_searched(self, use_jit, settings):
        _score, _move, searched = _frontier_node(_nine(_SPLIT_FOUR), Move(row=0, col=0), -1e7, **settings)
        assert (4, 6) in searched

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_only_win_ranked_past_the_cap_is_found(self, use_jit, settings):
        score, move, searched = _frontier_node(_nine(_CAPPED_DOUBLE_SPLIT_FOUR), Move(row=0, col=0), -1e7, **settings)
        assert (4, 4) in searched
        assert score >= 100_000
        assert move == Move(row=4, col=4)

    @pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
    def test_fours_beyond_the_cap_are_all_searched(self, use_jit, settings):
        fours = _four_moves(_cells(_SIX_FOURS), 9, 1)
        assert len(fours) == 6
        _score, _move, searched = _frontier_node(
            _nine(_SIX_FOURS), Move(row=0, col=0), -1e7, max_candidates=5, **settings
        )
        # The fours beyond the cap are kept and every other move past it is
        # still cut: the quiet move forced first, then the six fours.
        assert searched == fours | {(0, 0)}


def _immediate_fives(cells: tuple[int, ...], size: int, stone: int) -> bool:
    return any(
        not v and _five_at((*cells[:i], stone, *cells[i + 1 :]), size, *divmod(i, size), stone)
        for i, v in enumerate(cells)
    )


def _wins_within_three_plies(cells: tuple[int, ...], size: int, stone: int) -> set[tuple[int, int]]:
    """Moves after which *stone* wins by its next move whatever the reply,
    from the full-width oracle (depth 3 = mover, reply, mover)."""
    wins = set()
    for i, cell in enumerate(cells):
        if cell:
            continue
        after = (*cells[:i], stone, *cells[i + 1 :])
        r, c = divmod(i, size)
        if _five_at(after, size, r, c, stone) or fixed_depth(after, size, 3 - stone, 2, lambda *_: 0.0)[0] < 0:
            wins.add((r, c))
    return wins


# Mover lines that can become a four in one move; '.' empty, 'X' mover.
_SHORT_WIN_SEEDS = ("..XXX..", ".XX.X..", "..XX.X.", ".XXX...")


def _short_win_positions(seed: int, count: int):
    """7x7 positions with 7-10 empty cells, one seeded mover line and no
    immediate five for either side: any short win must be a four first."""
    rng = random.Random(seed)
    size = 7
    while count:
        mover = rng.choice((1, 2))
        dr, dc = rng.choice(((0, 1), (1, 0), (1, 1), (1, -1)))
        r0 = rng.randrange(size) if dr == 0 else 0
        c0 = rng.randrange(size) if dc == 0 else (0 if dc == 1 else size - 1)
        line = [(r0 + k * dr) * size + (c0 + k * dc) for k in range(7)]
        grid: list[int | None] = [None] * (size * size)
        for i, ch in zip(line, rng.choice(_SHORT_WIN_SEEDS), strict=True):
            grid[i] = mover if ch == "X" else 0
        rest = [i for i in range(size * size) if grid[i] is None]
        for i in rng.sample(rest, rng.randint(1, 4)):
            grid[i] = 0
        empties = grid.count(0)
        stones = size * size - empties
        # Black moves first: Black to move has equal counts, White to move
        # one more Black stone.
        if stones % 2 != (mover == 2):
            continue
        black = (stones + 1) // 2
        need_black = black - grid.count(1)
        need_white = (stones - black) - grid.count(2)
        rest = [i for i in range(size * size) if grid[i] is None]
        if need_black < 0 or need_white < 0 or need_black + need_white != len(rest):
            continue
        fill = [1] * need_black + [2] * need_white
        rng.shuffle(fill)
        for i, v in zip(rest, fill, strict=True):
            grid[i] = v
        cells = tuple(int(v or 0) for v in grid)
        if any(cells[i] and _five_at(cells, size, i // size, i % size, cells[i]) for i in range(len(cells))):
            continue
        if _immediate_fives(cells, size, 1) or _immediate_fives(cells, size, 2):
            continue
        count -= 1
        yield size, cells, mover


def _fill_legal(rng: random.Random, grid: list[int | None], size: int, mover: int) -> tuple[int, ...] | None:
    """Open 1-4 more cells and fill the rest with legal stone counts for
    *mover*; ``None`` if that fails or either side can make five at once."""
    rest = [i for i in range(size * size) if grid[i] is None]
    for i in rng.sample(rest, rng.randint(1, 4)):
        grid[i] = 0
    stones = size * size - grid.count(0)
    if stones % 2 != (mover == 2):  # Black moves first
        return None
    black = (stones + 1) // 2
    need_black = black - grid.count(1)
    need_white = (stones - black) - grid.count(2)
    rest = [i for i in range(size * size) if grid[i] is None]
    if need_black < 0 or need_white < 0 or need_black + need_white != len(rest):
        return None
    fill = [1] * need_black + [2] * need_white
    rng.shuffle(fill)
    for i, v in zip(rest, fill, strict=True):
        grid[i] = v
    cells = tuple(int(v or 0) for v in grid)
    if any(cells[i] and _five_at(cells, size, i // size, i % size, cells[i]) for i in range(len(cells))):
        return None
    if _immediate_fives(cells, size, 1) or _immediate_fives(cells, size, 2):
        return None
    return cells


# Lines whose centre cell, once filled, makes a split four (XX_XX, XXX_X).
_SPLIT_FOUR_SEEDS = ("XX..X..", "..X..XX", ".XX..X.", ".X..XX.")
_LINES = ((0, 1), (1, 0), (1, 1), (1, -1))


def _split_four_positions(seed: int, count: int):
    """7x7 positions with 8-11 empty cells and no immediate five for either
    side, seeded with two mover lines crossing at the centre, which then
    makes two split fours (#158)."""
    rng = random.Random(seed)
    size = 7
    while count:
        mover = rng.choice((1, 2))
        grid: list[int | None] = [None] * (size * size)
        for dr, dc in rng.sample(_LINES, 2):
            line = [(3 + k * dr) * size + (3 + k * dc) for k in range(-3, 4)]
            for i, ch in zip(line, rng.choice(_SPLIT_FOUR_SEEDS), strict=True):
                grid[i] = mover if ch == "X" else 0
        cells = _fill_legal(rng, grid, size, mover)
        if cells is None:
            continue
        count -= 1
        yield size, cells, mover


@pytest.mark.parametrize("settings", _SEARCH_SETTINGS)
@pytest.mark.parametrize(
    ("corpus", "seed", "count"), [(_short_win_positions, 136, 300), (_split_four_positions, 158, 150)],
    ids=["single-line", "split-four"],
)  # fmt: skip
def test_frontier_nodes_find_every_short_win_against_the_oracle(use_jit, settings, corpus, seed, count):
    """Above the futility threshold, a depth-2 node still finds every win
    the oracle sees within its horizon, and never claims a false one (#136).

    No side has an immediate five, so the urgent-move path never answers;
    the first move is a non-winning one, so the win must come from a later
    candidate that futility would have cut.
    """
    checked = 0
    failures = []
    for size, cells, to_move in corpus(seed=seed, count=count):
        wins = _wins_within_three_plies(cells, size, to_move)
        quiet = next((divmod(i, size) for i, v in enumerate(cells) if not v and divmod(i, size) not in wins), None)
        if quiet is None:
            continue
        board = Board(size=size, grid=[[Stone(cells[r * size + c]) for c in range(size)] for r in range(size)])
        score, _move, _searched = _frontier_node(
            board, Move(row=quiet[0], col=quiet[1]), 1.0, Stone(to_move), **settings
        )
        configuration = {"corpus": corpus.__name__, "seed": seed, "use_jit": use_jit, "first_move": quiet, **settings}
        if wins and score < 100_000:
            failures.append("missed win " + case_json(cells, size, to_move, configuration=configuration))
        if score >= 100_000 and _value(cells, size, to_move) != 1:
            failures.append("false win " + case_json(cells, size, to_move, configuration=configuration))
        checked += bool(wins)
    assert checked >= 50  # the corpus must exercise non-immediate short wins
    assert not failures, f"{len(failures)} failures, e.g.\n" + "\n".join(failures[:3])


# -- _is_four_threat_move: one rule on both backends (#142) -----------------------


def _run_of_four(cells: tuple[int, ...], size: int, row: int, col: int, stone: int) -> bool:
    """Oracle: placing *stone* at (row, col) gives an unbroken run of 4+."""
    for dr, dc in _LINES:
        run = 1
        for sign in (1, -1):
            r, c = row + dr * sign, col + dc * sign
            while 0 <= r < size and 0 <= c < size and cells[r * size + c] == stone:
                run += 1
                r, c = r + dr * sign, c + dc * sign
        if run >= 4:
            return True
    return False


def _random_states(seed: int, count: int):
    rng = random.Random(seed)
    for _ in range(count):
        size = rng.choice((9, 15))
        density = rng.choice((0.15, 0.3, 0.5))
        grid = [0] * (size * size)
        board = Board(size=size)
        for i in rng.sample(range(size * size), int(density * size * size)):
            stone = rng.choice((_B, _W))
            grid[i] = int(stone)
            board = board.place_stone(Move(row=i // size, col=i % size), stone)
        yield SearchState.from_board(board, _B), tuple(grid), size


class TestFourThreatBackends:
    """``_is_four_threat_move`` is an unbroken-run four heuristic: a run of
    four or more for the mover, or for the opponent (a block).  The Python
    fallback also counted a double open three for either side, which the
    JIT path never did, so search decisions depended on the backend (#142)."""

    @pytest.mark.parametrize("stone", [_B, _W], ids=["own", "opponent"])
    def test_double_three_is_not_a_four_threat(self, use_jit, stone):
        # F5 makes two open threes for Black: a fork, not a four.
        state = SearchState.from_board(_nine(_DOUBLE_THREE), stone)
        assert not _is_four_threat_move(state, Move(row=4, col=5), stone)

    @pytest.mark.parametrize("stone", [_B, _W], ids=["own", "opponent"])
    def test_run_of_four_is_a_four_threat(self, use_jit, stone):
        # E5 joins Black's B5, C5 and D5 into an unbroken four (or blocks it).
        board = _nine([((4, 1), _B), ((4, 2), _B), ((4, 3), _B), ((0, 0), _W), ((8, 8), _W), ((0, 8), _W)])
        assert _is_four_threat_move(SearchState.from_board(board, stone), Move(row=4, col=4), stone)

    def test_backends_agree_with_the_oracle(self, monkeypatch):
        mismatches = []
        for state, cells, size in _random_states(142, 40):
            for i, cell in enumerate(cells):
                if cell:
                    continue
                move = Move(row=i // size, col=i % size)
                for stone in (_B, _W):
                    expected = _run_of_four(cells, size, move.row, move.col, int(stone)) or _run_of_four(
                        cells, size, move.row, move.col, 3 - int(stone)
                    )
                    for jit in (True, False):
                        monkeypatch.setattr(evaluate, "_use_jit", jit)
                        if _is_four_threat_move(state, move, stone) != expected:
                            mismatches.append((size, cells, move, stone, jit))
        assert not mismatches, f"{len(mismatches)} mismatches, e.g. {mismatches[0][2:]}"
