"""The builds of platformio.ini and their pixi tasks (no hardware, no serial port).

One build per supported board since 2026-12-30. A flag on the wrong board
still compiles, so the table is pinned here: change it together with
platformio.ini, pixi.toml and the README's Build section.
"""

import configparser
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# environment -> its exact set of -D flags
BUILDS = {
    "arena-10-10-v2": {"ARENA_HW_10_10", "ARENA_10_10_V2", "PERF_ASYNC_FRAME",
                       "POWER_INPUT_PD_AT_BOOT", "BENCH_PANEL_RAW", "PANEL_IDENTITY_AT_BOOT"},
    "arena-10-14": {"ARENA_HW_10_14", "PERF_ASYNC_FRAME", "BENCH_PANEL_RAW",
                    "PANEL_IDENTITY_AT_BOOT"},
    "arena-10-10-v1": {"ARENA_HW_10_10", "PERF_ASYNC_FRAME"},
}
# pixi task suffix -> environment
TASKS = {"10-10-v2": "arena-10-10-v2", "10-14": "arena-10-14", "10-10-v1": "arena-10-10-v1"}


def _ini():
    cp = configparser.ConfigParser(inline_comment_prefixes=(";",))
    cp.read(ROOT / "platformio.ini")
    return cp


def _pixi_tasks():
    tasks, on = {}, False
    for line in (ROOT / "pixi.toml").read_text().splitlines():
        if line.startswith("["):
            on = line.strip() == "[tasks]"
            continue
        m = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*"(.*)"\s*$', line)
        if on and m:
            tasks[m.group(1)] = m.group(2)
    return tasks


def test_environments_are_the_three_builds():
    envs = {s[len("env:"):] for s in _ini().sections() if s.startswith("env:")}
    assert envs == set(BUILDS) | {"teensy41-base"}


def test_flags_of_each_build():
    cp = _ini()
    for env, want in BUILDS.items():
        sec = cp[f"env:{env}"]
        assert sec["extends"] == "env:teensy41-base"
        flags = set(re.findall(r"-D(\w+)", sec["build_flags"]))
        assert flags == want, env
    # every build is non-blocking, and exactly one hardware flag each
    for env, want in BUILDS.items():
        assert "PERF_ASYNC_FRAME" in want
        assert len([f for f in want if f.startswith("ARENA_HW_")]) == 1, env
    assert "build_flags" not in _ini()["env:teensy41-base"]


def test_v2_only_flags_stay_on_the_v2_build():
    for env, flags in BUILDS.items():
        if env != "arena-10-10-v2":
            assert not flags & {"ARENA_10_10_V2", "POWER_INPUT_PD_AT_BOOT"}, env


def test_pixi_tasks_point_at_the_builds():
    tasks = _pixi_tasks()
    for suffix, env in TASKS.items():
        assert tasks[f"build-{suffix}"] == f"pio run -e {env}"
        assert tasks[f"deploy-{suffix}"] == f"pio run -e {env} -t upload"
        assert tasks[f"monitor-{suffix}"] == f"python scripts/monitor.py -e {env}"
    named = {k for k in tasks if k.startswith(("build-", "deploy-", "monitor-"))}
    assert named == {f"{verb}-{s}" for verb in ("build", "deploy", "monitor") for s in TASKS}
    # no task names an environment that is gone
    for cmd in tasks.values():
        for env in re.findall(r"-e\s+(\S+)", cmd):
            assert env in BUILDS, cmd


def test_host_check_tasks():
    tasks = _pixi_tasks()
    assert tasks["check-commands"] == "python scripts/check_commands.py"
    # --host-only: tests/conftest.py leaves out every test that needs a controller
    assert tasks["test-host"] == "pytest tests --host-only -q"

