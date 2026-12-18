"""Replay #227 in a dedicated process, from the repository root."""

import platform
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.rules import check_winner
from gomoku_brain import pns

from scripts.diagnose_missed_wins import configuration, decide, emit


def parse(cell):
    return Move(row=int(cell[1:]) - 1, col=ord(cell[0]) - 65)


def observations():
    for line in Path(__file__).with_name("lost_wins.txt").read_text().splitlines():
        ids, prefix, played, claim = line.split("|")
        moves = [*prefix.split(), played]
        for case in ids.split(","):
            threads, _, end = case.split("/")
            if len(moves) != int(end) or not 1 <= int(claim) < int(end) or (int(end) - int(claim)) % 2:
                raise ValueError(case)
            yield case, int(threads[:-1]), moves, int(claim)


def positions(moves, claim):
    board, side = Board(size=15), Stone.BLACK
    for ply, cell in enumerate(moves, 1):
        if ply >= claim and (ply - claim) % 2 == 0:
            yield ply, board, side
        move = parse(cell)
        if not board.is_valid_move(move):
            raise ValueError(f"Illegal move at {ply}")
        board = board.place_stone(move, side)
        if check_winner(board, move):
            raise ValueError(f"Finished at {ply}")
        side = side.opponent()


def search(board, side, hint=None, nodes=200000, seconds=30):
    # Capture the root once. Avoid a mock recording every expansion.
    roots = []
    evaluate = pns._evaluate_leaf
    attacks = pns._attack_cells

    def capture(node, *args):
        if not roots:
            roots.append(node)
        return evaluate(node, *args)

    eligible = None

    def restrict(state, *args):
        nonlocal eligible
        cells = attacks(state, *args)
        if hint and state.ply == 0:
            move = parse(hint)
            candidate = (move.row, move.col)
            eligible = candidate in cells
            return [candidate] if eligible else []
        return cells

    trace = pns.PNSTrace()
    with patch.object(pns, "_evaluate_leaf", capture), patch.object(pns, "_attack_cells", restrict):
        _, move = pns.pns_threat_status(board, side, nodes, seconds, trace=trace)
    result = asdict(trace)
    result["move"] = str(move) if move else None
    if hint:
        result["candidate"] = hint
        # A forced block or immediate win bypasses the root generator.
        if eligible is False or (eligible is None and trace.status != "UNKNOWN"):
            result.update(
                status="NOT_TESTED",
                move=None,
                wins=(),
                reasons=("not_generated" if eligible is False else "forced_root",),
            )
    return result, roots[0] if roots else None


def follow(node, cell):
    move = parse(cell)
    for edge, child in zip(node.moves, node.children, strict=True):
        if edge == (move.row, move.col):
            return child
    return None


def wins(node):
    return [
        str(Move(row=r, col=c)) for (r, c), child in zip(node.moves, node.children, strict=True) if child.proof == 0
    ]


def advance(node, played, reply):
    """Follow only proved edges from the original claim, never a later fresh root."""
    if node is None or node.proof != 0:
        return None, "no_proof"
    attack = follow(node, played)
    if attack is None or attack.proof != 0:
        return None, "attack_not_proved"
    if reply is None:
        return None, "proved_break_move"
    child = follow(attack, reply)
    if child is None:
        return None, "reply_not_materialized"
    if child.proof != 0:
        return None, "reply_not_proved"
    return child, "covered"


def replay(case, threads, moves, claim):
    node = None
    for ply, board, side in positions(moves, claim):
        played = moves[ply - 1]
        decision = decide(board, side, threads, 120000, True)
        fresh, root = search(board, side)
        if ply == claim and fresh["status"] == "PROVED":
            node = root
        hints = wins(node) if node is not None else []
        retry = bounded = played_check = None
        if hints and ply > claim:
            retry = search(board, side, hints[0])[0]
            trace = decision["trace"]
            if trace["parent_limit"] is not None:
                seconds = min(trace["stage_limit"], trace["parent_limit"])
                bounded = search(board, side, hints[0], 120000, seconds)[0]
        reply = moves[ply] if ply < len(moves) else None
        node, edge = advance(node, played, reply)
        if reply is None:
            played_check = retry if retry and retry["candidate"] == played else search(board, side, played)[0]
        emit(
            case=case,
            ply=ply,
            played=played,
            decision=decision,
            fresh=fresh,
            hints=hints,
            retry=retry,
            bounded=bounded,
            reply=reply,
            edge=edge,
            played_check=played_check,
        )


def main():
    emit(
        python=sys.version,
        platform=platform.platform(),
        revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        settings={t: configuration(t, 120000)[1] for t in (1, 4)},
    )
    cases = list(observations())
    _, board, side = next(positions(*cases[0][2:]))
    decide(board, side, 1, 120000, True)
    for case in cases:
        replay(*case)


if __name__ == "__main__":
    main()
