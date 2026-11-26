# AWS final run: facts

Every number below is copied from `run.json`, `events.jsonl` (both in this folder), the UI screenshots, or a read-only
AWS/GitHub query named in the Source column. Nothing is estimated. "NOT RECORDED" means the file does not contain it.

## Outcome in one line

The run reached all three tasks done and approved, in parallel, on the AWS instance. It then ended `failed` at the PR step:
PRs #124 and #125 were opened and recorded; the third PR (#126) was created on GitHub, but `gh` returned a GraphQL error and
TreeFleet recorded `open_failed` and never reconciled it. So the UI never showed "three PRs ready".

## Facts

| Item | Value | Source |
|---|---|---|
| Run id | `b2597752` | `run.json` |
| Run stage (final) | `failed` | `run.json` |
| Instance type | `m7i-flex.large` | EC2 `describe-instances` and instance metadata, read before the run |
| Region | `ap-south-1` | `deploy/aws/demo-ready.ps1` |
| Box code | branch `feat/langfuse-observability`, HEAD `5a9dad8` | demo-ready check 3 |
| Mode | PR mode: `[pr] enabled = true`, `auto_merge = false`, `base = "main"`, `repo = "AmartyaKumar11/pr-sentinel-demo"` | `/etc/treefleet/treefleet.toml` on the box (read-only) |
| Goal (verbatim) | "Add a docstring to each of three independent functions, one task per function: (1) auth.hash_password, (2) admin.audit_log, (3) notifications.send_email. Each task edits only the module that contains its function and changes only that docstring, never behavior. The three tasks do not depend on each other and can run in parallel." | `run.json` |
| Plan approval | on; approved in the UI (`approval.granted`, `source: ui`) | `events.jsonl` |
| Routing | `composer-2.5-fast` for all 3 tasks, source `heuristic` (Jev not configured: `router.jev_skipped`) | `events.jsonl`, screenshots |
| Task count | 3 | `run.json` |
| Wall time (first event to last event) | 87.531 s (11:28:04.481Z to 11:29:32.012Z) | `events.jsonl`; there is no `report.json` for this run |
| Plan shown, then approved | approved at +10.139 s | `events.jsonl` |
| Time to first PR | 75.421 s from the first event (65.281 s from approval): PR #124 | `events.jsonl` `pr.opened` |
| Second PR | 81.523 s from the first event (71.383 s from approval): PR #125 | `events.jsonl` `pr.opened` |
| Time to green checks | NOT MEASURED. The run stopped at the PR step, so the PR poller never ran and no `pr.checks_green` event exists. A later read-only `gh` query shows all checks SUCCESS on #124, #125 and #126, with no timestamp captured | `events.jsonl`; `gh pr view` (supplemental) |
| Phase times | scan 0.003 s, planner 10.03 s, router 0.001 s, fleet 54.257 s, review 7.414 s, revise 0.0 s | `events.jsonl` `phase` events |

## Per-task time (worker spawn to worker exit, and spawn to review verdict)

| Task | Worker | Spawn to verdict | Status in `run.json` | Files (additions/deletions) | PR |
|---|---|---|---|---|---|
| `auth-hash-password-docstring` | 46.913 s | 50.186 s | `done`, verdict `approve` | `src/auth.py` +13 -1 | #125, open |
| `admin-audit-log-docstring` | 41.144 s | 49.136 s | `done`, verdict `approve` | `src/admin.py` +10 -1 | #124, open |
| `notifications-send-email-docstring` | 42.871 s | 49.179 s | `needs_review`, verdict `approve`, `pr_status: open_failed` | `src/notifications.py` +10 -1 | #126, open (not recorded in `run.json`) |

All three workers were spawned within 0.1 s of each other (11:28:21.935Z, .972Z, .997Z), so they ran in parallel.

## Pull requests

| PR | Task | URL | State when checked |
|---|---|---|---|
| #124 | admin.audit_log | https://github.com/AmartyaKumar11/pr-sentinel-demo/pull/124 | OPEN, not merged; checks `test` x2 and GitGuardian SUCCESS (read-only `gh`) |
| #125 | auth.hash_password | https://github.com/AmartyaKumar11/pr-sentinel-demo/pull/125 | OPEN, not merged; same checks SUCCESS |
| #126 | notifications.send_email | https://github.com/AmartyaKumar11/pr-sentinel-demo/pull/126 | OPEN, not merged; created 2026-11-25T11:29:30Z; same checks SUCCESS. Not in `run.json` (`pr_number: null`) |

No PR was merged or closed. #124 and #125 are recorded in `run.json`; #126 was found by listing PRs for the task branch.

## What went wrong at the PR step

- `events.jsonl` has `pr.open_failed` for `notifications-send-email-docstring` at 11:29:32.012Z with reason
  `GraphQL: Something went wrong while executing your query on 2026-11-25T11:29:31Z. Please include ... when reporting this issue.`
  (GitHub's request id is in the file.)
- GitHub shows PR #126 created at 11:29:30Z, one second before that error, so the PR was created and the follow-up query failed.
- There is no `pr.open_retry` event, so the bounded retry (`docs/STATUS.md`, 2026-11-24) did not fire for this error text.
- No code was changed. This is recorded as an observation, not a fix.

## Cost

| Item | Value | Source |
|---|---|---|
| Total cost | NOT RECORDED. The run failed before the reporter agent, so there is no `report.json` and no cost rows | absence of `report.json` on the box |
| DeepSeek tokens (recorded model calls) | planner: 582 in / 678 out (8.22 s). Reviewers: 469 / 270 (2.052 s), 471 / 239 (2.13 s), 528 / 395 (3.168 s). Sum of the four recorded calls: 2050 in / 1582 out. Four other `orchestrator.model_call` events carry no token fields | `events.jsonl` `orchestrator.model_call` |
| Cursor cost (estimate) | NOT RECORDED. Cursor token usage is stored in worker results and the report, neither of which exists for this run | no `report.json` |
| Worker-brain DeepSeek tokens | not reported by the framework (known limitation, `README.md`) | |

## Langfuse

- Trace URL: NOT CAPTURED. The Claude-in-Chrome tools were not available in this session (tool search found none), so I did not
  open Langfuse, and I did not enter credentials or use a separate browser profile.
- Screenshots of the trace list, agent graph and cost view: NOT TAKEN, for the same reason.
- Before the run, demo-ready check 5 passed: `auth_check orch=True worker=True` for the box's Langfuse keys.
  The box's Langfuse base URL is set through SSM; its value was not read.

## Files in this folder

| File | What it is |
|---|---|
| `00-plan-awaiting-approval-1440x900.png` | Plan card before approval (extra) |
| `01-plan-approved-workers-parallel-1440x900.png` | (a) Plan approved, 3 workers running in parallel, "Running · 3 of 3 tasks" |
| `02-mid-run-board-1440x900.png` | (b) Mid-run: 1 working, 2 in review ("Running · 1 of 3 tasks") |
| `03-final-state-run-failed-at-pr-open-1440x900.png` | (c) NOT the requested "three PRs ready". Final board: "Failed at done", the GraphQL error banner, 3 tasks in review, PR #124 shown as "checks pending" (the PR poller never ran, so the board never recorded green) |
| `run.json`, `events.jsonl` | Copied from `/var/lib/treefleet/runs/b2597752/` via SSM, read-only. Scanned for key, token and credential patterns: no matches |
| `driver-timeline.json` | The Playwright driver's poll log (wall-clock, local time +05:30) |
| `facts.md` | This file |
