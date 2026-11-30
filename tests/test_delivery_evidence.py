"""Each task records the length and SHA-256 of its instruction at every stage, and never the text."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from treefleet.contracts import RunEvent
from treefleet.cursor_run import PromptDeliveryError, build_prompt, delivery_evidence, run_cursor

pytestmark = pytest.mark.phase11

PLANNED = "In src/users.py make get_user raise ValueError('User id is required'). SECRET-PLAN-TEXT " * 30
PASSED = PLANNED[:-40]  # the model shortened it on the way to cursor_code


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _Sink:
    def __init__(self) -> None:
        self.events: list[RunEvent] = []

    def emit_sync(self, event: RunEvent) -> None:
        self.events.append(event)


def _patch(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeProc:
        def __init__(self) -> None:
            self.stdout = MagicMock()
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr("treefleet.cursor_run._read_stdout", lambda *a, **k: (False, ""))
    monkeypatch.setattr("treefleet.cursor_run.revert_out_of_scope", lambda *a, **k: [])
    monkeypatch.setattr("treefleet.cursor_run.collect_changes", lambda *a, **k: [])
    monkeypatch.setattr("treefleet.cursor_run.record_step", lambda *a, **k: None)


def _go(tmp_path: Path, sink: _Sink) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir(exist_ok=True)
    run_cursor(
        cli=tmp_path / "cursor-agent.py",
        worktree=worktree,
        instruction=PASSED,
        allowed=["src/users.py"],
        denied=[],
        timeout_s=5,
        model=None,
        sink=sink,  # type: ignore[arg-type]
        run_id="abc123",
        task_id="users",
        planned_instruction=PLANNED,
        passed_instruction=PASSED,
    )


def test_run_records_planned_passed_and_delivered_digests(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch(monkeypatch)
    sink = _Sink()
    _go(tmp_path, sink)
    events = [event for event in sink.events if event.type == "prompt.delivery"]
    assert len(events) == 1
    event = events[0]
    assert event.task_id == "users" and event.source == "worker"
    built = build_prompt(["src/users.py"], [], PASSED)
    assert event.payload == {
        "planned": {"chars": len(PLANNED), "sha256": _sha(PLANNED)},
        "passed": {"chars": len(PASSED), "sha256": _sha(PASSED)},
        "delivered": {"chars": len(built), "sha256": _sha(built)},
        "delivered_matches_built": True,
    }


def test_a_cut_is_visible_as_different_digests(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch(monkeypatch)
    sink = _Sink()
    _go(tmp_path, sink)
    payload = sink.events[-1].payload
    assert payload["planned"]["sha256"] != payload["passed"]["sha256"]  # type: ignore[index]
    assert payload["planned"]["chars"] > payload["passed"]["chars"]  # type: ignore[index]


def test_no_instruction_text_is_ever_recorded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch(monkeypatch)
    sink = _Sink()
    _go(tmp_path, sink)
    dumped = json.dumps([event.model_dump(mode="json") for event in sink.events])
    assert "SECRET-PLAN-TEXT" not in dumped
    assert "User id is required" not in dumped


def test_a_refused_delivery_still_leaves_evidence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch(monkeypatch)
    monkeypatch.setattr("treefleet.cursor_run.command_for", lambda cli, wt, model, text: ["agent", text[:400]])
    sink = _Sink()
    with pytest.raises(PromptDeliveryError):
        _go(tmp_path, sink)
    payload = sink.events[-1].payload
    assert payload["delivered_matches_built"] is False
    assert payload["delivered"]["chars"] == 400  # type: ignore[index]


def test_delivery_evidence_defaults_to_one_digest_when_nothing_was_cut() -> None:
    same = delivery_evidence("abc", "abc", "abc", "abc")
    assert same["planned"] == same["passed"] == same["delivered"]


def test_cursor_tool_passes_the_planned_instruction_through(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pytest.importorskip("crewai")
    from treefleet.worker import cursor_tool

    seen: dict[str, object] = {}

    def refuse(**kwargs: object) -> None:
        seen.update(kwargs)
        raise PromptDeliveryError("stop")

    monkeypatch.setattr(cursor_tool, "run_cursor", refuse)
    tool = cursor_tool.make_cursor_tool(
        cli=tmp_path / "c", worktree=tmp_path, allowed=["a.py"], denied=[], model=None, timeout_s=5, planned=PLANNED
    )
    tool.run(instruction=PASSED)  # type: ignore[attr-defined]
    assert seen["planned_instruction"] == PLANNED
    assert seen["passed_instruction"] == PASSED
