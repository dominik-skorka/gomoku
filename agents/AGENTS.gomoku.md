# Project: Gomoku (`dominik-skorka/gomoku`)

## P1. Repository

- Default branch: `master`. Do not rename it.
- Dominik's laptop: Ubuntu LTS, bash-compatible shell.
- uv-managed Python workspace (build backend: hatchling) with a web frontend. Follow the versions and configuration pinned in the repository; do not upgrade tooling or lockfiles only because newer releases exist.

| Path | Responsibility |
|---|---|
| `packages/gomoku/` | Core rules, board, interfaces and game engine |
| `packages/gomoku-brain/` | Search brains, evaluation, move generation, tactical solvers |
| `packages/gomoku-cli/` | CLI, match, benchmark and review tools |
| `packages/gomoku-fastapi/` | HTTP API |
| `web/` | Old copy of the frontend, kept until sub-issue 4 of #265; it is developed in `dominik-skorka/gomoku-web`. Do not change it, except `openapi/v1.json` and `src/api/schema.d.ts`, which are regenerated when the API changes (CI checks them) and then copied to `gomoku-web` |
| `compose.yaml`, `compose.dev.yaml`, `deploy/`, `docs/WEB_ARCHITECTURE.md` | Old copies, kept until sub-issue 4 of #265; they are developed in `dominik-skorka/gomoku-deploy` (the page's part of the document in `gomoku-web`). Do not change them |
| `docs/` | Architecture, threats, API and project documentation |

Before changes, read `README.md`, `docs/ARCHITECTURE.md`, applicable package docs, root `pyproject.toml`, `.python-version`, lockfiles and the relevant `.github/workflows/`.

### Releases

Skills: `prepare-release`, `publish-release`. The parent issue is dominik-skorka/gomoku-deploy#3; nothing can be published until `ci.yml` has a job `release`.

- Version: one for the whole workspace: `version` in the root `pyproject.toml` and in the four `packages/*/pyproject.toml`, and these packages in `uv.lock` (`uv lock`).
- First release: 0.6.0, because `gomoku-fastapi` already told 0.5.0 in saved games.
- The highest matching row decides. Before 1.0.0 an incompatible change raises MINOR; Dominik decides on 1.0.0.

| Raises | Changes |
|---|---|
| MINOR | New feature or setting; a brain plays differently with the same settings (its own kind in the changelog, "Engines play differently"); incompatible change of the API, the CLI, `gomoku.toml` or the recording format |
| PATCH | Fix, speed without a change of play, documentation that users read |

## P2. Engineering conventions

- Python baseline: 3.14t (free-threaded), compatible with plain 3.14. Use `uv`, the workspace lockfile, Ruff and Pyright with the existing settings.
- Preserve explicit interfaces and protocols (`BoardView`, `SearchBoard`, `Player`, `Evaluator`, `MoveGenerator`). Use `@typing.override` for overrides. Do not add `from __future__ import annotations` (banned by the Ruff configuration).
- Restore board state on search exit, including failure, cancellation and timeout. Treat concurrency and cache lifetime as explicit design concerns under free-threaded Python.
- Keep test oracles independent of production move generation, win detection and search.
- Data models: pydantic. Application settings and configuration: pydantic-settings.
- Logging and observability: prefer Pydantic Logfire with one shared setup, instrumented centrally at application entry points, over ad hoc `print` statements or separate logging configurations for diagnostics. User-facing CLI output is exempt.
- If a change introduces or reveals significant code duplication, point it out and propose a better solution; ask before taking that approach.
- Use the smallest coherent change that matches the existing architecture. No speculative abstractions, unrelated formatting or redundant helpers. ADRs state alternatives, consequences and validation.

### Tactical search correctness

- Check the exact solver's contract before changing heuristic policy. A threat-space disproof is not a game-theoretic loss or proof of safety; `UNKNOWN` is neither `PROVED` nor `DISPROVED`. Timeouts and exhausted budgets are not proofs.
- For a suspected bad move, provide a reproducible board or recording, side to move, selected move, configuration, seed and search budget; separate observation from hypothesis. Reproduce the defect on the current default branch before changing production logic; if it does not reproduce, document the negative result.
- When comparing with the independent oracle, align legal moves, side-to-move score perspective, terminal values and horizon semantics, and include all tied best moves. A restricted tactical solver need not find every win, but every claimed proof must be sound.

