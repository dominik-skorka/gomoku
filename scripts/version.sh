#!/usr/bin/env bash
# Prints the version of this checkout, which all packages of the workspace
# share, and fails if one of them or uv.lock has another one.  CI compares it
# with the target branch and with the title of a release
# (actions/component-release in gomoku-deploy).
set -euo pipefail
cd "$(dirname "$0")/.."

declared() { sed -n '/^\[project\]$/,/^\[/s/^version = "\(.*\)"$/\1/p' "$1"; }

version=$(declared pyproject.toml)
[ -n "$version" ] || { echo "pyproject.toml has no version in [project]" >&2; exit 1; }

for file in packages/*/pyproject.toml; do
    found=$(declared "$file")
    [ "$found" = "$version" ] || { echo "pyproject.toml says $version, $file says $found" >&2; exit 1; }
done

# uv.lock writes a pre-release the way of PEP 440: 0.6.0-beta.1 is 0.6.0b1.
normal=${version/-beta./b}
normal=${normal/-rc./rc}
# Packages of this workspace are the ones from a local path.
locked=$(awk -v RS= '/^\[\[package\]\]/ && /\nsource = \{ (editable|virtual) = / { match($0, /\nversion = "[^"]*"/); print substr($0, RSTART + 12, RLENGTH - 13) }' uv.lock | sort -u)
[ "$locked" = "$normal" ] || { echo "pyproject.toml says $version, uv.lock says ${locked//$'\n'/ and }" >&2; exit 1; }

echo "$version"
