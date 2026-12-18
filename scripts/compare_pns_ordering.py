"""Offline crossover experiment for #231. Run in a dedicated process."""

import platform
import subprocess
import sys
from itertools import permutations
from unittest.mock import patch

from gomoku_brain import pns, threat

from scripts.diagnose_lost_wins import advance, observations, parse, positions, search, wins
from scripts.diagnose_missed_wins import configuration, decide, emit


def reconstruct(moves, claim):
    steps = list(positions(moves, claim))
    _, start, side = steps[0]
    proof, node = search(start, side)
    if proof["status"] != "PROVED":
        node = None
    edges = []
    for ply, _, _ in steps[:-1]:
        node, reason = advance(node, moves[ply - 1], moves[ply])
        edges.append(reason)
    _, board, player = steps[-1]
    hints = wins(node) if node is not None else []
    hint = next((cell for cell in hints if board.is_valid_move(parse(cell))), None)
    return board, player, hint, proof, edges


def order(cells, candidate, mode):
    if mode == "A" or candidate not in cells:
        return cells
    if mode == "C":
        return [candidate]
    index = cells.index(candidate)
    return [candidate, *cells[:index], *cells[index + 1 :]]


def trial(board, side, threads, hint, mode):
    """Instrument only the traced own PNS call, including the same hooks for A."""
    move = parse(hint) if hint else None
    candidate = (move.row, move.col) if move and board.is_valid_move(move) else None
    solve = threat.pns_threat_status
    generate = pns._attack_cells
    rank = None

    def own(state, stone, **kwargs):
        if kwargs.get("trace") is None:
            return solve(state, stone, **kwargs)
        entry = state.ply

        def attacks(current, *args):
            nonlocal rank
            cells = generate(current, *args)
            if current is state and current.ply == entry and candidate in cells:
                rank = cells.index(candidate) + 1
                return order(cells, candidate, mode)
            return cells

        with patch.object(pns, "_attack_cells", attacks):
            return solve(state, stone, **kwargs)

    with patch.object(threat, "pns_threat_status", own):
        result = decide(board, side, threads, 120000, True)
    return dict(mode=mode, rank=rank, **result)


def histories():
    grouped = {}
    for case, _, moves, claim in observations():
        grouped.setdefault((tuple(moves), claim), []).append(case)
    return [(ids, *reconstruct(moves, claim)) for (moves, claim), ids in grouped.items()]


def main():
    emit(
        python=sys.version,
        platform=platform.platform(),
        revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        settings={t: configuration(t, 120000)[1] for t in (1, 4)},
    )
    cases = histories()
    for ids, _, _, hint, proof, edges in cases:
        emit(ids=ids, hint=hint, proof=proof, edges=edges)
    _, board, side, hint, _, _ = cases[0]
    for threads in (1, 4):
        for mode in "ABC":
            trial(board, side, threads, hint, mode)
    for repeat, schedule in enumerate(permutations("ABC"), 1):
        for ids, board, side, hint, _, _ in cases:
            for threads in (1, 4) if repeat % 2 else (4, 1):
                for mode in schedule:
                    emit(
                        case=ids[0],
                        threads=threads,
                        repeat=repeat,
                        hint=hint,
                        **trial(board, side, threads, hint, mode),
                    )


if __name__ == "__main__":
    main()
