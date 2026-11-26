# AWS final run 2: facts

Every number below is copied from `run.json`, `events.jsonl` (both in this folder), the UI screenshots, or a read-only
AWS/GitHub query named in the Source column. Nothing is estimated. "NOT RECORDED" means the file does not contain it.

## Outcome in one line

The re-run on branch `fix/pr-open-reconcile` ended with all three tasks `done`, three PRs opened and recorded, and all three
`approved_green` ("3 ready to merge" on the board). **But the GitHub error that caused the first failure did not recur in this
run, so the new adoption path was not exercised live.** The fix is verified by unit tests only (494 passed), not by this run.

## Facts

| Item | Value | Source |
|---|---|---|
| Run id | `3617fdfd` | `run.json` |
| Run stage (last recorded) | `awaiting_prs` (the orchestrator was still polling; see "Run state at the end") | `run.json` |
| Instance type | `m7i-flex.large` | EC2 `describe-instances` |
| Region | `ap-south-1` | `deploy/aws/demo-ready.ps1` |
| Box code | branch `fix/pr-open-reconcile`, HEAD `8825d06` (`8825d063b1c0250848c8c2812b75284362d4b23d`); previous HEAD `5a9dad8` on `feat/langfuse-observability` | demo-ready check 3; SSM checkout output |
| Mode | PR mode: `[pr] enabled = true`, `auto_merge = false`, `base = "main"`, `repo = "AmartyaKumar11/pr-sentinel-demo"` | `/etc/treefleet/treefleet.toml` on the box, read-only, same as run 1 |
| Goal | Same text as run `b2597752`, checked character for character before submitting | `run.json` here and in `evidence/aws-final/` |
| Plan approval | on; approved in the UI (`approval.granted`) at +10.267 s | `events.jsonl` |
| Routing | `composer-2.5-fast` for all 3 tasks, source `heuristic` (Jev not configured) | `events.jsonl`, screenshots |
| Task count | 3 | `run.json` |
| First event to last recorded event | 169.732 s (13:34:09.894Z to 13:36:59.626Z, last event `pr.checks`). No `run.done` event and no wall time exist, because the run was not finished | `events.jsonl` |
| Plan-approval time | +10.267 s from the first event | `events.jsonl` |
| Time to first PR | 115.051 s from the first event (104.785 s from approval): PR #127 | `events.jsonl` `pr.opened` |
| Time to each PR | #127 +115.051 s, #128 +122.526 s, #129 +128.438 s (from the first event) | `events.jsonl` |
| Time to green checks | #127 +167.379 s, #128 +168.660 s, #129 +169.732 s (from the first event); 157.112 s, 158.393 s, 159.465 s from approval | `events.jsonl` `pr.checks_green` |
| Phase times | scan 0.003 s, planner 10.247 s, router 0.001 s, fleet 94.054 s, review 5.912 s, revise 0.0 s | `events.jsonl` `phase` events |

## Per-task time (worker spawn to worker exit, and spawn to review verdict)

| Task | Worker | Spawn to verdict | Status | Files (additions/deletions) | PR | PR head sha |
|---|---|---|---|---|---|---|
| `admin-audit-log-docstring` | 85.784 s | 87.828 s | `done`, `approve`, `approved_green`, checks passing | `src/admin.py` +11 -1 | #127 | `cf026fb946c72295f6fdce664a6b4ac07db2cf9d` |
| `auth-hash-password-docstring` | 46.993 s | 88.812 s | `done`, `approve`, `approved_green`, checks passing | `src/auth.py` +6 -1 | #128 | `ade6dd7488b9e90b0ca71438e567045630e17860` |
| `notifications-send-email-docstring` | 84.922 s | 87.694 s | `done`, `approve`, `approved_green`, checks passing | `src/notifications.py` +10 -1 | #129 | `99a1784ef6b08c42428cf43c84dbbaf98102496e` |

The three workers ran in parallel (screenshot 01 shows 3 cards in "Working"). `auth-hash-password-docstring` had a short
worker time but the same review time as the others, because review starts after the slowest worker finishes. Per-task worker
times differ from run 1 (41 to 47 s there, 47 to 86 s here); nothing in the files explains why, and I did not investigate.

