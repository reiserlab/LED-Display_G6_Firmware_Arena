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
