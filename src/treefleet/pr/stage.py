"""Open and watch this run's pull requests. Shared code: no agent framework imports."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from treefleet.git.refs import BaseDrift
from treefleet.pr.config import PrSettings
from treefleet.pr.loop import (
    _POLL_BACKOFF_S,
    _POLL_FAILS,
    PollHooks,
    PollItemError,
    awaiting,
    poll_message,
    poll_once,
)
from treefleet.pr.models import PR, OpenPR
from treefleet.pr.preflight import external_hook_block
from treefleet.pr.safety import PrSafetyError, PushRejected, pr_body, push_refspec, task_branch
from treefleet.pr.trust import trusted_logins

Push = Callable[[str], str]


_NON_FF_MARKERS = ("non-fast-forward", "fetch first", "tip of your current branch is behind")
_FETCH_TIMEOUT_S = 120


def _non_fast_forward(proc: object) -> bool:
    text = f"{getattr(proc, 'stderr', '')}\n{getattr(proc, 'stdout', '')}".lower()
    return any(marker in text for marker in _NON_FF_MARKERS)


def merge_remote_tip(worktree: Path, branch: str) -> None:
    """Merge the remote branch tip into the task worktree. A fast-forward or a clean merge only.

    Raises PushRejected when the remote is not ahead, cannot be fetched, or does not merge cleanly.
    """
    from treefleet.git.worktrees import run_git

    fetched = run_git(["fetch", "origin", branch], cwd=worktree, timeout=_FETCH_TIMEOUT_S)
    if fetched.returncode != 0:
        raise PushRejected("remote branch could not be fetched")
    tip = run_git(["rev-parse", "FETCH_HEAD"], cwd=worktree)
    if tip.returncode != 0 or not tip.stdout.strip():
        raise PushRejected("remote branch could not be fetched")
    behind = run_git(["merge-base", "--is-ancestor", tip.stdout.strip(), "HEAD"], cwd=worktree)
    if behind.returncode == 0:
        raise PushRejected("push rejected but the remote branch is not ahead")
    merged = run_git(["merge", "--no-edit", tip.stdout.strip()], cwd=worktree, timeout=_FETCH_TIMEOUT_S)
    if merged.returncode != 0:
        run_git(["merge", "--abort"], cwd=worktree)
        raise PushRejected("remote branch changes do not merge cleanly")


def git_push(repo: Path, run_id: str, task_id: str, settings: PrSettings, worktree: Path | None = None) -> str:
    """Push exactly tf/<run>/<task>. The remote URL is checked and never returned.

    A non-fast-forward rejection fetches the remote branch, merges it into the task worktree, and retries
    the push once. It never forces. Any other failure raises PrSafetyError.
    """
    from treefleet.git.worktrees import run_git

    remote = run_git(["remote", "get-url", "origin"], cwd=repo)
    if remote.returncode != 0:
        raise PrSafetyError("origin does not match pr.repo")
    args = push_refspec(
        run_id,
        task_id,
        remote_url=remote.stdout.strip(),
        configured_repo=settings.repo,
        base=settings.base,
    )
    branch = task_branch(run_id, task_id)
    pushed = run_git(args, cwd=repo, timeout=_FETCH_TIMEOUT_S)
    if pushed.returncode != 0:
        if not _non_fast_forward(pushed):
            raise PrSafetyError("git push failed")
        if worktree is None or not worktree.is_dir():
            raise PushRejected("push rejected and the task worktree is not available to merge into")
        merge_remote_tip(worktree, branch)
        retried = run_git(args, cwd=repo, timeout=_FETCH_TIMEOUT_S)
        if retried.returncode != 0:
            raise PushRejected("push rejected again after merging the remote branch")
    sha = run_git(["rev-parse", branch], cwd=repo)
    if sha.returncode != 0 or not sha.stdout.strip():
        raise PrSafetyError("git push failed")
    return sha.stdout.strip()


def _existing_pr(provider: object, branch: str, base: str) -> PR | None:
    """The open PR already on GitHub for this head, or None. A provider with no lookup returns None."""
    finder = getattr(provider, "find_open_pr", None)
    if not callable(finder):
        return None
    try:
        found = finder(branch, base)
    except Exception:
        return None
    return found if isinstance(found, PR) else None


def drive(
    tasks: list[dict[str, str]],
    provider: object,
    hooks: PollHooks,
    settings: PrSettings,
    *,
    run_id: str,
    remote_url: str,
    push: Push,
    login: str,
    hook_hosts: list[str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
    deadline: float | None = None,
    base_check: Callable[[], BaseDrift | None] | None = None,
) -> tuple[list[OpenPR], str]:
    """Push, open, and poll. Returns the pull requests and done, timed_out, pr_poll_failed or watch_skipped.

    ``base_check`` runs once before the first push. When it reports that the base branch moved after the run
    started, every task gets a ``pr.base_behind`` event and every pull request body carries the same note. The
    branches are not rebased and the pull requests are still opened.
    """
    if not settings.enabled:
        return [], "done"
    blocked = external_hook_block(settings, list(hook_hosts or []))
    if blocked:
        raise PrSafetyError(blocked)
    # login is only for a provider with no user() lookup. GhProvider and FakeProvider both have one.
    # Hooks from the shared builder already resolved this. Raw test hooks have not.
    if hooks.trust_checked:
        trusted, problem = set(hooks.trusted), hooks.trust_problem
    else:
        trusted, problem = trusted_logins(
            settings,
            provider,
            fallback="" if callable(getattr(provider, "user", None)) else login,
        )
    if problem:
        for task in tasks:
            hooks.note("pr.trust_unresolved", task["id"], {"reason": problem})
        return [], "needs_review"
    drift: BaseDrift | None = None
    if base_check is not None:
        try:
            drift = base_check()
        except Exception:
            # The check itself broke. Say it could not be made instead of passing as current.
            drift = BaseDrift(base=settings.base, started_sha="", current_sha="", behind=None)
    base_note = drift.detail if drift is not None else ""
    if drift is not None:
        for task in tasks:
            hooks.note(
                "pr.base_behind",
                task["id"],
                {"note": drift.note, "detail": drift.detail, "behind": drift.behind, "base": drift.base},
            )
    opened: list[OpenPR] = []
    for task in tasks:
        task_id = task["id"]
        branch = task_branch(run_id, task_id)
        # Build the refspec even when push is injected, so a bad remote still aborts.
        push_refspec(run_id, task_id, remote_url=remote_url, configured_repo=settings.repo, base=settings.base)
        try:
            sha = push(task_id)
        except PushRejected as exc:
            hooks.note("pr.push_rejected", task_id, {"reason": exc.reason[:300]})
            raise
        body = pr_body(
            goal=task.get("goal", ""),
            purpose=task.get("purpose", ""),
            scope=task.get("scope", ""),
            verdict=task.get("verdict", ""),
            checks=task.get("checks", ""),
            run_id=run_id,
            task_id=task_id,
            plan=task.get("plan", ""),
            acceptance=[line for line in task.get("acceptance", "").split("\n") if line.strip()],
            base_note=base_note,
        )

        def on_retry(attempt: int, reason_class: str) -> None:
            hooks.note(
                "pr.open_retry",
                task_id,
                {"attempt": attempt, "reason_class": reason_class},
            )

        try:
            pr = provider.open_pr(  # type: ignore[call-arg]
                branch,
                settings.base,
                task.get("title") or task_id,
                body,
                on_retry=on_retry,
            )
        except Exception as exc:
            # A create can fail after GitHub made the PR. Adopt it instead of recording a failure.
            pr = _existing_pr(provider, branch, settings.base)
            if pr is None:
                # Emit before re-raise so the board leaves "review" and shows a PR-stage failure.
                hooks.note(
                    "pr.open_failed",
                    task_id,
                    {
                        "reason": str(exc)[:300],
                        "base": settings.base,
                        "head": branch,
                    },
                )
                raise
        item = OpenPR(
            task_id=task_id,
            number=pr.number,
            url=pr.url,
            head=branch,
            head_sha=sha or pr.head_sha,
            opened_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        opened.append(item)
        opened_payload: dict[str, object] = {"number": pr.number, "url": pr.url, "sha": item.head_sha}
        if getattr(pr, "adopted", False):
            opened_payload["adopted"] = True
        hooks.note("pr.opened", task_id, opened_payload)
    if not settings.watch:
        # Demo and hand-off mode: the pull requests are open, so stop here and let the report list them.
        for item in opened:
            hooks.note("pr.watch_skipped", item.task_id, {"number": item.number, "url": item.url})
        return opened, "watch_skipped"
    outcome = poll_until(
        opened,
        provider,
        hooks,
        settings,
        trusted=trusted,
        sleep=sleep,
        now=now,
        deadline=deadline,
    )
    return opened, outcome


def poll_until(
    opened: list[OpenPR],
    provider: object,
    hooks: PollHooks,
    settings: PrSettings,
    *,
    trusted: set[str] | None = None,
    login: str = "",
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
    deadline: float | None = None,
) -> str:
    """Keep polling until every pull request is merged or closed, or the deadline passes."""
    known = set(settings.trusted_commenters) if trusted is None else trusted
    if not known and login:
        known = {login}
    end = now() + settings.max_wait_minutes * 60 if deadline is None else deadline
    consecutive = 0
    while awaiting(opened):
        try:
            poll_once(
                opened,
                provider,
                trusted=known,
                auto_merge=settings.auto_merge,
                hooks=hooks,
                # A stage handed an already-passed deadline still gets one look at its pull requests.
                deadline=end if now() < end else None,
                now=now,
            )
        except Exception as exc:
            consecutive += 1
            task_id = exc.task_id if isinstance(exc, PollItemError) else ""
            cause = exc.cause if isinstance(exc, PollItemError) else exc
            hooks.note(
                "pr.poll_error",
                task_id,
                {"task": task_id, "message": poll_message(cause), "consecutive": consecutive},
            )
            if consecutive >= _POLL_FAILS:
                _give_up(opened, task_id, hooks)
                return "pr_poll_failed"
            sleep(_POLL_BACKOFF_S[min(consecutive - 1, len(_POLL_BACKOFF_S) - 1)])
            continue
        consecutive = 0
        if not awaiting(opened):
            return "done"
        if now() >= end:
            return "timed_out"
        sleep(settings.poll_seconds)
    return "done"


def _give_up(opened: list[OpenPR], task_id: str, hooks: PollHooks) -> None:
    affected = [item for item in opened if item.task_id == task_id and item.status not in {"merged", "cancelled"}]
    if not affected:
        affected = [item for item in opened if item.status not in {"merged", "cancelled"}]
    for item in affected:
        item.status = "needs_review"
        hooks.note("pr.poll_failed", item.task_id, {"reason": "PR polling failed", "number": item.number})
    notify = task_id or (affected[0].task_id if affected else "")
    hooks.note(
        "reaction.fired",
        notify,
        {"event": "pr_poll_failed", "task": notify, "action": "notify", "attempt": _POLL_FAILS, "escalate": False},
    )


_TIMED = ("pr.comment_seen", "pr.revision_started", "pr.revision_pushed", "pr.checks_green")


def timings_for(events_path: Path, task_id: str) -> dict[str, str]:
    """First timestamp of each pull-request timing event for one task."""
    found: dict[str, str] = {}
    if not events_path.is_file():
        return found
    for line in events_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("task_id") != task_id:
            continue
        kind = str(event.get("type") or "")
        if kind in _TIMED and kind not in found:
            found[kind] = str(event.get("ts") or "")
    return found


def status_lines(tasks: list[dict[str, object]]) -> list[str]:
    """One row per task. No comment text and no tokens."""
    rows: list[str] = []
    for task in tasks:
        number = task.get("pr_number") or "-"
        row = (
            f"{task.get('task_id')} pr={number} status={task.get('pr_status') or task.get('status') or '-'} "
            f"checks={task.get('pr_checks') or '-'}"
        )
        timings = task.get("timings")
        if isinstance(timings, dict):
            for kind in _TIMED:
                if timings.get(kind):
                    row += f" {kind}={timings[kind]}"
        rows.append(row)
    return rows


def merge_task(provider: object, number: int) -> None:
    """The CLI merge command. The poller does not call this."""
    provider.merge(number)  # type: ignore[attr-defined]
