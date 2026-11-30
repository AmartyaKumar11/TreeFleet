"""Poll only the pull requests this run opened."""

from __future__ import annotations

import concurrent.futures
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from treefleet.git.proofs import in_scope
from treefleet.guards.text import redact
from treefleet.pr.accept import classify_check, format_revision, parse_acceptance, revision_request
from treefleet.pr.models import CheckRun, OpenPR, PRState, TrackedComment
from treefleet.pr.safety import (
    EXTERNAL_REVIEW_MARKER,
    MARKER,
    PushRejected,
    comment_kind,
    delimited_feedback,
    public_text,
)
from treefleet.reactions import Action, Event, ReactionTable, default_table, resolve

_POLL_BACKOFF_S = (5.0, 15.0, 45.0)
_POLL_FAILS = 5

_DONE = frozenset({"merged", "cancelled"})


@dataclass
class PollHooks:
    """The stage supplies these. Tests pass plain functions. merge is not one of them."""

    revise: Callable[[str, str], str | None]
    resolve_conflict: Callable[[str], str | None]
    emit: Callable[[str, str, dict[str, object]], None]
    judge: Callable[[str, str, str], tuple[str, str]] | None = None
    diff: Callable[[str], str] | None = None
    login: str = ""
    trusted: set[str] = field(default_factory=set)
    trust_problem: str = ""
    trust_checked: bool = False
    # Names of the checks TreeFleet defines and runs (the configured check_ids). A failing check with
    # any other name is third-party: it is logged and never starts a revision. None keeps the old
    # behavior of treating every check as ours, and only a hand-built test hook leaves it None.
    own_checks: frozenset[str] | None = None
    # Vetting of a pushed revision: changed paths, the task's scope, and its acceptance bullets.
    revision_paths: Callable[[str], list[str]] | None = None
    task_scope: Callable[[str], tuple[list[str], list[str]]] | None = None
    task_acceptance: Callable[[str], list[str]] | None = None
    # Seconds left before the stage deadline, or None for no limit. poll_once sets it from its deadline.
    remaining: Callable[[], float | None] | None = None
    events: list[tuple[str, str, dict[str, object]]] = field(default_factory=list)

    def note(self, kind: str, task_id: str, payload: dict[str, object]) -> None:
        self.events.append((kind, task_id, payload))
        self.emit(kind, task_id, payload)


def check_parts(state: PRState) -> tuple[str, list[str]]:
    """Overall label plus any check value this table does not know."""
    if not state.check_runs:
        return "pending", []
    labels: list[str] = []
    unknown: list[str] = []
    for run in state.check_runs:
        label, raw = classify_check(status=run.status, conclusion=run.conclusion)
        labels.append(label)
        if raw:
            unknown.append(raw)
    if any(item == "failing" for item in labels):
        return "failing", unknown
    if unknown or any(item != "passing" for item in labels):
        return "pending", unknown
    return "passing", unknown


def check_label(state: PRState) -> str:
    return check_parts(state)[0]


def _green(runs: tuple[CheckRun, ...]) -> bool:
    if not runs:
        return False
    return all(classify_check(status=item.status, conclusion=item.conclusion)[0] == "passing" for item in runs)


def _is_own(name: str, own: frozenset[str]) -> bool:
    """A check is ours when its name is a configured check id, alone or as the last part of 'workflow / job'."""
    lowered = name.strip().lower()
    last = lowered.rsplit(" / ", 1)[-1].strip()
    return any(lowered == known.lower() or last == known.lower() for known in own)


def failing_runs(state: PRState, hooks: PollHooks) -> tuple[list[CheckRun], list[CheckRun]]:
    """Failing check runs split into (ours, third-party). With no configured set, every one is ours."""
    failing = [
        run for run in state.check_runs if classify_check(status=run.status, conclusion=run.conclusion)[0] == "failing"
    ]
    if hooks.own_checks is None:
        return failing, []
    own = hooks.own_checks
    return [run for run in failing if _is_own(run.name, own)], [run for run in failing if not _is_own(run.name, own)]


