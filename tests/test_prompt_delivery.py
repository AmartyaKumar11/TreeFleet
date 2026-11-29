"""The instruction that reaches cursor-agent is the instruction that was built, whole, with a guard."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from treefleet.cursor_run import (
    MAX_COMMAND_CHARS_WINDOWS,
    PromptDeliveryError,
    build_prompt,
    command_for,
    run_cursor,
    verify_delivery,
)

HOSTILE_UNIT = (
    "In src/users.py, make get_user raise ValueError('User id is required') when user_id is blank.\n"
    'Test that charge with an empty user_id raises ValueError("Token is required"); keep `existing` tests.\n'
    "Naïve café — 日本語 ✓ ünïcödé ’quoted’ and a \\ backslash, a % sign, a ^ caret, an & amp, a | pipe.\n"
    "\ttabbed line with $VAR and `backticks` and {braces} and <angle> brackets.\n"
)
# Far longer than the 400 characters that used to survive, and longer than any task seen so far.
LONG_INSTRUCTION = HOSTILE_UNIT * 40


def test_instruction_is_longer_than_anything_seen_before() -> None:
    assert len(LONG_INSTRUCTION) > 5000
    assert "'" in LONG_INSTRUCTION and '"' in LONG_INSTRUCTION and "\n" in LONG_INSTRUCTION
    assert "`" in LONG_INSTRUCTION and any(ord(ch) > 127 for ch in LONG_INSTRUCTION)


def test_build_prompt_keeps_every_character() -> None:
    prompt = build_prompt(["src/users.py"], [], LONG_INSTRUCTION)
    assert prompt.endswith(LONG_INSTRUCTION)
    assert len(prompt) > len(LONG_INSTRUCTION)


def test_os_delivers_the_prompt_unchanged(tmp_path: Path) -> None:
    """Real process, real argv: the child sees exactly the built prompt."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import sys\nfrom pathlib import Path\nPath('seen.bin').write_bytes(sys.argv[-1].encode('utf-8'))\n",
        encoding="utf-8",
    )
    out = tmp_path / "seen.bin"
    prompt = build_prompt(["tests/test_billing.py"], [], LONG_INSTRUCTION)
    argv = command_for(probe, tmp_path, None, prompt)
    verify_delivery(argv, prompt)
    proc = subprocess.run(argv, cwd=tmp_path, capture_output=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    seen = out.read_bytes().decode("utf-8")
    assert len(seen) == len(prompt)
    assert hashlib.sha256(seen.encode("utf-8")).hexdigest() == hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def test_run_cursor_passes_the_whole_instruction(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    captured: dict[str, object] = {}

    class FakeProc:
        def __init__(self) -> None:
            self.stdout = MagicMock()
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    def fake_popen(argv: list[str], **kwargs: object) -> FakeProc:
        captured["argv"] = argv
        return FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr("treefleet.cursor_run._read_stdout", lambda *a, **k: (False, ""))
    monkeypatch.setattr("treefleet.cursor_run.revert_out_of_scope", lambda *a, **k: [])
    monkeypatch.setattr("treefleet.cursor_run.collect_changes", lambda *a, **k: [])
    monkeypatch.setattr("treefleet.cursor_run.record_step", lambda *a, **k: None)
    run_cursor(
        cli=tmp_path / "cursor-agent.py",
        worktree=worktree,
        instruction=LONG_INSTRUCTION,
        allowed=["tests/test_billing.py"],
        denied=[],
        timeout_s=5,
        model=None,
    )
    argv = captured["argv"]
    assert isinstance(argv, list)
    assert argv[-1] == build_prompt(["tests/test_billing.py"], [], LONG_INSTRUCTION)
    assert argv[-1].endswith(LONG_INSTRUCTION)


def test_guard_rejects_a_changed_prompt() -> None:
    prompt = build_prompt(["a.py"], [], "full instruction text")
    with pytest.raises(PromptDeliveryError, match="mismatch"):
        verify_delivery(["agent", prompt[:-5]], prompt)
    with pytest.raises(PromptDeliveryError, match="mismatch"):
        verify_delivery(["agent", prompt.replace("full", "FULL")], prompt)
    verify_delivery(["agent", prompt], prompt)


def test_run_cursor_fails_before_launch_when_the_command_line_changes_the_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    launched: list[object] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: launched.append(a))
    monkeypatch.setattr("treefleet.cursor_run.command_for", lambda cli, wt, model, text: ["agent", text[:400]])
    with pytest.raises(PromptDeliveryError):
        run_cursor(
            cli=tmp_path / "cursor-agent.py",
            worktree=worktree,
            instruction=LONG_INSTRUCTION,
            allowed=["a.py"],
            denied=[],
            timeout_s=5,
            model=None,
        )
    assert launched == []


def test_windows_command_line_limit_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    prompt = "x" * (MAX_COMMAND_CHARS_WINDOWS + 1)
    with pytest.raises(PromptDeliveryError, match="Windows command line"):
        verify_delivery(["agent", prompt], prompt)
    short = "x" * 1000
    verify_delivery(["agent", short], short)


def test_cursor_tool_records_a_delivery_failure_and_never_launches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pytest.importorskip("crewai")
    from treefleet.worker import cursor_tool

    def refuse(**_kwargs: object) -> None:
        raise PromptDeliveryError("prompt delivery mismatch: test")

    monkeypatch.setattr(cursor_tool, "run_cursor", refuse)
    failures: list[str] = []
    tool = cursor_tool.make_cursor_tool(
        cli=tmp_path / "cursor-agent",
        worktree=tmp_path,
        allowed=["a.py"],
        denied=[],
        model=None,
        timeout_s=5,
        delivery_failures=failures,
    )
    reply = tool.run(instruction=LONG_INSTRUCTION)
    assert '"ok": false' in reply
    assert failures == ["prompt delivery mismatch: test"]
