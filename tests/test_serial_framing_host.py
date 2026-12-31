"""Offline test of the host link (no controller, no serial port).

src/SerialManager.cpp and src/FrameLink.h themselves are compiled on the host, with a fake
clock and a fake USB port (tests/host/serial_framing_host_test.cpp, stand-ins for the Teensy
headers in tests/host/arduino_stub/), and get the wire-format vectors of
tests/data/host_link_vectors.json, the same file the other hosts test with. The rest of the
C++ test: cut, damaged and random input, the limits, and one reply at a time.

Skipped when no C++ compiler is on the path.

Run:
    pixi run pytest tests/test_serial_framing_host.py
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

# The board flags only satisfy src/constants.h (a build without one is refused there); the
# framing is the same code for every board.
FLAGS = ["-std=c++17", "-O1", "-Wall", "-Wno-unused-variable", "-Wno-unused-parameter",
         "-DARENA_HW_10_10", "-DARENA_10_10_V2", "-DPERF_ASYNC_FRAME", "-DDEBUG_SERIAL"]


def vector_lines(data):
    """tests/data/host_link_vectors.json in the line format of the C++ test."""
    for f in data["frames"]:
        kind = "in" if f["direction"] == "host to controller" else "out"
        yield f"{kind} {f['request']} {f['opcode']} {f['body'] or '-'} {f['frame']}"
    for q in data["sequences"]:
        writes = " ".join(f"{t} {b or '-'}" for t, b in q["writes"])
        expect = " ".join(f"{r} {op} {body or '-'}" for r, op, body in q["expect"])
        yield f"seq {q['last_by_ms']} {len(q['writes'])} {writes} {len(q['expect'])} {expect}"


def test_serial_framing_on_the_host(tmp_path):
    cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
    if cxx is None:
        pytest.skip("no C++ compiler on the path")
    root = Path(__file__).resolve().parent.parent
    exe = tmp_path / "serial_framing_host_test"
    # No -Werror: a firmware source file is compiled here for a machine it was not written for.
    build = subprocess.run([cxx, *FLAGS, f"-I{root / 'tests' / 'host' / 'arduino_stub'}", f"-I{root / 'src'}",
                            str(root / "tests" / "host" / "serial_framing_host_test.cpp"), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr
    # The fake clock moves only between calls into the firmware: a wait loop in there would never end.
    data = json.loads((root / "tests" / "data" / "host_link_vectors.json").read_text())
    run = subprocess.run([str(exe)], input="\n".join(vector_lines(data)), capture_output=True, text=True, timeout=60)
    want = f"ok {len(data['frames'])} frames {len(data['sequences'])} sequences"
    assert run.returncode == 0 and run.stdout.strip() == want, run.stdout + run.stderr


# The three statements of SerialManager.cpp that the host build removes (usbRead: mask the USB
# interrupt for one packet's copy, and put the mask back).
MASK_STATEMENTS = (
    '__asm__ volatile("mrs %0, basepri" : "=r"(saved));',
    '__asm__ volatile("msr basepri_max, %0\\n isb" : : "r"(mask) : "memory");',
    '__asm__ volatile("msr basepri, %0\\n isb" : : "r"(saved) : "memory");',
)


def test_the_host_build_compiles_the_firmware_file_itself():
    """The C++ test includes src/SerialManager.cpp, not a copy, and the only code it removes
    from it is the three interrupt-mask statements."""
    root = Path(__file__).resolve().parent.parent
    test = (root / "tests" / "host" / "serial_framing_host_test.cpp").read_text()
    assert '#include "SerialManager.cpp"' in test
    src = (root / "src" / "SerialManager.cpp").read_text()
    for statement in MASK_STATEMENTS:
        assert src.count(statement) == 1, f"SerialManager.cpp no longer has this statement once: {statement}"
        src = src.replace(statement, "")
    assert "__asm__" not in src and "asm(" not in src, \
        "SerialManager.cpp has other inline assembly than the three mask statements: the host build would hide it"