def _note_external(item: OpenPR, runs: list[CheckRun], state: PRState, hooks: PollHooks) -> None:
    """Log each third-party failure once per head. Names and states only. A third party never starts a revision."""
    for run in runs:
        status = run.conclusion or run.status
        key = f"{state.head_sha}:{run.name}:{status}"
        if key in item.external_failures:
            continue
        item.external_failures.append(key)
        hooks.note(
            "pr.external_check_failed",
            item.task_id,
            {"number": item.number, "check": public_text(run.name)[:80], "status": public_text(status)[:40]},
        )


class PollItemError(Exception):
    """One pull request's poll raised. The loop records it and keeps running."""

    def __init__(self, task_id: str, cause: BaseException) -> None:
        self.task_id = task_id
        super().__init__(task_id)
        self.cause = cause


def poll_message(exc: BaseException) -> str:
    text, _count = redact(str(exc))
    return " ".join(text.split())[:300]


def poll_once(
    opened: list[OpenPR],
    provider: object,
    *,
    trusted: set[str],
    table: ReactionTable | None = None,
    auto_merge: bool = False,
    hooks: PollHooks,
    deadline: float | None = None,
    now: Callable[[], float] = time.monotonic,
) -> None:
    """Read get_pr and list_comments only for numbers in `opened`.

    With a deadline, it is checked before each pull request. Past it, the rest are marked needs_review
    and left alone. The same deadline bounds every revision through hooks.remaining.
    """
    policy = table or default_table()
    hooks.remaining = None if deadline is None else (lambda: deadline - now())
    for item in opened:
        if item.status in _DONE:
            continue
        if deadline is not None and now() >= deadline:
            _deadline_hold(item, hooks, "stage deadline reached before this pull request was polled")
            continue
        try:
            _poll_item(item, provider, trusted=trusted, policy=policy, auto_merge=auto_merge, hooks=hooks)
        except PushRejected as exc:
            _push_rejected(item, exc, hooks)
        except Exception as exc:
            raise PollItemError(item.task_id, exc) from exc


class DeadlineReached(RuntimeError):
    """The stage deadline left no time for a revision. This is not a revision round."""


def _deadline_hold(item: OpenPR, hooks: PollHooks, reason: str) -> None:
    """Out of time. Mark the pull request for a person and say why. Never a revision round."""
    item.status = "needs_review"
    item.unresolved = True
    item.pending_revision = False
    item.last_failure = reason[:1800]
    hooks.note("pr.deadline_reached", item.task_id, {"number": item.number, "reason": reason[:300]})


def _bounded[T](hooks: PollHooks, call: Callable[[], T]) -> T:
    """Run a revision hook inside the time that is left. Raises DeadlineReached when none is or it runs out."""
    left = hooks.remaining() if hooks.remaining is not None else None
    if left is None:
        return call()
    if left <= 0:
        raise DeadlineReached("no time left to start a revision")
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = pool.submit(call)
    try:
        return future.result(timeout=left)
    except concurrent.futures.TimeoutError as exc:
        raise DeadlineReached("the stage deadline passed during the revision") from exc
    finally:
        # Never wait for a revision that overran. The worker is cleaned up by its own timeouts.
        pool.shutdown(wait=False, cancel_futures=True)


def _push_rejected(item: OpenPR, exc: PushRejected, hooks: PollHooks) -> None:
    """The remote branch moved and could not be merged. Stop revising this PR. Never force."""
    item.status = "needs_review"
    item.unresolved = True
    item.pending_revision = False
    item.last_failure = public_text(exc.reason)[:1800]
    hooks.note("pr.push_rejected", item.task_id, {"number": item.number, "reason": exc.reason[:300]})


def _is_external_review(comment: object) -> bool:
    return str(getattr(comment, "body", "")).lstrip("﻿ \t\r\n").startswith(EXTERNAL_REVIEW_MARKER)


