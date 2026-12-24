#!/usr/bin/env bash
# Checks that an API image tells its clients which engine and commit it is.
#
#   scripts/check_image_revision.sh IMAGE ENGINE REVISION
#
# ENGINE is gomoku or gomoku-rs.
set -euo pipefail

usage="usage: scripts/check_image_revision.sh IMAGE ENGINE REVISION"
image=${1:?$usage} engine=${2:?$usage} revision=${3:?$usage}

container=$(docker run --detach --publish 127.0.0.1::8000 "$image")
trap 'docker rm --force "$container" >/dev/null' EXIT
address=$(docker port "$container" 8000/tcp)

reply=$(curl --silent --show-error --fail --max-time 5 --retry 30 --retry-delay 1 --retry-all-errors \
  "http://$address/v1/brains/threat/settings")
for expected in "\"name\":\"$engine\"" "\"revision\":\"$revision\""; do
  if [[ $reply != *"$expected"* ]]; then
    echo "FAILED: expected $expected in $reply" >&2
    exit 1
  fi
done
echo "ok    $image is $engine at $revision"
