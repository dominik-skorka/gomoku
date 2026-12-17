"""Reproduce #225 from the repository root. Emit one JSON object per line."""

import json
import platform
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.rules import check_winner
from gomoku.settings import GomokuSettings
from gomoku_brain import BRAINS
from gomoku_brain.pns import PNSTrace, pns_threat_status
from gomoku_brain.threat import own_pns_trace
from gomoku_cli import review_ci
from gomoku_cli.brain_spec import resolve_session_brain
from gomoku_cli.match_worker import _start_diagnostics, _stop_diagnostics


def emit(**data):
    print(json.dumps(data, allow_nan=False), flush=True)


def positions():
    for line in Path(__file__).with_name("missed_wins.txt").read_text().splitlines():
        ids, prefix, played, win = line.split("|")
        board, side = Board(size=15), Stone.BLACK
        for cell in prefix.split():
            move = Move(row=int(cell[1:]) - 1, col=ord(cell[0]) - 65)
            board = board.place_stone(move, side)
            if check_winner(board, move):
                raise ValueError(f"Finished position: {ids}")
            side = side.opponent()
        yield ids.split(",")[0], board, side, played, win


def schedule():
    for repeat in range(3):
        for threads in (1, 4):
            limits = (120000, 200000)
            for nodes in limits if repeat % 2 == 0 else limits[::-1]:
                yield repeat + 1, threads, nodes


def configuration(threads, nodes):
    spec = review_ci.profile_spec("api", None)
    spec.overrides.update(probe_threads=threads, pns_nodes=nodes)
    return resolve_session_brain("threat", spec.overrides, GomokuSettings())


def decide(board, side, threads, nodes, enabled):
    name, settings = configuration(threads, nodes)
    brain = BRAINS[name].brain_cls(**settings)
    trace = PNSTrace() if enabled else None
    diag = _start_diagnostics(side)
    token = own_pns_trace.set(trace)
    try:
        start = time.monotonic()
        move = brain.get_move(board, side)
        elapsed = time.monotonic() - start
    finally:
        own_pns_trace.reset(token)
        _stop_diagnostics()
    return {
        "move": str(move),
        "elapsed": elapsed,
        "path": diag.decision_path,
        "emergency": diag.decision_path in {"threat_timeout", "threat_fallback_timeout"},
        "trace": asdict(trace) if trace else None,
    }


def main():
    emit(
        python=sys.version,
        platform=platform.platform(),
        revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        settings={f"{t}T-{n}": configuration(t, n)[1] for t in (1, 4) for n in (120000, 200000)},
    )
    cases = list(positions())
    for threads in (1, 4):
        decide(cases[2][1], cases[2][2], threads, 120000, True)
    for case, board, side, played, win in cases:
        trace = PNSTrace()
        status, move = pns_threat_status(board, side, 200000, 30, trace=trace)
        emit(case=case, played=played, expected=win, reference=str(move), status=status.name, details=asdict(trace))
        for repeat, threads, nodes in schedule():
            modes = (True,)
            if case == "1T/52/11":
                modes = (True, False) if repeat % 2 else (False, True)
            for enabled in modes:
                emit(
                    case=case,
                    repeat=repeat,
                    threads=threads,
                    nodes=nodes,
                    enabled=enabled,
                    **decide(board, side, threads, nodes, enabled),
                )


if __name__ == "__main__":
    main()