def _poll_item(
    item: OpenPR,
    provider: object,
    *,
    trusted: set[str],
    policy: ReactionTable,
    auto_merge: bool,
    hooks: PollHooks,
) -> None:
    state = provider.get_pr(item.number)  # type: ignore[attr-defined]
    if state.head_sha and item.head and not str(item.head).startswith("tf/"):
        return
    if state.state == "merged":
        item.status = "merged"
        hooks.note("pr.merged", item.task_id, {"number": item.number})
        return
    if state.state == "closed":
        item.status = "cancelled"
        hooks.note("pr.closed", item.task_id, {"number": item.number, "reason": "pull request closed"})
        return
    comments = provider.list_comments(item.number, item.last_comment_id)  # type: ignore[attr-defined]
    acted = False
    for comment in comments:
        item.last_comment_id = max(item.last_comment_id, comment.id)
        kind = comment_kind(comment, trusted, opened_at=item.opened_at)
        if kind not in {"own", "stale"} and _is_external_review(comment):
            # The external reviewer fixes its own findings. A second fixer here would fight it.
            hooks.note("pr.external_review_seen", item.task_id, {"comment_id": comment.id})
            continue
        if kind != "trusted":
            hooks.note(
                "pr.comment_ignored",
                item.task_id,
                {
                    "author": comment.author,
                    "number": item.number,
                    "reason": kind,
                    "comment_id": comment.id,
                    "created_at": comment.created_at,
                },
            )
            continue
        _on_comment(item, comment, provider, policy, hooks)
        acted = True
    previous_head = item.head_sha
    label, unknown = check_parts(state)
    for value in unknown:
        hooks.note("pr.unknown_check_state", item.task_id, {"value": value, "number": item.number})
    head_changed = bool(state.head_sha) and state.head_sha != previous_head
    label_changed = item.checks != label
    if state.head_sha:
        item.head_sha = state.head_sha
    if acted or item.status in _DONE or item.status == "needs_review":
        _publish_checks(item, state, label, hooks, changed=head_changed or label_changed)
        return
    if state.mergeable == "CONFLICTING":
        _on_conflict(item, provider, policy, hooks)
        return
    if label == "failing" and state.head_sha == previous_head and item.checks != "revising":
        own_failed, external_failed = failing_runs(state, hooks)
        _note_external(item, external_failed, state, hooks)
        if own_failed:
            _on_checks(item, provider, policy, hooks, failed=own_failed if hooks.own_checks is not None else None)
            return
        # Only third-party checks failed. Record the head's state and keep waiting; never revise.
        _publish_checks(item, state, label, hooks, changed=head_changed or label_changed)
        return
    if (
        label == "passing"
        and state.mergeable != "CONFLICTING"
        and not item.pending_revision
        and item.status != "approved_green"
    ):
        _on_green(item, provider, policy, auto_merge, hooks)
        return
    _publish_checks(item, state, label, hooks, changed=head_changed or label_changed)


def _publish_checks(
    item: OpenPR,
    state: object,
    label: str,
    hooks: PollHooks,
    *,
    changed: bool,
) -> None:
    """Record the current head's checks without treating that as approval."""
    if not changed or (item.checks == "revising" and label == "failing"):
        return
    item.checks = label
    hooks.note(
        "pr.checks",
        item.task_id,
        {
            "checks": label,
            "number": item.number,
            "sha": getattr(state, "head_sha", ""),
            "approved": False,
        },
    )


def _attempt(item: OpenPR, name: str) -> int:
    item.rounds[name] = item.rounds.get(name, 0) + 1
    return item.rounds[name]


def _exhausted(item: OpenPR, summary: str, hooks: PollHooks) -> None:
    item.status = "needs_review"
    item.last_failure = public_text(summary)[:1800]
    hooks.note("pr.checks", item.task_id, {"status": "needs_review", "number": item.number})


def _diff(item: OpenPR, hooks: PollHooks) -> str:
    if hooks.diff is None:
        return ""
    return hooks.diff(item.task_id)


def _post(item: OpenPR, provider: object, attempt: int, diff: str, request: str) -> None:
    provider.post_comment(item.number, format_revision(attempt, diff, request))  # type: ignore[attr-defined]


class AcceptanceUnavailable(RuntimeError):
    """The reviewer cannot be asked. This is not a revision round."""

    def __init__(self, reason: str = "reviewer unavailable") -> None:
        self.reason = reason
        super().__init__(reason)


