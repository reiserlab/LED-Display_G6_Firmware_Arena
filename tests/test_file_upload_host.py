"""An upload that replaces a file, with the power cut or the card failing at every step: the
firmware's own code (src/FileUpload.cpp, src/SdManager.cpp) on the computer, on a card in memory.
Needs no controller. What the card model leaves out: tests/host/arduino_stub/SD.h."""

import shutil
import subprocess
from pathlib import Path

import pytest

from .test_serial_framing_host import FLAGS


def test_a_replaced_file_is_never_lost(tmp_path):
    cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
    if cxx is None:
        pytest.skip("no C++ compiler on the path")
    host = Path(__file__).resolve().parent / "host"
    exe = tmp_path / "file_upload_host_test"
    flags = [f for f in FLAGS if f != "-DDEBUG_SERIAL"]
    build = subprocess.run([cxx, *flags, f"-I{host / 'arduino_stub'}", f"-I{host.parent.parent / 'src'}",
                            str(host / "file_upload_host_test.cpp"), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and run.stdout.startswith("ok "), run.stdout + run.stderr
    cuts, faults = int(run.stdout.split()[1]), int(run.stdout.split()[3])
    assert cuts >= 3 * 13 and faults >= 3 * 3 * 13, run.stdout   # open, 3 writes, sync, close, 2 renames of 3 steps, remove
