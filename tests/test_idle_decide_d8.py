"""15.D8: table-driven idle watchdog decisions."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "deploy" / "aws" / "idle_decide.py"


def _load():
    import sys

    name = "treefleet_idle_decide_d8"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, MOD)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # dataclasses needs the module registered before @dataclass runs
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        (
            dict(
                idle_minutes=45,
                max_uptime_hours=12,
                minutes_since_active=60,
                uptime_minutes=30,
                has_ui_connection=True,
                has_agent_process=False,
                events_recent=False,
                boot_grace=False,
            ),
            "keep",
        ),
        (
            dict(
                idle_minutes=45,
                max_uptime_hours=12,
                minutes_since_active=10,
                uptime_minutes=30,
                has_ui_connection=False,
                has_agent_process=True,
                events_recent=False,
                boot_grace=False,
            ),
            "keep",
        ),
        (
            dict(
                idle_minutes=45,
                max_uptime_hours=12,
                minutes_since_active=5,
                uptime_minutes=10,
                has_ui_connection=False,
                has_agent_process=False,
                events_recent=False,
                boot_grace=True,
            ),
            "keep",
        ),
        (
            dict(
                idle_minutes=45,
                max_uptime_hours=12,
                minutes_since_active=50,
                uptime_minutes=60,
                has_ui_connection=False,
                has_agent_process=False,
                events_recent=False,
                boot_grace=False,
            ),
            "poweroff_idle",
        ),
        (
            dict(
                idle_minutes=45,
                max_uptime_hours=12,
                minutes_since_active=10,
                uptime_minutes=12 * 60 + 1,
                has_ui_connection=False,
                has_agent_process=False,
                events_recent=False,
                boot_grace=False,
            ),
            "poweroff_max_uptime",
        ),
        (
            dict(
                idle_minutes=45,
                max_uptime_hours=12,
                minutes_since_active=10,
                uptime_minutes=12 * 60 + 1,
                has_ui_connection=True,
                has_agent_process=False,
                events_recent=False,
                boot_grace=False,
            ),
            "keep",
        ),
    ],
)
def test_decide_table(kwargs: dict, expected: str) -> None:
    mod = _load()
    assert mod.decide(mod.IdleInputs(**kwargs)) == expected


def _inputs(**over):
    base = dict(
        idle_minutes=45,
        max_uptime_hours=12,
        minutes_since_active=300,
        uptime_minutes=120,
        has_ui_connection=False,
        has_agent_process=False,
        events_recent=False,
        boot_grace=False,
    )
    base.update(over)
    return _load().IdleInputs(**base)


def test_active_sentinel_keeps_an_otherwise_idle_box_up() -> None:
    mod = _load()
    assert mod.decide(_inputs(has_sentinel=True)) == "keep"


def test_inactive_sentinel_lets_the_idle_timer_power_off() -> None:
    mod = _load()
    assert mod.decide(_inputs(has_sentinel=False)) == "poweroff_idle"
    assert mod.decide(_inputs()) == "poweroff_idle", "the field defaults to inactive"


def test_the_twelve_hour_cap_still_applies_with_sentinel_active() -> None:
    mod = _load()
    assert mod.decide(_inputs(has_sentinel=True, uptime_minutes=12 * 60 + 1)) == "poweroff_max_uptime"
    assert mod.decide(_inputs(has_sentinel=True, uptime_minutes=12 * 60 - 1)) == "keep"


def test_a_ui_connection_still_beats_the_cap() -> None:
    mod = _load()
    assert mod.decide(_inputs(has_sentinel=True, has_ui_connection=True, uptime_minutes=13 * 60)) == "keep"


def test_idle_watch_script_reads_the_sentinel_unit() -> None:
    script = (ROOT / "deploy" / "aws" / "idle-watch.sh").read_text(encoding="utf-8")
    assert "pr-sentinel.service" in script
    assert 'SENTINEL="$has_sentinel"' in script and "has_sentinel=os.environ" in script
