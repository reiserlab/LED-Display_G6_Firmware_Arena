"""Offline tests of the panel reply tail decoder (no controller).

The same vectors run against the Python reference (panel_tail_codec.py) and,
when a C++ compiler is on the path, against the firmware's own decoder
(src/PanelTail.h, through tests/host/panel_tail_host_test.cpp).
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from . import panel_tail_codec as tc

# Section 2 of the spec, draft 2: (bytes 4-5, kind, value).
SPEC_VECTORS = [
    ("9FA0", tc.TEMP, 253),      # 25.3 C
    ("B38C", tc.TEMP, 412),      # 41.2 C
    ("8014", tc.TEMP, 0),        # 0 C or below
    ("FFD0", tc.TEMP, 1022),     # 102.2 C or above
    ("100C", tc.STATUS, 0),      # no flags
    ("1020", tc.STATUS, 1),      # restarted
    ("1078", tc.STATUS, 3),      # restarted + error showing
    ("206C", tc.ERROR, 3),       # PE03
    ("0000", tc.NOTHING, 0),     # old firmware, or nothing to send
    ("FFFF", tc.REJECTED, 0),    # bus stuck high: temperature 1023 is never sent
]


def _shifted(reply: bytes, bits: int, total: int) -> bytes:
    """`reply` as the controller receives it `bits` late, in a transaction of `total` bytes."""
    value = int.from_bytes(reply + bytes(total), "big") >> bits
    return value.to_bytes(len(reply) + total, "big")[:total]


@pytest.mark.parametrize("hexbytes,kind,value", SPEC_VECTORS)
def test_spec_vectors(hexbytes, kind, value):
    tail = bytes.fromhex(hexbytes)
    assert tc.decode(int.from_bytes(tail, "big")) == (kind, value)
    if kind == tc.TEMP:
        assert tc.encode_temp(value) == tail
    if kind == tc.STATUS:
        assert tc.encode_typed(1, value) == tail
    if kind == tc.ERROR:
        assert tc.encode_typed(2, value) == tail


@pytest.mark.parametrize("bits", [0, 1, 2])
@pytest.mark.parametrize("total", [5, 53])
def test_late_reply_decodes_the_same(bits, total):
    """A reply 0-2 bits late decodes to the same message, in a 5-byte block too."""
    for hexbytes, kind, value in SPEC_VECTORS[:9]:
        rx = _shifted(bytes.fromhex("013062") + bytes.fromhex(hexbytes), bits, total)
        assert tc.decode(tc.word(rx, bits)) == (kind, value), (hexbytes, bits, total)


def test_unused_bits_are_ignored():
    for low in range(4):
        assert tc.decode(0x9FA0 | low) == (tc.TEMP, 253)


def test_every_single_bit_error_is_rejected_or_nothing():
    """One flipped bit in the 14 used bits never yields another valid message."""
    for hexbytes, kind, value in SPEC_VECTORS[:8]:
        w = int(hexbytes, 16)
        for bit in range(2, 16):
            assert tc.decode(w ^ (1 << bit)).kind in (tc.REJECTED, tc.NOTHING), (hexbytes, bit)


def test_unknown_types_are_not_rejected():
    for msg_type in (3, 4, 5, 6, 7):
        w = int.from_bytes(tc.encode_typed(msg_type, 0x55), "big")
        assert tc.decode(w) == (tc.UNKNOWN, (msg_type << 8) | 0x55)
    assert tc.decode(int.from_bytes(tc.encode_typed(0, 1), "big")).kind == tc.UNKNOWN


def test_status_flag_names():
    assert tc.status_flag_names(0x23) == ["restarted", "error_showing", "psram_missing"]


def test_firmware_decoder_matches_reference(tmp_path):
    """Compile src/PanelTail.h on the host and compare it with the reference for every 16-bit word and shift."""
    cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
    if cxx is None:
        pytest.skip("no C++ compiler on the path")
    root = Path(__file__).resolve().parent.parent
    exe = tmp_path / "panel_tail_host_test"
    subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{root / 'src'}",
                    str(root / "tests" / "host" / "panel_tail_host_test.cpp"), "-o", str(exe)], check=True)
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.split()
    assert len(out) == 65536 + 3 * len(SPEC_VECTORS)
    for w in range(65536):
        kind, value = tc.decode(w)
        assert out[w] == f"{kind}:{value}", hex(w)
    # Then each spec vector as a 5-byte reply 0, 1 and 2 bits late.
    i = 65536
    for hexbytes, kind, value in SPEC_VECTORS:
        for bits in range(3):
            expect = (kind, value)
            if hexbytes == "FFFF" and bits:
                # Shifted in from beyond the reply are zeros, so the word differs; the reference decides.
                rx = _shifted(bytes.fromhex("013062FFFF"), bits, 5)
                expect = tc.decode(tc.word(rx, bits))
            assert out[i] == f"{expect[0]}:{expect[1]}", (hexbytes, bits)
            i += 1
