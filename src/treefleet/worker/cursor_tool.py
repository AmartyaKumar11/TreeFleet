"""CrewAI tool that delegates to the cursor runner."""

from __future__ import annotations

import json
from pathlib import Path

from crewai.tools import tool

from treefleet.contracts import CursorUsage
from treefleet.cursor_run import PromptDeliveryError, cursor_instruction, run_cursor
from treefleet.events import EventSink
from treefleet.observability import cursor_span


def make_cursor_tool(
    *,
    cli: Path,
    worktree: Path,
    allowed: list[str],
    denied: list[str],
    model: str | None,
    timeout_s: float,
    sink: EventSink | None = None,
    run_id: str | None = None,
    task_id: str | None = None,
    usages: list[CursorUsage] | None = None,
    notes: list[str] | None = None,
    files: list[str] | None = None,
    revision: str = "",
    saboteur: bool = False,
    delivery_failures: list[str] | None = None,
    planned: str | None = None,
):
    launched = 0

    @tool("cursor_code")
    def cursor_code(instruction: str) -> str:
        """Edit files inside the worktree by directing cursor-agent. Returns JSON."""
        nonlocal launched
        if launched >= 2:
            return '{"ok": false, "error": "cursor_code already ran twice. Call git_diff and return notes."}'
        launched += 1
        with cursor_span(model=model, task_id=task_id) as span:
            try:
                result = run_cursor(
                    cli=cli,
                    worktree=worktree,
                    instruction=cursor_instruction(instruction, revision=revision, saboteur=saboteur),
                    allowed=allowed,
                    denied=denied,
                    model=model,
                    timeout_s=timeout_s,
                    sink=sink,
                    run_id=run_id,
                    task_id=task_id,
                    planned_instruction=planned,
                    passed_instruction=instruction,
                )
            except PromptDeliveryError as exc:
                if delivery_failures is not None:
                    delivery_failures.append(str(exc))
                return json.dumps({"ok": False, "error": "prompt delivery failed. Stop and return notes."})
            span.finish(
                duration_s=result.duration_s,
                usage=result.usage,
                exit_code=result.exit_code,
                timed_out=result.timed_out,
            )
        if usages is not None and result.usage is not None:
            usages.append(result.usage)
        if notes is not None and result.output_tail:
            notes.append(result.output_tail)
        if files is not None:
            files.extend(result.files_changed)
        return result.model_dump_json()

    return cursor_code
