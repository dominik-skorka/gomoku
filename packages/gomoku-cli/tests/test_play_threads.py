"""The single-game policy must not change server or match defaults."""

import os
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from gomoku.recorder import load_record
from gomoku.settings import GomokuSettings
from gomoku_brain import resolve_brain
from gomoku_cli import main
from gomoku_cli.brain_spec import resolve_session_brain


@pytest.mark.parametrize(
    ("gil", "cpus", "expected"),
    [(False, 4, 4), (False, 8, 4), (False, 3, 1), (False, None, 1), (True, 8, 1)],
)
def test_play_uses_available_cpus_only_without_gil(monkeypatch, gil, cpus, expected):
    monkeypatch.setattr(sys, "_is_gil_enabled", lambda: gil)
    monkeypatch.setattr(os, "process_cpu_count", lambda: cpus)
    settings = main._load_settings(Path(__file__).resolve().parents[3] / "gomoku.toml")
    assert main._resolve_play_brain("threat", {}, settings)[1]["probe_threads"] == expected
    assert main._resolve_play_brain("alphabeta", {}, settings)[1]["probe_threads"] == 1
    assert resolve_brain("threat", settings.brains)[1]["probe_threads"] == 1
    assert resolve_session_brain("threat", {}, settings)[1]["probe_threads"] == 1


@pytest.mark.parametrize(
    ("alias", "overrides", "expected"),
    [
        ({}, {}, 4),
        ({"probe_threads": 1}, {}, 1),
        ({"probe_threads": 2}, {}, 2),
        ({}, {"probe_threads": 1}, 1),
        ({"probe_threads": 1}, {"probe_threads": 3}, 3),
    ],
)
def test_play_alias_precedence(monkeypatch, alias, overrides, expected):
    settings = GomokuSettings(brains={"guest": {"type": "threat", **alias}})
    monkeypatch.setattr(sys, "_is_gil_enabled", lambda: False)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 4)
    assert main._resolve_play_brain("guest", overrides, settings)[1]["probe_threads"] == expected


def test_play_records_actual_thread_counts(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "_is_gil_enabled", lambda: False)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 4)
    observed = []

    def capture(config, black, white, observers, diagnostics):
        observed.extend([black.settings.probe_threads, white.settings.probe_threads])
        raise SystemExit(0)

    monkeypatch.setattr(main, "Game", capture)
    result = CliRunner().invoke(
        main.cli,
        [
            "play",
            "--black",
            "threat",
            "--white",
            "threat,probe_threads=1",
            "--record",
            "--record-dir",
            str(tmp_path),
            "--no-diagnostics",
        ],
    )
    assert result.exit_code == 0, result.output
    assert observed == [4, 1]
    recording = load_record(next(tmp_path.glob("*.json")))
    assert [player.settings["probe_threads"] for player in recording.players] == observed


def test_play_validates_both_players_before_loading_a_book(tmp_path):
    book = tmp_path / "broken.json"
    book.write_text("{")
    result = CliRunner().invoke(
        main.cli,
        ["play", "--black", "alphabeta", "--opening-book", str(book), "--white", "threat,probe_threads=0"],
    )
    assert result.exit_code == 2, result.exception
    assert "--white" in result.output
    assert "probe_threads" in result.output
