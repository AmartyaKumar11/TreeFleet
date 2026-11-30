"""Pure patcher for /etc/treefleet/treefleet.toml on the EC2 host (tested offline; run by render-config.sh).

Keys are set inside their own table, never anywhere else, so a `repo` or `enabled` key in another
table is left alone. Values that come from outside (SSM) are validated before they reach the file.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
BASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")


def _section_bounds(lines: list[str], name: str) -> tuple[int, int] | None:
    start: int | None = None
    for index, line in enumerate(lines):
        header = re.match(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$", line)
        if header is None:
            continue
        if start is not None:
            return start, index
        if header.group(1).strip() == name:
            start = index
    return None if start is None else (start, len(lines))


def set_key(text: str, section: str, key: str, value: str) -> str:
    """Set `key = value` (value is already TOML) inside [section]. Adds the table or the key when missing."""
    lines = text.splitlines()
    bounds = _section_bounds(lines, section)
    row = f"{key} = {value}"
    if bounds is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend([f"[{section}]", row])
        return "\n".join(lines) + "\n"
    start, end = bounds
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for index in range(start + 1, end):
        if pattern.match(lines[index]):
            lines[index] = row
            return "\n".join(lines) + "\n"
    lines.insert(start + 1, row)
    return "\n".join(lines) + "\n"


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render(
    text: str,
    *,
    opt: str,
    worktrees: str,
    pr_repo: str,
    pr_base: str,
    trusted: list[str],
) -> str:
    """Return the host config. Raises ValueError for a repo, base or login that is not plain."""
    if not REPO_RE.match(pr_repo):
        raise ValueError("PR repo must look like owner/name")
    if not BASE_RE.match(pr_base) or ".." in pr_base:
        raise ValueError("PR base is not a plain branch name")
    if not trusted or not all(LOGIN_RE.match(item) for item in trusted):
        raise ValueError("trusted commenters must be plain GitHub logins")
    opt = opt.rstrip("/")
    text = set_key(text, "paths", "worktree_other", _quote(worktrees))
    text = set_key(text, "paths", "orchestrator_venv", _quote(f"{opt}/.venv-orch"))
    text = set_key(text, "paths", "worker_venv", _quote(f"{opt}/.venv-worker"))
    text = set_key(text, "pr", "enabled", "true")
    text = set_key(text, "pr", "repo", _quote(pr_repo))
    text = set_key(text, "pr", "base", _quote(pr_base))
    text = set_key(text, "pr", "trusted_commenters", "[" + ", ".join(_quote(item) for item in trusted) + "]")
    text = set_key(text, "pr", "watch", "false")
    text = set_key(text, "pr", "auto_merge", "false")
    return text


def main(argv: list[str]) -> int:
    path, opt, worktrees, pr_repo, pr_base, trusted = argv[1:7]
    target = Path(path)
    body = target.read_text(encoding="utf-8") if target.is_file() else ""
    logins = [item.strip() for item in trusted.split(",") if item.strip()]
    target.write_text(
        render(body, opt=opt, worktrees=worktrees, pr_repo=pr_repo, pr_base=pr_base, trusted=logins),
        encoding="utf-8",
    )
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
