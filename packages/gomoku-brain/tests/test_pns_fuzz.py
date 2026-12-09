"""Fuzz PNS soundness on small, nearly full boards.

Every ``PROVED`` claim must be a real win: the claimed move wins against
every legal reply, checked by exhaustive search.  Small boards with a few
empty cells keep the exhaustive search cheap while still producing forced
blocks, counter-fours and quiet endgames, where threat-space search can
go wrong.  Before the fix in ``_expand`` (a node whose defender had no
tactical reply counted as proved), a third of the proofs on such boards
were false.

``DISPROVED`` is not checked against the exhaustive value: it means no
forced win *by threats*, and a quiet win may still exist.
"""

import pytest
from gomoku.board import Board
from gomoku.models import Stone
from gomoku_brain import evaluate, threat_detect
from gomoku_brain.pns import PNSStatus, pns_threat_status
from search_oracle import _five_at, _positions, _value, case_json

# The breaker probe's root extension (the moves breaking an incoming VCF)
# adds root moves outside the threat space; it must stay sound.
_ROOT_CHECKS = {"check_root_counterattacks": True, "vcf_depth": 20}


@pytest.mark.parametrize(
    ("options", "count"),
    [({}, 200), (_ROOT_CHECKS, 1000)],
    ids=["plain", "root-checks"],
)
@pytest.mark.parametrize("use_jit", [True, False])
def test_every_pns_proof_is_a_real_win(use_jit, options, count, monkeypatch):
    monkeypatch.setattr(evaluate, "_use_jit", use_jit)
    monkeypatch.setattr(threat_detect, "_SCAN_KIT", None)
    proofs = 0
    false_proofs = []
    for size, cells, to_move in _positions(seed=7, count=count):
        board = Board(size=size, grid=[[Stone(cells[r * size + c]) for c in range(size)] for r in range(size)])
        status, move = pns_threat_status(board, Stone(to_move), max_nodes=20_000, max_time_s=10.0, **options)
        if status is not PNSStatus.PROVED:
            continue
        proofs += 1
        i = move.row * size + move.col
        after = (*cells[:i], to_move, *cells[i + 1 :])
        wins = _five_at(after, size, move.row, move.col, to_move) or _value(after, size, 3 - to_move) == -1
        if not wins:
            configuration = {"seed": 7, "use_jit": use_jit, "max_nodes": 20_000, **options}
            false_proofs.append(
                case_json(cells, size, to_move, configuration=configuration, claimed_move=(move.row, move.col))
            )
    assert proofs >= 30  # the sample must exercise proofs, not only disproofs
    assert not false_proofs, f"{len(false_proofs)} false proofs of {proofs}, e.g. {false_proofs[:3]}"
