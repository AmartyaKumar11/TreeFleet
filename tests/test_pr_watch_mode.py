"""[pr] watch = false returns after the PRs open. watch = true is bounded by the stage deadline."""

from __future__ import annotations

import threading
import time

import pytest

from treefleet.pr.config import PrSettings, load_pr
from treefleet.pr.fake import FakeProvider
from treefleet.pr.loop import PollHooks, poll_once
from treefleet.pr.models import CheckRun, OpenPR
from treefleet.pr.stage import drive, poll_until

pytestmark = pytest.mark.phase11

URL = "https://github.com/octo/demo.git"


def _settings(**updates: object) -> PrSettings:
    base: dict[str, object] = {"enabled": True, "repo": "octo/demo", "base": "main", "poll_seconds": 5}
    base.update(updates)
    return PrSettings.model_validate(base)


def _tasks() -> list[dict[str, str]]:
    return [
        {"id": "alpha", "title": "Alpha", "goal": "ship alpha", "scope": "src/a.py", "verdict": "approve"},
        {"id": "beta", "title": "Beta", "goal": "ship beta", "scope": "src/b.py", "verdict": "approve"},
    ]


def _hooks(revise: object = None) -> PollHooks:
    return PollHooks(
        revise=revise or (lambda _t, _f: "sha-new"),  # type: ignore[arg-type]
        resolve_conflict=lambda _t: None,
        emit=lambda *_a: None,
        judge=lambda _t, _c, _d: ("satisfied", "ok"),
        own_checks=frozenset({"pytest"}),
    )


def test_watch_defaults_to_true_and_loads_false() -> None:
    assert PrSettings().watch is True
    assert load_pr({"enabled": True, "repo": "o/n", "base": "main", "watch": False}).watch is False


def test_watch_false_returns_right_after_the_prs_open() -> None:
    fake = FakeProvider()
    fake.login = "ada"
    hooks = _hooks()
    slept: list[float] = []
    opened, outcome = drive(
        _tasks(),
        fake,
        hooks,
        _settings(watch=False),
        run_id="run",
        remote_url=URL,
        push=lambda task_id: f"sha-{task_id}",
        login="ada",
        sleep=slept.append,
        now=lambda: 0.0,
    )
    assert outcome == "watch_skipped"
    assert [item.task_id for item in opened] == ["alpha", "beta"]
    assert all(item.url for item in opened)
    skipped = [event for event in hooks.events if event[0] == "pr.watch_skipped"]
    assert [event[1] for event in skipped] == ["alpha", "beta"]
    assert skipped[0][2]["url"] == opened[0].url
    assert fake.reads == [], "no get_pr or list_comments after opening"
    assert slept == []
    assert fake.merged == []


def test_watch_true_still_polls() -> None:
    fake = FakeProvider()
    fake.login = "ada"
    hooks = _hooks()
    _opened, outcome = drive(
        _tasks()[:1],
        fake,
        hooks,
        _settings(),
        run_id="run",
        remote_url=URL,
        push=lambda task_id: f"sha-{task_id}",
        login="ada",
        sleep=lambda _s: None,
        now=lambda: 0.0,
        deadline=0.0,
    )
    assert outcome == "timed_out"
    assert fake.reads, "watch = true polls at least once"
    assert not any(event[0] == "pr.watch_skipped" for event in hooks.events)


def _opened(fake: FakeProvider, name: str = "alpha") -> OpenPR:
    pr = fake.open_pr(f"tf/run/{name}", "main", name, "body")
    return OpenPR(task_id=name, number=pr.number, url=pr.url, head=pr.head, head_sha=pr.head_sha)


def test_deadline_is_checked_before_each_pull_request() -> None:
    fake = FakeProvider()
    first, second = _opened(fake, "alpha"), _opened(fake, "beta")
    clock = [0.0]
    hooks = _hooks()
    real_get = fake.get_pr

    def get_pr(number: int):  # type: ignore[no-untyped-def]
        clock[0] = 100.0  # polling the first item uses up the time
        return real_get(number)

    fake.get_pr = get_pr  # type: ignore[method-assign]
    poll_once([first, second], fake, trusted=set(), hooks=hooks, deadline=50.0, now=lambda: clock[0])
    assert second.status == "needs_review"
    assert first.status == "open"
    assert ("get", second.number) not in fake.reads
    assert any(e[0] == "pr.deadline_reached" and e[1] == "beta" for e in hooks.events)


def test_no_revision_starts_when_the_deadline_has_passed() -> None:
    fake = FakeProvider()
    item = _opened(fake)
    fake.set_state(item.number, check_runs=(CheckRun("pytest", "completed", "failure"),))
    revised: list[str] = []
    hooks = _hooks(lambda task, _f: revised.append(task) or "sha")
    clock = [0.0]
    real_get = fake.get_pr

    def get_pr(number: int):  # type: ignore[no-untyped-def]
        state = real_get(number)
        clock[0] = 100.0  # time runs out after the read and before the revision
        return state

    fake.get_pr = get_pr  # type: ignore[method-assign]
    poll_once([item], fake, trusted=set(), hooks=hooks, deadline=50.0, now=lambda: clock[0])
    assert revised == []
    assert item.status == "needs_review"
    assert item.pending_revision is False
    assert any(e[0] == "pr.deadline_reached" for e in hooks.events)


def test_max_wait_is_respected_when_a_revision_is_pending() -> None:
    """A revision that outlives the deadline is abandoned: the stage ends on time, the PR needs a person."""
    fake = FakeProvider()
    item = _opened(fake)
    fake.set_state(item.number, check_runs=(CheckRun("pytest", "completed", "failure"),))
    release = threading.Event()
    hooks = _hooks(lambda _t, _f: release.wait(30) and "late-sha" or None)
    deadline = time.monotonic() + 0.4
    started = time.monotonic()
    try:
        outcome = poll_until(
            [item],
            fake,
            hooks,
            _settings(),
            trusted=set(),
            sleep=lambda _s: None,
            deadline=deadline,
        )
        elapsed = time.monotonic() - started
    finally:
        release.set()
    assert outcome == "timed_out"
    assert elapsed < 5, "the stage did not wait for the slow revision"
    assert item.status == "needs_review"
    assert item.pending_revision is False
    assert item.head_sha != "late-sha"
    assert any(e[0] == "pr.deadline_reached" for e in hooks.events)
    assert fake.posted == []


def test_a_revision_that_fits_the_deadline_still_completes() -> None:
    fake = FakeProvider()
    item = _opened(fake)
    fake.set_state(item.number, check_runs=(CheckRun("pytest", "completed", "failure"),))

    def revise(_t: str, _f: str) -> str:
        fake.set_state(item.number, head_sha="new", check_runs=(CheckRun("pytest", "completed", "success"),))
        return "new"

    hooks = _hooks(revise)
    poll_once([item], fake, trusted=set(), hooks=hooks, deadline=time.monotonic() + 30)
    assert item.head_sha == "new"
    assert item.status == "open"
    assert not any(e[0] == "pr.deadline_reached" for e in hooks.events)
