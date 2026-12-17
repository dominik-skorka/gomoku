"""Worker process for ``gomoku match`` and ``gomoku review``: one brain over JSON lines.

Run by :mod:`gomoku_cli.match` with ``PYTHONPATH`` pointing at the source
tree of the revision under test, so every import below resolves to that
revision's code.  Protocol, one JSON object per line:

* start-up: the worker prints ``{"ready": true, "brain": NAME}``, or
  ``{"error": MESSAGE}`` and exits when ``--overrides`` (brain settings
  as JSON, see :mod:`gomoku_cli.brain_spec`) name an unknown setting or
  an invalid value
* ``{"moves": [[row, col], ...]}`` asks for a move; optional keys
  ``"overrides"`` (settings merged into the brain's own, nested tables
  included) and ``"diagnostics": true`` (also return ``"path"``, the
  brain's decision path).  Reply: ``{"move": [row, col], "ms": ...}``.
* ``{"op": "settings"}`` returns ``{"type": TYPE, "settings": {...}}``.
* ``{"op": "profile", "positions": [[[r, c], ...], ...], "top": N}`` runs
  the brain on each position under cProfile and returns ``{"text": ...}``,
  the top *N* functions by self time.
* ``{"op": "status", "moves": [...], "nodes": N, "time_s": T}`` runs a
  threat-space proof-number search for the side to move (or for
  ``"stone"``, 1 = black, 2 = white, when given; with ``"space": "brain"``
  in the brain's own threat space, if it has one) and returns
  ``{"status": "PROVED"|"DISPROVED"|"UNKNOWN", "move": [r, c] | null}``.

  Defence validation requests set ``check_root_counterattacks`` to true.
  Only a solver that ran this check returns ``root_checked: true``.

A request that fails gets ``{"error": MESSAGE}`` and the worker
carries on.  An empty line ends the session.  Everything a brain or its logging
prints goes to stderr, so stdout carries only the protocol.
"""

import argparse
import inspect
import json
import os
import sys
import time
from typing import Any


def merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Return *base* with *overrides* applied; nested tables merge key by key."""
    merged = dict(base)
    for key, value in overrides.items():
        if isinstance(value, dict):
            current = merged.get(key)
            merged[key] = merge(current if isinstance(current, dict) else {}, value)
        else:
            merged[key] = value
    return merged


def _runtime(expected: str, settings: dict) -> dict:
    """Check the build separately from the live GIL state after warm-up."""
    import sysconfig

    from gomoku_brain.evaluate import _should_use_jit

    free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
    version = ".".join(map(str, sys.version_info[:3])) + ("t" if free_threaded else "")
    gil = sys._is_gil_enabled()
    if version != expected or gil == free_threaded or not _should_use_jit():
        raise ValueError(f"Expected {expected} with matching GIL mode and JIT, got {version}, GIL={gil}")
    return {
        "python": version,
        "build": sys.version,
        "gil": gil,
        "jit": True,
        "cpu": os.cpu_count(),
        "affinity": sorted(os.sched_getaffinity(0)),
        "settings": settings,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--brain", required=True)
    parser.add_argument("--size", type=int, default=15)
    parser.add_argument("--overrides", default="{}", help="brain settings to change, as a JSON object")
    args = parser.parse_args()

    # Keep the protocol on the real stdout and send everything else a
    # brain or its logging might print to stderr.
    pipe = os.fdopen(os.dup(sys.stdout.fileno()), "w", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr

    from gomoku.board import Board
    from gomoku.models import Move, Stone
    from gomoku.settings import GomokuSettings
    from gomoku_brain import BRAINS

    from gomoku_cli.brain_spec import resolve_session_brain

    try:
        brain_type, base_settings = resolve_session_brain(args.brain, json.loads(args.overrides), GomokuSettings())
    except ValueError as exc:
        pipe.write(json.dumps({"error": f"{type(exc).__name__}: {exc}"}) + "\n")
        return
    brains: dict[str, Any] = {}

    def brain_for(overrides: dict[str, Any]) -> Any:
        key = json.dumps(overrides, sort_keys=True)
        if key not in brains:
            spec = BRAINS[brain_type]
            settings = spec.settings_cls(**merge(base_settings, overrides)).model_dump()
            brains[key] = spec.brain_cls(**settings)
        return brains[key]

    def position(moves: list[list[int]]) -> tuple[Board, Stone]:
        board = Board(size=args.size)
        stone = Stone.BLACK
        for row, col in moves:
            board = board.place_stone(Move(row=row, col=col), stone)
            stone = stone.opponent()
        return board, stone

    def think(request: dict[str, Any]) -> dict[str, Any]:
        brain = brain_for(request.get("overrides") or {})
        board, stone = position(request["moves"])
        diag = _start_diagnostics(stone) if request.get("diagnostics") else None
        started = time.perf_counter()
        try:
            move = brain.get_move(board, stone)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if diag is not None:
                _stop_diagnostics()
        reply: dict[str, Any] = {"move": [move.row, move.col], "ms": elapsed_ms}
        if diag is not None:
            reply["path"] = diag.decision_path or None
        return reply

    def status(request: dict[str, Any]) -> dict[str, Any]:
        validate = request.get("check_root_counterattacks", False)
        unsupported = {"status": "UNKNOWN", "move": None, "root_checked": False}
        board, stone = position(request["moves"])
        if request.get("stone") is not None:  # ask about the side *not* to move
            stone = Stone(request["stone"])
        nodes, time_s = int(request.get("nodes", 200_000)), float(request.get("time_s", 30.0))
        try:
            from gomoku_brain.pns import pns_threat_status
        except ImportError:  # revisions before PNSStatus: a miss is only "unknown"
            if validate:
                return unsupported
            from gomoku_brain.pns import pns_threat_search

            found = pns_threat_search(board, stone, max_nodes=nodes, max_time_s=time_s)
            name = "PROVED" if found is not None else "UNKNOWN"
        else:
            # "space": "brain" judges with the brain's own threat space
            # (threat brains that have one), so a brain configured to see
            # more threats is not judged by a search that sees fewer.
            space = getattr(brain_for({}), "own_space", None) if request.get("space") == "brain" else None
            options: dict[str, Any] = {}
            if space is not None:
                options["space"] = space
            if validate:
                if "check_root_counterattacks" not in inspect.signature(pns_threat_status).parameters:
                    return unsupported
                options["check_root_counterattacks"] = True
            state, found = pns_threat_status(board, stone, max_nodes=nodes, max_time_s=time_s, **options)
            name = state.name
        result: dict[str, Any] = {"status": name, "move": None if found is None else [found.row, found.col]}
        if validate:
            result["root_checked"] = True
        return result

    def profile(request: dict[str, Any]) -> dict[str, Any]:
        import cProfile
        import io
        import pstats

        brain = brain_for(request.get("overrides") or {})
        prof = cProfile.Profile()
        for moves in request["positions"]:
            board, stone = position(moves)
            prof.enable()
            brain.get_move(board, stone)
            prof.disable()
        out = io.StringIO()
        stats = pstats.Stats(prof, stream=out).strip_dirs()
        stats.sort_stats(request.get("sort", "tottime")).print_stats(int(request.get("top", 30)))
        return {"text": out.getvalue()}

    # Warm up (JIT compilation, lazy imports) so think times exclude it.
    centre = args.size // 2
    warm = [[centre, centre], [centre, centre + 1], [centre + 1, centre], [centre - 1, centre + 1]]
    warm += [[centre + 1, centre + 1], [centre - 1, centre]]
    brain_for({}).get_move(*position(warm))

    ready: dict[str, Any] = {"ready": True, "brain": args.brain}
    if expected := os.environ.get("GOMOKU_MATCH_PYTHON"):
        try:
            ready["runtime"] = _runtime(expected, base_settings)
        except ValueError as exc:
            pipe.write(json.dumps({"error": str(exc)}) + "\n")
            return
    pipe.write(json.dumps(ready) + "\n")

    for line in sys.stdin:
        line = line.strip()
        if not line:
            break
        try:
            request = json.loads(line)
            op = request.get("op", "move")
            if op == "move":
                reply = think(request)
            elif op == "settings":
                reply = {"type": brain_type, "settings": base_settings}
            elif op == "status":
                reply = status(request)
            elif op == "profile":
                reply = profile(request)
            else:
                reply = {"error": f"unknown op {op!r}"}
        except Exception as exc:  # a bad request must not take the engine down
            reply = {"error": f"{type(exc).__name__}: {exc}"}
        pipe.write(json.dumps(reply) + "\n")


def _start_diagnostics(stone: Any) -> Any:
    """Activate per-move diagnostics if this revision has them."""
    try:
        from gomoku.diagnostics import MoveDiagnostics, set_move_diagnostics
    except ImportError:
        return None
    diag = MoveDiagnostics(move_number=1, stone=stone)
    set_move_diagnostics(diag)
    return diag


def _stop_diagnostics() -> None:
    from gomoku.diagnostics import set_move_diagnostics

    set_move_diagnostics(None)


if __name__ == "__main__":
    main()
