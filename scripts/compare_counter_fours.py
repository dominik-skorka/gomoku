"""Offline #78 experiment. Run in a dedicated process, never alongside another brain."""

import platform
import subprocess
import sys
from unittest.mock import patch

from gomoku_brain import threat
from gomoku_brain.threat_detect import _find_winning_move

from scripts.audit_quiet_replies import batch, position, quiet, records, sample, verify
from scripts.audit_quiet_replies import probe as reference
from scripts.diagnose_lost_wins import parse
from scripts.diagnose_missed_wins import configuration, decide, emit

FOCUS = "4T/46/11"


def prioritize(scored, cells):
    forcing, rest = [], []
    for item in scored:
        move = item[1]
        (forcing if (move.row, move.col) in cells else rest).append(item)
    return forcing + rest


def trial(board, side, threads, mode, *, explain=False):
    original = threat.ThreatBrain._probe_breakers
    attacks = threat._attack_cells
    info = {}

    def probe(brain, state, stone, scored, *args, **kwargs):
        cells = set()
        if mode == "B" or explain:
            cells = {
                (move.row, move.col)
                for move, block in threat._find_four_threats(state, stone, split=brain.own_space.split_fours)
                if block is not None
            }
        if explain:
            info["ranking"] = [(str(m), score) for score, m in scored]
            info["fours"] = sorted(cells)
        if mode == "B":
            scored = prioritize(scored, cells)
        info["screen"] = kwargs.get("screen", False)

        def screen(current, *params):
            generated = attacks(current, *params)
            if explain:
                info["attacks"] = generated
            if mode == "B" and current is state:
                return [*generated, *sorted(cells)]
            return generated

        with patch.object(threat, "_attack_cells", screen):
            scoped, unresolved = original(brain, state, stone, scored, *args, **kwargs)
        info["scoped"] = str(scoped) if scoped else None
        info["notes"] = list(kwargs.get("notes") or ())
        return scoped, unresolved

    with patch.object(threat.ThreatBrain, "_probe_breakers", probe):
        result = decide(board, side, threads, 120000, True)
    return dict(mode=mode, probe=info, **result)


# Previous #78 hits, including actual archived replies absent from the top three.
HITS = {
    "4T/130/8": ["H8"],
    "4T/65/14": ["G6", "H8", "H6"],
    FOCUS: ["G9", "H10"],
    "4T/22/14": ["M9"],
    "1T/65/32": ["L4"],
}


def selected(rows):
    fixtures = list(sample())
    expected = [(r["case"], mode) for i, r in enumerate(fixtures) for mode in ("AB" if i % 2 == 0 else "BA")]
    if [(r["case"], r["mode"]) for r in rows] != expected:
        raise ValueError("Expected complete paired decisions in sample order")
    for fixture, first, second in zip(fixtures, rows[::2], rows[1::2], strict=True):
        if first["move"] != second["move"] or fixture["case"] in HITS:
            for move in dict.fromkeys((first["move"], second["move"])):
                yield fixture, move


def check(item):
    fixture, cell = item
    case = fixture["case"]
    board, side = position(fixture["prefix"])
    move = parse(cell)
    if not board.is_valid_move(move):
        raise ValueError(cell)
    after = board.place_stone(move, side)
    opponent = side.opponent()
    status, best = reference(after, opponent, root=True)
    evidence = []
    if status == "DISPROVED":
        candidates = quiet(after, opponent)
        replies = candidates[:3]
        replies.extend(m for m in map(parse, HITS.get(case, ())) if m in candidates)
        # A forced block can be low-ranked or itself make a threat.
        block = _find_winning_move(after, side)
        if block is not None:
            replies.append(block)
        for reply in dict.fromkeys(replies):
            evidence.append(verify(after, opponent, reply))
    return {"case": case, "move": cell, "status": status, "attack": str(best) if best else None, "evidence": evidence}


def main():
    emit(
        python=sys.version,
        platform=platform.platform(),
        revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        settings={t: configuration(t, 120000)[1] for t in (1, 4)},
    )
    cases = list(sample())
    focus = next(row for row in cases if row["case"] == FOCUS)
    board, side = position(focus["prefix"])
    for threads in (1, 4):
        for mode in "AB":
            emit(warmup=threads, **trial(board, side, threads, mode, explain=True))
    for index, row in enumerate(cases):
        board, side = position(row["prefix"])
        threads = int(row["case"][0])
        for mode in "AB" if index % 2 == 0 else "BA":
            emit(case=row["case"], **trial(board, side, threads, mode))


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    elif len(sys.argv) == 3 and sys.argv[1] == "check":
        batch(check, selected(records(sys.argv[2])))
    else:
        raise SystemExit("Pass no arguments to measure, or check FILE to verify the decisions.")
