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
}
# pixi task suffix -> environment
TASKS = {"10-10-v2": "arena-10-10-v2", "10-14": "arena-10-14"}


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


def test_environments_are_the_two_builds():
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
    assert tasks["sim-build"] == "python sim/build.py native"
    assert tasks["sim-test"] == "pytest sim -q"


def test_ci_builds_every_board_and_runs_the_checks():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    boards = re.search(r"^\s*board:\s*\[([^\]]*)\]", code, re.M)
    assert boards, "no board matrix in ci.yml"
    assert {b.strip() for b in boards.group(1).split(",")} == set(TASKS)
    # the commands of each job in their order, each alone on its line (no `|| true`), and no other command
    parts = re.split(r"^  ([\w-]+):\s*\n", code.split("\njobs:\n")[1], flags=re.M)
    jobs = dict(zip(parts[1::2], parts[2::2]))
    runs = {job: [r.strip() for r in re.findall(r"^\s+run:(.*)$", text, re.M)] for job, text in jobs.items()}
    assert runs == {"host": ["pixi run check-commands", "pixi run test-host"],
                    "build": ["pixi run build-${{ matrix.board }}"],
                    "sim": ["pixi run sim-build", "pixi run sim-test"],
                    "sim_web": ["python3 sim/build.py web --emcc em++", "node sim/test-page.js"],
                    "panel_model": ["python3 sim/linkage.py --panel panel-firmware"]}
    assert re.search(r"repository: reiserlab/LED-Display_G6_Firmware_Panel\n          ref: main\n          path: panel-firmware$", jobs["panel_model"], re.M)
    assert len(re.findall(r"\brun:", code)) == sum(map(len, runs.values()))
    assert re.search(r"^    container: emscripten/emsdk:\d+\.\d+\.\d+$", jobs["sim_web"], re.M)
    assert "run: |" not in code and "shell:" not in code
    # the one thing that CI keeps: the simulator for web pages, after its tests passed, with its commit in it
    kept = "actions/upload-artifact@"
    assert code.count(kept) == 1 and jobs["sim_web"].index("node sim/test-page.js") < jobs["sim_web"].index(kept)
    assert re.search(r"^          name: arena-sim-web\n          path: sim/build/arena-sim-web\n          if-no-files-found: error\n          retention-days: 90$",
                     jobs["sim_web"], re.M)
    assert "GIT_CONFIG_KEY_0: safe.directory" in jobs["sim_web"]
    # a pull request's newer push replaces its run; a run on main is never dropped
    assert "group: ci-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}" in code
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in code
    # every pull request: the trigger has no branch or path filter, and no job or
    # step is switched off or allowed to fail
    assert re.search(r"^on:\n  pull_request:\s*\n  push:\n    branches: \[main\]\n  workflow_dispatch:\s*\n\S", code, re.M), \
        "CI must run on every pull request and every push to main"
    for word in ("if:", "continue-on-error", "paths", "branches-ignore"):
        assert word not in code, word
    # CI never uploads firmware and never runs a task that talks to a controller
    for word in ("deploy-", "test-serial", "upload", "--transport=serial"):
        assert word not in code.replace(kept, ""), word
