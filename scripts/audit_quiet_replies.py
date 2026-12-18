"""Offline measurements for #78. Run from the repository root."""

import json
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gomoku.board import Board
from gomoku.models import Stone
from gomoku.rules import check_winner
from gomoku_brain.alphabeta_ordering import _scored_moves
from gomoku_brain.candidates import get_candidate_moves
from gomoku_brain.pns import pns_threat_status
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_detect import _find_four_threats, _find_three_threats, _find_winning_move

from scripts.diagnose_lost_wins import parse
from scripts.diagnose_missed_wins import decide, emit

PATHS = ("vcf_aware_search", "vct_aware_search")
CONTROL = "H8 G7 I9 G6 H9"


def position(prefix):
    board, side = Board(size=15), Stone.BLACK
    for cell in prefix.split():
        move = parse(cell)
        if not board.is_valid_move(move):
            raise ValueError(cell)
        board = board.place_stone(move, side)
        if check_winner(board, move):
            raise ValueError(prefix)
        side = side.opponent()
    return board, side


def sample():
    for line in Path(__file__).with_name("quiet_sample.txt").read_text().splitlines():
        case, path, history = line.split("|")
        prefix, played = history.rsplit(" ", 1)
        yield {"case": case, "path": path, "prefix": prefix, "played": played}


def replay(row):
    board, side = position(row["prefix"])
    threads = int(row["case"][0])
    return dict(**row, current=decide(board, side, threads, 120000, True))


def run_replay():
    for t in (1, 4):
        emit(control=t, decision=decide(*position(CONTROL), t, 120000, True))
    with ThreadPoolExecutor(4) as pool:
        for record in pool.map(replay, sample()):
            emit(**record)


def probe(board, attacker, nodes=200000, seconds=15, *, root=False):
    status, best = pns_threat_status(board, attacker, nodes, seconds, check_root_counterattacks=root)
    return status.name, best


def ranked(board, side):
    state = SearchState.from_board(board, side)
    return [move for _, move in _scored_moves(state, get_candidate_moves(state), side)]


def quiet(board, attacker):
    forcing = {m for m, _ in _find_four_threats(board, attacker)}
    forcing.update(m for m, _ in _find_three_threats(board, attacker))
    return [m for m in ranked(board, attacker) if m not in forcing]


def screen(board, defender, cell):
    move = parse(cell)
    if not board.is_valid_move(move):
        raise ValueError(cell)
    after = board.place_stone(move, defender)
    if check_winner(after, move) or after.is_full():
        raise ValueError("Expected a nonterminal breaker")
    attacker = defender.opponent()
    start = time.monotonic()
    replies = quiet(after, attacker)
    quick = []
    for reply in replies[:3]:
        status, _ = probe(after.place_stone(reply, attacker), attacker, 2000, 0.05)
        quick.append((str(reply), status))
    cost = time.monotonic() - start
    before, _ = probe(after, attacker, root=True)
    return {"move": cell, "before": before, "quick": quick, "seconds": cost, "count": len(replies)}


def screen_row(row):
    decision = row["current"]
    if decision["path"] not in PATHS:
        return {"case": row["case"], "skipped": decision["path"]}
    return dict(case=row["case"], **screen(*position(row["prefix"]), decision["move"]))


def records(path):
    with Path(path).open() as source:
        return [r for line in source if "case" in (r := json.loads(line))]


def batch(fn, items):
    with ThreadPoolExecutor(4) as pool:
        for record in pool.map(fn, items):
            emit(**record)


def controls():
    board, side = position(CONTROL)
    for cell in ("G4", "G5", "H7", "I7", "G9", "J9", "H10", "H11"):
        after = board.place_stone(parse(cell), side)
        emit(control=cell, plain=probe(after, side.opponent())[0], **screen(board, side, cell))


def verify(after, attacker, reply):
    """Require a proof after every legal answer, including distant cells."""
    if not after.is_valid_move(reply):
        raise ValueError(reply)
    board = after.place_stone(reply, attacker)
    if check_winner(board, reply):
        raise ValueError("A winning move is not a quiet setup")
    if board.is_full():
        return {"reply": str(reply), "result": "DRAW", "checked": 0}
    defender = attacker.opponent()
    win = _find_winning_move(board, defender)
    if win is not None:
        return {"reply": str(reply), "result": "FIVE", "answer": str(win), "checked": 1}
    status, best = probe(board, attacker)
    if status != "PROVED":
        return {"reply": str(reply), "result": status, "checked": 0}
    moves = list(dict.fromkeys([best, *ranked(board, defender), *board.get_valid_moves()]))
    for n, move in enumerate(moves, 1):
        next_board = board.place_stone(move, defender)
        verdict = "FIVE" if check_winner(next_board, move) else probe(next_board, attacker, root=True)[0]
        if verdict != "PROVED":
            return {"reply": str(reply), "result": verdict, "answer": str(move), "checked": n}
    return {"reply": str(reply), "result": "PROVED", "checked": len(moves)}


