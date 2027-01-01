"""Per-board analog-input calibration (F2): GET_ANALOG_IN_RAW 0xA5, SET_ANALOG_CAL 0xA6,
GET_ANALOG_CAL 0xA7 and the 0xA4 flags byte (docs/analog-calibration.md).

Read-only by default: the record shape, the raw read, the flags, the argument
rejections and the display-active refusal. Sampling a point only holds it in
RAM, so the sample / discard test changes nothing stored. Anything that WRITES
the record (the deadband round trip, restored afterwards) runs only with
AI_CAL_DESTRUCTIVE=1 in the environment. A real calibration needs a known
voltage on the BNC and a meter: use scripts/analog_cal.py, not pytest.
"""
import os
import struct

import pytest

from .commands import (
    GET_ANALOG_CAL_CMD,
    GET_ANALOG_IN_CMD,
    GET_ANALOG_IN_RAW_CMD,
    SET_ANALOG_CAL_CMD,
    FEATURE_AI_CAL_SHORT_SPAN,
    GET_CONTROLLER_INFO_CMD,
    controller_features,
)

ACTION_SAMPLE_A = 0
ACTION_SAMPLE_B = 1
ACTION_SET_DEADBAND = 2
ACTION_COMMIT = 3
ACTION_DISCARD = 4
ACTION_CLEAR = 0xFF
# Commit methods, stored in the channel's valid byte (constants.h ai_cal_method_*).
METHOD_DRIVEN, METHOD_AO_METER, METHOD_AO_COMMANDED = 1, 2, 3
# method: (minimum span in mV, gain tolerance)
METHOD_LIMITS = {METHOD_DRIVEN: (8000, 0.03), METHOD_AO_METER: (3000, 0.03), METHOD_AO_COMMANDED: (3000, 0.05)}
FLAG_CH1_CAL, FLAG_CH2_CAL, FLAG_12BIT = 0x01, 0x02, 0x04
RECORD_LEN = 34
CLIP_GUARD = 64
DESTRUCTIVE = os.environ.get("AI_CAL_DESTRUCTIVE") == "1"


def parse_record(payload):
    assert len(payload) == RECORD_LEN, f"expected the {RECORD_LEN}-byte record, got {len(payload)}B"
    version, adc_bits, source, flags = payload[0], payload[1], payload[2], payload[3]
    chans = []
    for i in range(2):
        valid, raw_a, mv_a, raw_b, mv_b, deadband, t = struct.unpack(
            "<BHhHhHI", bytes(payload[4 + 15 * i : 19 + 15 * i]))
        chans.append({"valid": valid, "raw_a_x16": raw_a, "mv_a": mv_a, "raw_b_x16": raw_b, "mv_b": mv_b,
                      "deadband_mv": deadband, "unix_time": t})
    return {"version": version, "adc_bits": adc_bits, "source": source, "flags": flags, "ch": chans}


def read_record(transport):
    st, echo, payload, _ = transport.command(GET_ANALOG_CAL_CMD)
    assert st == 0, "GET_ANALOG_CAL failed"
    assert echo == GET_ANALOG_CAL_CMD
    return parse_record(payload)


def test_get_analog_cal_shape(transport):
    rec = read_record(transport)
    assert rec["version"] == 2
    assert rec["adc_bits"] == 12, "F1 moved the raw scale to 12-bit; the record must say so"
    assert rec["source"] in (0, 1), f"source must be 0 (none) or 1 (eeprom), got {rec['source']}"
    assert not (rec["flags"] & ~0x7F), f"unknown record flag bits: 0x{rec['flags']:02x}"
    # Bit 6: the Analog In 2 points in force were taken on the other converter (repeat its calibration).
    assert not (rec["flags"] & 0x40) or rec["ch"][1]["valid"], "the repeat mark needs valid Analog In 2 points"
    for c in rec["ch"]:
        assert c["valid"] in (0, METHOD_DRIVEN, METHOD_AO_METER, METHOD_AO_COMMANDED), \
            f"valid byte must be 0 or a commit method, got {c['valid']}"
        assert c["deadband_mv"] <= 2000
        if c["valid"]:
            # The commit checks (constants.h), by method: a minimum span between
            # the points and a gain near the circuit's nominal 19800 mV / 4095 counts.
            min_span, gain_tol = METHOD_LIMITS[c["valid"]]
            dmv = c["mv_b"] - c["mv_a"]
            draw = (c["raw_b_x16"] - c["raw_a_x16"]) / 16.0
            assert abs(dmv) >= min_span, f"method {c['valid']} channel with points only {dmv} mV apart"
            assert draw != 0
            gain = dmv / draw
            assert abs(gain / (19800 / 4095) - 1) <= gain_tol, \
                f"method {c['valid']} channel with implausible gain {gain:.4f} mV/count"