## Pull requests

| PR | Task | URL | State when checked (read-only `gh`) |
|---|---|---|---|
| #127 | admin.audit_log | https://github.com/AmartyaKumar11/pr-sentinel-demo/pull/127 | OPEN, not merged; 3 checks SUCCESS |
| #128 | auth.hash_password | https://github.com/AmartyaKumar11/pr-sentinel-demo/pull/128 | OPEN, not merged; 3 checks SUCCESS |
| #129 | notifications.send_email | https://github.com/AmartyaKumar11/pr-sentinel-demo/pull/129 | OPEN, not merged; 3 checks SUCCESS |

PRs #124, #125 and #126 (run `b2597752`) are untouched: all OPEN, not merged, checks SUCCESS. No PR was merged or closed.

## Did the fix get exercised?

- `events.jsonl` has no `pr.open_retry` and no `pr.open_failed`. None of the 3 `pr.opened` payloads carries `adopted: true`.
- So `gh pr create` and its read-back worked normally for all three tasks; the GraphQL error from run 1 did not repeat.
- What this run shows: the fix did not break the normal path. What it does not show: that a created-then-errored PR is adopted.
  That behavior is covered by the unit tests only (`tests/test_pr_provider.py`, `tests/test_pr_stage.py`).

## Run state at the end

- The orchestrator (pid 1765) was still running in the `pr` stage, polling the three open PRs. Because `auto_merge` is false and no
  PR was merged, it has no natural end before its `max_wait_minutes`. There is no `report.json` on the box for this run
  (`ls` of the run folder shows only `run.json`, `events.jsonl`, `events.jsonl.lock` and the three worker logs).
- Shutting the instance down stops that process. `run.json` therefore stays at `awaiting_prs`, and the board's run history will
  show the run as not finished.

## Cost

| Item | Value | Source |
|---|---|---|
| Total cost | NOT RECORDED. No `report.json`, so no cost rows | absence of `report.json` on the box |
| DeepSeek tokens (recorded model calls) | planner: 582 in / 534 out (7.835 s). Reviewers: 459 / 180 (1.466 s), 479 / 235 (1.82 s), 461 / 429 (2.567 s). Sum of those four calls: 1981 in / 1378 out. Four other `orchestrator.model_call` events carry no token fields | `events.jsonl` `orchestrator.model_call` |
| Cursor cost (estimate) | NOT RECORDED. Cursor usage is stored in worker results and the report, which do not exist for this run | no `report.json` |
| Worker-brain DeepSeek tokens | not reported by the framework (known limitation, `README.md`) | |

## Langfuse

- Skipped: the Claude-in-Chrome tools were not available in this session (tool search found none, and the only MCP server that
  failed to connect is `claude-artifacts`). I did not open Langfuse, enter credentials, or use another browser profile.
- Trace list and trace detail screenshots: NOT TAKEN. Trace URL: NOT CAPTURED.
- demo-ready check 5 passed before the run: `auth_check orch=True worker=True`.

## Files in this folder

| File | What it is |
|---|---|
| `00-plan-awaiting-approval-1440x900.png` | Plan card awaiting approval |
| `01-workers-running-parallel-1440x900.png` | Plan approved, 3 workers running in parallel |
| `02-mid-run-board-1440x900.png` | Mid-run: 2 working, 1 in review |
| `03-final-three-prs-ready-1440x900.png` | Final board: "3 ready to merge", PR #127 and #128 visible with "checks passing" (the third card is below the fold) |
| `04-final-full-page-1440.png` | Playwright `full_page` capture. It is 1440x900, because the board scrolls inside the page, not the document |
| `05-final-tall-1440x1500.png` | Final board in a taller 1440x1500 viewport so the third card is visible (extra) |
| `run.json`, `events.jsonl` | Copied from `/var/lib/treefleet/runs/3617fdfd/` via SSM, read-only. Scanned for key, token and credential patterns before saving: no matches |
| `driver-timeline.json` | The Playwright driver's poll log (local time +05:30) |
| `facts.md` | This file |