def verify_row(row):
    board, side = position(row["prefix"])
    move = parse(row["move"])
    if not board.is_valid_move(move):
        raise ValueError(move)
    after = board.place_stone(move, side)
    start = time.monotonic()
    evidence = [verify(after, side.opponent(), parse(cell)) for cell, _ in row["quick"]]
    return {"case": row["case"], "evidence": evidence, "seconds": time.monotonic() - start}


def verify_sample(path):
    prefixes = {r["case"]: r["prefix"] for r in sample()}
    batch(
        verify_row,
        [dict(**row, prefix=prefixes[row["case"]]) for row in records(path) if row.get("before") == "DISPROVED"],
    )


def control_reply(pair):
    cell, reply = pair
    board, side = position(CONTROL)
    after = board.place_stone(parse(cell), side)
    moves = quiet(after, side.opponent())
    rank = moves.index(parse(reply)) + 1 if parse(reply) in moves else None
    return dict(case=cell, rank=rank, **verify(after, side.opponent(), parse(reply)))


def alternatives(case):
    row = next(row for row in sample() if row["case"] == case)
    board, side = position(row["prefix"])

    def check(move):
        after = board.place_stone(move, side)
        status, best = probe(after, side.opponent(), root=True)
        return {"cell": str(move), "status": status, "attack": str(best)}

    batch(check, ranked(board, side))


def inspect_move(case, cell):
    row = next(row for row in sample() if row["case"] == case)
    board, side = position(row["prefix"])
    result = screen(board, side, cell)
    emit(**result)
    after = board.place_stone(parse(cell), side)
    if result["before"] == "DISPROVED":
        for reply in quiet(after, side.opponent()):
            test = verify(after, side.opponent(), reply)
            emit(**test)
            if test["result"] == "PROVED":
                break


def outcome(evidence):
    results = {e["result"] for e in evidence}
    if "PROVED" in results:
        return "quiet"
    if "UNKNOWN" in results or not evidence:
        return "unresolved"
    return "no_hit_in_shortlist"


def report(replay_file, screen_file, verify_file):
    rows = records(replay_file)
    screens = records(screen_file)
    checks = records(verify_file)
    ids = [row["case"] for row in sample()]
    if ids != [row["case"] for row in rows] or ids != [row["case"] for row in screens]:
        raise ValueError("Expected complete replay and screen in fixture order")
    expected = [r["case"] for r in screens if r.get("before") == "DISPROVED"]
    if expected != [r["case"] for r in checks]:
        raise ValueError("Incomplete or mismatched verification")
    evidence = {r["case"]: r["evidence"] for r in checks}
    counts = Counter()
    for row, screen in zip(rows, screens, strict=True):
        current = row["current"]
        path = current["path"]
        if path not in PATHS:
            if screen.get("skipped") != path:
                raise ValueError(row["case"])
            counts[path, "skipped"] += 1
            continue
        if screen["move"] != current["move"]:
            raise ValueError(row["case"])
        result = screen["before"]
        if result == "DISPROVED":
            tests = evidence[row["case"]]
            if [r["reply"] for r in tests] != [cell for cell, _ in screen["quick"]]:
                raise ValueError(row["case"])
            result = outcome(tests)
        counts[path, result] += 1
    for (path, result), count in sorted(counts.items()):
        emit(path=path, result=result, count=count)


def main(args):
    match args:
        case ["replay"]:
            run_replay()
        case ["screen", path]:
            batch(screen_row, records(path))
        case ["verify", path]:
            verify_sample(path)
        case ["report", replay_file, screen_file, verify_file]:
            report(replay_file, screen_file, verify_file)
        case ["controls"]:
            controls()
            batch(
                control_reply,
                [
                    ("I7", "G8"),
                    ("J9", "G8"),
                    ("H7", "G8"),
                    ("H10", "G9"),
                    ("H11", "I8"),
                    ("H11", "G9"),
                    ("H11", "I10"),
                    ("G4", "G8"),
                    ("G5", "G8"),
                    ("G9", "G8"),
                ],
            )
        case ["alternatives", case]:
            alternatives(case)
        case ["inspect", case, cell]:
            inspect_move(case, cell)
        case _:
            raise SystemExit(
                "Use replay, screen FILE, verify FILE, report REPLAY SCREEN VERIFY, "
                "controls, alternatives ID or inspect ID MOVE"
            )


if __name__ == "__main__":
    main(sys.argv[1:])
