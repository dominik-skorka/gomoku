"""The website writes the recording format of the CLI: its files load here.

The files are the output of ``web/src/game/recording.ts``; the web tests
fail when it changes (``web/src/game/recording.test.ts``).
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from gomoku.models import Stone
from gomoku.recorder import load_record

FIXTURES = Path(__file__).parents[3] / "web" / "src" / "game" / "fixtures"


@pytest.mark.parametrize(
    ("name", "board_size", "moves", "winner", "line"),
    [
        ("web-win", 15, 9, Stone.BLACK, ["A8", "B8", "C8", "D8", "E8"]),
        ("web-draw", 5, 25, None, None),
        ("web-resigned", 15, 6, Stone.WHITE, None),
    ],
)
def test_finished_game(name: str, board_size: int, moves: int, winner: Stone | None, line: list[str] | None):
    record = load_record(FIXTURES / f"{name}.json")
    assert record.format_version == 1
    assert record.game_config.board_size == board_size
    assert [m.number for m in record.moves] == list(range(1, moves + 1))
    assert [m.stone for m in record.moves] == [Stone.BLACK if i % 2 == 0 else Stone.WHITE for i in range(moves)]
    assert record.result is not None
    assert record.result.winner is winner
    winning_moves = record.result.winning_moves
    assert (winning_moves and [str(m) for m in winning_moves]) == line
    assert record.ended_at is not None


def test_unfinished_game():
    record = load_record(FIXTURES / "web-unfinished.json")
    assert record.started_at == datetime(2026, 12, 23, 20, 5, 9, 120000, tzinfo=UTC)
    assert record.ended_at is None
    assert record.result is None
    assert [str(m.move) for m in record.moves] == ["A8", "A9", "B8", "B9", "C8", "C9"]
    assert record.moves[0].think_time_ms == 1500
    black, white = record.players
    assert (black.provider, black.settings) == ("human", {})
    assert white.provider == "alphabeta"
    level = {"level": "Medium", "level_id": "medium", "server": "Python"}
    assert white.settings.items() >= ({"depth": 2, "vcf_depth": 0, "time_limit_s": 10} | level).items()


def test_game_played_on_by_other_players():
    """The keys that only the website writes (``engine``, ``earlier``) are ignored."""
    record = load_record(FIXTURES / "web-played-on.json")
    assert len(record.moves) == 8
    assert [p.provider for p in record.players] == ["threat", "human"]
    assert record.players[0].settings["depth"] == 5
