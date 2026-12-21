"""Offline checks of the mode, metronome and 1 ms sample records (no controller).

The parsers of tests/metronome_codec.py against hand-built records, and the
slot rule the page shares with the firmware (Spread::slot_tick, rate_valid).
No test here uses the `transport` fixture, so this file never opens a port:
    pixi run pytest tests/test_metronome_codec.py
The checks against a controller are in tests/test_modes_metronome.py.
"""

import struct

import pytest

from . import metronome_codec as mc

# ── Offline: the record parsers ───────────────────────────────────────────────


def _mode_bytes(mode=0, selected=0, disp=0, refresh=400, tick=0, flags=0, hz=8000, tpf=20, pairs=10,
                all_on=0, rmax=6, board=0):
    return struct.pack("<BBBBHBBHHBBBB", 1, mode, selected, disp, refresh, tick, flags, hz, tpf, pairs, all_on, rmax,
                       board)


def test_parse_operating_mode():
    m = mc.parse_operating_mode(_mode_bytes(mode=0xFF, selected=3, disp=1, refresh=100, flags=3, hz=12000, tpf=120,
                                            pairs=15, all_on=6))
    assert (m.mode, m.selected, m.panel_disp_mode, m.refresh_hz) == (mc.MODE_CUSTOM, mc.MODE_TWO_PHOTON, 1, 100)
    assert m.display_running and m.dark_on_error
    assert (m.metronome_hz, m.ticks_per_frame, m.pairs, m.all_on_range, m.range_max) == (12000, 120, 15, 6, 6)
    assert m.name == "custom"
    assert (m.board_id, m.board) == (0, "board not reported")
    assert mc.parse_operating_mode(_mode_bytes(board=2)).board == "arena_10-10 v2"
    assert mc.parse_operating_mode(_mode_bytes(board=3)).board == "arena_10-14"
    assert mc.parse_operating_mode(_mode_bytes(board=9)).board == "board 9"
    assert len(_mode_bytes()) == mc.OPERATING_MODE_BYTES
    with pytest.raises(ValueError):
        mc.parse_operating_mode(_mode_bytes()[:-1])
    with pytest.raises(ValueError):
        mc.parse_operating_mode(b"\x02" + _mode_bytes()[1:])


def test_parse_metronome():
    counters = list(range(100, 110))
    raw = struct.pack("<BBHHBB", 1, 0x05, 8000, 80, 15, 3) + struct.pack("<10I", *counters) + struct.pack("<HH", 37, 9100)
    assert len(raw) == mc.METRONOME_BYTES
    c = mc.parse_metronome(raw)
    assert c.sending and not c.supply_sampled and c.analog_paused
    assert (c.metronome_hz, c.ticks_per_frame, c.pairs, c.ticks_lost) == (8000, 80, 15, 3)
    assert [c.ticks, c.frames, c.late_slots, c.skipped_slots, c.skipped_frames, c.conversions, c.conv_skipped,
            c.conv_missed, c.samples, c.samples_held] == counters
    assert (c.isr_max_us, c.last_frame_us) == (37, 9100)
    with pytest.raises(ValueError):
        mc.parse_metronome(raw + b"\x00")


def test_parse_analog_samples():
    body = struct.pack("<hhHB", -1234, 5000, 1870, 0) + struct.pack("<hhHB", 10000, -10000, 0, 0x1F)
    raw = struct.pack("<BBIIB", 1, 0x07, 5002, 5000, 2) + body
    r = mc.parse_analog_samples(raw)
    assert r.ai1_calibrated and r.ai2_calibrated and r.supply_present
    assert (r.next, r.first, len(r.samples)) == (5002, 5000, 2)
    assert (r.samples[0].ai1_mv, r.samples[0].ai2_mv, r.samples[0].supply_ma, r.samples[0].flags) == (-1234, 5000, 1870, 0)
    assert r.samples[1].flags == (mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2 | mc.SAMPLE_HELD_SUPPLY
                                  | mc.SAMPLE_CLIP_1 | mc.SAMPLE_CLIP_2)
    empty = mc.parse_analog_samples(struct.pack("<BBIIB", 1, 0, 7, 7, 0))
    assert empty.samples == [] and empty.first == empty.next
    with pytest.raises(ValueError):
        mc.parse_analog_samples(raw[:-1])                       # count does not match the length
    with pytest.raises(ValueError):
        mc.parse_analog_samples(raw[:5])
    assert mc.build_get_analog_samples() == b"\xFF\xFF\xFF\xFF\x1A"
    assert mc.build_get_analog_samples(0x01020304, 5) == b"\x04\x03\x02\x01\x05"
    # A full reply fits one response: the controller drops a payload unless 3 + length < 200
    # (byte_count_per_response_max in src/constants.h).
    assert 3 + mc.SAMPLES_HEADER_BYTES + mc.SAMPLES_MAX * mc.SAMPLE_BYTES < 200


def test_slot_rule_matches_the_plan():
    # 8 kHz: 20 panels every second tick, 30 panels three ticks in four; Dim one tick in eight.
    assert [mc.slot_tick(k, 20, 10) for k in range(10)] == list(range(0, 20, 2))
    assert [mc.slot_tick(k, 20, 15) for k in range(15)] == [t for t in range(20) if t % 4 != 3]
    assert [mc.slot_tick(k, 80, 10) for k in range(10)] == list(range(0, 80, 8))
    assert mc.rate_valid(8000, 400, 15) and mc.rate_valid(12000, 400, 20) and mc.rate_valid(8000, 100, 15)
    assert not mc.rate_valid(8000, 60, 10) and not mc.rate_valid(8000, 800, 15) and not mc.rate_valid(8000, 0, 10)
    for disp, refresh, _dark in mc.MODE_TABLE.values():
        assert disp in (0, 1, 2) and mc.rate_valid(8000, refresh, 20) and mc.rate_valid(12000, refresh, 20)
    assert [m for m, row in mc.MODE_TABLE.items() if row[2]] == [mc.MODE_TWO_PHOTON]


def test_summarize_samples():
    S = mc.AnalogSample
    samples = [S(100, -50, 2000, 0), S(102, -50, 2010, 0), S(98, -50, 1990, 0),
               S(100, -50, 2000, mc.SAMPLE_HELD_2 | mc.SAMPLE_HELD_SUPPLY),
               S(9999, -50, 2000, mc.SAMPLE_HELD_1 | mc.SAMPLE_CLIP_1)]
    r = mc.summarize_samples(samples)
    assert r["n"] == 5
    assert r["ai1"]["n"] == 4 and r["ai1"]["mean"] == 100 and r["ai1"]["pp"] == 4
    assert abs(r["ai1"]["sd"] - 2 ** 0.5) < 1e-9
    assert r["ai1"]["held"] == 0.2 and r["ai1"]["clipped"] == 0.2
    assert r["ai2"]["n"] == 4 and r["ai2"]["sd"] == 0 and r["ai2"]["held"] == 0.2 and r["ai2"]["clipped"] == 0
    assert r["supply"]["n"] == 4 and r["supply"]["mean"] == 2000 and r["supply"]["pp"] == 20
    empty = mc.summarize_samples([])
    assert empty["n"] == 0 and empty["ai1"]["n"] == 0 and empty["ai1"]["held"] == 0.0