class CheckUnavailable(RuntimeError):
    """A check could not start. This is not a revision round."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class WorkerStartFailed(RuntimeError):
    """The worker exited before its first step. This is not a revision round."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _revise(item: OpenPR, feedback: str, provider: object, hooks: PollHooks, *, attempt: int) -> str | None:
    """Push one revision. None means the worker made no commit."""
    item.pending_revision = True
    hooks.note("pr.revision_started", item.task_id, {"attempt": attempt, "number": item.number})
    try:
        new_sha = _bounded(hooks, lambda: hooks.revise(item.task_id, feedback))
    except DeadlineReached as exc:
        _deadline_hold(item, hooks, str(exc))
        raise
    except (WorkerStartFailed, PushRejected):
        item.pending_revision = False
        raise
    except CheckUnavailable as exc:
        item.pending_revision = False
        item.status = "needs_review"
        item.unresolved = True
        item.last_failure = exc.reason[:1800]
        hooks.note("check.unavailable", item.task_id, {"task": item.task_id, "reason": exc.reason[:300]})
        raise
    item.pending_revision = False
    if not new_sha:
        hooks.note(
            "pr.revision_failed",
            item.task_id,
            {"task": item.task_id, "reason": "revision made no commit"},
        )
        return None
    item.head_sha = new_sha
    item.checks = "pending"
    item.unresolved = False
    if item.status == "approved_green":
        item.status = "open"
    hooks.note("pr.revision_pushed", item.task_id, {"attempt": attempt, "sha": new_sha, "number": item.number})
    return new_sha


def _judge(item: OpenPR, body: str, diff: str, hooks: PollHooks) -> tuple[str, str]:
    if hooks.judge is None:
        raise AcceptanceUnavailable("reviewer unavailable")
    try:
        verdict, reason = hooks.judge(item.task_id, body, diff)
    except AcceptanceUnavailable:
        raise
    except Exception as exc:
        raise AcceptanceUnavailable("reviewer unavailable") from exc
    if verdict not in {"satisfied", "unsatisfied"}:
        verdict, reason = parse_acceptance(verdict)
    reason = public_text(reason)[:120] or "does not match the request"
    if body and body in reason:
        reason = "matches the request" if verdict == "satisfied" else "does not match the request"
    return verdict, reason


def _unavailable(item: OpenPR, tracked: TrackedComment, hooks: PollHooks, reason: str) -> None:
    """Needs you, with no round spent and no 'not satisfied' comment."""
    why = reason or "reviewer unavailable"
    tracked.status = "needs_human"
    tracked.reason = why[:1800]
    item.status = "needs_review"
    item.unresolved = True
    item.pending_revision = False
    item.last_failure = tracked.reason
    hooks.note("acceptance.unavailable", item.task_id, {"task": item.task_id, "reason": why[:300]})


def _reviewer_block(hooks: PollHooks) -> str:
    """Only the shared builder marks a missing judge. A raw hook still runs the worker."""
    return str(getattr(hooks.judge, "blocked_reason", "") or "")