def test_short_span_feature_bit(transport):
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    assert controller_features(info) & (1 << FEATURE_AI_CAL_SHORT_SPAN), \
        "feature bit 7 (ai_cal_short_span) must be set: the commit takes a method byte"


def test_commit_method_byte_is_checked(transport):
    """A commit of a wrong length or with an unknown method is refused before
    anything else, so this needs no voltage on the input. A known method with no points held gets
    the usual 'both points' refusal. Neither stores anything."""
    before = read_record(transport)
    if before["flags"] & 0x18:
        pytest.skip("Analog In 2 has calibration points held in RAM; commit or discard them first")
    for tail in (b"\x00", b"\x00" * 3, b"\x00" * 6):
        st, _, payload, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([2, ACTION_COMMIT]) + tail)
        assert st != 0 and b"commit takes" in bytes(payload), f"{len(tail)} extra bytes: {st} {bytes(payload)!r}"
    for bad in (0, 4, 0xFF):
        st, _, payload, _ = transport.command(
            SET_ANALOG_CAL_CMD, bytes([2, ACTION_COMMIT]) + struct.pack("<IB", 0, bad))
        assert st != 0 and b"method" in bytes(payload), f"method {bad}: {st} {bytes(payload)!r}"
    for good in (METHOD_DRIVEN, METHOD_AO_METER, METHOD_AO_COMMANDED):
        st, _, payload, _ = transport.command(
            SET_ANALOG_CAL_CMD, bytes([2, ACTION_COMMIT]) + struct.pack("<IB", 0, good))
        assert st != 0 and b"both points" in bytes(payload), f"method {good}: {st} {bytes(payload)!r}"
    assert read_record(transport)["ch"] == before["ch"], "a refused commit must not change the record"


def test_get_analog_in_raw_shape(transport):
    st, echo, payload, _ = transport.command(GET_ANALOG_IN_RAW_CMD)
    assert st == 0 and echo == GET_ANALOG_IN_RAW_CMD
    assert len(payload) == 4
    r1, r2 = struct.unpack("<HH", bytes(payload))
    assert 0 <= r1 <= 4095 and 0 <= r2 <= 4095, f"12-bit counts expected, got {r1}, {r2}"


def test_analog_in_flags_match_record(transport):
    rec = read_record(transport)
    st, _, payload, _ = transport.command(GET_ANALOG_IN_CMD)
    assert st == 0 and len(payload) == 5
    flags = payload[4]
    assert flags & FLAG_12BIT
    assert bool(flags & FLAG_CH1_CAL) == bool(rec["ch"][0]["valid"])
    assert bool(flags & FLAG_CH2_CAL) == bool(rec["ch"][1]["valid"])


