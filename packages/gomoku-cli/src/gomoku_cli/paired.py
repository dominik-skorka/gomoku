"""Paired strength comparisons. One manifest covers every batch and retry."""

import hashlib
import json
import math
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.rules import check_winner

from gomoku_cli import match

type Payload = dict[str, Any]


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def number(value: str, low: int, high: int) -> int:
    if not re.fullmatch(r"[0-9]{1,19}", value) or not low <= int(value) <= high:
        raise ValueError(f"Expected an integer in {low}..{high}")
    return int(value)


@dataclass(frozen=True)
class Comparison:
    brains: tuple[str, ...]
    revision: str
    python: str
    games: int
    batch: int
    seed: int
    threads: tuple[int, int]

    @classmethod
    def parse(cls, inputs: dict[str, str]) -> Comparison:
        mode = inputs["mode"]
        if mode not in ("alphabeta", "threat", "both", "smoke"):
            raise ValueError("Unsupported comparison")
        brains = ("alphabeta", "threat") if mode in ("both", "smoke") else (mode,)
        revision = inputs["base"]
        if not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError("Supply the full engine commit SHA")
        python = inputs["python"]
        if python not in ("3.14.10", "3.14.10t"):
            raise ValueError("Unsupported Python")
        games = number(inputs["paired_games"], 2, 300)
        batch = number(inputs["batch"], 1, 15)
        if games % 2 or math.ceil(games / (2 * batch)) * len(brains) > 100:
            raise ValueError("Use even games and at most 100 batches")
        if mode == "smoke":
            if games != 4:
                raise ValueError("Smoke requires four games per brain")
            batch = 1
        return cls(
            brains,
            revision,
            python,
            games,
            batch,
            number(inputs["seed"], 0, 2**32 - 1),
            (number(inputs["threads_a"], 1, 64), number(inputs["threads_b"], 1, 64)),
        )

    def specs(self, brain: str) -> tuple[match.EngineSpec, match.EngineSpec]:
        a, b = [match.EngineSpec(brain, rev=self.revision, overrides={"probe_threads": t}) for t in self.threads]
        return a, b

    def batches(self) -> dict[str, tuple[str, range]]:
        pairs = self.games // 2
        return {
            f"{brain}-{start}": (brain, range(start, min(start + self.batch, pairs)))
            for brain in self.brains
            for start in range(0, pairs, self.batch)
        }

    def manifest(self) -> Payload:
        subprocess.run(["git", "merge-base", "--is-ancestor", self.revision, "origin/master"], check=True)
        config = subprocess.check_output(["git", "show", f"{self.revision}:gomoku.toml"])
        settings = {}
        for brain in self.brains:
            settings[brain] = []
            for spec, t in zip(self.specs(brain), self.threads, strict=True):
                engine = match.Engine(spec, match.resolve_source(spec, match.find_repo()), 15, 600)
                try:
                    runtime = engine.runtime
                    if not runtime or runtime["settings"].get("probe_threads") != t:
                        raise ValueError("Engine revision does not support requested threads")
                    settings[brain].append(runtime["settings"])
                finally:
                    engine.close()
        return {
            "version": 1,
            "comparison": asdict(self),
            "harness": os.environ["GITHUB_SHA"],
            "lock": hashlib.sha256(Path("uv.lock").read_bytes()).hexdigest(),
            "config": hashlib.sha256(config).hexdigest(),
            "settings": settings,
            "openings": match.generate_openings(self.games // 2, self.seed),
        }


def validate_game(record: match.GameRecord, opening: list, index: int, black: bool) -> None:
    if (
        type(record.opening) is not int
        or record.opening != index
        or record.a_is_black is not black
        or list(map(tuple, record.moves[:7])) != list(map(tuple, opening))
        or not 7 < len(record.moves) <= 150
    ):
        raise ValueError("Unexpected game, colour or opening")
    board = Board(size=15)
    stone = Stone.BLACK
    counts = {"a": 0, "b": 0}
    winner = None
    for ply, (row, col) in enumerate(record.moves):
        if winner or type(row) is not int or type(col) is not int:
            raise ValueError("Illegal continuation")
        move = Move(row=row, col=col)
        if not board.is_valid_move(move):
            raise ValueError("Illegal move")
        player = "a" if (stone == Stone.BLACK) == black else "b"
        if ply >= 7:
            counts[player] += 1
        board = board.place_stone(move, stone)
        if check_winner(board, move) is not None:
            winner = player
        stone = stone.opponent()
    if (
        record.winner != winner
        or record.reason != ("five in a row" if winner else "move limit")
        or (not winner and len(record.moves) != 150)
    ):
        raise ValueError("Invalid game outcome")
    for player, times in (("a", record.a_ms), ("b", record.b_ms)):
        if len(times) != counts[player] or any(
            type(t) not in (float, int) or not math.isfinite(t) or t < 0 for t in times
        ):
            raise ValueError("Invalid timing data")


def validate_batch(payload: Payload, manifest: Payload, ids: range) -> list[match.GameRecord]:
    if payload["manifest"] != digest(manifest) or payload["checksum"] != digest(payload["games"]):
        raise ValueError("Incompatible or corrupt batch")
    games = [match.GameRecord(**g) for g in payload["games"]]
    schedule = [(i, black) for i in ids for black in (True, False)]
    for game, (i, black) in zip(games, schedule, strict=True):
        validate_game(game, manifest["openings"][i], i, black)
    return games


def aggregate(config: Comparison, manifest: Payload, batches: Payload) -> Payload:
    expected = config.batches()
    if batches.keys() != expected.keys():
        raise ValueError("Incomplete batch coverage")
    result = {}
    for brain in config.brains:
        games = []
        for key, (name, ids) in expected.items():
            if name == brain:
                if batches[key]["key"] != key:
                    raise ValueError("Batch ID mismatch")
                games.extend(validate_batch(batches[key], manifest, ids))
        summary = match.summarize(games)
        lower = -summary.elo_high if summary.elo_high is not None else None
        upper = -summary.elo_low if summary.elo_low is not None else None
        result[brain] = {
            "summary_a": asdict(summary),
            "elo_b_minus_a": -summary.elo if summary.elo is not None else None,
            "lower": lower,
            "upper": upper,
            "non_inferior": lower is not None and lower > -20,
            "games": [asdict(game) for game in games],
        }
    return result
