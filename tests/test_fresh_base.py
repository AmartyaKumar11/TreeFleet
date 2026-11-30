"""Runs branch from the fresh tip of origin, and a PR says when its base moved. No network, no GitHub."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from treefleet.contracts import RunRequest
from treefleet.git.refs import (
    StaleBaseError,
    check_base_drift,
    prepare_base_ref,
    resolve_base,
)
from treefleet.git.worktrees import create_worktree
from treefleet.pr.config import PrSettings
from treefleet.pr.fake import FakeProvider
from treefleet.pr.loop import PollHooks
from treefleet.pr.models import PR
from treefleet.pr.stage import drive
from treefleet.sessions import RunStore, load_run, note_base
from treefleet.ui.server import _run_base, create_app

ROOT = Path(__file__).resolve().parents[1]
GOAL = "Add unit tests for the notifications helper module now."


def _run(args: list[str], cwd: Path) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _identity(path: Path) -> None:
    _run(["config", "user.email", "t@local"], path)
    _run(["config", "user.name", "t"], path)


def _commit_file(path: Path, name: str, text: str, message: str) -> str:
    target = path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _run(["add", name], path)
    _run(["commit", "-m", message], path)
    return _run(["rev-parse", "HEAD"], path)


class Remote:
    """A bare origin, a clone that is the repo under test, and a second clone that moves origin forward."""

    def __init__(self, root: Path) -> None:
        self.bare = root / "origin.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(self.bare)], check=True, capture_output=True)
        self.pusher = root / "pusher"
        subprocess.run(["git", "clone", str(self.bare), str(self.pusher)], check=True, capture_output=True)
        _identity(self.pusher)
        _run(["checkout", "-B", "main"], self.pusher)
        self.first = _commit_file(self.pusher, "README.md", "hi\n", "init")
        _run(["push", "-u", "origin", "main"], self.pusher)
        self.repo = root / "repo"
        subprocess.run(["git", "clone", str(self.bare), str(self.repo)], check=True, capture_output=True)
        _identity(self.repo)

    def advance(self, name: str = "src/digest.py", text: str = "def digest():\n    return 1\n") -> str:
        tip = _commit_file(self.pusher, name, text, f"add {name}")
        _run(["push", "origin", "main"], self.pusher)
        return tip


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    return Remote(tmp_path)


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-secret-value")
    monkeypatch.setenv("TYPESAFE_API_KEY", "typesafe-secret-value")


def _client(repo: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, dict[str, object]]:
    _env(monkeypatch)
    app = create_app(repo, root=ROOT, token="test-token", models=[])
    client = TestClient(app, base_url="http://127.0.0.1")
    captured: dict[str, object] = {}

    def fake_launch(goal, worker_model, plan_approval, **kwargs):  # noqa: ANN001
        captured.update(kwargs)
        return "abcd1234"

    monkeypatch.setattr(app.state.board, "launch", fake_launch)
    return client, captured


def _headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token", "Host": "127.0.0.1"}


def _post(client: TestClient, repo: Path, **extra: object):
    body = {"goal": GOAL, "repo": str(repo.resolve()), "plan_approval": False, **extra}
    return client.post("/api/runs", headers=_headers(), json=body)


def test_ui_payload_without_base_ref_starts_from_the_remote_tip(
    remote: Remote, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tip = remote.advance()
    assert _run(["rev-parse", "HEAD"], remote.repo) == remote.first
    client, captured = _client(remote.repo, monkeypatch)

    response = _post(client, remote.repo)

    assert response.status_code == 200
    assert captured["base_sha"] == tip
    assert captured["base_ref"] == tip
    assert captured["base_label"] == "origin/main"
    assert captured["base_fetched"] is True
    tree = create_worktree(remote.repo, "r1", "t1", tmp_path / "w", str(captured["base_ref"]))
    assert (tree / "src" / "digest.py").is_file()


def test_cli_run_branches_from_the_remote_tip(remote: Remote, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from treefleet import cli
    from treefleet.orchestrator.pipeline import RunOutcome

    _env(monkeypatch)
    tip = remote.advance()
    seen: list[RunRequest] = []

    def fake_run(request: RunRequest, settings: object, approve: object = None) -> RunOutcome:  # noqa: ARG001
        seen.append(request)
        return RunOutcome(0, None, {}, "r", "")

    monkeypatch.setattr(cli, "require_known", lambda *a, **k: None)
    monkeypatch.setattr(cli, "run_blocking", fake_run)
    monkeypatch.setattr(cli, "_confirmed_checks", lambda *a, **k: ({}, []))
    monkeypatch.setattr("treefleet.confirm.confirm_run", lambda *a, **k: (0, []))

    code = cli._run([GOAL, "--repo", str(remote.repo), "--no-approval", "--yes", "--no-checks"])

    assert code == 0
    request = seen[0]
    assert request.base_ref == tip
    assert request.base_label == "origin/main"
    assert request.base_fetched is True
    tree = create_worktree(remote.repo, "r2", "t1", tmp_path / "w", request.base_ref)
    assert (tree / "src" / "digest.py").is_file()


def test_fetch_failure_refuses_unless_allow_stale(
    remote: Remote, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from treefleet import cli

    remote.advance()
    _run(["remote", "set-url", "origin", str(tmp_path / "gone.git")], remote.repo)
    message = "cannot fetch origin/main; refusing to branch from a possibly stale base"

    with pytest.raises(StaleBaseError, match="cannot fetch origin/main; refusing to branch from a possibly stale base"):
        resolve_base(remote.repo, "HEAD")

    client, captured = _client(remote.repo, monkeypatch)
    refused = _post(client, remote.repo)
    assert refused.status_code == 502
    assert refused.json()["error"].startswith(message)
    assert "base_ref" not in captured

    allowed = _post(client, remote.repo, allow_stale=True)
    assert allowed.status_code == 200
    assert captured["base_sha"] == remote.first
    assert captured["base_fetched"] is False
    assert "not fetched" in str(captured["base_label"])

    monkeypatch.setattr(cli, "require_known", lambda *a, **k: None)
    monkeypatch.setattr("treefleet.confirm.confirm_run", lambda *a, **k: (0, []))
    monkeypatch.setattr(cli, "_confirmed_checks", lambda *a, **k: ({}, []))
    args = [GOAL, "--repo", str(remote.repo), "--no-approval", "--yes", "--no-checks"]
    assert cli._run(args) == 2
    assert message in capsys.readouterr().err


def test_cli_allow_stale_flag_branches_from_the_local_copy(
    remote: Remote, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from treefleet import cli
    from treefleet.orchestrator.pipeline import RunOutcome

    _env(monkeypatch)
    remote.advance()
    _run(["remote", "set-url", "origin", str(tmp_path / "gone.git")], remote.repo)
    seen: list[RunRequest] = []

    def fake_run(request: RunRequest, settings: object, approve: object = None) -> RunOutcome:  # noqa: ARG001
        seen.append(request)
        return RunOutcome(0, None, {}, "r", "")

    monkeypatch.setattr(cli, "require_known", lambda *a, **k: None)
    monkeypatch.setattr(cli, "run_blocking", fake_run)
    monkeypatch.setattr(cli, "_confirmed_checks", lambda *a, **k: ({}, []))
    monkeypatch.setattr("treefleet.confirm.confirm_run", lambda *a, **k: (0, []))
    base = [GOAL, "--repo", str(remote.repo), "--no-approval", "--yes", "--no-checks"]

    assert cli._run(base) == 2
    assert not seen
    assert cli._run([*base, "--allow-stale"]) == 0
    assert seen[0].base_ref == remote.first
    assert seen[0].base_fetched is False


def test_repo_without_origin_behaves_as_before(tmp_path: Path) -> None:
    repo = tmp_path / "solo"
    repo.mkdir()
    _run(["init", "-b", "main"], repo)
    _identity(repo)
    first = _commit_file(repo, "README.md", "hi\n", "init")

    found = resolve_base(repo, "HEAD")

    assert (found.ref, found.sha, found.fetched) == ("HEAD", first, False)
    assert prepare_base_ref(repo, "HEAD") == ("HEAD", first)
    with pytest.raises(RuntimeError, match="could not fetch"):
        prepare_base_ref(repo, "feature/missing")
    assert check_base_drift(repo, first, "main") is None


def test_explicit_ref_prefers_origin_over_a_stale_local_branch(remote: Remote) -> None:
    tip = remote.advance()
    assert _run(["rev-parse", "main"], remote.repo) == remote.first

    ref, sha = prepare_base_ref(remote.repo, "main")

    assert sha == tip
    assert ref == tip
    assert _run(["rev-parse", "origin/main"], remote.repo) == tip


def test_head_uses_the_pr_base_when_prs_are_on(remote: Remote) -> None:
    _run(["checkout", "-b", "release"], remote.pusher)
    release = _commit_file(remote.pusher, "release.txt", "r\n", "release")
    _run(["push", "origin", "release"], remote.pusher)

    found = resolve_base(remote.repo, "HEAD", pr_base="release")

    assert found.sha == release
    assert found.label == "origin/release"


def test_head_uses_the_default_branch_without_a_pr_base(remote: Remote) -> None:
    tip = remote.advance()

    found = resolve_base(remote.repo, "HEAD")

    assert found.sha == tip
    assert found.label == "origin/main"


def _hooks(events: list[tuple[str, str, dict[str, object]]]) -> PollHooks:
    def emit(kind: str, task_id: str, payload: dict[str, object]) -> None:
        events.append((kind, task_id, payload))

    return PollHooks(
        revise=lambda *_a: "sha",
        resolve_conflict=lambda *_a: "sha",
        emit=emit,
        judge=lambda *_a: ("satisfied", "ok"),
    )


class _BodyProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.bodies: list[str] = []

    def open_pr(self, head: str, base: str, title: str, body: str, on_retry: object | None = None) -> PR:
        self.bodies.append(body)
        return super().open_pr(head, base, title, body, on_retry)


def _drive(provider: FakeProvider, hooks: PollHooks, base_check) -> None:  # noqa: ANN001
    settings = PrSettings.model_validate(
        {"enabled": True, "repo": "octo/demo", "base": "main", "watch": False, "trusted_commenters": ["ada"]}
    )
    drive(
        [{"id": "alpha", "title": "Alpha", "goal": "g", "scope": "s", "verdict": "approve"}],
        provider,
        hooks,
        settings,
        run_id="run",
        remote_url="https://github.com/octo/demo.git",
        push=lambda _task: "sha-alpha",
        login="ada",
        sleep=lambda _s: None,
        now=lambda: 0.0,
        deadline=0.0,
        base_check=base_check,
    )


def test_base_moving_during_a_run_is_recorded_and_in_the_pr_body(remote: Remote, tmp_path: Path) -> None:
    started = _run(["rev-parse", "HEAD"], remote.repo)
    moved = remote.advance("a.txt", "a\n")
    moved = remote.advance("b.txt", "b\n")
    provider = _BodyProvider()
    events: list[tuple[str, str, dict[str, object]]] = []
    record_path = tmp_path / "runs" / "run" / "run.json"
    store = RunStore.start(
        record_path,
        run_id="run",
        repo=str(remote.repo),
        base_sha=started,
        goal=GOAL,
        routing_mode="router",
        pid=1,
        started=0.0,
    )
    bundle = SimpleNamespace(store=store)

    def check():  # noqa: ANN202
        found = check_base_drift(remote.repo, started, "main")
        if found is not None:
            note_base(bundle, found.detail)
        return found

    _drive(provider, _hooks(events), check)

    drift = [row for row in events if row[0] == "pr.base_behind"]
    assert drift and drift[0][2]["note"] == "base is 2 commits behind origin/main"
    assert drift[0][2]["behind"] == 2
    assert provider.bodies, "the pull request is still opened"
    line = f"Base: base is 2 commits behind origin/main (run base {started[:7]}, origin/main now {moved[:7]})"
    assert line in provider.bodies[0]
    assert load_run(record_path).base_note == line.removeprefix("Base: ")


def test_base_that_did_not_move_adds_no_note(remote: Remote) -> None:
    started = _run(["rev-parse", "HEAD"], remote.repo)
    provider = _BodyProvider()
    events: list[tuple[str, str, dict[str, object]]] = []

    _drive(provider, _hooks(events), lambda: check_base_drift(remote.repo, started, "main"))

    assert not [row for row in events if row[0] == "pr.base_behind"]
    assert "Base:" not in provider.bodies[0]


def test_unreachable_origin_is_reported_not_hidden(remote: Remote, tmp_path: Path) -> None:
    started = _run(["rev-parse", "HEAD"], remote.repo)
    _run(["remote", "set-url", "origin", str(tmp_path / "gone.git")], remote.repo)
    provider = _BodyProvider()
    events: list[tuple[str, str, dict[str, object]]] = []

    _drive(provider, _hooks(events), lambda: check_base_drift(remote.repo, started, "main"))

    assert "Base: could not check whether origin/main moved after this run started" in provider.bodies[0]
    assert any(row[0] == "pr.base_behind" for row in events)


def test_run_header_reads_the_base_from_events() -> None:
    events = [
        {"type": "run.base", "payload": {"ref": "origin/main", "sha": "cdcf12a912d6", "fetched": True}},
        {"type": "pr.base_behind", "payload": {"note": "base is 1 commit behind origin/main"}},
    ]
    assert _run_base(events) == {
        "ref": "origin/main",
        "sha": "cdcf12a",
        "fetched": True,
        "note": "base is 1 commit behind origin/main",
    }
    assert _run_base([]) == {}


def test_run_request_base_fields_are_optional() -> None:
    plain = RunRequest(goal=GOAL, repo="x")
    assert (plain.base_ref, plain.base_label, plain.base_fetched) == ("HEAD", None, False)
    pinned = RunRequest(goal=GOAL, repo="x", base_ref="a" * 40, base_label="origin/main", base_fetched=True)
    assert pinned.base_fetched is True


def test_bootstrap_fast_forwards_the_default_branch_and_reports_failure() -> None:
    boot = (ROOT / "deploy" / "aws" / "bootstrap.sh").read_text(encoding="utf-8")
    assert 'merge --ff-only "origin/${default_branch}"' in boot
    assert "WARNING: could not fast-forward" in boot
    assert boot.index("fetch --depth 1 origin") < boot.index("--ff-only")


def _shallow_clone(remote: Remote, root: Path) -> Path:
    target = root / "shallow"
    subprocess.run(["git", "clone", "--depth", "1", remote.bare.as_uri(), str(target)], check=True, capture_output=True)
    _identity(target)
    assert _run(["rev-parse", "--is-shallow-repository"], target) == "true"
    return target


def test_shallow_clone_starts_from_the_remote_tip_and_counts_drift(remote: Remote, tmp_path: Path) -> None:
    remote.advance("a.txt", "a\n")
    shallow = _shallow_clone(remote, tmp_path)
    started = _run(["rev-parse", "HEAD"], shallow)
    remote.advance("b.txt", "b\n")
    tip = remote.advance("c.txt", "c\n")

    found = resolve_base(shallow, "HEAD")
    drift = check_base_drift(shallow, started, "main")

    assert found.sha == tip
    assert drift is not None
    assert drift.behind == 2
    assert drift.note == "base is 2 commits behind origin/main"
    assert _run(["rev-parse", "--is-shallow-repository"], shallow) == "true"


def test_drift_that_cannot_be_counted_degrades_to_could_not_check(remote: Remote, tmp_path: Path) -> None:
    shallow = _shallow_clone(remote, tmp_path)
    remote.advance("a.txt", "a\n")

    drift = check_base_drift(shallow, "0" * 40, "main")

    assert drift is not None
    assert drift.behind is None
    assert drift.note == "could not check whether origin/main moved after this run started"


def test_git_timeout_never_fails_the_run_start_or_the_drift_check(
    remote: Remote, monkeypatch: pytest.MonkeyPatch
) -> None:
    import treefleet.git.refs as refs

    started = _run(["rev-parse", "HEAD"], remote.repo)

    def hang(args: list[str], cwd: Path | None = None, timeout: float = 30):  # noqa: ANN202
        if args[0] == "fetch":
            raise subprocess.TimeoutExpired(args, timeout)
        return real(args, cwd=cwd, timeout=timeout)

    real = refs.run_git
    monkeypatch.setattr(refs, "run_git", hang)

    drift = check_base_drift(remote.repo, started, "main")
    assert drift is not None and drift.behind is None
    with pytest.raises(StaleBaseError):
        resolve_base(remote.repo, "HEAD")
    assert resolve_base(remote.repo, "HEAD", allow_stale=True).stale_allowed is True


def test_a_broken_drift_check_is_reported_in_the_pr_body(remote: Remote) -> None:
    provider = _BodyProvider()
    events: list[tuple[str, str, dict[str, object]]] = []

    def broken() -> None:
        raise RuntimeError("boom")

    _drive(provider, _hooks(events), broken)

    assert provider.bodies, "the pull request is still opened"
    assert "Base: could not check whether origin/main moved after this run started" in provider.bodies[0]
