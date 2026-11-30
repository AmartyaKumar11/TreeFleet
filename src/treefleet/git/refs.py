"""Validate and resolve git ref names from untrusted callers."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from treefleet.git.worktrees import git_environ, run_git

_MAX_REF = 200
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_HEX_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")


class RefNameError(ValueError):
    """The ref name is not a safe git ref."""


class StaleBaseError(RuntimeError):
    """origin exists but its base branch could not be fetched, so the base may be stale."""


@dataclass(frozen=True)
class BaseResolution:
    """Where a run branches from.

    ``ref`` is what the worktree and the review use. It is a commit sha whenever the base came from
    origin, so a later fetch cannot move it. ``label`` is the human name, for example ``origin/main``.
    """

    ref: str
    sha: str
    label: str
    fetched: bool
    stale_allowed: bool = False


@dataclass(frozen=True)
class BaseDrift:
    """The base branch moved on origin after the run started. ``behind`` is None when it could not be checked."""

    base: str
    started_sha: str
    current_sha: str
    behind: int | None

    @property
    def note(self) -> str:
        if self.behind is None:
            return f"could not check whether origin/{self.base} moved after this run started"
        unit = "commit" if self.behind == 1 else "commits"
        return f"base is {self.behind} {unit} behind origin/{self.base}"

    @property
    def detail(self) -> str:
        if self.behind is None:
            return self.note
        return f"{self.note} (run base {self.started_sha[:7]}, origin/{self.base} now {self.current_sha[:7]})"


def validate_ref_name(name: str) -> str:
    """Return a stripped ref, or raise RefNameError.

    Rejects whitespace, ``..``, leading ``-``, control characters, ``@{``,
    backslash, and anything ``git check-ref-format --allow-onelevel`` rejects.
    """
    if not isinstance(name, str):
        raise RefNameError("ref name must be a string")
    value = name.strip()
    if not value:
        raise RefNameError("ref name is empty")
    if len(value) > _MAX_REF:
        raise RefNameError(f"ref name exceeds {_MAX_REF} characters")
    if name != value:
        raise RefNameError("ref name must not have leading or trailing whitespace")
    if any(ch.isspace() for ch in value):
        raise RefNameError("ref name must not contain whitespace")
    if _CTRL.search(value):
        raise RefNameError("ref name must not contain control characters")
    if ".." in value:
        raise RefNameError("ref name must not contain '..'")
    if value.startswith("-"):
        raise RefNameError("ref name must not start with '-'")
    if "@{" in value:
        raise RefNameError("ref name must not contain '@{'")
    if "\\" in value:
        raise RefNameError("ref name must not contain a backslash")
    proc = subprocess.run(
        ["git", "check-ref-format", "--allow-onelevel", value],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        env=git_environ(),
    )
    if proc.returncode != 0:
        raise RefNameError("ref name failed git check-ref-format")
    return value


def resolve_commit(repo: Path, ref: str) -> str | None:
    """Return the commit SHA for ref, or None if it does not resolve."""
    proc = run_git(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=repo, timeout=30)
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def has_origin(repo: Path) -> bool:
    """True when the repository has a remote named origin."""
    proc = run_git(["remote", "get-url", "origin"], cwd=repo, timeout=15)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def default_branch(repo: Path) -> str:
    """The branch name origin calls its default. Falls back to the checked-out branch, then ``main``."""
    proc = run_git(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], cwd=repo, timeout=15)
    name = proc.stdout.strip() if proc.returncode == 0 else ""
    if name.startswith("origin/"):
        return name.removeprefix("origin/")
    current = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, timeout=15)
    branch = current.stdout.strip() if current.returncode == 0 else ""
    if branch and branch != "HEAD":
        return branch
    return "main"


def pr_base_for(settings: object, override: str | None = None) -> str | None:
    """The branch a pull request targets: the per-run override, else [pr].base when PRs are enabled."""
    if override and override.strip():
        return override.strip()
    pr = getattr(settings, "pr", None)
    if pr is not None and getattr(pr, "enabled", False):
        base = str(getattr(pr, "base", "") or "").strip()
        return base or None
    return None


def fetch_origin_branch(repo: Path, branch: str, *, timeout: float = 120) -> str | None:
    """Fetch origin/<branch> and return its commit sha, or None when the fetch or the lookup fails."""
    spec = f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
    try:
        proc = run_git(["fetch", "origin", spec], cwd=repo, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return resolve_commit(repo, f"refs/remotes/origin/{branch}")


def _unfetched(repo: Path, ref: str, *, fetch_timeout: float) -> tuple[str, str]:
    """The original behavior: HEAD as is, any other ref fetched from origin then resolved by name."""
    if ref == "HEAD":
        sha = resolve_commit(repo, "HEAD")
        if not sha:
            raise RuntimeError("HEAD could not be resolved in the repository")
        return "HEAD", sha

    fetch = run_git(["fetch", "origin", ref], cwd=repo, timeout=fetch_timeout)
    if fetch.returncode != 0:
        detail = (fetch.stderr or fetch.stdout or "").strip().splitlines()
        hint = detail[-1] if detail else "git fetch failed"
        # Never echo a long remote blob; keep one short line.
        raise RuntimeError(f"could not fetch '{ref}' from origin: {hint[:200]}")

    for candidate in (ref, f"origin/{ref}", f"refs/remotes/origin/{ref}"):
        sha = resolve_commit(repo, candidate)
        if sha:
            return candidate, sha
    raise RuntimeError(f"base_ref '{ref}' could not be resolved after fetch")


def resolve_base(
    repo: Path,
    base_ref: str = "HEAD",
    *,
    pr_base: str | None = None,
    allow_stale: bool = False,
    fetch_timeout: float = 120,
) -> BaseResolution:
    """Choose the commit a run branches from, preferring the fresh tip of origin.

    With an origin remote the effective base is the explicit ref, else ``pr_base``, else the repository's
    default branch. That branch is fetched and ``origin/<base>`` is resolved before any local branch of the
    same name. A failed fetch refuses to start unless ``allow_stale`` is set, because the local branch may
    be old. Without an origin remote the repository is local-only and behaves as it always did.
    """
    ref = validate_ref_name(base_ref)
    if not has_origin(repo):
        effective, sha = _unfetched(repo, ref, fetch_timeout=fetch_timeout)
        return BaseResolution(ref=effective, sha=sha, label=effective, fetched=False)
    if ref != "HEAD" and _HEX_SHA.match(ref):
        pinned = resolve_commit(repo, ref)
        if pinned:
            return BaseResolution(ref=pinned, sha=pinned, label=pinned[:12], fetched=False)
    base = (validate_ref_name(pr_base) if pr_base else default_branch(repo)) if ref == "HEAD" else ref
    base = base.removeprefix("origin/")
    sha = fetch_origin_branch(repo, base, timeout=fetch_timeout)
    if sha:
        return BaseResolution(ref=sha, sha=sha, label=f"origin/{base}", fetched=True)
    if not allow_stale:
        raise StaleBaseError(
            f"cannot fetch origin/{base}; refusing to branch from a possibly stale base "
            "(pass --allow-stale or set allow_stale_base = true to use the local copy)"
        )
    local = resolve_commit(repo, base) or resolve_commit(repo, f"origin/{base}") or resolve_commit(repo, "HEAD")
    if not local:
        raise RuntimeError(f"base_ref '{ref}' could not be resolved")
    return BaseResolution(ref=local, sha=local, label=f"{base} (local, not fetched)", fetched=False, stale_allowed=True)


def check_base_drift(repo: Path, base_sha: str, base: str, *, fetch_timeout: float = 120) -> BaseDrift | None:
    """Fetch origin/<base> and report how far it moved past ``base_sha``. None when it did not move.

    None also when the repository has no origin or ``base_sha`` is empty. A fetch that fails returns a drift
    whose ``behind`` is None, so the caller can say the check could not be made instead of staying silent.
    """
    if not base_sha or not base or not has_origin(repo):
        return None
    current = fetch_origin_branch(repo, base, timeout=fetch_timeout)
    if current is None:
        return BaseDrift(base=base, started_sha=base_sha, current_sha="", behind=None)
    if current == base_sha:
        return None
    try:
        counted = run_git(["rev-list", "--count", f"{base_sha}..{current}"], cwd=repo, timeout=30)
        behind = int(counted.stdout.strip()) if counted.returncode == 0 else None
    except (subprocess.TimeoutExpired, OSError, ValueError):
        # A shallow clone can lack the history to count. Say so; never fail the run over it.
        behind = None
    if behind == 0:
        return None
    return BaseDrift(base=base, started_sha=base_sha, current_sha=current, behind=behind)


def prepare_base_ref(
    repo: Path,
    base_ref: str,
    *,
    fetch_timeout: float = 120,
    pr_base: str | None = None,
    allow_stale: bool = False,
) -> tuple[str, str]:
    """Validate, fetch from origin, and resolve ``base_ref``.

    Returns ``(effective_ref, sha)``. Raises ``RefNameError`` for bad names, ``StaleBaseError`` when origin
    exists but cannot be fetched, and ``RuntimeError`` when a fetch or resolve fails (caller maps to HTTP).
    """
    found = resolve_base(repo, base_ref, pr_base=pr_base, allow_stale=allow_stale, fetch_timeout=fetch_timeout)
    return found.ref, found.sha
