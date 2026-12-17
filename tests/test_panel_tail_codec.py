"""Offline tests of the panel reply tail decoder (no controller).

The same vectors run against the Python reference (panel_tail_codec.py) and,
when a C++ compiler is on the path, against the firmware's own decoder
(src/PanelTail.h, through tests/host/panel_tail_host_test.cpp).
"""

import shutil
import struct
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


# --- GET_PANEL_TAIL (0xD8) replies ---

def _table(rows, flags=0x03, period=10, panels=None):
    head = bytes([tc.SNAPSHOT_VER, flags, period, len(rows) if panels is None else panels])
    return head + b"".join(struct.pack("<HBB", *r) for r in rows)


def test_table_reply():
    t = tc.parse_table(_table([(318, 0x00, 3), (0xFFFF, 0xFF, 0xFF), (1022, 0x21, 254)], panels=2))
    assert (t["check_on"], t["logging"], t["temp_period"], t["panels"], t["panels_max"]) == (True, True, 10, 2, 3)
    a, b, c = t["rows"]
    assert a == {"panel": 1, "temp_c": 31.8, "flags": 0, "flag_names": [], "temp_age_s": 0.3}
    assert b == {"panel": 2, "temp_c": None, "flags": None, "flag_names": [], "temp_age_s": None}
    assert (c["temp_c"], c["flag_names"], c["temp_age_s"]) == (102.2, ["restarted", "psram_missing"], 25.4)


@pytest.mark.parametrize("panels", [20, 40, 48])
def test_table_length_per_build(panels):
    payload = _table([(250, 0, 0)] * panels)
    assert len(payload) == 4 + 4 * panels <= 196     # 196 = largest payload of one framed reply (3 + payload < 200)
    assert len(tc.parse_table(payload)["rows"]) == panels


def test_table_reply_bad_input():
    good = _table([(250, 0, 0)] * 4)
    no_temp_with_age = _table([(0xFFFF, 0, 3)])
    temp_without_age = _table([(250, 0, 0xFF)])
    more_addressed_than_records = _table([(250, 0, 0)] * 4, panels=5)
    for bad in (b"", good[:3], good[:-1], good + b"\0", bytes([2]) + good[1:],
                no_temp_with_age, temp_without_age, more_addressed_than_records):
        with pytest.raises(ValueError):
            tc.parse_table(bad)


def test_one_panel_reply():
    payload = struct.pack("<BBBHBBIIIIIIIHI", 1, 15, 0x01, 384, 0x02, 3, 40, 61000, 123456,
                          1000, 2, 5, 0, 7, 480180)
    assert len(payload) == tc.ONE_PANEL_LEN
    r = tc.parse_one(payload)
    assert (r["panel"], r["addressed"], r["absent"]) == (15, True, False)
    assert (r["temp_c"], r["flag_names"], r["error_code"], r["error_name"]) == (38.4, ["error_showing"], 3, "PE03")
    assert (r["temp_age_ms"], r["status_age_ms"], r["error_age_ms"]) == (40, 61000, 123456)
    assert (r["accepted"], r["rejected"], r["stale"], r["unknown"], r["error_events"], r["match"]) == \
        (1000, 2, 5, 0, 7, 480180)


def test_one_panel_reply_nothing_received():
    payload = struct.pack("<BBBHBBIIIIIIIHI", 1, 3, 0x03, 0xFFFF, 0xFF, 0xFF,
                          0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0, 0, 0, 0, 0, 9)
    r = tc.parse_one(payload)
    assert r["absent"] and r["temp_c"] is None and r["flags"] is None and r["error_code"] is None
    assert r["error_name"] is None and r["temp_age_ms"] is None and r["status_age_ms"] is None
    assert r["error_age_ms"] is None and r["match"] == 9
    with pytest.raises(ValueError):
        tc.parse_one(payload[:-1])


def test_error_names():
    assert [tc.error_name(c) for c in (0, 1, 4, 99, 100, 127)] == ["ERR", "PE01", "PE04", "PE99", "CE", "CE"]
