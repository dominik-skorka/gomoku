"""Run one isolated Threat review profile for CI from the repository root."""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from gomoku_cli import match, review

# Import the API from the engine's own archive, never the other arm's checkout.
_API = """
import json
from pathlib import Path
import gomoku_fastapi.deps as deps
from gomoku.settings import GomokuSettings
if not Path(deps.__file__).resolve().is_relative_to(Path.cwd()):
    raise RuntimeError("API missing from this revision")
settings = GomokuSettings(api={"max_time_limit_s": 2})
brain = deps.build_brain("threat", {"probe_threads": 1}, settings)
print(json.dumps(brain.settings.model_dump(mode="json")))
"""


def api_settings(source: Path) -> dict[str, Any]:
    paths = os.pathsep.join(str(p) for p in (source / "packages").glob("*/src"))
    env = dict(os.environ, PYTHONPATH=paths, GOMOKU_CONFIG=str(source / "gomoku.toml"))
    return json.loads(subprocess.check_output([sys.executable, "-P", "-c", _API], cwd=source, env=env))


def profile_spec(profile: str, rev: str) -> match.EngineSpec:
    if profile == "cli":
        return match.EngineSpec("threat", rev=rev)
    if profile != "api":
        raise ValueError(f"Unknown profile {profile}")
    return match.EngineSpec(
        "threat",
        rev=rev,
        overrides={"time_limit_s": 2.0, "pns_time_s": 2.0, "fallback": {"time_limit_s": 2.0}, "probe_threads": 1},
    )


def preflight(spec: match.EngineSpec) -> dict[str, Any]:
    source = match.resolve_source(spec, Path.cwd())
    if source is None or not (source / "gomoku.toml").is_file():
        raise ValueError("Missing engine configuration")
    engine = match.Engine(spec, source, 15, 600)
    try:
        actual = engine.query({"op": "settings"})["settings"]
    finally:
        engine.close()
    if spec.overrides:
        if actual != api_settings(source) or actual.get("time_limit_s") != 2:
            raise ValueError(f"{spec.label}: worker settings differ from the 2 s API profile")
    elif actual.get("time_limit_s") != 0:
        raise ValueError(f"{spec.label}: expected unlimited CLI move budget")
    return actual


def diagnostics(games: list[review.GameReview]) -> dict[str, Any]:
    paths: dict[str, Counter[str]] = {"a": Counter(), "b": Counter()}
    timeouts: dict[str, list[dict[str, Any]]] = {"a": [], "b": []}
    affected: Counter[str] = Counter()
    for game in games:
        record = game.record
        if not record.paths or len(record.paths) != len(record.moves) - 7:
            raise ValueError(f"Missing decision paths in game {game.index}")
        seen = set()
        for i, path in enumerate(record.paths):
            if not path:
                raise ValueError(f"Missing decision path in game {game.index} at ply {i + 8}")
            side = "b" if (i % 2 == 0) == record.a_is_black else "a"
            paths[side][path] += 1
            if path in {"threat_timeout", "threat_fallback_timeout"}:
                seen.add(side)
                times = record.a_ms if side == "a" else record.b_ms
                timeouts[side].append(
                    {
                        "game": game.index + 1,
                        "ply": i + 8,
                        "ms": times[i // 2],
                        "move": record.moves[i + 7],
                        "history": record.moves[: i + 7],
                    }
                )
        affected.update(seen)
    return {
        side: {
            "moves": counts.total(),
            "paths": counts,
            "affected_games": affected[side],
            "timeout_count": len(timeouts[side]),
            "timeouts": sorted(timeouts[side], key=lambda t: -t["ms"]),
        }
        for side, counts in paths.items()
    }


def report(a: match.EngineSpec, b: match.EngineSpec, games: list[review.GameReview], out: Path) -> int:
    totals = review.tally(games)
    status, reason = review.verdict(totals)
    review.save_review(out / "review.json", a, b, games)
    data = diagnostics(games)
    (out / "diagnostics.json").write_text(json.dumps(data, indent=2))
    print(review.format_report(a, b, games, boards=False))
    for side, row in data.items():
        print(
            f"{side.upper()} Threat emergencies {row['timeout_count']}/{row['moves']} moves, "
            f"{row['affected_games']}/{len(games)} games. Paths {dict(row['paths'])}"
        )
        if row["timeouts"]:
            print("Longest timeout", row["timeouts"][0])
    if status == "WARN":
        print(f"::warning::{reason}")
    return int(status == "FAIL")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["cli", "api"], required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--games", type=int, default=6)
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    if args.games < 2 or args.games % 2 or args.jobs < 1:
        parser.error("Use an even positive game count and at least one job")
    out = Path("review-" + args.profile)
    out.mkdir(exist_ok=True)

    def pinned(ref: str) -> match.EngineSpec:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"], text=True
        ).strip()
        return profile_spec(args.profile, sha)

    a, b = pinned(args.base), pinned(args.head)
    print(f"Profile {args.profile}, seed 1, {args.games} games, {args.jobs} jobs, A {a.label}, B {b.label}")
    settings = {
        "profile": args.profile,
        "seed": 1,
        "jobs": args.jobs,
        "games": args.games,
        "base": a.rev,
        "head": b.rev,
        "a": preflight(a),
        "b": preflight(b),
    }
    (out / "settings.json").write_text(json.dumps(settings, indent=2))
    games = review.run_review(a, b, games=args.games, seed=1, jobs=args.jobs, opening_stones=7)
    return report(a, b, games, out)


if __name__ == "__main__":
    sys.exit(main())
