"""Offline tests of the stage 1 firmware logic (no controller, no serial port).

The firmware's own pure headers (brightness range, spread-send schedule,
1 ms averaging, operating-mode table) are compiled on the host and checked by
tests/host/stage1_host_test.cpp. Skipped when no C++ compiler is on the path.

Run:
    pixi run pytest tests/test_stage1_host.py
"""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_stage1_headers_on_the_host(tmp_path):
    cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
    if cxx is None:
        pytest.skip("no C++ compiler on the path")
    root = Path(__file__).resolve().parent.parent
    exe = tmp_path / "stage1_host_test"
    subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{root / 'src'}",
                    str(root / "tests" / "host" / "stage1_host_test.cpp"), "-o", str(exe)], check=True)
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0 and run.stdout.strip() == "ok", run.stdout + run.stderr


def test_led_scan_start_asks_the_gate():
    """The 0xDB start takes its refusal from LedScanGate.h, with the start-up scan's flag.

    The gate itself is checked on the host (test_led_scan_gate in the C++ file). This pins
    the one line that hands it the controller's state: without the first argument a scan
    sent in the first seconds after a restart is accepted and then ended with no error.
    """
    root = Path(__file__).resolve().parent.parent
    src = (root / "src" / "CommandProcessor.cpp").read_text()
    case = src[src.index("case LED_SCAN_CMD:"):]
    case = case[:case.index("#endif")]
    flat = "".join(case.split())
    call = "LedScanGate::startRefusal(late_boot_blank_pending_,inventory_.fingerprintActive(),identity_.active())"
    assert flat.count(call) == 1, "the LED scan start no longer asks LedScanGate with the three states"
    assert flat.count("LedScan::start(") == 1, "more than one way to start a scan"
    assert flat.index("CE_DISPLAY_ACTIVE") < flat.index(call), "order: display check, then the gate"
    # The gate's answer is kept, the scan starts in the very next statement and only without
    # an answer, and an answer leaves as status 1 with its text (nothing between may clear it).
    assert f"err={call};if(!err)err=LedScan::start(" in flat, \
        "the gate's refusal is dropped, or something stands between the gate and the start"
    after = flat[flat.index("LedScan::start("):]
    assert after.count("err=") == 1, "err is set again after the start (only the length error may follow)"
    assert "if(err){current_source_->sendResponse(command_byte,1,err);break;}" in after, \
        "a refusal no longer leaves as status 1 with its text"
