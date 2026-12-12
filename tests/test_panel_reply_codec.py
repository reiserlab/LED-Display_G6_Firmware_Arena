"""Offline (no hardware) checks of the panel reply reference model and codec (tests/panel_reply_codec.py).

Runs inside the HIL suite but needs no transport.
"""

import struct

import pytest

from .panel_reply_codec import (
    CL_EMPTY,
    CL_MATCH,
    CL_MISMATCH,
    CL_NONE,
    CLASS_AFTER_PSRAM,
    PANEL_LEN,
    SUMMARY_FIXED_LEN,
    classify,
    crc8_autosar,
    expected_reply,
    parse_panel,
    parse_summary,
    shift_left,
)


def _block(cmd, n, version=0x01, fill=0):
    """A parity-stamped panel block of n bytes."""
    b = bytearray([version, cmd] + [fill] * (n - 2))
    ones = bin(b[0]).count("1") + sum(bin(x).count("1") for x in b[1:])
    if ones & 1:
        b[0] |= 0x80
    return bytes(b)


def _delayed(reply, bits, tail=0x00):
    """`reply` as received when the return path delays it by `bits` bits (4 bytes)."""
    v = (int.from_bytes(reply + bytes([tail]), "big") >> bits) & 0xFFFFFFFF
    return v.to_bytes(4, "big")


def test_crc8_check_value():
    assert crc8_autosar(b"123456789") == 0xDF


def test_layout_lengths():
    assert SUMMARY_FIXED_LEN == 69
    assert PANEL_LEN == 43


def test_expected_reply_ignores_the_header_parity_bit():
    blk = bytes([0x81, 0x11]) + bytes(51)      # header with the parity bit set
    plain = bytes([0x01, 0x11]) + bytes(51)    # the same block with it cleared
    assert blk != plain and crc8_autosar(blk) != crc8_autosar(plain)
    assert expected_reply(blk) == expected_reply(plain)
    hdr, cmd, chk = expected_reply(blk)
    assert cmd == 0x11 and chk == crc8_autosar(plain)
    assert (bin(hdr).count("1") + bin(cmd).count("1") + bin(chk).count("1")) % 2 == 0, "even parity over the reply"
    assert hdr & 0x7F == 0x01


def test_expected_reply_of_the_comm_check_frame():
    # The frame IspController::pollPanelAlive sends: [hdr][0x01][0..199].
    cc = bytearray([0x01, 0x01] + list(range(200)))
    hdr, cmd, chk = expected_reply(bytes(cc))
    assert cmd == 0x01 and chk == crc8_autosar(bytes(cc))


@pytest.mark.parametrize("bits", [0, 1, 2])
def test_match_at_each_bit_delay(bits):
    blk = _block(0x31, 203, fill=0x5A)
    raw = _delayed(expected_reply(blk), bits, tail=0xC3)
    assert shift_left(raw, bits) == expected_reply(blk)
    assert classify(raw, blk) == (CL_MATCH, bits)


def test_three_bit_delay_is_not_a_match():
    blk = _block(0x31, 203, fill=0x5A)
    assert classify(_delayed(expected_reply(blk), 3), blk)[0] == CL_MISMATCH


@pytest.mark.parametrize("bits", [0, 1, 2])
def test_empty_reply(bits):
    blk = _block(0x11, 53)
    assert classify(_delayed(bytes([0x81, 0, 0]), bits), blk) == (CL_EMPTY, None)


@pytest.mark.parametrize("raw", [b"\x00\x00\x00\x00", b"\xff\xff\xff\xff"])
def test_no_reply(raw):
    assert classify(raw, _block(0x11, 53)) == (CL_NONE, None)


def test_mismatch_when_the_panel_confirms_another_block():
    sent = _block(0x11, 53, fill=0x00)
    other = _block(0x11, 53, fill=0x02)
    assert expected_reply(sent) != expected_reply(other)
    assert classify(_delayed(expected_reply(other), 1), sent) == (CL_MISMATCH, None)


@pytest.mark.parametrize("n,cmd", [(4, 0x51), (5, 0x61)])
def test_psram_blocks_are_kept_apart(n, cmd):
    blk = _block(cmd, n, version=0x02, fill=0x07)
    assert classify(_delayed(expected_reply(blk), 1), blk) == (CL_MATCH, 1)
    assert classify(b"\x00\x00\x00\x00", blk) == (CL_NONE | CLASS_AFTER_PSRAM, None)
    assert classify(_delayed(bytes([0x81, 0, 0]), 1), blk) == (CL_EMPTY | CLASS_AFTER_PSRAM, None)
    assert classify(b"\x12\x34\x56\x78", blk) == (CL_MISMATCH | CLASS_AFTER_PSRAM, None)


def test_parse_summary_and_panel():
    fixed = struct.pack("<BBBB10I3IBB4s3sI", 1, 1, 30, 40, 1050, 988, 4, 3, 2, 1, 1, 1, 50, 30, 0, 988, 0,
                        17, 2, b"\x00\x00\x00\x00", b"\x81\x11\x42", 123456)
    per = [0] * 40
    per[17] = 9
    s = parse_summary(fixed + struct.pack("<40H", *per))
    assert s.check_on and (s.panels, s.panels_max) == (30, 40)
    assert s.checked == s.match + s.bad + s.psram + s.absent and s.absent == 50
    assert s.shift == (0, 988, 0) and s.psram == 3
    assert (s.last_bad_panel, s.last_bad_class, s.last_bad_exp) == (17, 2, b"\x81\x11\x42")
    assert s.bad_per_panel[17] == 9 and sum(s.bad_per_panel) == 9
    with pytest.raises(ValueError):
        parse_summary(fixed + b"\x00" * 10)
    with pytest.raises(ValueError):
        parse_summary(b"\x02" + fixed[1:] + struct.pack("<40H", *per))   # a version this codec does not read

    d = parse_panel(struct.pack("<BBBB8I4s3s", 1, 18, 7, 2, 500, 1, 8, 0, 0, 0, 0, 20, b"\xff" * 4, b"\x81\x11\x42"))
    assert d.panel == 18 and d.addressed and d.known and d.inventory_absent and d.none == 8 and d.checked == 529