## P3. Checks

Run focused tests (e.g. `uv run pytest -q packages/gomoku-brain/tests/`), Ruff and Pyright during implementation. The required CI checks on the PR head are the full run (section 5). Use the commands below, for both interpreters, when CI cannot run or to reproduce a CI failure:

```bash
UV_PYTHON=3.14t uv sync --all-packages --frozen
UV_PYTHON=3.14t uv run ruff check .
UV_PYTHON=3.14t uv run ruff format --check .
UV_PYTHON=3.14t uv run pyright
UV_PYTHON=3.14t uv run pytest -q
```

Repeat with `UV_PYTHON=3.14`. Results on another Python version are not equivalent. If CI commands change, follow CI.

Web, API and containers (Node version from `web/package.json` and the Web workflow):

```bash
# Repository root
uv run python scripts/export_openapi.py --check

# web/
pnpm install --frozen-lockfile
pnpm run gen:api
git diff --exit-code -- src/api/schema.d.ts
pnpm run check
pnpm test
pnpm run build
pnpm exec playwright install --with-deps chromium
pnpm run test:e2e
```

Container builds use the existing Dockerfiles and workflow build contexts, including the example plug-in build. If Docker, browsers, system packages or network are unavailable, report `NOT RUN` and rely on the GitHub Actions checks; do not attempt unapproved privileged installation.

### Local tooling

- Node and pnpm are not installed on Dominik's laptop. Run web tooling in the Playwright Docker image whose tag matches `@playwright/test` in `web/package.json` (`mcr.microsoft.com/playwright:v<version>-noble`), using the pnpm version from `packageManager`. Verify the exact command before recording it as evidence.
- The web e2e tests already run in the required `web` check, in CI on the PR and after merge on `master`; a local rerun is not required when that check passed on the relevant revision.

### CI map

| Workflow | Trigger | Runs |
|---|---|---|
| `ci.yml` | PR, push to `master`, manual | `test (3.14t)`, `test (3.14)`; `bench` job only on manual runs |
| `web.yml` | PR, push to `master`, manual | `web (lint, types, tests, build)` including e2e, `OpenAPI document is current`, `container images build` |
| `perf.yml`, `review.yml` | PR touching engine, match, bench or review code (see `paths` in each file), manual | Speed benchmark, blunder review |
| `match.yml` | `match` label on a PR, manual | Strength match (up to 300 min) |
| `claude-security.yml` | `security-scan` label on a PR | Security scan of the PR (cost-bearing, needs approval) |
| `claude-security-scheduled.yml` | manual only (no schedule despite the name) | Whole-repository security scan, up to 360 min (cost-bearing, needs approval) |
| `labeler.yml` | PR opened or updated | `area:*` labels |

Adding any label to a PR can cancel a running strength match (#119); avoid relabelling while `match` runs.

Required checks: read them from the live ruleset (`gh api repos/{owner}/{repo}/rulesets`) and `.github/workflows/`; verify them for the exact accepted PR head and for the merge commit. A skipped optional benchmark is not a passing benchmark. The security scans are opt-in (`security-scan` label or manual dispatch) and need approval.

## P4. Benchmarks and engine strength

- Use `gomoku bench`, `gomoku match` and `gomoku review` and the related workflows; read current CLI help and the issue first.
- Pin baseline commit, configuration, seeds, paired openings, environment, interpreter and concurrency. Measure correctness and performance separately.
- Report Elo with confidence interval, latency (median and p95), tactical outcomes and sample size. Do not claim improvement from a statistically inconclusive result.
- Use the thresholds accepted in the issue or plan; thresholds in a draft are proposals, not results. Do not start unusually expensive runs without approval.

## P5. Engine review checklist (in addition to section 6)

- A claimed tactical proof that fails against a legal reply, or a scoped disproof or timeout used as proof of safety.
- Mandatory defensive moves pruned by an unproven heuristic; board or hash state left modified after an exception or timeout.
- Weakened regression assertions, reduced samples, or an oracle reusing the production logic it verifies.
- Incompatible terminal, horizon or score semantics in reference comparisons.
- Performance or strength claims without reproducible, comparable evidence.
