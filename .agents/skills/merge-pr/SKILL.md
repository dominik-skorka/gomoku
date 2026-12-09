---
name: merge-pr
description: Squash merge a PR that Dominik accepted at a specific head revision, then verify the default branch after merge (AGENTS.md sections 4, 5, 7). Use only after Dominik's explicit acceptance of the PR.
---

# Merge PR (role: Integrator)

> Generated from Dominik's shared sources by `build-agents-md.sh`; do not edit in the repository (see the AGENTS.md header).

Rules: AGENTS.md sections 2 (gate 3), 4, 5, 7.

## Preconditions (all required; otherwise stop and report)

- Dominik explicitly accepted this PR at the current head SHA. Acceptance of an earlier head does not count.
- All required checks passed on that head; the branch is up to date with the target.
- Independent review done; correctness findings resolved.
- No unresolved blocking items in the PR or issue.

## Steps

1. If the PR is still a draft, stop: `verify-change` marks it ready after the review.
2. Squash merge with the PR title as commit title, pinned to the accepted head SHA (e.g. `gh pr merge N --squash --match-head-commit <sha>`, or `PUT /repos/{owner}/{repo}/pulls/{n}/merge` with `merge_method=squash` and `sha`).
3. Confirm the merge commit, the closed issue (when `Closes #N` applies) and the deleted task branch.
4. Wait for all required checks on the merge commit on the target branch (fresh CI runners).
5. Comment in the issue, starting with `Status: Done` (or `Status: Integrated` for a merge into an integration branch): merge commit, accepted head, post-merge check results, remaining limitations.
6. If any post-merge check fails, follow `revert-change` immediately.

## Output

- Short report to Dominik in Polish: merge commit, post-merge results, issue state.

## Stop

Never use auto-merge, admin bypass or force push to complete a merge.
