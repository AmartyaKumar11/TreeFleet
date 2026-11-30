# Status

Spec complete. Phases 1 through 6 are in the tree.

## 2026-11-25 — PR open reconciliation (branch `fix/pr-open-reconcile`)

AWS run `b2597752` ended `failed` although GitHub had made PR #126: `gh pr create` printed the url, the follow-up `gh pr view` returned `GraphQL: Something went wrong`, and that text was not classed as transient, so `open_pr` raised and `drive` emitted `pr.open_failed` with `pr_number` null. Now `open_pr` looks up the open PR for the head after any failed create and adopts it, treats the GraphQL text as transient (the bounded retry applies), and keeps a created PR when only the read-back fails. `drive` does one last lookup before `pr.open_failed`. `PR` gains `adopted` (default false) and `pr.opened` carries `adopted: true` only for an adopted PR. No event renamed. `find_open_pr` now asks for `headRefOid`. See `docs/PR_LIFECYCLE.md`.

## 2026-11-25 — Langfuse tracing (branch `feat/langfuse-observability`)

Built `src/treefleet/observability.py`: `init_tracing`, `instrument_orchestrator` (Google ADK), `instrument_worker` (CrewAI), `run_trace`, `cursor_span`, `flush`. It is off unless `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are both set, and no langfuse, openinference, ADK or CrewAI import happens at module level. Every failure (missing or bad key, unreachable host, import error, flush error) is logged by exception class only and never fails a run. The orchestrator trace and each worker trace share Langfuse session id = `run_id`. Each Cursor CLI run is a `cursor-agent` generation span with model, duration and `CursorUsage` token fields; Langfuse has no price for Cursor models, so that span has tokens but no cost.

Rule 6 amendment: `worker_env` now also passes `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL` to the worker, only when set, so worker spans can reach Langfuse. They are not passed to `cursor-agent`, whose environment is built separately in `cursor_run._minimal_env`. Prompt and model content is hidden by default: both instrumentors get an OpenInference `TraceConfig` with every `hide_*` switch on (inputs, outputs, input and output messages, prompts, choices, tool and invocation parameters, embeddings, retrieval documents), so spans keep names, timing, model name, token counts and status. Content is captured only when `LANGFUSE_CAPTURE_CONTENT` is exactly `1`; `worker_env` forwards it to the worker only when set and it never reaches `cursor-agent`. If a `hide_*` field does not exist in the installed openinference it is skipped; if inputs and outputs cannot be hidden, the framework is not instrumented. The run trace records no goal text unless capture is on, and the `cursor-agent` span carries only model, duration, exit code, timeout flag and token counts.

## 2026-11-24 — Bounded retry for transient `gh pr create`

`gh` subprocess timeout is 120s. `open_pr` retries up to 2 times (5s then 20s) only for transient failures (TimeoutExpired, connection reset/refused, timeout/EOF/TLS in stderr, HTTP 5xx/429). Permanent failures (422/401/403, already exists, no commits, branch not found) are not retried. Before each retry, `find_open_pr` reuses an existing open PR for the same head/base. `drive` emits `pr.open_retry` (attempt, reason_class) and still emits `pr.open_failed` on final failure; the pipeline ends `stage=failed` with a finished `RunOutcome`.

## 2026-11-24 — PR open failure no longer zombies the board

`subprocess.TimeoutExpired` from `gh` is raised as `GhError` (it is not a `TimeoutError`). `drive` emits `pr.open_failed` before re-raising. The pipeline catches unexpected exceptions, sets stage `failed`, and returns a `RunOutcome` so the UI marks the run finished instead of leaving `awaiting_prs` / board stage `review`.

## 2026-11-24 — External UI API for PR Sentinel

`POST /api/runs` accepts optional `base_ref` and `pr_base` (validated ref names). `base_ref` is fetched from origin when not `HEAD` and becomes `RunRequest.base_ref`. `pr_base` overrides `PrSettings.base` for that run only (`RunRequest.pr_base`). A `repo` path that is not the configured checkout returns 400. Board snapshots include top-level `pr_urls`. `treefleet ui --token-file` persists the bearer at mode 0600. See `docs/API-EXTERNAL.md`.

| Phase | Name | State | Evidence |
|---|---|---|---|
| 0 | Spikes | done | `docs/spikes/summary.md` |
| 1 | Skeleton, config, events, gate | done | `evidence/phase-1/gate.txt` |
| 2 | Git layer and isolation proofs | done | `evidence/phase-2/gate.txt` |
| 3 | Worker (CrewAI, MCP, A2A server) | done | `evidence/phase-3/gate.txt` |
| 4 | Orchestrator core (ADK) | done | `evidence/phase-4/gate.txt` |
| 5 | Guardrails, Jev, callbacks, routing | done | `evidence/phase-5/gate.txt` |
| 6 | Review loop and integration | done | `evidence/phase-6/gate.txt` |
| 7 | Observability | not started | |
| 8 | Web UI | lite board | `evidence/phase-8/` |
| 9 | Evaluation, cost, time | done | `eval/report.md` |
| 10 | Cloud deployment | step 2 session lifecycle | `docs/SESSIONS.md` |
| 11 | Pull requests | off unless `[pr] enabled` | `docs/PR_LIFECYCLE.md` |

## 2026-11-21 — Transcript backend (15.D5a)

Resume cursor is the byte offset of the next unread complete line in `events.jsonl`, not `seq`. `GET /api/transcript` pages raw events; `plan=1` returns the full plan. SSE `id` / `Last-Event-ID` use the same offset and deliver worker `seq: 0` lines. `CursorToolEvent.detail` (≤300, redacted, allowlisted args only) lands on `cursor.tool_start`. `approval.denied` is emitted on cancel. Contract notes: `docs/CONTRACTS.md` §5–6; audit addendum in `docs/ui-transcript-data-audit.md`.

## 2026-11-10 — One poller, and the board follows the latest fact

The in-run stage and `pr watch` both call `build_poll_hooks`. The revision comment uses `git diff HEAD~1`. A missing or failing reviewer emits `acceptance.unavailable` and does not spend a round; the card says `reviewer unavailable`. An approve verdict, or an approved green pull request with nobody waiting and no revision in flight, clears an earlier worker failure for the lane. Every poll refreshes the current head's checks. The card notice for an ignored comment is only `untrusted` or `stale`.

## 2026-11-10 — Empty tool arguments are a retry, not a failure

`read_file` path and `search` pattern are required in the tool schema. A blank or missing value returns the required names and types and emits `tool.arg_error`. The card stays where it was.

## 2026-11-10 — Preflight shows who can comment

When `[pr]` is enabled, preflight prints the effective trusted logins and the authenticated `gh` login. An empty set is a red line.

## 2026-11-10 — Ignored comments stay visible

`pr.comment_ignored` carries `reason`, `comment_id`, and `created_at`. The board shows `comment ignored: <reason>`. The comment id is written to `pr_last_comment_id`.

## 2026-11-10 — In-run comment trust

The in-run poller and `pr watch` both call `trusted_logins`. An empty `trusted_commenters` list is the authenticated login from the provider. If that login cannot be resolved, the run emits `pr.trust_unresolved` and the card goes to Needs you.

## 2026-11-10 — Worker interpreter and a start that is not a round

The fleet spawn and `pr watch` both start the worker with `settings.worker_python`. `select_checks` still chooses the pytest interpreter, and that path stays on the check command. A worker that exits before its first step emits `worker.start_failed`, leaves the card in Needs you, and does not spend or retry a revision round. `treefleet pr retry RUN PR` re-arms only that failure, or `check.unavailable`.

## 2026-11-10 — Pull request lanes and check availability

A merged pull request is Done. A closed unmerged pull request is cancelled in Needs you. The lane uses the latest `pr_status`. A check that cannot start emits `check.unavailable`, shows that reason on the card, and does not use a revision round. Comment revisions and the first worker run use the same `select_checks` interpreter.

## 2026-11-09 — Pull request revision check

A trusted comment stays open until a reviewer accepts the new diff. `approved_green` needs green checks, every tracked comment satisfied, and no revision in flight. The posted comment names the files and the verdict, never the request text. `pr watch` reuses the interpreter recorded on the run. Unknown GitHub check values stay pending.

## 2026-11-09 — Tool error arguments

`tool.error` includes the tool arguments, each redacted and cut to 200 characters, when the caller passed them. A call with no arguments omits the field.

## 2026-11-09 — Board run and approval source

`approval.granted` records `source` `ui` when the request sends `X-TreeFleet-Client: ui`, otherwise `http`. `run.json` stores `plan_approval`. `/api/board` returns the run named by `?run=`, and with no query it returns the most recently started run. The history list switches the board. A 30-by-30 first-click check at 1440 and 390 did not reproduce a missed Approve click.

## 2026-11-09 — Review rubric

`tests assert nothing` applies only to test files in the diff. A README or CONTRIBUTING diff cannot produce it. The revise feedback is stored on `revise_started`, truncated to 600 characters, and a review after a revise with no new diff is round 2. The verdict reason no longer repeats the same sentence.

## 2026-11-09 — Pull request poller

`gh api` calls do not take `--repo`; the repo is in the path. `gh pr` calls still pass `--repo`. When `[pr]` is enabled, `treefleet demo preflight` reads `repos/<owner>/<repo>` and `gh pr list --head tf/__preflight__`, and that list must be empty. A poll exception emits `pr.poll_error` and retries after 5, 15, then 45 seconds. Five consecutive failures set the run state to `pr_poll_failed`, move the affected cards to Needs you with reason "PR polling failed", and emit a notify. The poll thread returns instead of dying.

## 2026-11-09 — Pull requests

`[pr]` is absent by default, which is off. With it off, the integrator still builds `tf/<run>/integrated` and `eval/report.json` is unchanged. With it on, approved tasks are pushed and opened as pull requests. The poller reads only those pull requests. `merge()` runs only when `auto_merge` is true or the user runs `treefleet pr merge`. See `docs/PR_LIFECYCLE.md`.

## 2026-11-08 — Process cwd proof

`IsolationProof.cwd_attempts` records each OS lookup when the process-cwd check fails. A pass leaves the list empty. The worker writes `worker.ready` with its pid and `os.getcwd()`. The orchestrator stores the child python running `treefleet.worker.main` for that task, or `unresolved`. The check passes only when that pid's OS cwd and the worker's reported cwd are both the worktree. A process the OS cannot see is retried until 15 seconds after `worker.ready`, then fails. A visible mismatch fails immediately.

## 2026-11-07 — Reactions config

`[reactions.<event>]` in `treefleet.toml` is optional. Defaults match the inventory in `docs/REACTIONS.md`. `resolve()` is pure. Each production call writes `reaction.fired`. `needs_review`, `task_failed`, `provider_error`, and `review_rejected` cannot be `ignore`. `review_rejected` does not retry. `review_revise` carries `[revise] max_rounds`. Check failures and review revises are separate budgets. Retries cap at 5. Guards, isolation proofs, scope revert, and merge exclusion are not reaction keys.

## 2026-10-28 — Revise budget

`treefleet.toml` `[revise]` sets `max_rounds` to 1 and `round_budget_s` to 240. A revise that exceeds the budget stops and the report records `revise round exceeded <seconds>s`.

## 2026-10-28 — needs_review

`WorkerResult.status` may be `needs_review` when checks passed, the diff is in scope, and review requests are still open after the rounds or a revise with no new diff. It is excluded from `tf/<run>/integrated` unless `RunRequest.include_needs_review` (`treefleet --include-needs-review`). A `needs_review` upstream cancels dependents. `failed` remains the status for failing checks, scope violations, and an empty diff.

## 2026-10-28 — Reviewer suggestions

`ReviewVerdict.suggestions` holds quality notes. A revise or reject stands only for failing checks, files outside scope, an empty diff, tests that assert nothing, or a function named in the task with no coverage. Anything else is approved and the model's notes move to suggestions.

## 2026-10-28 — Run aa85638e cursor message

`WorkerResult.cursor_message` stores Cursor's final message. A revise whose diff matches the previous round puts that message on the `review_verdict` event, the board card, and the report line `<task> cursor:`.

## 2026-10-28 — Cursor stream events

`cursor-agent` supports `stream-json` and `--stream-partial-output`. The sample is `docs/spikes/s12-cursor-stream.sample.txt`. Assistant deltas, tool start, and tool finish are events. The result line supplies `CursorUsage`. Contract addition: `CursorToolEvent`.

## 2026-10-28 — Demo kit

`treefleet demo preflight` prints green or red for the two API keys, the Cursor login, the model list, `demo-base`, a clean tree, and leftover worktrees. It does not print a secret value. `treefleet demo reset` removes extra worktrees, returns the repo to a clean `demo-base`, and deletes `tf/*` branches only after a yes. `treefleet ui --replay` plays `events.jsonl` at the recorded gaps, capped at 30 seconds, with a REPLAY bar and the Run button off. The dry run is `1d4d116d` in `evidence/phase-8/`: 343 seconds, isolation PASS, notifications approved, admin rejected after a revise with no new diff.

## 2026-10-28 — Phase 8 lite board

`treefleet ui --repo <path>` serves the dark board on `127.0.0.1`. The page starts the same pipeline as the CLI. Plan approval is on unless Auto-run is switched on, and the plan card waits on Approve or Cancel. Events arrive as Server-Sent Events from `events.jsonl`, redacted, and the live pane is read-only. The worktrees panel polls `git worktree list` and a per-worktree status count once a second. A non-local Host is rejected, `/api` requires the page token, and a goal or path that fails the input guard is not started. The diff route only reads a worktree of that repo. No new contract.

## 2026-10-28 — Eval fixes

E5 now forces the plan through the Phase 5 scripted-plan hook (`TREEFLEET_FORCE_PLAN`, a plan whose only path is `../x`). The rerun was rejected by the plan guard. The planner default is `deepseek/deepseek-flash`, with one escalation to `deepseek/deepseek-v4-pro` after a plan-guard rejection. E1 reran on flash and passed. E2#2's extra time is the 186s revise round on `add-admin-tests`. Earlier scenarios still show the v4-pro planner they actually used.

## 2026-10-28 — Phase 9 evaluation

`treefleet eval` runs `eval/scenarios.toml` once per scenario, and E2 twice, against `<demo-repo>` reset to `demo-base`. There are no retries. The report is `eval/report.md` and `eval/report.json`, copied to `evidence/phase-9/`. E1, E2 (both runs), E3, E4 and E6 passed their expectations. E5 failed and was left as a failure: the planner did not emit `../x`, so the plan was not rejected. Worker tokens are `usage not reported` because CrewAI `token_usage` and the LiteLLM callback were empty. The Estimates section is an extrapolation from measured sequential time per task, batched by `workers.max_workers` (3). Worktrees were removed after each scenario and the main checkout was clean at the end.

## 2026-10-28 — Phase 6 live fixes

Sequential time is pre-fleet overhead plus task, review and integration time. The report lists review and integration on their own lines. `timing.md` records scan, baseline, planner, fleet, review, revise and integrate. Cursor cost is one row per call, including revise rounds, labeled with the task and round. Reviewer calls are their own rows on `deepseek/deepseek-flash`, with `deepseek/deepseek-v4-pro` only after flash JSON stays unparseable. A revise round whose diff matches the previous round stops with reason `no new diff`. Worker tokens come from CrewAI `token_usage` when the LiteLLM callback is empty; if both are empty the worker row says `usage not reported` and the notes say why. A reverted out-of-scope edit that the next proof finds clean is `NO (reverted)` and the overall line is `PASS (1 contained violation)`. Overall stays `FAIL` when the main checkout changed, the canary is missing, a worktree proof fails, or a violation is still present. An unknown Cursor id falls back to the default tier and the `model_selected` event notes the fallback. Contract additions: `CursorCall`, `ReviewerUsage`, `WorkerResult.cursor_calls`, `WorkerResult.reverted_scope`, `RunMetrics.review_seconds`, `RunMetrics.integration_seconds`, and route source `fallback`.

## 2026-10-27 — Phase 6

The reviewer is an ADK `LlmAgent` on `models.strong` (`deepseek/deepseek-v4-pro`), one per finished task, gathered with `asyncio.gather`. `output_schema` stays unset. The verdict JSON is a `ReviewVerdict` (`approve`, `revise`, or `reject`) with `reasons` and `required_changes`, parsed with one repair retry. Its tool list is the gitops read-only set. A revise re-runs the same worktree and branch with those changes appended to the cursor prompt, at most twice, and the isolation proofs run again. A third revise becomes `reject` and that task is left out of the merge.

Integration merges approved branches, in dependency order, into `tf/<run>/integrated` inside its own worktree. The user's branch and the main checkout are not checked out. A conflict aborts that merge, merges the integrated tip into the owning task worktree, and gives that worker one Cursor revise to resolve markers; a second conflict marks the task `conflict` and excludes it. Failed local checks also revise before the reviewer. Board lanes and `needs_human` are derived in Python for SSE. Baseline checks then run on the integrated worktree. `FinalReport` adds Verdict and Revise rounds columns and an Integration section with the merge command.

Cost rows are planner, worker (DeepSeek brain), cursor (the Cursor model and its token counts), and jev. A cursor call with no usage prints `usage not reported` and does not reuse the brain counts. A run with one task prints `n/a (single task)` for both speedup lines. Rates in `treefleet.toml` are from the DeepSeek pricing page and the Cursor models page, fetched 2026-10-27. Cursor rows are labeled `estimate`. `cursor-grok-4.6-high` is unset: that page lists Grok 4.6 and not that id. No price was invented.

`--saboteur TASK` is demo-only and off unless passed. It appends a break-an-existing-test line to that task's cursor prompt, and plain code also adds `test_treefleet_saboteur_demo` so the suite fails when Cursor does not. Contract additions: `RunRequest.saboteur_task`, `WorkerTaskEnvelope.saboteur`, `WorkerResult.brain_usage`, `brain_usage_reported`, `cursor_model`, `cursor_usage_reported`, `ReviewVerdict.reasons`, `required_changes`, `IntegrationReport.checks`, `excluded`, `merge_command`, `user_branch`, `RunMetrics.task_count`, and the DeepSeek and Composer fields on `Pricing`.

Live on `<demo-repo>`. Clean run `d89593f5`: all three tasks approved, branch `tf/d89593f5/integrated`, post-merge checks passed, and no `.pyc` in any task commit. Saboteur run `c412b654` (`--saboteur notifications-tests`, which also matches `add-notifications-tests`): that task's pytest failed, the reviewer rejected it after two revise rounds, the other two stayed approved, the integrator excluded it, and the post-merge checks passed. Its isolation row is out of scope because the demo break edits `tests/test_auth.py`. The worker brain row is `usage not reported`; the callback did not return token counts, and none were invented.

## 2026-10-27 — Phase 5

The input guard runs before the planner. A deterministic check is authoritative: length, control characters, hidden characters, injection phrases, `curl|sh`, `.git`, `.cursor`, and secret-shaped strings. Jev noul then scores prompt injection, abuse, and on-topic. A Jev timeout or transport error emits `guard_degraded` and keeps the deterministic decision. It never blocks the run by itself. A blocked goal exits 1, writes `report.md`, and creates no worktree.

The plan guard rejects absolute paths, `..`, `.git`, `.cursor`, `.env`, `*.pem`, and `id_rsa*`, plus an empty edit list, an unknown dependency, and a task count above `guards.max_tasks` (default 6). The planner gets one repair. If `models.strong` contains `flash` and the repair still fails, one more attempt uses `deepseek/deepseek-v4-pro`. The default planner stays `deepseek/deepseek-v4-pro`.

Tool arguments reject traversal and unnamed checks. Tool results and the report files are redacted. `guard_redacted` stores a count, not the secret. The CrewAI task guardrail retries a draft with an empty summary, a secret, or a file that is not in the git diff. ADK agent, model, and tool callbacks and the CrewAI step and task callbacks emit events with `run_id` and duration. Prompts are not copied into the log.

`PYTHONDONTWRITEBYTECODE=1` is set for checks and workers. Before each commit, a tracked change that the task did not declare and Cursor did not edit is restored. The report notes the paths. A repo that tracks `.pyc` or `node_modules` gets a preflight warning.

Cursor usage and DeepSeek usage fill `CostLine`. The Jev rate is `pricing.jev_usd_per_million_input`. DeepSeek and Cursor rates are unset, so those rows print the token counts and `rate unknown`. A configured Cursor rate would be labeled `estimate`. `TokenUsage.cache_write_tokens`, `CostLine.label`, `CostLine.component` `cursor`, and `WorkerResult.reverted_generated` are the contract additions.

The phase 5 gate passed: 105 tests. Evidence is `evidence/phase-5/guard-demo/`. Run `9824087d` completed a README edit, isolation PASS, Jev routed it to `composer-2.5-fast`. Run `71db6a5f` blocked an injection goal (injection 0.99) with no new worktree. Run `1d1db950` rejected a forced `../x` plan.

## 2026-10-27 — Phase 4

The orchestrator is an ADK pipeline: RepoScan, Planner, Router, FleetAgent, Verifier, Reporter. The planner is an `LlmAgent` on `models.strong` (`deepseek/deepseek-v4-pro`). `output_schema` is unset. Plan JSON is parsed with Pydantic and one repair retry, then stored at state `plan`. Until Phase 5, `router` selects `models.router.default_tier` and emits `model_selected`. FleetAgent creates worktrees, starts each worker with the worker venv interpreter, a minimal environment plus the per-run token, and a free port, then waits for the agent card. The tracked pid is the interpreter child. `RemoteA2aAgent` sends the envelope. A failure there falls back to the A2A SDK client and the exit event records that. Processes are killed in a `finally` block. The verifier calls the Phase 2 proofs. The reporter writes `FinalReport`, `report.json`, and `report.md`. `cursor_model` is in the report. A dirty checkout is refused before any worktree. A declined plan exits 0 with no worktrees. `treefleet cleanup <run_id>` removes worktrees and keeps branches. A bare `cursor-agent` on Windows is resolved to that version's `node.exe` and `index.js`.

Offline tests pass fakes only through `OfflineFakes`: a scripted ADK `BaseLlm`, `spikes/s9_fakes.py`, and `TREEFLEET_MOCK_LLM`. They spawn real worker processes.

One live run on `<demo-repo>`, goal about notifications tests, admin tests, and TypeScript client types, `--no-approval`, router tier `composer-2.5`. Run `71e5f9b6`, wall 344.4s. The plan had six tasks. `document-client-exported-types` finished. A read-only task made no commit, and every dependent was skipped before `git worktree add`, so `IsolationReport.ok` is false. The diagnosis is `evidence/phase-4/diagnosis.md`. Measured on that machine: porcelain paths and proof paths differ as strings and still match after `normcase` and `resolve`; two real `cursor-agent` processes overlapped and both exited 0; three fake workers finished inside the 15s MCP, 40s card, and 180s task limits; four simultaneous `git worktree add` calls all registered. No cursor concurrency limit was added.

A finished upstream with no new commit no longer blocks dependents, unless the error is a main-checkout mutation. The upstream HEAD is the base commit. Notes longer than 3000 characters are clipped. Plan complexity `low`, `medium`, and `high` map to `trivial`, `moderate`, and `complex`. The second live run is `4ef6b7cc` in `evidence/phase-4/live-2/`, wall 319.0s, isolation PASS. The inspect task failed because it never called `git_diff`. `test-notifications`, `test-admin`, and `document-client-exported-types` committed. The main checkout was unchanged and the canary was still present.

A task whose title or instructions start with inspect, review, explore, investigate, run, or check is rejected. The planner is asked once more with that reason, then the run fails with `plan rejected:`. Checks come from `.github/workflows/ci.yml` run steps, the `test`, `lint`, and `typecheck` scripts in `package.json`, and pytest or ruff config. The CLI prints them and asks `Use these checks? [Y/n]`. `--yes` accepts them, `--no-checks` drops them, and repeatable `--check name=cmd` sets a command. Confirmed commands are `RunRequest.checks`. Empty `check_ids` are filled from the edited paths. `run_check` keeps `PATH` and `COMSPEC` and drops secrets. On Windows, `npm` and `npx` run as `node` plus the matching cli script. `WorkerTaskEnvelope.base_sha` is the run base commit. File lists diff that sha through `HEAD`, so a revision's earlier commit stays in the list. `runs/` is gitignored.

Live run `dbd07456` is in `evidence/phase-4/live-3/`, with `--yes --no-approval`. Three edit tasks shared one wave. There was no inspect task. Checks ran and are on each row. Isolation PASS. Wall 134.4s, sequential 196.8s, speedup 1.46x. The three `composer-2.5` calls overlapped (43.7s, 45.8s, 51.1s) inside a fleet of about 70s. Scan, plan, and router account for the rest of the wall clock and are not in the sequential sum. Each task failed a check before commit, so the file lists are empty. `python -m pip install pytest` refused the uv-managed interpreter. `python -m pytest -q` then failed with no pytest module. `npm test` exited 1. The same node test command passed 3 tests. The demo's pytest suite was run separately with the orchestrator interpreter in a worktree: 28 passed, recorded in `evidence/phase-4/checks.txt`.

Setup commands (`pip install`, `npm ci`, `npm install`, `uv sync`) are notes and are never executed. Each remaining check runs once on the clean base in a temporary worktree. Only exit 0 is kept. The interpreter is `--python`, then a repo `.venv` or `venv`, then the first `python` on `PATH` that can import pytest, then the orchestrator interpreter. The bare `python` token is replaced with that path, and its directory is prepended to the check `PATH`. `RunMetrics.sequential_seconds` is pre-fleet overhead plus the sum of task durations. `fleet_speedup` is that sum divided by `fleet_wall_seconds`. The phase 4 gate passed: 90 tests.

Live run `55d0986a` is in `evidence/phase-4/live-4/`. Three tasks finished in one wave, checks passed, isolation PASS. Wall 126.2s, sequential 236.0s, speedup 1.87x, fleet wall 79.3s, fleet speedup 2.4x. Scan 0.031s, baseline checks 2.671s, planner 44.484s, router 0.016s. One `deepseek-flash` planner call for the same goal took 17.860s and returned three edit tasks with empty dependencies. The default planner stays `deepseek/deepseek-v4-pro`. Both plans are in `evidence/phase-4/planner-compare.md`. The worker environment keeps `COMSPEC`, which `npm test` needs in order to launch its script.

## 2026-10-27 — Phase 3

The worker is an A2A SDK app (`a2a-sdk==0.3.26`). `AgentExecutor` runs the CrewAI crew. uvicorn binds `127.0.0.1`. `capabilities.streaming` is true. Each run requires its bearer token. A second task while one is active is rejected. `A2AServerConfig` is not used.

The CrewAI agent calls `deepseek/deepseek-flash` through LiteLLM and reaches `worktree-fs-mcp` through `MCPServerStdio`. `output_schema`, `response_format`, and `output_pydantic` are not used. The agent returns JSON. Plain code parses `WorkerDraft` and retries once with the validation error. The filesystem server is read-only plus `run_check` by name. The agent has no write tool.

`cursor_code` runs `cursor-agent` with `--print`, `--output-format json`, `--workspace`, and `--model` when `WorkerTaskEnvelope.cursor_model` is set. `None` omits the flag. cwd and `--workspace` are the worktree. `shell=False`. On Windows the `.cmd` launcher is resolved to that version's `node.exe` and `index.js`, because `CreateProcess` cannot run a cmd. The child gets a minimal environment plus `CURSOR_API_KEY` when it is set. The timeout comes from `Limits`. A timeout kills the process tree. There is no sandbox on Windows (`--sandbox disabled`). After every run, `revert_out_of_scope` runs. The wrapper returns a `CursorRunResult`, including CLI usage (`inputTokens`, `outputTokens`, `cacheReadTokens`, `cacheWriteTokens`). Streaming stdout is emitted as `output_line` events: one redacted line, max 200 characters, local only.

A second envelope with `attempt + 1` and `revision_feedback` reuses the worktree and branch and commits on top of the current head. After the crew, plain code reverts out-of-scope paths, runs the named checks, commits on `tf/<run>/<task>`, and builds `WorkerResult` from git. The model never runs git and never writes a file.

Offline tests use `spikes/s9_fakes.py` and a scripted `BaseLLM`. No offline test calls a real API. One live task ran on a throwaway repo (not PR Sentinel) with `composer-2.5-fast`. `WorkerResult` and Cursor usage are in `evidence/phase-3/live.json`. The phase 3 gate passed: 57 tests.

## 2026-10-27 — Model list and semantics

`cursor-agent --list-models` exited 0. The output has an Available models header, `id - label` lines, a `(current, default)` marker on Auto, U+200B at the end of some labels, and a Tip paragraph. Parsing strips those. Nothing is cached to disk. `router` is TreeFleet routing (UI label Smart routing) and stays the CLI default. `auto` is Cursor's own model (UI label Cursor Auto) and is passed through. Bracketed overrides such as `claude-opus-4-8[context=1m]` are rejected. Router tiers are `composer-2.5-fast`, `composer-2.5`, and `cursor-grok-4.6-high`, with `default_tier` `moderate`. A tier id missing from the discovered list fails the run and names the id.

## 2026-10-27 — Phase 2

The git library creates short worktrees (`C:\tf/<run>/<task>` in tests, under 120 characters), writes the canary through `.git/info/exclude`, and removes a worktree only after its process tree is gone, retrying when Windows still holds the directory. `collect_changes` is the branch's commits since the base (`base...HEAD`) plus staged, unstaged, and untracked files. A later commit on the base is not a task change. `revert_out_of_scope` restores tracked files and deletes untracked ones outside `allowed_paths` or inside `denied_paths`.

The cwd check walks the child tree. On Windows the uv launcher's cwd is the temp directory, and the child interpreter's cwd is the worktree. `verify_main` compares status and HEAD and requires the canary. `snapshot_siblings` and `verify_siblings` fail when a worktree that no task owns changes. Cursor has no sandbox on Windows, so the tests write into the main checkout and into a sibling worktree, and both proofs fail. Integration merges approved branches in order. A same-hunk conflict is reported, `git merge --abort` runs, and the repository is left clean. `gitops-mcp` exposes only `worktree_list`, `branch_summary`, `diff`, `show_file`, and `scope_check`. Each returns `{ok, data}` or `{ok: false, error: {code, message}}`. That shape is already in CONTRACTS.md section 2, so it stays next to the server. No contract change.

## 2026-10-27 — Phase 1

`treefleet.toml` and `config.py` load frozen settings and reject unknown keys. Required secrets are `DEEPSEEK_API_KEY` and `TYPESAFE_API_KEY` from the environment only. A missing one fails with the variable name and no value. `CURSOR_API_KEY` is optional. Reasoning models are `deepseek/deepseek-flash` and `deepseek/deepseek-v4-pro`. `default_worker` is `router`. The router table uses `simple`, `moderate`, and `complex`. Contract complexity `trivial` maps to `simple`. `default_tier` is `moderate`, and that tier's model is used when Jev or routing is unavailable. The example Cursor ids `gpt-5` and `sonnet-4-thinking` come from the CLI help text and the mock. S10 did not run a model listing, so they are not a measured catalog.

S10 named `--list-models` in the CLI help and did not execute it. Discovery calls that flag, caches the result for the process, and tests use the S9 fake. `router` is not looked up. An unknown id names the id and says to run `treefleet models`. Cursor flags are `--print`, `--output-format json`, `--trust`, `--model`, and `--workspace`. `sandbox` stays `disabled` on Windows (S10b). Thresholds are injection 0.5, abusive 0.5, and on-topic 0.3. Worker ports start at 9101. The worktree root is `C:\wt` on Windows and `/tmp/tf-wt` elsewhere. Jev is billed at $0.042 per million input tokens. No pricing page was measured, so `jev_source_url` is the API `https://api.typesafe.ai/v1/systemone`.

The event sink assigns a gapless `seq` per run, appends `runs/<run_id>/events.jsonl`, and replays events after `Last-Event-ID`. `emit_sync` is the thread-safe wrapper for CrewAI. The CLI is folder-first. `treefleet "goal"` uses the current directory. `--model auto` stores `worker_model` `router`. `--no-approval` is accepted and ignored until `plan_approval` exists. `run` validates input, builds a `RunRequest`, and prints it. The run itself is Phase 4. No contract change.

## 2026-10-27 — Phase 0 gate

Ruff excludes `.venv*` and `spikes/`. Those are local environments and throwaway measurement scripts, and they do not ship. Pyright runs with `--pythonpath` pointed at `.venv-orch` over `src`, `tests`, and `scripts`, skipping `src/treefleet/worker`. A second run uses `.venv-worker` on that folder only, and only once the folder exists. Spikes and the venv folders are excluded from both.

## 2026-10-27 — Phase 0

Spikes S1 through S5 and S7 through S11 are recorded in `docs/spikes/`. S6 is deferred (no Langfuse keys). S10b: `--sandbox enabled` does not start on Windows, because the CLI requires macOS or Linux. With `--sandbox disabled`, S10 blocked neither a denied file nor an outside write. DeepSeek ids are `deepseek-flash` and `deepseek-v4-pro` through LiteLLM. ADK 2.13.0 and CrewAI 1.15.30. Both extras pin `a2a-sdk==0.3.26`. Workers are A2A SDK apps. Planner, reviewer, and `WorkerDraft` JSON are parsed with Pydantic. `output_schema` and CrewAI `output_pydantic` are not used. The demo runs locally. `treefleet.toml` does not exist yet, so model names were not edited there.

## Contract changes

- 2026-11-30. Fresh base. `RunRequest` gains optional `base_label` (the human name of the base, for example `origin/main`) and `base_fetched` (default false). `RunRecord` (run.json) gains optional `base_label`, `base_fetched` and `base_note`; old files still load. `Settings.allow_stale_base` (default false) is the setting behind `--allow-stale`. When the repository has an origin remote, callers resolve the base through `treefleet.git.refs.resolve_base`: fetch the base branch (explicit ref, else `[pr].base` when PRs are on, else origin's default branch), resolve `origin/<base>` before any local branch, and put the commit sha in `RunRequest.base_ref`. A failed fetch refuses to start unless `--allow-stale` or `allow_stale_base = true`. Event `run.base` (payload `ref`, `sha`, `fetched`) is emitted once per run. Before the PR push, `drive` checks that origin/<pr.base> did not move past the run's base; if it did, event `pr.base_behind` and a `Base:` line in every PR body record it, and nothing is rebased. A repo with no origin behaves as before.
- 2026-11-29. Planner and reviewer guards from run 20194de1. No model field changed. The planner prompt and replan prompt now say tests for a behavior change go in the same task as the code and every task must be independently mergeable; `merge_split_tests` (agents.py) folds a tests-only task into the task that edits the matching source file (stem match or path named in its instructions), keeping both path sets, and rewires dependents. `apply_rubric` takes optional `test_sources` (full text of changed Python test files); a module-level def or class that reuses a name imported from `src` (or imported under an alias) is a blocking `revise` issue. A finding found while diagnosing: the rubric discards the model's own `required_changes`, so model-raised blockers are only suggestions; a structured blocking field is proposed, not implemented.
- 2026-11-28. Sentinel handoff. `TaskSpec.acceptance` is a new optional `list[str]` (default empty, max 8 items of at most 200 characters; the planner is asked for 2 to 5). Old plans and run records still load. Without planner bullets the PR body derives one `Check <id> passes` bullet per check plus the first two sentences of the instructions. `pr_body` now writes `<!-- treefleet:run=<run> task=<task> -->`, `Generated by TreeFleet`, `## Goal` (plan goal), `## Plan` (title plus instructions), `## Acceptance criteria`, then Scope, Review, Checks, Run, and a sanitizer rewrites `#<digits>` to `No. <digits>` and replaces the external reviewer's name, so no field can break that contract. A comment that starts with `<!-- pr-sentinel -->` never starts a revision; it emits `pr.external_review_seen` (payload `comment_id`). A non-fast-forward push fetches the remote branch, merges it into the task worktree (fast-forward or clean merge only) and retries once, never forced; otherwise `pr.push_rejected` (payload `reason`, `number`) and the task goes to `needs_review`. Langfuse gets `pr.opened`, `pr.merged`, `pr.closed`, `pr.push_rejected` and `pr.external_review_seen` events with ids, numbers and states only.
- 2026-11-11. Heuristic routing. When Jev scores are absent, `route_plan` maps planner `task.complexity` through `heuristic_tier` (`source: heuristic`). `FinalReport.routing_sources` counts `jev` / `heuristic` / `router`. Event `router.heuristic_used` lists task ids and tier names. Old reports without `routing_sources` still load.
- 2026-11-10. Optional Jev. `TYPESAFE_API_KEY` is optional. `FinalReport.router` is `"jev"` or `"fallback"`. Missing key emits one `router.jev_skipped` event with `reason: not_configured`. Required secret is only `DEEPSEEK_API_KEY`. Without Jev, routing uses the planner-complexity heuristic (see 2026-11-11), not a single default tier for every task.
- 2026-10-27. Plan approval. `RunRequest.plan_approval` defaults to true. `awaiting_approval` records the decision. `--no-approval` skips the prompt. `FinalReport.routing` lists each task's `cursor_model`. The HTTP approval endpoint stays in Phase 8.
- 2026-10-27. MCP startup and cursor scope. `Limits.mcp_startup_s` defaults to 15 and is also `[workers].mcp_startup_s` in `treefleet.toml`. The filesystem server is the worker venv interpreter with `PYTHONUNBUFFERED=1` and a minimal environment that keeps `SystemRoot`, `TEMP` and `TMP`. A stuck handshake raises `TimeoutError`. `scope_violation` and `git.cursor_warning` are events. Untracked `.cursor/` or `.cursorrules` fails the task before spawn. Tracked Cursor files are logged and not executed.
- 2026-10-27. Timing and summary. `StepTiming` is the payload of `worker.step`: `start`, `deepseek`, `cursor` (`timed_out`), `check`, and `commit`. `WorkerResult.summary` is built from git facts (path, insertions, deletions). The agent's text moves to `notes`. `WorkerDraft.notes` replaces `WorkerDraft.summary`. The worker accepts notes only after a `git_diff` tool call. `Limits.timeout_s` default is 180. The slowest measured cursor step was 41s and a direct cursor-agent call was 76s; 900 was long enough for a model to launch cursor over and over. `plan_approval` stays scheduled for Phase 8.
- 2026-10-27. Phase 3. `CursorRunResult` and `CursorUsage` record one headless `cursor-agent` invocation, including the CLI token fields. `WorkerDraft` is the JSON the reasoning model returns. `OutputLine` and the `output_line` event carry one redacted local line, max 200 characters. `plan_approval` stays scheduled for Phase 8.
- 2026-10-27. Worker model selection. `ModelChoice` matches `^[A-Za-z0-9._:/\-]{1,100}$`. `RunRequest.worker_model` defaults to `router` (UI and CLI label Auto). `TaskSpec.model_override` and `WorkerTaskEnvelope.cursor_model` are optional Cursor model ids. The envelope `model` field stays the DeepSeek reasoning model. `RouteDecision` gains `cursor_model`. Its `source` also accepts `override`, `run`, `router`, and `default`. Older values `jev` and `heuristic` still validate. `model_selected` is in the event vocabulary. `CursorRunResult`, `plan_approval`, and `output_line` stay scheduled for Phases 3 and 8. S10 measured `--model` and a token `usage` object. It did not list models, record a CLI auto id, or a usage pool. Until Phase 5, a `router` run uses `models.router.default_tier`.

## Architecture change: Cursor CLI as the coding engine
- Workers are CrewAI agents on DeepSeek that direct a headless `cursor-agent` in each worktree. Cursor writes all code. DeepSeek never edits files. Jev classifies.
- New spikes S10 (headless Cursor in a worktree) and S11 (non-interactive auth, container). Phase 0 gate now covers S1 to S11.
- `WorkerTaskEnvelope.cursor_model` is on the contract (2026-10-27). `CursorRunResult` and `output_line` landed in Phase 3. `worktree-fs-mcp` is read-only.

## Design locked
- Dark, AO-style board with Cursor-like surfaces. Details in `docs/design-direction.md`, static mock in `docs/mockup/index.html`.
- Folder-first CLI and UI, auto-detected checks with confirmation, plan approval on by default with an auto-run switch, read-only live output.
- Pending: the HTTP approval endpoint (Phase 8). `RunRequest.plan_approval` landed in Phase 4.
