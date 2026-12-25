#!/usr/bin/env bash
# Checks that the compiled Numba kernels of an API image fit every CPU, and
# that a new server compiles nothing for its moves.
#
#   scripts/check_image_kernels.sh IMAGE
set -euo pipefail

image=${1:?usage: scripts/check_image_kernels.sh IMAGE}
positions=$(dirname "$0")/../packages/gomoku-cli/src/gomoku_cli/bench_positions.json

# A build and a server on the same machine would agree on its CPU too, so look
# at the CPU that Numba compiles for: its name, and no features beyond it.
target=$(docker run --rm "$image" python -c '
from numba.core.registry import cpu_target
_triple, name, features = cpu_target.target_context.codegen().magic_tuple()
print(f"{name}[{features}]")')
if [[ $target != "generic[]" ]]; then
  echo "FAILED: kernels are compiled for $target, expected generic[]" >&2
  exit 1
fi

container=$(docker run --detach \
  --env GOMOKU_API__RATE_LIMIT_DEFAULT= --env GOMOKU_API__RATE_LIMIT_COMPUTE= "$image")
trap 'docker rm --force "$container" >/dev/null' EXIT

# The opening and every fourth position of `gomoku bench`, asked as the page asks.
docker exec --interactive "$container" python -c '
import json, sys, time, urllib.request

SERVER = "http://127.0.0.1:8000"
for attempt in range(60):
    try:
        urllib.request.urlopen(f"{SERVER}/healthz", timeout=5).close()
        break
    except OSError:
        time.sleep(0.5)
else:
    sys.exit("FAILED: the server does not start")

data = json.load(sys.stdin)
opening = [[], [(7, 7)], [(7, 7), (7, 8), (8, 8)]]
positions = opening + [position["moves"] for position in data["positions"][::4]]
for name, overrides in (("threat", {}), ("alphabeta", {}), ("mcts", {"iterations": 200})):
    seconds = []
    for moves in positions:
        grid = [[0] * data["size"] for _ in range(data["size"])]
        for ply, (row, col) in enumerate(moves):
            grid[row][col] = 1 + ply % 2
        body = {
            "board": {"size": data["size"], "grid": grid},
            "side_to_move": 1 + len(moves) % 2,
            "brain": name,
            "brain_overrides": overrides,
        }
        request = urllib.request.Request(
            f"{SERVER}/v1/move", json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        start = time.perf_counter()
        urllib.request.urlopen(request, timeout=60).close()
        seconds.append(time.perf_counter() - start)
    print(f"{name}: first move {seconds[0]:.2f} s, {len(seconds)} moves {sum(seconds):.1f} s")
' <"$positions"

# Numba writes what it compiles next to the sources.
changes=$(docker diff "$container")
compiled=$(grep -E '\.nb[ic]$' <<<"$changes" || true)
if [[ -n $compiled ]]; then
  echo "FAILED: the server compiled kernels that the image should have:" >&2
  echo "$compiled" >&2
  exit 1
fi
echo "ok    the kernels of $image fit every CPU, and the server compiled nothing"