def test_sample_holds_point_in_ram_only(transport):
    """Sampling replies with statistics and holds the point in RAM; the stored
    record does not change, and discard forgets the point. A clipped input (an
    open BNC reads +10 V, above the range) must be refused instead."""
    before = read_record(transport)
    if before["flags"] & 0x18:
        # Someone's calibration is in progress on ch 2: sampling would replace
        # their point, and a commit here could store their pair.
        pytest.skip("Analog In 2 has calibration points held in RAM; commit or discard them first")
    try:
        st, echo, payload, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([2, ACTION_SAMPLE_A]) + struct.pack("<h", 0))
        assert echo == SET_ANALOG_CAL_CMD
        if st != 0:
            assert b"clipped" in bytes(payload), f"unexpected refusal: {bytes(payload)!r}"
        else:
            assert len(payload) == 12
            ch, pt, mean_x16, sd_x16, mn, mx, n = struct.unpack("<BBHHHHH", bytes(payload))
            assert (ch, pt, n) == (2, 0, 1024)
            assert CLIP_GUARD <= mn <= mean_x16 / 16 <= mx <= 4095 - CLIP_GUARD
            assert read_record(transport)["flags"] & 0x08, "ch 2 point A should show as held"
        after = read_record(transport)
        assert after["ch"] == before["ch"], "a sample must not change the stored record"
        assert not (after["flags"] & 0x10), "point B was never sampled here"
        st, _, _, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([2, ACTION_COMMIT]))
        assert st != 0, "commit with one point (or none) must be refused"
    finally:
        st, _, payload, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([2, ACTION_DISCARD]))
        assert st == 0
    assert not (parse_record(payload)["flags"] & 0x18), "discard must forget ch 2's held points"
    assert read_record(transport)["ch"] == before["ch"]


@pytest.mark.skipif(not DESTRUCTIVE, reason="writes EEPROM + the SD mirror (restored afterwards); set AI_CAL_DESTRUCTIVE=1")
def test_deadband_round_trip(transport):
    rec0 = read_record(transport)
    before = rec0["ch"][1]["deadband_mv"]

    def points(rec):
        return [{k: v for k, v in c.items() if k != "deadband_mv"} for c in rec["ch"]]

    try:
        st, echo, payload, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([2, ACTION_SET_DEADBAND]) + struct.pack("<H", 123))
        assert st == 0 and echo == SET_ANALOG_CAL_CMD
        assert len(payload) == RECORD_LEN, "SET_ANALOG_CAL replies with the record"
        rec = read_record(transport)
        assert rec["ch"][1]["deadband_mv"] == 123
        assert rec["source"] == 1, "a save makes EEPROM the source"
        # A save for something else changes neither the points nor the mark
        # "Analog In 2 points from the other converter" (flags bit 6).
        assert points(rec) == points(rec0)
        assert rec["flags"] & 0x40 == rec0["flags"] & 0x40, "a deadband save must keep the repeat mark as it was"
    finally:
        transport.command(SET_ANALOG_CAL_CMD, bytes([2, ACTION_SET_DEADBAND]) + struct.pack("<H", before))
    rec = read_record(transport)
    assert rec["ch"][1]["deadband_mv"] == before
    assert points(rec) == points(rec0) and rec["flags"] & 0x40 == rec0["flags"] & 0x40


def test_set_analog_cal_refused_while_displaying(transport):
    """Calibration is an inactive-state operation (it samples the Mode 4 input and
    writes EEPROM + SD): with the display running the firmware answers
    CE_DISPLAY_ACTIVE and leaves the record untouched."""
    from .commands import ALL_ON_CMD, ALL_OFF_CMD
    before = read_record(transport)
    st, _, _, _ = transport.command(ALL_ON_CMD)
    assert st == 0
    try:
        st, _, payload, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([2, ACTION_SET_DEADBAND]) + struct.pack("<H", 321))
        assert st != 0, "SET_ANALOG_CAL must be refused while the display is active"
        assert b"Stop display" in bytes(payload)
    finally:
        transport.command(ALL_OFF_CMD)
    assert read_record(transport) == before


def test_set_analog_cal_rejects_bad_args(transport):
    st, _, _, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([3, ACTION_SET_DEADBAND, 0, 0]))
    assert st != 0, "ch 3 must be refused"
    st, _, _, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([1, 7]))
    assert st != 0, "unknown action must be refused"
    st, _, _, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([1, ACTION_SET_DEADBAND]) + struct.pack("<H", 5000))
    assert st != 0, "deadband > 2000 mV must be refused"
    st, _, _, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([1, ACTION_SET_DEADBAND]))
    assert st != 0, "deadband without a value must be refused"
    st, _, _, _ = transport.command(SET_ANALOG_CAL_CMD, bytes([1, ACTION_SAMPLE_A]))
    assert st != 0, "a sample without the applied voltage must be refused"
