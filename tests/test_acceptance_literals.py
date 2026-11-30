"""Quoted literals in the acceptance bullets must appear in the added test lines."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from treefleet.contracts import ReviewVerdict
from treefleet.orchestrator.review import _prompt, apply_rubric, missing_literals

pytestmark = pytest.mark.phase11

BULLETS = [
    'charge with an empty user_id raises ValueError("Token is required")',
    'charge with a negative amount raises ValueError("Amount must be positive")',
    'charge with currency "xx" raises ValueError("Unsupported currency")',
    "charge returns a receipt for a valid card",
    "refund of an unknown id raises KeyError('No such charge')",
]


def _diff(*asserts: str) -> str:
    rows = "".join(f"+    assert {item}\n" for item in asserts)
    return f"diff --git a/tests/test_billing.py b/tests/test_billing.py\n+def test_all():\n{rows}"


def _approve() -> ReviewVerdict:
    return ReviewVerdict(task_id="billing-tests", verdict="approve", confidence=0.9, reasons=["fine"])


def _run(diff: str, *, blocks: bool = True, bullets: list[str] | None = None) -> ReviewVerdict:
    return apply_rubric(
        _approve(),
        checks_failed=False,
        outside_scope=False,
        empty_diff=False,
        test_text=diff,
        functions=[],
        acceptance=BULLETS if bullets is None else bullets,
        literal_blocks=blocks,
    )


PARTIAL = _diff('"Token is required" in msg', '"Amount must be positive" in msg')
COMPLETE = _diff(
    '"token is required" in msg',  # case differs
    '"Amount must be positive" in msg',
    '"Unsupported currency" in msg',
    '"xx" == code',
    '"No such charge" in msg',
)


def test_two_of_five_tests_is_blocked_with_the_missing_literals_named() -> None:
    verdict = _run(PARTIAL)
    assert verdict.verdict == "revise"
    joined = " ".join(verdict.required_changes)
    for literal in ("Unsupported currency", "No such charge"):
        assert literal in joined
    assert "Token is required" not in joined


def test_a_complete_test_set_passes_and_case_is_ignored() -> None:
    verdict = _run(COMPLETE)
    assert verdict.verdict == "approve"
    assert verdict.required_changes == []


def test_bullets_with_no_quoted_literal_are_ignored() -> None:
    assert missing_literals(["charge returns a receipt for a valid card"], PARTIAL) == []
    assert _run(PARTIAL, bullets=["charge returns a receipt for a valid card"]).verdict == "approve"


def test_literals_shorter_than_three_characters_are_ignored() -> None:
    assert missing_literals(['status is "ok"', "code 'no' means refusal"], PARTIAL) == []


def test_second_round_turns_the_check_into_a_suggestion() -> None:
    verdict = _run(PARTIAL, blocks=False)
    assert verdict.verdict == "approve"
    assert verdict.required_changes == []
    assert any("Unsupported currency" in item for item in verdict.suggestions)


def test_no_test_lines_means_nothing_to_compare() -> None:
    source_only = "diff --git a/src/billing.py b/src/billing.py\n+raise ValueError('Token is required')\n"
    assert missing_literals(BULLETS, source_only) == []


def test_literal_in_a_source_line_does_not_count_as_tested() -> None:
    mixed = "diff --git a/src/billing.py b/src/billing.py\n+raise ValueError('Unsupported currency')\n" + PARTIAL
    assert "Unsupported currency" in missing_literals(BULLETS, mixed)


def test_other_blockers_still_win() -> None:
    verdict = apply_rubric(
        _approve(),
        checks_failed=True,
        outside_scope=False,
        empty_diff=False,
        test_text=PARTIAL,
        functions=[],
        acceptance=BULLETS,
    )
    assert verdict.verdict == "reject"


def test_reviewer_prompt_lists_the_acceptance_bullets() -> None:
    task = SimpleNamespace(
        id="billing-tests",
        instructions="Write tests for charge in tests/test_billing.py.",
        allowed_paths=["tests/test_billing.py"],
        acceptance=BULLETS,
        check_ids=["pytest"],
    )
    result = SimpleNamespace(status="done", checks=[])
    prompt = _prompt(task, result, 1, "diff", "")  # type: ignore[arg-type]
    assert "Acceptance criteria" in prompt
    for bullet in BULLETS:
        assert f"- {bullet}" in prompt