def _satisfy(item: OpenPR, tracked: TrackedComment, provider: object, table: ReactionTable, hooks: PollHooks) -> None:
    """Revise until the reviewer is satisfied or the comment's rounds are spent."""
    blocked = _reviewer_block(hooks)
    if blocked:
        _unavailable(item, tracked, hooks, blocked)
        return
    limit = resolve(Event.pr_comment, 1, table).max_attempts
    while tracked.status != "satisfied" and tracked.rounds_used < limit:
        feedback = revision_request(tracked.body, reason=tracked.reason)
        try:
            sha = _revise(item, feedback, provider, hooks, attempt=tracked.rounds_used + 1)
        except (CheckUnavailable, DeadlineReached):
            return
        except WorkerStartFailed as exc:
            tracked.status = "needs_human"
            tracked.reason = exc.reason[:1800]
            item.status = "needs_review"
            item.unresolved = True
            item.pending_revision = False
            item.last_failure = tracked.reason
            hooks.note(
                "worker.start_failed",
                item.task_id,
                {"task": item.task_id, "reason": exc.reason[:300]},
            )
            return
        if sha is None:
            tracked.rounds_used += 1
            tracked.status = "unsatisfied"
            tracked.reason = "revision made no commit"
            continue
        diff = _diff(item, hooks)
        try:
            verdict, reason = _judge(item, tracked.body, diff, hooks)
        except AcceptanceUnavailable as exc:
            _unavailable(item, tracked, hooks, exc.reason or "reviewer unavailable")
            return
        problem = _vet_revision(item, hooks) if verdict == "satisfied" else ""
        if problem:
            tracked.rounds_used += 1
            tracked.status = "needs_human"
            tracked.reason = problem[:1800]
            _hold_for_review(item, problem, hooks)
            return
        tracked.rounds_used += 1
        tracked.reason = reason
        tracked.status = verdict
        request = "satisfied" if verdict == "satisfied" else f"not satisfied ({reason[:120]})"
        _post(item, provider, tracked.rounds_used, diff, request)
    if tracked.status != "satisfied":
        tracked.status = "needs_human"
        item.status = "needs_review"
        item.unresolved = True
        item.last_failure = tracked.reason[:1800]
        hooks.note(
            "pr.checks",
            item.task_id,
            {"status": "needs_review", "number": item.number, "reason": tracked.reason[:300]},
        )


def _on_comment(item: OpenPR, comment: object, provider: object, table: ReactionTable, hooks: PollHooks) -> None:
    body = str(getattr(comment, "body", ""))
    comment_id = int(getattr(comment, "id", 0))
    existing = next((row for row in item.comments if row.id == comment_id), None)
    if existing is not None and existing.status in {"needs_human", "satisfied"}:
        return
    attempt = _attempt(item, "pr_comment")
    decision = resolve(Event.pr_comment, attempt, table)
    hooks.note(
        "pr.comment_seen",
        item.task_id,
        {"comment_id": comment_id, "number": item.number, "attempt": attempt},
    )
    hooks.note("pr.comment", item.task_id, {"author_trusted": True, "number": item.number, "attempt": attempt})
    if existing is None:
        tracked = TrackedComment(id=comment_id, body=body)
        item.comments.append(tracked)
    else:
        existing.body = body
        tracked = existing
    item.unresolved = True
    if decision.action != Action.send_to_agent:
        tracked.status = "needs_human"
        _exhausted(item, "round limit reached", hooks)
        return
    _satisfy(item, tracked, provider, table, hooks)


def _vet_revision(item: OpenPR, hooks: PollHooks) -> str:
    """Review a pushed revision against the task's own scope and acceptance bullets, not only its trigger.

    Returns "" when it passes or nothing is configured, else a short public reason. The scope test is
    plain code. The acceptance test asks the reviewer; an unavailable reviewer is logged and does not block,
    because cost fails open.
    """
    if hooks.revision_paths is not None and hooks.task_scope is not None:
        allowed, denied = hooks.task_scope(item.task_id)
        outside = [path for path in hooks.revision_paths(item.task_id) if not in_scope(path, allowed, denied)]
        if outside:
            hooks.note(
                "pr.revision_out_of_scope",
                item.task_id,
                {"number": item.number, "count": len(outside), "paths": [public_text(p)[:120] for p in outside[:5]]},
            )
            return f"revision changed {len(outside)} file(s) outside the task scope"
    bullets = hooks.task_acceptance(item.task_id) if hooks.task_acceptance is not None else []
    if bullets and hooks.judge is not None and not _reviewer_block(hooks):
        criteria = "The revision must still satisfy every acceptance criterion:\n" + "\n".join(
            f"- {b}" for b in bullets
        )
        try:
            verdict, reason = _judge(item, criteria, _diff(item, hooks), hooks)
        except AcceptanceUnavailable as exc:
            hooks.note("pr.revision_review_skipped", item.task_id, {"number": item.number, "reason": exc.reason[:120]})
            return ""
        if verdict != "satisfied":
            hooks.note("pr.revision_unsatisfied", item.task_id, {"number": item.number, "reason": reason[:120]})
            return f"revision does not meet the acceptance criteria ({reason[:120]})"
    return ""


