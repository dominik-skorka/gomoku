#!/usr/bin/env bash
# Checks that the compiled Numba kernels of an API image fit every CPU, and
# that the first moves of a new server compile nothing.
#
#   scripts/check_image_kernels.sh IMAGE
set -euo pipefail

image=${1:?usage: scripts/check_image_kernels.sh IMAGE}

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

container=$(docker run --detach --publish 127.0.0.1::8000 "$image")
trap 'docker rm --force "$container" >/dev/null' EXIT
address=$(docker port "$container" 8000/tcp)
curl --silent --show-error --fail --output /dev/null --max-time 5 --retry 30 --retry-delay 1 --retry-all-errors \
  "http://$address/healthz"

# The position on which the Dockerfile runs the brains.
e="0,0,0,0,0,0,0,0,0,0,0,0,0,0,0"
grid="[[$e],[$e],[$e],[$e],[$e],
  [0,0,0,0,0,2,0,0,0,0,0,0,0,0,0],
  [0,0,0,0,0,0,1,0,2,2,0,0,0,0,0],
  [0,0,0,0,0,0,0,1,2,0,0,0,0,0,0],
  [0,0,0,0,0,0,0,1,2,0,0,0,0,0,0],
  [0,0,0,0,0,0,1,0,0,1,0,0,0,0,0],
  [$e],[$e],[$e],[$e],[$e]]"
for brain in threat alphabeta mcts; do
  overrides="{}"
  if [[ $brain == mcts ]]; then overrides='{"iterations":200}'; fi
  seconds=$(curl --silent --show-error --fail --output /dev/null --max-time 60 --write-out '%{time_total}' \
    --json "{\"board\":{\"size\":15,\"grid\":$grid},\"side_to_move\":1,\"brain\":\"$brain\",\"brain_overrides\":$overrides}" \
    "http://$address/v1/move")
  echo "first move of $brain: $seconds s"
done

# Numba writes what it compiles next to the sources.
compiled=$(docker diff "$container" | grep -E '\.nb[ic]$' || true)
if [[ -n $compiled ]]; then
  echo "FAILED: the server compiled kernels that the image should have:" >&2
  echo "$compiled" >&2
  exit 1
fi
echo "ok    the kernels of $image fit every CPU, and the first moves compiled nothing"
