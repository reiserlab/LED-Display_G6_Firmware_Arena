"""Offline test of the USB-C Power Delivery start (no controller, no serial port).

src/PowerInput.cpp itself is compiled on the host, with a fake clock, a fake FUSB302 on a fake
I2C bus and a fake USB-C source (tests/host/power_input_host_test.cpp, stand-ins for the Teensy
headers in tests/host/arduino_stub/). It checks the start as setup() makes it (at its end), and
the trace entries that say when the start was and what the CC lines showed.

The source in the test is a model, not a measurement of a supply: it offers every 150 ms and
answers as the PD specification says; in one scenario it stops offering after 3 s (19 offers;
the specification allows a source to stop after 50, and the supply on the bench did not stop).
It does not model a hard reset reaching the chip, or the time setup() does not poll the chip.
The last tests give the traces of these runs to the bench tool (bench-10-10-v2/power_input.py).
The bench record of 2026-12-31 is on the branch claude/usb-pd-negotiation-96f3e0 (f62455b,
bench-10-10-v2/logs/pd-2026-12-31/), with the early start that was tried there.

Skipped when no C++ compiler is on the path.

Run:
    pixi run pytest tests/test_power_input_host.py
"""

import importlib.util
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
    "a_second_start_clears_the_trace",
    "a_cc_line_that_cannot_be_read_says_so",
    "a_cc_line_that_cannot_be_selected_says_so",
    "no_cc_line_can_be_read",
    "a_level_from_before_does_not_pick_the_line",
    "one_failed_reading_is_tried_again",
    "a_turned_cable_shows_each_line",
    "a_loss_before_an_i2c_fault_stays_in_the_trace",
    "a_second_start_on_a_dead_bus_does_not_claim_off",
    "a_level_from_before_on_cc1_does_not_win",
    "a_stop_that_fails_half_way_is_finished",
    "a_stuck_bus_ends_the_start_soon",
    "a_register_that_never_works_leaves_the_oscillator_off",
    "a_slow_failure_on_one_line_leaves_the_other_its_tries",
    "a_lost_selection_with_pd_off_mixes_no_lines",
    "a_full_trace_says_how_much_is_missing",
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


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("power_input_tool", ROOT / "bench-10-10-v2" / "power_input.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _firmware_trace(exe, tool, scenario):
    """The trace the firmware file made in this scenario, as the bench tool prints it."""
    run = subprocess.run([str(exe), scenario, "trace"], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
    lines = tool.trace_lines(bytes.fromhex(run.stdout.split()[0]))
    return [re.sub(r"^(>=)? *", "", s) for s in lines]


def test_the_tool_reads_what_the_firmware_writes(exe, tool):
    t = _firmware_trace(exe, tool, "late_start_misses_a_source_that_stopped_offering")
    assert re.fullmatch(r"0 ms  PD start   4\.50\d s after the controller started", t[0])
    assert t[1].endswith("CC lines   CC1 none, CC2 3 A, input voltage yes")
    assert t[-1].endswith("state      off")
    t = _firmware_trace(exe, tool, "no_source_on_usb_c_costs_no_time")
    assert len(t) == 2 and t[1].endswith("CC1 none, CC2 none, input voltage yes")
    t = _firmware_trace(exe, tool, "a_cc_line_that_cannot_be_read_says_so")
    assert all(s.endswith("I2C error  reg 0x40 read") for s in t[1:4])
    assert t[4].endswith("CC1 none, CC2 not read, input voltage yes")
    t = _firmware_trace(exe, tool, "no_cc_line_can_be_read")
    assert any(s.endswith("CC1 not read, CC2 not read, input voltage not read") for s in t)
    t = _firmware_trace(exe, tool, "a_pull_up_that_goes_away_is_traced")
    assert t[-1].endswith("CC lines   CC2 none, input voltage yes")
    t = _firmware_trace(exe, tool, "a_full_trace_says_how_much_is_missing")
    assert len(t) == 30
    assert re.search(r"trace full +at least 65535 later events not kept; state at the last one: bus_error$", t[-1])


def test_the_tool_on_odd_traces(tool):
    def lines(*entries):
        return tool.trace_lines(bytes([len(entries)]) + b"".join(bytes(e) for e in entries))
    assert tool.trace_lines(b"\x00") == []
    assert lines((0xFF, 0xFF, 6, 0xFF, 0xFF, 0xFF)) == [">= 65535 ms  PD start   at least 16777.215 s after the controller started"]
    assert lines((1, 0, 3, 0x61, 0x11, 255))[0].endswith("in state unknown (255)")
    assert lines((1, 0, 5, 4, 0, 0))[0].endswith("state      contract")
    assert lines((1, 0, 9, 4, 0, 0xAB))[0].endswith("9          04 00 AB")   # a kind the tool does not know
    assert "at least 65535 later" in lines((1, 0, 8, 0xFF, 0xFF, 0))[0]
    for bad in (b"", b"\x01", b"\x01\x00\x00\x05\x04\x00", b"\x00\x00"):
        with pytest.raises(ValueError):
            tool.trace_lines(bad)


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
    # Word for word: startAsSetupDoes() in the host program is a copy of this. PD goes off again
    # only without a contract, and nothing else waits here.
    assert " ".join(start.group(1).split()) == (
        "if (PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr) { Health::watchdogKick(); "
        "PowerInput::serviceUntilSettled(1500); if (!PowerInput::contract()) PowerInput::pdStop(true); "
        "Health::watchdogKick(); }")
    for call in ("PowerInput::pdStart(", "PowerInput::serviceUntilSettled(", "PowerInput::pdStop("):
        assert body.count(call) == 1, call
    assert body[start.end():].strip() == "}"
