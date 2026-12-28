# Development

Checks, CI and releases.  How work is organized is in [AGENTS.md](../AGENTS.md).

## Checks

```bash
# Sync all packages
uv sync

# Run tests
uv run pytest

# Lint and format (both enforced in CI: `ruff check` and `ruff format --check`)
uv run ruff check --fix .
uv run ruff format .

# Type check (also in CI): the interfaces in gomoku.interfaces are enforced here
uv run pyright
```

## Threat review in CI

[Blunder review](../.github/workflows/review.yml) runs two independent jobs for
engine, API, CLI, configuration and review workflow changes. Each plays
three colour-swapped pairs (seed 1) by default. To reproduce from the
repository root, use committed revisions and replace the base as needed.

```bash
uv run python -m gomoku_cli.review_ci --base origin/master --profile cli --jobs 2
uv run python -m gomoku_cli.review_ci --base origin/master --profile api --jobs 2
```

The CLI profile keeps the shipped whole-move limit of zero. The API profile
checks both workers against their own revision's FastAPI brain factory at
a 2 s cap, including PNS, fallback and one probe thread. Unsupported settings
fail the job. The worker watchdog is independent of the move deadline.
The jobs upload separate `review-cli` and `review-api` artifacts with settings,
game records, decision paths and timeout histories. See the
[Threat guide](../packages/gomoku-brain/docs/THREAT_BRAIN.md#timeout-diagnostics).

A relative FAIL stops that job. WARN is visible even if both arms share
the same number of bugs. Check the separate F1/F2 results even on PASS.
For #210 the deadline case is a strict expected failure. Reproduce it
unmasked on the affected revision and remove the marker with the fix.

```bash
uv run pytest -q --runxfail packages/gomoku-brain/tests/test_threat_budget.py -k test_f1_defence
```

**Rollout.** The checks are advisory. Before making them required, use a
stable aggregate check on every PR, including an explicit outcome for
unrelated paths, and verify that cancelled or failed jobs block it. A
path-filtered required workflow alone can leave unrelated PRs pending.
For strength-affecting changes, record both reviews before a long paired
match under the affected settings. Stop on FAIL and investigate WARN.
The current `match` label runs the legacy CLI review and 300-game match
(`--fail-if-weaker`), without enforcing API-profile evidence. A subsequent
ruleset decision should address that gap. The speed benchmark measures
latency and does not report emergency-move frequency. Keep that metric in
the review evidence until benchmark telemetry is extended.

## Resumable paired comparisons

Run **Strength match** manually. The default `legacy` mode uses `base` and
`games` as before. In paired modes, select a trusted workflow branch and
supply the full 40-character engine commit from master history as `base`.
Both sides use that revision and its TOML. The CLI, locked environment and
opening generator come from the selected workflow commit.

| Input | Meaning |
| --- | --- |
| `mode` | `alphabeta`, `threat`, `both`, or `smoke` |
| `paired_games` | Even games per brain, 2–300, default 4 |
| `batch` | 1–15 opening pairs per job, default 15, at most 100 jobs total |
| `threads_a`, `threads_b` | Override only probe_threads, 1–64, defaults 1 and 4 |
| `seed` | 0–4294967295, default 1 |
| `python` | 3.14.10t (default) or 3.14.10 with the engine JIT enabled |
| `resume` | Previous completed, failed or cancelled run ID, blank for a fresh run |

For example, the following smoke dispatch plays one pair per brain after
six review games per brain. FAIL blocks the comparison. WARN is recorded.

```bash
gh workflow run match.yml --ref master -f mode=smoke -f base=65c2bef590455d653326f2e93f0f650ede6b3715
```

Smoke uses four games per brain in one-pair batches. After the deliberate
pause, repeat the dispatch with `-f resume=RUN_ID` to play the second pair.
For a full comparison choose `both`, `paired_games=300` and `batch=15`.
Each of the 20 jobs runs one game at a time on standard Ubuntu runners,
up to four jobs in parallel. Both colours of each opening share a runner.
Runner variation can affect timed choices. Check public-repository billing
and runner availability before dispatching long comparisons.

**Recovery.** Use a fresh dispatch on the same ref and unchanged workflow
commit with identical comparison inputs and the latest source run ID.
Use this procedure instead of GitHub's rerun button. Keep the successful
plan artifact and completed batch artifacts for up to 14 days. The plan
includes the review evidence and any previously recovered games.
An interrupted job can lose its whole batch. If preparation failed, evidence
expired, or validation fails, start a fresh comparison. Never combine samples
from incompatible runs.

Inspect the aggregate job summary and download the `combined` artifact for
the full records. Partial runs report coverage only. Each brain uses the
original paired estimator across every global opening ID. Positive B−A Elo
favours B. For #189 the unrounded lower 95% bound must exceed −20 Elo.
The legacy weaker-engine test is a separate criterion. Smoke samples serve
only to verify the workflow.

## Security scan

Adding the `security-scan` label to a pull request scans its changes for
vulnerabilities with the
[Claude Security plugin](https://code.claude.com/docs/en/claude-security)
(`.github/workflows/claude-security.yml`; drafts included).  Pushes and
other labels start no scan, because each scan costs API credit: to scan the
latest commit again, remove the label and add it back.  The scan posts its
findings as a review on the pull request, often with a suggested fix, and
the check fails on a CRITICAL or HIGH finding.  Pull requests from forks
fail the check by design: the scan spends the repository's model credential
and can run the pull request's code.  A scan of the whole repository runs only on demand
(`.github/workflows/claude-security-scheduled.yml`):

```bash
gh workflow run claude-security-scheduled.yml
```

Its report is in the run summary.  The repository is public, so the reviews
and reports are public too: fix a CRITICAL or HIGH finding before merging
the pull request that reports it.  A clean scan is not proof that there are
no vulnerabilities.

## Known vulnerabilities

A daily run of the workflow
[Vulnerabilities](https://github.com/dominik-skorka/gomoku/actions/workflows/vulnerabilities.yml)
looks for known vulnerabilities in the packages of `uv.lock`, those for
development included, in the database [OSV](https://osv.dev/) and in the
advisories that the authors of the packages publish on GitHub.  It fails for
every one: take a newer version of the package.  `gomoku-deploy` looks at the published image, where only a serious
one with a fix counts, and
[says what to do](https://github.com/dominik-skorka/gomoku-deploy/blob/main/docs/DEPLOYMENT.md#when-the-daily-check-finds-a-vulnerability).

## Releases

[CHANGELOG.md](../CHANGELOG.md) says what changed in each version.  CI publishes a
version as a tag and a [GitHub Release](https://github.com/dominik-skorka/gomoku/releases)
when a pull request `chore(release): vX.Y.Z` is merged; no other pull request
may change the version.

CI also publishes the container image of every commit on `master`, once the
other jobs of `ci.yml` have passed, as `ghcr.io/dominik-skorka/gomoku-api:sha-<commit>`. A
release gives that same image its version as a second name.
