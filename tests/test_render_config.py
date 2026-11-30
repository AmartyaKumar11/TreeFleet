"""The EC2 host config: the [pr] table is rendered for the demo, and nothing outside its table is touched."""

from __future__ import annotations

import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

from treefleet.pr.config import load_pr

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "deploy" / "aws" / "render_config.py"


def _load():
    name = "treefleet_render_config"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, MOD)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _render(text: str, **overrides: object) -> dict:
    args: dict = {
        "opt": "/opt/treefleet",
        "worktrees": "/var/lib/treefleet/wt",
        "pr_repo": "AmartyaKumar11/pr-sentinel-demo",
        "pr_base": "main",
        "trusted": ["AmartyaKumar11"],
    }
    args.update(overrides)
    return tomllib.loads(_load().render(text, **args))


def test_the_pr_table_is_rendered_for_the_demo() -> None:
    table = _render("")["pr"]
    assert table == {
        "enabled": True,
        "repo": "AmartyaKumar11/pr-sentinel-demo",
        "base": "main",
        "trusted_commenters": ["AmartyaKumar11"],
        "watch": False,
        "auto_merge": False,
    }


def test_the_rendered_table_loads_as_pr_settings() -> None:
    settings = load_pr(_render("")["pr"])
    assert settings.enabled and settings.watch is False and settings.auto_merge is False
    assert tuple(settings.trusted_commenters) == ("AmartyaKumar11",)


def test_the_tracked_config_renders_to_a_loadable_pr_table() -> None:
    text = (ROOT / "treefleet.toml").read_text(encoding="utf-8")
    parsed = _render(text)
    assert load_pr(parsed["pr"]).watch is False
    assert parsed["paths"]["orchestrator_venv"] == "/opt/treefleet/.venv-orch"
    assert parsed["paths"]["worker_venv"] == "/opt/treefleet/.venv-worker"
    assert parsed["paths"]["worktree_other"] == "/var/lib/treefleet/wt"


def test_repo_and_base_can_be_overridden() -> None:
    table = _render("", pr_repo="octo/other-repo", pr_base="release/1.0")["pr"]
    assert table["repo"] == "octo/other-repo" and table["base"] == "release/1.0"


def test_existing_pr_keys_are_replaced_and_other_tables_keep_their_keys() -> None:
    before = '[other]\nenabled = false\nrepo = "keep/me"\n\n[pr]\nenabled = false\nwatch = true\nrepo = "old/one"\n'
    parsed = _render(before)
    assert parsed["other"] == {"enabled": False, "repo": "keep/me"}
    assert parsed["pr"]["watch"] is False and parsed["pr"]["repo"] == "AmartyaKumar11/pr-sentinel-demo"
    assert parsed["pr"]["enabled"] is True


def test_rendering_twice_gives_the_same_file() -> None:
    mod = _load()
    args = {
        "opt": "/opt/treefleet",
        "worktrees": "/w",
        "pr_repo": "a/b",
        "pr_base": "main",
        "trusted": ["a"],
    }
    once = mod.render("[x]\ny = 1\n", **args)
    assert mod.render(once, **args) == once


@pytest.mark.parametrize(
    "overrides",
    [
        {"pr_repo": 'a/b"\nwatch = true'},
        {"pr_repo": "just-a-name"},
        {"pr_base": "main\nauto_merge = true"},
        {"pr_base": "../main"},
        {"trusted": []},
        {"trusted": ['bad"login']},
    ],
)
def test_unplain_values_are_refused(overrides: dict) -> None:
    with pytest.raises(ValueError):
        _load().render(
            "",
            **{**{"opt": "/o", "worktrees": "/w", "pr_repo": "a/b", "pr_base": "main", "trusted": ["a"]}, **overrides},
        )


def test_the_shell_script_reads_plain_ssm_parameters_without_decryption() -> None:
    script = (ROOT / "deploy" / "aws" / "render-config.sh").read_text(encoding="utf-8")
    assert "PR_REPO" in script and "PR_BASE" in script and "render_config.py" in script
    assert "--with-decryption" not in script


def test_bootstrap_installs_the_renderer_next_to_the_script() -> None:
    boot = (ROOT / "deploy" / "aws" / "bootstrap.sh").read_text(encoding="utf-8")
    assert "/usr/local/lib/treefleet/render_config.py" in boot
