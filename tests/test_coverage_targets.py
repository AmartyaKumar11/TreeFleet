"""The coverage rule only targets backticked names that are functions or methods defined in the repo source."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from treefleet.contracts import ReviewVerdict
from treefleet.orchestrator.review import apply_rubric, coverage_targets, defined_functions, repo_functions

pytestmark = pytest.mark.phase11

SOURCE = """
def send_email(to, subject, body):
    return True


class Mailer:
    def deliver(self, payload):
        return payload
"""

INSTRUCTIONS = (
    "In src/notifications.py, update `send_email` so an empty `to` value raises ValueError. "
    "Edit `notifications.py` and `src.notifications.send_email`; keep `ab` and `subject` as they are."
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "notifications.py").write_text(SOURCE, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("def helper_only_in_tests():\n    pass\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def _verdict() -> ReviewVerdict:
    return ReviewVerdict(task_id="send-email", verdict="approve", confidence=0.9, reasons=["fine"])


def _rubric(names: list[str], test_text: str) -> ReviewVerdict:
    return apply_rubric(
        _verdict(),
        checks_failed=False,
        outside_scope=False,
        empty_diff=False,
        test_text=test_text,
        functions=names,
    )


def test_defined_functions_include_methods_and_skip_bad_syntax() -> None:
    assert defined_functions({"a.py": SOURCE, "b.py": "def ("}) == {"send_email", "deliver"}


def test_repo_functions_read_the_base_commit_and_skip_test_files(repo: Path) -> None:
    found = repo_functions(repo, "main")
    assert {"send_email", "deliver"} <= found
    assert "helper_only_in_tests" not in found


def test_repo_functions_is_empty_for_an_unknown_ref(repo: Path) -> None:
    assert repo_functions(repo, "no-such-ref") == set()


def test_a_backticked_parameter_name_is_ignored(repo: Path) -> None:
    targets = coverage_targets(INSTRUCTIONS, repo_functions(repo, "main"))
    assert targets == ["send_email"]
    assert "to" not in targets and "subject" not in targets


def test_file_names_dotted_paths_and_short_names_are_ignored() -> None:
    assert coverage_targets("`notifications.py` `src.notifications.send_email` `ab`", {"ab", "send_email"}) == []


def test_a_name_defined_only_after_the_base_commit_is_not_a_target(repo: Path) -> None:
    assert coverage_targets("add `brand_new` helper", repo_functions(repo, "main")) == []


def test_an_ignored_parameter_no_longer_causes_a_revision() -> None:
    test_text = "diff --git a/tests/t.py b/tests/t.py\n+def test_empty():\n+    assert send_email('', 'a', 'b')\n"
    targets = coverage_targets("empty `to` raises", {"send_email"})
    assert _rubric(targets, test_text).verdict == "approve"


def test_a_real_function_without_tests_still_blocks() -> None:
    test_text = "diff --git a/tests/t.py b/tests/t.py\n+def test_other():\n+    assert other() is True\n"
    result = _rubric(coverage_targets("update `send_email`", {"send_email"}), test_text)
    assert result.verdict == "revise"
    assert "no coverage for send_email" in result.reasons


def test_a_real_function_with_tests_passes() -> None:
    test_text = "diff --git a/tests/t.py b/tests/t.py\n+def test_ok():\n+    assert send_email('a', 'b', 'c') is True\n"
    assert _rubric(coverage_targets("update `send_email`", {"send_email"}), test_text).verdict == "approve"


def test_other_blockers_are_unchanged() -> None:
    result = apply_rubric(
        _verdict(),
        checks_failed=True,
        outside_scope=False,
        empty_diff=False,
        test_text="+def test_a():\n+    assert 1\n",
        functions=[],
    )
    assert result.verdict == "reject"
    empty = apply_rubric(
        _verdict(), checks_failed=False, outside_scope=False, empty_diff=True, test_text="", functions=[]
    )
    assert empty.verdict == "reject"
    noassert = _rubric([], "+def test_a():\n+    pass\n")
    assert noassert.verdict == "revise" and "tests assert nothing" in noassert.reasons
