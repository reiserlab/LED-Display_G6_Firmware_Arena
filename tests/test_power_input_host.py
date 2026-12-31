"""Offline test of the USB-C Power Delivery start (no controller, no serial port).

src/PowerInput.cpp itself is compiled on the host, with a fake clock, a fake FUSB302 on a fake
I2C bus and a fake USB-C source (tests/host/power_input_host_test.cpp, stand-ins for the Teensy
headers in tests/host/arduino_stub/). It checks the start as setup() makes it (at its end), and
the trace entries that say when the start was and what the CC lines showed.

The source in the test is a model, not a measurement of a supply: it offers every 150 ms and
answers as the PD specification says; in one scenario it stops offering after 3 s (19 offers;
the specification allows a source to stop after 50, and the supply on the bench did not stop).
It does not model a hard reset reaching the chip, or the time setup() does not poll the chip.
The bench record of 2026-12-31 is on the branch claude/usb-pd-negotiation-96f3e0 (f62455b,
bench-10-10-v2/logs/pd-2026-12-31/), with the early start that was tried there.

Skipped when no C++ compiler is on the path.

Run:
    pixi run pytest tests/test_power_input_host.py
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

FLAGS = ["-std=c++17", "-Wall", "-Wno-unused-variable", "-Wno-unused-parameter",
         "-DARENA_HW_10_10", "-DARENA_10_10_V2", "-DPERF_ASYNC_FRAME"]

SCENARIOS = [
    "late_start_misses_a_source_that_stopped_offering",
    "late_start_gets_the_contract_from_a_source_that_keeps_offering",
    "late_start_gets_the_contract_on_cc1",
    "restart_in_a_session_gets_the_contract_again",
    "no_source_on_usb_c_costs_no_time",
    "a_pull_up_that_goes_away_is_traced",
]


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
    if cxx is None:
        pytest.skip("no C++ compiler on the path")
    out = tmp_path_factory.mktemp("power_input") / "power_input_host_test"
    # No -Werror: a firmware source file is compiled here for a machine it was not written for.
    build = subprocess.run([cxx, *FLAGS, f"-I{ROOT / 'tests' / 'host' / 'arduino_stub'}", f"-I{ROOT / 'src'}",
                            str(ROOT / "tests" / "host" / "power_input_host_test.cpp"), "-o", str(out)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr
    return out


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_power_delivery_start_on_the_host(exe, scenario):
    # One run per scenario: the module keeps its state in file-level variables. The fake clock
    # moves in the firmware's waits and I2C transfers, so a wait loop without either would hang.
    run = subprocess.run([str(exe), scenario], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and run.stdout.strip() == "ok", run.stdout + run.stderr


def test_every_scenario_of_the_host_program_is_run():
    src = (ROOT / "tests" / "host" / "power_input_host_test.cpp").read_text()
    assert sorted(re.findall(r'name == "(\w+)"', src)) == sorted(SCENARIOS)


def test_the_host_build_compiles_the_firmware_file_itself():
    src = (ROOT / "tests" / "host" / "power_input_host_test.cpp").read_text()
    assert '#include "PowerInput.cpp"' in src


def _setup_body() -> str:
    """The text of setup() in src/main.cpp, comments removed."""
    text = (ROOT / "src" / "main.cpp").read_text()
    text = re.sub(r"//[^\n]*", "", text)
    start = text.index("void setup() {")
    end = text.index("\nvoid loop() {")
    return text[start:end]


def test_setup_starts_power_delivery_as_its_last_step():
    """The start is the last step of setup(), so that loop() takes over the polling at once:
    the chip acknowledges what a source sends, and a source that gets no answer sends a hard
    reset. begin() needs the ADC, which cmdProc.begin() sets up."""
    body = _setup_body()
    order = ["cmdProc.initAnalogOut();", "blinkStartupPattern();", "serial.begin();", "cmdProc.begin();",
             "PowerInput::begin();", "spi.begin();", "sd.begin();", "Health::watchdogBegin();"]
    at = [body.index(s) for s in order]
    assert at == sorted(at), dict(zip(order, at))
    for once in order:
        assert body.count(once) == 1, once
    start = re.search(r"#ifdef POWER_INPUT_PD_AT_BOOT(.*?)#endif", body, flags=re.S)
    assert start and start.start() > at[-1]
    for call in ("PowerInput::pdStart(", "PowerInput::serviceUntilSettled(1500);", "PowerInput::pdStop(true);"):
        assert start.group(1).count(call) == 1 and body.count(call) == 1, call
    assert start.group(1).count("Health::watchdogKick();") == 2
    assert body[start.end():].strip() == "}"
