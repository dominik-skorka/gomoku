"""Contracts for the isolated #78 counter-four experiment."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from gomoku.models import Stone
from gomoku_brain import threat


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts import compare_counter_fours

    return compare_counter_fours


def test_stable_priority_preserves_candidates(runner):
    items = [(i, runner.parse(cell)) for i, cell in enumerate(("G11", "E3", "D3", "D2"))]
    assert runner.prioritize(items, {(2, 4), (1, 3), (7, 7)}) == [items[1], items[3], items[0], items[2]]
    assert runner.prioritize(items, set()) == items


@pytest.mark.parametrize("mode", ["A", "B"])
def test_probe_scope_and_restoration(runner, monkeypatch, mode):
    state = object()
    brain = SimpleNamespace(own_space=SimpleNamespace(split_fours=True))
    scored = [(9, runner.parse("G11")), (1, runner.parse("E3"))]

    def attacks(*_):
        return [(10, 6)]

    def probe(self, board, side, ordered, *args, **kwargs):
        assert ordered == (scored if mode == "A" else scored[::-1])
        assert threat._attack_cells(board) == ([(10, 6)] if mode == "A" else [(10, 6), (2, 4)])
        assert threat._attack_cells(object()) == [(10, 6)]
        assert kwargs["budget"] is budget
        raise RuntimeError("interrupted")

    budget = object()

    def decide(*args):
        threat.ThreatBrain._probe_breakers(brain, state, Stone.BLACK, scored, budget=budget, screen=True)

    monkeypatch.setattr(runner, "decide", decide)
    monkeypatch.setattr(threat, "_attack_cells", attacks)
    monkeypatch.setattr(threat, "_find_four_threats", lambda *a, **kw: [(runner.parse("E3"), runner.parse("D2"))])
    monkeypatch.setattr(threat.ThreatBrain, "_probe_breakers", probe)
    with pytest.raises(RuntimeError, match="interrupted"):
        runner.trial(None, Stone.BLACK, 4, mode)
    assert threat.ThreatBrain._probe_breakers is probe
    assert threat._attack_cells is attacks


def test_focus_counter_four_and_forced_reply(runner):
    fixture = next(row for row in runner.sample() if row["case"] == runner.FOCUS)
    board, side = runner.position(fixture["prefix"])
    assert side is Stone.BLACK
    after = board.place_stone(runner.parse("E3"), side)
    assert str(runner._find_winning_move(after, side)) == "D2"
    assert str(runner._find_winning_move(after.place_stone(runner.parse("H10"), Stone.WHITE), side)) == "D2"


def test_recheck_all_changed_and_known_moves(runner):
    rows = []
    for i, fixture in enumerate(runner.sample()):
        for mode in "AB" if i % 2 == 0 else "BA":
            rows.append({"case": fixture["case"], "mode": mode, "move": "E3" if i == 0 and mode == "B" else "G11"})
    results = list(runner.selected(rows))
    assert {r["case"] for r, _ in results} == set(runner.HITS) | {rows[0]["case"]}
    assert [cell for r, cell in results if r["case"] == rows[0]["case"]] == ["G11", "E3"]
    with pytest.raises(ValueError, match="complete"):
        list(runner.selected(rows[:-1]))


def test_unknown_reference_does_not_imply_safety(runner, monkeypatch):
    monkeypatch.setattr(runner, "reference", lambda *a, **kw: ("UNKNOWN", None))
    result = runner.check(({"case": "test", "prefix": "H8"}, "H9"))
    assert result["status"] == "UNKNOWN" and not result["evidence"]
