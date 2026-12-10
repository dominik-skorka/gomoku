"""VCF/VCT caches are scoped by ``ThreatSpace`` (#167).

A cached proof or disproof holds only for the threat space it was computed
in.  Queries for the same position and attacker under two different spaces
may share one cache dict; neither may reuse the other's result.  The
reference value of each query is the same search with a fresh cache.
"""

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain.threat_search import _vcf, _vct
from gomoku_brain.threat_space import DEFAULT_THREAT_SPACE, RUNS_ONLY_THREAT_SPACE, ThreatSpace

FAR_WHITE = [(0, 0), (0, 14), (14, 0)]


def _board(black: list[tuple[int, int]], white: list[tuple[int, int]]) -> Board:
    board = Board(size=15)
    for r, c in black:
        board = board.place_stone(Move(row=r, col=c), Stone.BLACK)
    for r, c in white:
        board = board.place_stone(Move(row=r, col=c), Stone.WHITE)
    return board


# One blocked three on row 7: its only four is blocked, so VCF fails unless
# the space takes the block away.
_BLOCKED_THREE = _board([(7, 3), (7, 4), (7, 5)], [(7, 2), (0, 14), (14, 0)])
_NO_BLOCK = ThreatSpace(block_fours=False)

# An open two on row 7: no VCT while the defender may answer the three,
# a win when the space takes the three's defences away.
_OPEN_TWO = _board([(7, 4), (7, 5)], FAR_WHITE)
_NO_THREE_BLOCK = ThreatSpace(block_threes=False)


def test_fixtures_differ_between_spaces():
    assert _vcf(_BLOCKED_THREE, Stone.BLACK, 20) is None
    assert _vcf(_BLOCKED_THREE, Stone.BLACK, 20, space=_NO_BLOCK) is not None
    assert _vct(_OPEN_TWO, Stone.BLACK, 10) is None
    assert _vct(_OPEN_TWO, Stone.BLACK, 10, space=_NO_THREE_BLOCK) is not None


@pytest.mark.parametrize(
    "spaces",
    [(DEFAULT_THREAT_SPACE, _NO_BLOCK), (_NO_BLOCK, DEFAULT_THREAT_SPACE)],
    ids=["disproof-first", "proof-first"],
)
def test_vcf_cache_does_not_reuse_another_space(spaces):
    cache: dict = {}
    for space in spaces:
        expected = _vcf(_BLOCKED_THREE, Stone.BLACK, 20, space=space)
        assert _vcf(_BLOCKED_THREE, Stone.BLACK, 20, cache=cache, space=space) == expected


@pytest.mark.parametrize(
    "spaces",
    [(DEFAULT_THREAT_SPACE, _NO_THREE_BLOCK), (_NO_THREE_BLOCK, DEFAULT_THREAT_SPACE)],
    ids=["disproof-first", "proof-first"],
)
def test_vct_caches_do_not_reuse_another_space(spaces):
    vct_cache: dict = {}
    vcf_cache: dict = {}
    for space in spaces:
        expected = _vct(_OPEN_TWO, Stone.BLACK, 10, space=space)
        got = _vct(_OPEN_TWO, Stone.BLACK, 10, vct_cache=vct_cache, vcf_cache=vcf_cache, space=space)
        assert got == expected


def test_equal_spaces_share_entries():
    # Equal spaces are the same search, so a second instance reuses the
    # first one's entries instead of adding its own.
    cache: dict = {}
    _vcf(_BLOCKED_THREE, Stone.BLACK, 20, cache=cache, space=ThreatSpace(block_fours=False))
    size = len(cache)
    assert size > 0
    _vcf(_BLOCKED_THREE, Stone.BLACK, 20, cache=cache, space=ThreatSpace(block_fours=False))
    assert len(cache) == size


@pytest.mark.parametrize("space", [DEFAULT_THREAT_SPACE, RUNS_ONLY_THREAT_SPACE, _NO_BLOCK, _NO_THREE_BLOCK])
def test_space_hash_agrees_with_equality(space):
    copy = ThreatSpace(**{name: getattr(space, name) for name in ThreatSpace.__dataclass_fields__})
    assert copy == space
    assert hash(copy) == hash(space)
    assert hash(space) == hash(space)
    assert {space: 1}[copy] == 1
