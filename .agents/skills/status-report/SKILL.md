---
name: status-report
description: Produce a short status report of work in progress, items waiting for Dominik and blockers, from the live GitHub state (role Coordinator; AGENTS.md section 8). Use when a session resumes work, when Dominik asks "where are we", or at the end of a working session.
---

# Status report (role: Coordinator)

Rules: AGENTS.md sections 2, 7, 8.

## Steps

1. Read the live state; never rely on conversation history alone: the issue In Progress, its PR (head SHA, checks, review, draft or ready), the default branch's latest commit and its post-merge checks, issues and PRs updated since the last report.
2. Classify each open item: In Progress, waiting for Dominik (which gate), blocked (by what), Integrated (if an integration branch exists), Done since the last report.
3. Check consistency: more than one issue In Progress (WIP limit 1), a PR without an issue, a merged PR whose issue is still open, failing post-merge checks, decisions made in chat but missing in the issue.
4. Write the report in Polish, at most about 15 lines, with links and SHAs.

## Output

| Section | Content |
|---|---|
| Done | merged or closed since the last report, with evidence links |
| In progress | issue, PR, head SHA, next step |
| Waiting for Dominik | gate and the exact question |
| Blocked | cause and proposed unblocking |
| Problems | inconsistencies found in step 3 |

End with the single next decision for Dominik, if any.

## Stop

Report only; do not change issues, PRs or branches.
