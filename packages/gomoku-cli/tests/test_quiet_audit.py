"""Offline quiet-reply measurement contracts (#78)."""

from pathlib import Path

import pytest
from gomoku.board import Board
from gomoku.models import Stone


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts import audit_quiet_replies

    return audit_quiet_replies


def test_archived_sample(audit):
    rows = list(audit.sample())
    assert len(rows) == len({r["case"] for r in rows}) == 120
    assert len({r["prefix"] for r in rows}) == 119
    for row in rows:
        profile, game, ply = row["case"].split("/")
        assert profile in ("1T", "4T") and 0 <= int(game) < 150
        assert row["path"] in audit.PATHS
        board, _ = audit.position(row["prefix"])
        assert board.stone_count() + 1 == int(ply)
        assert board.is_valid_move(audit.parse(row["played"]))
    with pytest.raises(ValueError):
        audit.position("H8 H8")


def test_g8_is_not_always_in_the_shortlist(audit):
    for move, rank in (("I7", 3), ("J9", 4)):
        board, side = audit.position(f"{audit.CONTROL} {move}")
        assert audit.quiet(board, side).index(audit.parse("G8")) + 1 == rank


def test_counter_four_beats_quiet_setup(audit):
    board, side = audit.position("G5 I11 H6 E9 I9 F11 K8 F10 F4 I7 D2")
    result = audit.verify(board, side, audit.parse("G9"))
    assert (result["result"], result["answer"]) == ("FIVE", "E3")


@pytest.mark.parametrize("last", ["DISPROVED", "UNKNOWN", "PROVED"])
def test_all_legal_answers_including_distant_cells(audit, monkeypatch, last):
    calls = []

    def solve(board, side, *, root=False):
        assert side is Stone.BLACK
        assert root == (board.stone_count() == 2)
        calls.append(board)
        if board.at(14, 14) is Stone.WHITE:
            return last, None
        return "PROVED", audit.parse("H9")

    monkeypatch.setattr(audit, "probe", solve)
    result = audit.verify(Board(size=15), Stone.BLACK, audit.parse("H8"))
    assert len(calls) == 225
    assert result["checked"] == 224
    assert result["result"] == last


def test_inconclusive_setup_cannot_be_a_loss(audit, monkeypatch):
    monkeypatch.setattr(audit, "probe", lambda *_: ("UNKNOWN", None))
    result = audit.verify(Board(size=15), Stone.BLACK, audit.parse("H8"))
    assert result == {"reply": "H8", "result": "UNKNOWN", "checked": 0}


def test_unresolved_is_distinct_from_no_hit(audit):
    assert audit.outcome([{"result": "DISPROVED"}, {"result": "FIVE"}]) == "no_hit_in_shortlist"
    assert audit.outcome([{"result": "UNKNOWN"}, {"result": "FIVE"}]) == "unresolved"
    assert audit.outcome([{"result": "UNKNOWN"}, {"result": "PROVED"}]) == "quiet"


def test_reject_incomplete_audit(audit, tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    with pytest.raises(ValueError, match="complete replay"):
        audit.report(empty, empty, empty)
