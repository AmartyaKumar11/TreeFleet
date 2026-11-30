"""Revision policy: only TreeFleet's own checks and trusted comments start a revision."""

from __future__ import annotations

import pytest

from treefleet.pr.fake import FakeProvider
from treefleet.pr.loop import PollHooks, poll_once
from treefleet.pr.models import CheckRun, OpenPR

pytestmark = pytest.mark.phase11

TRUSTED = {"ada"}


def _setup(
    *,
    own: frozenset[str] | None = frozenset({"pytest"}),
    judge_verdict: str = "satisfied",
    paths: list[str] | None = None,
    bullets: list[str] | None = None,
) -> tuple[FakeProvider, OpenPR, PollHooks, list[str]]:
    fake = FakeProvider()
    pr = fake.open_pr("tf/run/alpha", "main", "Alpha", "body")
    item = OpenPR(task_id="alpha", number=pr.number, url=pr.url, head=pr.head, head_sha=pr.head_sha)
    revised: list[str] = []

    def revise(task_id: str, feedback: str) -> str:
        revised.append(feedback)
        sha = f"rev{len(revised)}"
        fake.set_state(pr.number, head_sha=sha, check_runs=(CheckRun("pytest", "completed", "success"),))
        return sha

    hooks = PollHooks(
        revise=revise,
        resolve_conflict=lambda _task: None,
        emit=lambda *_a: None,
        judge=lambda _t, _c, _d: (judge_verdict, "reason"),
        diff=lambda _task: "diff --git a/src/a.py b/src/a.py\n+x",
        own_checks=own,
        revision_paths=(lambda _task: paths) if paths is not None else None,
        task_scope=(lambda _task: (["src/**"], [])) if paths is not None else None,
        task_acceptance=(lambda _task: bullets) if bullets is not None else None,
    )
    return fake, item, hooks, revised


def _fail(fake: FakeProvider, item: OpenPR, *runs: CheckRun) -> None:
    fake.set_state(item.number, check_runs=tuple(runs), head_sha=item.head_sha)


def _kinds(hooks: PollHooks) -> list[str]:
    return [event[0] for event in hooks.events]


def test_third_party_failure_never_starts_a_revision() -> None:
    fake, item, hooks, revised = _setup()
    _fail(
        fake,
        item,
        CheckRun("pytest", "completed", "success"),
        CheckRun("GitGuardian Security Checks", "completed", "failure"),
    )
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert revised == []
    assert item.status == "open"
    assert item.rounds == {}
    events = [event for event in hooks.events if event[0] == "pr.external_check_failed"]
    assert len(events) == 1, "logged once per head, not once per poll"
    assert events[0][2] == {"number": item.number, "check": "GitGuardian Security Checks", "status": "failure"}
    assert "pr.revision_started" not in _kinds(hooks)


def test_a_third_party_failure_never_reaches_approved_green() -> None:
    fake, item, hooks, _revised = _setup()
    _fail(
        fake,
        item,
        CheckRun("pytest", "completed", "success"),
        CheckRun("some-bot", "completed", "failure"),
    )
    for _ in range(3):
        poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert item.status != "approved_green"


def test_own_check_failure_still_revises_and_feedback_names_only_own_checks() -> None:
    fake, item, hooks, revised = _setup()
    _fail(
        fake,
        item,
        CheckRun("pytest", "completed", "failure"),
        CheckRun("GitGuardian Security Checks", "completed", "failure"),
    )
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert len(revised) == 1
    assert "pytest" in revised[0]
    assert "GitGuardian" not in revised[0]
    assert "pr.external_check_failed" in _kinds(hooks)


def test_own_check_matches_a_workflow_job_name() -> None:
    fake, item, hooks, revised = _setup()
    _fail(fake, item, CheckRun("ci / pytest", "completed", "failure"))
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert len(revised) == 1


def test_trusted_comment_still_revises_when_a_third_party_check_is_failing() -> None:
    fake, item, hooks, revised = _setup()
    _fail(fake, item, CheckRun("GitGuardian Security Checks", "completed", "failure"))
    fake.add_comment(item.number, "ada", "please rename the helper")
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert len(revised) == 1
    assert "rename the helper" in revised[0]


def test_untrusted_comment_does_not_revise() -> None:
    fake, item, hooks, revised = _setup()
    fake.add_comment(item.number, "stranger", "please rename the helper")
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert revised == []


def test_no_configured_checks_means_no_check_driven_revision() -> None:
    fake, item, hooks, revised = _setup(own=frozenset())
    _fail(fake, item, CheckRun("pytest", "completed", "failure"))
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert revised == []
    assert "pr.external_check_failed" in _kinds(hooks)


# A revision is reviewed against the task's own scope and acceptance bullets.


def test_revision_that_leaves_the_allowed_paths_is_held_for_review() -> None:
    fake, item, hooks, revised = _setup(paths=["src/a.py", "docs/other.md"])
    _fail(fake, item, CheckRun("pytest", "completed", "failure"))
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert len(revised) == 1
    assert item.status == "needs_review"
    assert "pr.revision_out_of_scope" in _kinds(hooks)
    assert fake.posted == []


def test_revision_that_misses_an_acceptance_bullet_is_held_for_review() -> None:
    fake, item, hooks, _revised = _setup(
        paths=["src/a.py"], bullets=["greet() returns a greeting"], judge_verdict="unsatisfied"
    )
    _fail(fake, item, CheckRun("pytest", "completed", "failure"))
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert item.status == "needs_review"
    assert "pr.revision_unsatisfied" in _kinds(hooks)


def test_revision_in_scope_and_meeting_the_bullets_is_posted() -> None:
    fake, item, hooks, _revised = _setup(paths=["src/a.py"], bullets=["greet() returns a greeting"])
    _fail(fake, item, CheckRun("pytest", "completed", "failure"))
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert item.status == "open"
    assert len(fake.posted) == 1


def test_the_judge_sees_the_acceptance_bullets_not_only_the_failing_check() -> None:
    seen: list[str] = []
    fake, item, hooks, _revised = _setup(paths=["src/a.py"], bullets=["greet() returns a greeting"])
    hooks.judge = lambda _t, comment, _d: seen.append(comment) or ("satisfied", "ok")
    _fail(fake, item, CheckRun("pytest", "completed", "failure"))
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert seen and "greet() returns a greeting" in seen[0]


def test_comment_revision_is_vetted_too() -> None:
    fake, item, hooks, _revised = _setup(paths=["src/a.py", "README.md"])
    fake.add_comment(item.number, "ada", "please rename the helper")
    poll_once([item], fake, trusted=TRUSTED, hooks=hooks)
    assert item.status == "needs_review"
    assert "pr.revision_out_of_scope" in _kinds(hooks)
