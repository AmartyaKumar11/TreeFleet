"""Tests belong with the code they test; a test-local wrapper of a production function blocks approval."""

from __future__ import annotations

import pytest

from treefleet.contracts import Plan, ReviewVerdict, TaskSpec
from treefleet.orchestrator.agents import _PLAN_INSTRUCTION, merge_split_tests
from treefleet.orchestrator.review import apply_rubric, shadowed_symbols

pytestmark = pytest.mark.phase11

# The exact shape the tests-only worker wrote in run 20194de1.
WRAPPER = """
import pytest
from src.orders import cancel_order as _cancel_order


def cancel_order(order_id, token):
    if not order_id or not order_id.strip():
        raise ValueError("Order id is required")
    return _cancel_order(order_id, token)


def test_empty_id():
    with pytest.raises(ValueError, match="Order id is required"):
        cancel_order("", "t")
"""

CLEAN = """
import pytest
from src.orders import cancel_order


def test_empty_id():
    with pytest.raises(ValueError, match="Order id is required"):
        cancel_order("", "t")
"""


def _task(task_id: str, paths: list[str], text: str = "Change the behavior as described here.") -> TaskSpec:
    return TaskSpec(id=task_id, title=f"Task {task_id}", instructions=text, allowed_paths=paths, acceptance=["ok"])


def _plan(*tasks: TaskSpec) -> Plan:
    return Plan(goal="Validate the order id on cancel", rationale="two files", tasks=list(tasks))


def test_prompt_states_the_rule() -> None:
    assert "SAME task" in _PLAN_INSTRUCTION
    assert "independently mergeable" in _PLAN_INSTRUCTION


def test_tests_only_task_merges_into_its_source_task() -> None:
    plan = _plan(
        _task("validate-cancel-order-id", ["src/orders.py"]),
        _task("add-cancel-order-tests", ["tests/test_orders.py"], "Add tests for cancel_order validation."),
    )
    merged = merge_split_tests(plan)
    assert [t.id for t in merged.tasks] == ["validate-cancel-order-id"]
    task = merged.tasks[0]
    assert task.allowed_paths == ["src/orders.py", "tests/test_orders.py"]
    assert "Add tests for cancel_order validation." in task.instructions


def test_unrelated_tests_task_is_left_alone_and_dependents_are_rewired() -> None:
    plan = _plan(
        _task("code", ["src/orders.py"]),
        _task("other-tests", ["tests/test_billing.py"]),
    )
    assert merge_split_tests(plan) is plan
    chained = _plan(
        _task("code", ["src/orders.py"]),
        _task("tests", ["tests/test_orders.py"]),
        TaskSpec(
            id="docs",
            title="Docs",
            instructions="Document the change in the readme file.",
            allowed_paths=["README.md"],
            depends_on=["tests"],
            acceptance=["ok"],
        ),
    )
    merged = merge_split_tests(chained)
    assert [t.id for t in merged.tasks] == ["code", "docs"]
    assert merged.tasks[1].depends_on == ["code"]


def test_wrapper_from_run_20194de1_is_flagged() -> None:
    found = shadowed_symbols({"tests/test_orders.py": WRAPPER})
    assert found and "cancel_order" in found[0]
    assert shadowed_symbols({"tests/test_orders.py": CLEAN}) == []


def test_shadow_check_is_conservative() -> None:
    helper = "from src.orders import cancel_order\n\ndef make_token():\n    return 't'\n\ndef test_x():\n    pass\n"
    assert shadowed_symbols({"tests/test_orders.py": helper}) == []
    assert shadowed_symbols({"tests/test_orders.py": "def broken(:\n"}) == []
    assert shadowed_symbols({"tests/test_orders.js": WRAPPER}) == []


def _approve() -> ReviewVerdict:
    return ReviewVerdict(task_id="alpha", verdict="approve", confidence=0.9, reasons=["fine"])


def _rubric(sources: dict[str, str]) -> ReviewVerdict:
    return apply_rubric(
        _approve(),
        checks_failed=False,
        outside_scope=False,
        empty_diff=False,
        test_text="diff --git a/tests/test_orders.py b/tests/test_orders.py\n+    assert True\n",
        functions=[],
        test_sources=sources,
    )


def test_wrapper_blocks_approval_with_revise() -> None:
    verdict = _rubric({"tests/test_orders.py": WRAPPER})
    assert verdict.verdict == "revise"
    assert "shadowing the production symbol" in verdict.required_changes[0]
    assert _rubric({"tests/test_orders.py": CLEAN}).verdict == "approve"