def _hold_for_review(item: OpenPR, reason: str, hooks: PollHooks) -> None:
    item.status = "needs_review"
    item.unresolved = True
    item.pending_revision = False
    item.last_failure = public_text(reason)[:1800]
    hooks.note("pr.checks", item.task_id, {"status": "needs_review", "number": item.number, "reason": reason[:300]})


def _on_checks(
    item: OpenPR,
    provider: object,
    table: ReactionTable,
    hooks: PollHooks,
    failed: list[CheckRun] | None = None,
) -> None:
    attempt = _attempt(item, "checks_failed")
    decision = resolve(Event.checks_failed, attempt, table)
    if failed is None:
        summary = provider.get_failed_check_summary(item.number)  # type: ignore[attr-defined]
    else:
        summary = "\n".join(f"{run.name} {run.conclusion or run.status}" for run in failed)[:1800]
    item.checks = "failing"
    hooks.note("pr.checks", item.task_id, {"checks": "failing", "number": item.number, "attempt": attempt})
    if decision.action != Action.send_to_agent:
        item.checks = "revising"
        _exhausted(item, summary, hooks)
        return
    item.checks = "revising"
    try:
        sha = _revise(item, delimited_feedback(summary or "a check failed"), provider, hooks, attempt=attempt)
    except (CheckUnavailable, DeadlineReached):
        return
    if sha is None:
        return
    problem = _vet_revision(item, hooks)
    if problem:
        _hold_for_review(item, problem, hooks)
        return
    _post(item, provider, attempt, _diff(item, hooks), "not satisfied (a check failed)")


def _on_conflict(item: OpenPR, provider: object, table: ReactionTable, hooks: PollHooks) -> None:
    if item.checks == "conflict":
        return
    attempt = _attempt(item, "merge_conflict")
    decision = resolve(Event.merge_conflict, attempt, table)
    hooks.note("pr.conflict", item.task_id, {"number": item.number, "attempt": attempt})
    if decision.action != Action.send_to_agent:
        item.checks = "conflict"
        _exhausted(item, "merge conflict", hooks)
        return
    item.checks = "conflict"
    hooks.note(
        "pr.revision_started", item.task_id, {"attempt": attempt, "number": item.number, "reason": "merge_conflict"}
    )
    try:
        new_sha = _bounded(hooks, lambda: hooks.resolve_conflict(item.task_id))
    except DeadlineReached as exc:
        _deadline_hold(item, hooks, str(exc))
        return
    if not new_sha:
        hooks.note(
            "pr.revision_failed",
            item.task_id,
            {"task": item.task_id, "reason": "revision made no commit"},
        )
        return
    item.head_sha = new_sha
    item.checks = "pending"
    _post(item, provider, attempt, _diff(item, hooks), "satisfied")
    hooks.note("pr.revision_pushed", item.task_id, {"attempt": attempt, "sha": new_sha, "number": item.number})


def _comments_block(item: OpenPR) -> bool:
    return item.pending_revision or any(comment.status != "satisfied" for comment in item.comments)


def _on_green(item: OpenPR, provider: object, table: ReactionTable, auto_merge: bool, hooks: PollHooks) -> None:
    item.checks = "passing"
    hooks.note("pr.checks_green", item.task_id, {"number": item.number, "checks": "passing"})
    if _comments_block(item) or item.unresolved:
        return
    decision = resolve(Event.approved_green, 1, table)
    action = decision.action
    if Event.approved_green.value in table.defaults and action == Action.ignore:
        action = Action.notify
    item.status = "approved_green"
    hooks.note(
        "pr.checks",
        item.task_id,
        {"checks": "passing", "approved": True, "action": action.value, "number": item.number},
    )
    if auto_merge:
        provider.merge(item.number)  # type: ignore[attr-defined]


def awaiting(opened: list[OpenPR]) -> bool:
    return any(item.status not in _DONE for item in opened)


def pr_comment_body_has_marker(body: str) -> bool:
    return MARKER in body
