"""Operating modes, metronome counters and 1 ms analog samples (feature bit 15).

EVERY TEST HERE OPENS THE CONTROLLER'S SERIAL PORT (the `transport` fixture
finds an attached arena by itself). The offline checks of the record parsers
are in tests/test_metronome_codec.py.

On a controller (non-blocking builds; skipped when feature bit 15 is clear):

  M1  mode_record               : 0x1E is 16 bytes and consistent with 0x1C / 0x17
  M2  each_mode_sets_its_row    : 0x1D sets display mode and refresh rate together
  M3  refused_while_running     : 0x1D while a display runs is refused, nothing changes
  M4  custom_read_back          : 0x1B or 0x16 makes the mode read custom; 0x1D ends it
  M5  bad_requests_refused      : mode 4, wrong length; a refresh rate the metronome cannot make
  M6  counters_advance          : ticks at the metronome rate; frames only while a display runs
  M7  no_late_or_skipped_slots  : all-on in Standard and in Dim, last-frame length as the spread says
  M8  clear_counters            : 0x94 bit 0
  M9  samples_latest            : 0x97 with first = 0xFFFFFFFF
  M10 samples_continuous        : a 1 s record read in 26-sample replies has no gap, 1000 samples a second,
                                  with the display stopped and with all-on running
  M11 two_photon_dark_on_error  : a pattern that does not exist shows the error glyph in Standard (0.75 s, on
                                  every panel) and leaves the display dark in 2P imaging

All-on is shown at range 6 (1/64) so the arena draws little current.

What the tests leave behind: the display stopped, the operating mode, panel
display mode and refresh rate as found (a refresh rate found then counts as set
by the host), and the ALL-ON RANGE AT 6. The all-on range is not restored: the
only command that sets it also turns every LED on, at the range it sets.

Run this file alone against a bench controller (the whole serial suite formats the SD card):
    pixi run pytest tests/test_modes_metronome.py --transport=serial --port <device>
"""

import struct
import time

import pytest

from . import metronome_codec as mc
from .commands import (
    ALL_ON_CMD,
    FEATURE_MODES_METRONOME,
    GET_ANALOG_SAMPLES_CMD,
    GET_CONTROLLER_INFO_CMD,
    GET_METRONOME_CMD,
    GET_OPERATING_MODE_CMD,
    GET_PANEL_DISPLAY_MODE_CMD,
    GET_REFRESH_RATE_CMD,
    RANGE_MAX,
    SET_METRONOME_CMD,
    SET_OPERATING_MODE_CMD,
    SET_PANEL_DISPLAY_MODE_CMD,
    SET_PATTERN_ID_CMD,
    SET_REFRESH_RATE_CMD,
    STOP_DISPLAY_CMD,
    controller_features,
)

# ── On a controller ───────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def modes(transport):
    """Skip unless the firmware has the mode table; leave it stopped, in the mode found."""
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_MODES_METRONOME):
        pytest.skip("firmware has no operating modes (feature bit 15): a blocking build")
    transport.command(STOP_DISPLAY_CMD)
    before = _get_mode(transport)
    yield transport
    transport.command(STOP_DISPLAY_CMD)
    transport.command(SET_OPERATING_MODE_CMD, bytes([before.selected]))
    if before.mode == mc.MODE_CUSTOM:
        # The mode's row was changed with 0x1B / 0x16: put those values back.
        transport.command(SET_PANEL_DISPLAY_MODE_CMD, bytes([before.panel_disp_mode]))
        transport.command(SET_REFRESH_RATE_CMD, struct.pack("<H", before.refresh_hz))


def _get_mode(t) -> mc.OperatingMode:
    st, _, p, _ = t.command(GET_OPERATING_MODE_CMD)
    assert st == 0, f"GET_OPERATING_MODE status {st}"
    return mc.parse_operating_mode(p)


def _set_mode(t, mode: int) -> mc.OperatingMode:
    st, _, p, _ = t.command(SET_OPERATING_MODE_CMD, bytes([mode]))
    assert st == 0, f"SET_OPERATING_MODE {mode} status {st}: {bytes(p)!r}"
    return mc.parse_operating_mode(p)


def _counters(t) -> mc.MetronomeCounters:
    st, _, p, _ = t.command(GET_METRONOME_CMD)
    assert st == 0, f"GET_METRONOME status {st}"
    return mc.parse_metronome(p)


def _clear(t) -> mc.MetronomeCounters:
    st, _, p, _ = t.command(SET_METRONOME_CMD, bytes([1]))
    assert st == 0
    return mc.parse_metronome(p)


def _all_on_dim(t):
    st, _, p, _ = t.command(ALL_ON_CMD, bytes([RANGE_MAX]))
    assert st == 0, f"ALL_ON at range {RANGE_MAX} status {st}: {bytes(p)!r}"


def _samples(t, first=mc.SAMPLES_LATEST, count=mc.SAMPLES_MAX) -> mc.AnalogSamples:
    st, _, p, _ = t.command(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first, count))
    assert st == 0, f"GET_ANALOG_SAMPLES status {st}: {bytes(p)!r}"
    return mc.parse_analog_samples(p)


def test_m1_mode_record(modes):
    m = _get_mode(modes)
    assert m.metronome_hz in (8000, 12000)
    assert m.selected in mc.MODE_TABLE and m.mode in (*mc.MODE_TABLE, mc.MODE_CUSTOM)
    assert not m.display_running
    assert m.range_max == RANGE_MAX and 0 <= m.all_on_range <= RANGE_MAX
    assert m.board_id in mc.BOARD_NAMES, f"board id {m.board_id}: every build reports the board it is for"
    assert m.ticks_per_frame * m.refresh_hz == m.metronome_hz
    assert 1 <= m.pairs <= m.ticks_per_frame
    st, _, p, _ = modes.command(GET_PANEL_DISPLAY_MODE_CMD)
    assert st == 0 and p[0] == m.panel_disp_mode
    st, _, p, _ = modes.command(GET_REFRESH_RATE_CMD)
    assert st == 0 and struct.unpack("<H", bytes(p))[0] == m.refresh_hz


def test_m2_each_mode_sets_its_row(modes):
    for mode, (disp, refresh, dark) in mc.MODE_TABLE.items():
        m = _set_mode(modes, mode)
        assert (m.mode, m.selected) == (mode, mode)
        assert (m.panel_disp_mode, m.refresh_hz, m.dark_on_error) == (disp, refresh, dark)
        assert m.tick_source == 0
        assert m.ticks_per_frame == m.metronome_hz // refresh
        assert _get_mode(modes) == m
    _set_mode(modes, mc.MODE_STANDARD)


def test_m3_refused_while_running(modes):
    _set_mode(modes, mc.MODE_STANDARD)
    _all_on_dim(modes)
    try:
        assert _get_mode(modes).display_running
        st, _, p, _ = modes.command(SET_OPERATING_MODE_CMD, bytes([mc.MODE_DIM]))
        assert st == 1 and b"stop the display first" in bytes(p)
        m = _get_mode(modes)
        assert (m.mode, m.refresh_hz) == (mc.MODE_STANDARD, 400)
    finally:
        modes.command(STOP_DISPLAY_CMD)
    assert _set_mode(modes, mc.MODE_DIM).mode == mc.MODE_DIM
    _set_mode(modes, mc.MODE_STANDARD)


def test_m4_custom_read_back(modes):
    _set_mode(modes, mc.MODE_STANDARD)
    modes.command(SET_PANEL_DISPLAY_MODE_CMD, bytes([1]))
    m = _get_mode(modes)
    assert (m.mode, m.selected, m.panel_disp_mode) == (mc.MODE_CUSTOM, mc.MODE_STANDARD, 1)
    assert _set_mode(modes, mc.MODE_STANDARD).mode == mc.MODE_STANDARD      # selecting a mode ends custom
    st, _, _, _ = modes.command(SET_REFRESH_RATE_CMD, struct.pack("<H", 200))
    assert st == 0
    m = _get_mode(modes)
    assert (m.mode, m.refresh_hz) == (mc.MODE_CUSTOM, 200)
    m = _set_mode(modes, mc.MODE_STANDARD)
    assert (m.mode, m.refresh_hz, m.panel_disp_mode) == (mc.MODE_STANDARD, 400, 0)


def test_m5_bad_requests_refused(modes):
    before = _get_mode(modes)
    for args in (bytes([4]), bytes([0xFF]), b"", bytes([0, 0])):
        st, _, _, _ = modes.command(SET_OPERATING_MODE_CMD, args)
        assert st == 1, f"SET_OPERATING_MODE {args!r} must be refused"
    # 7 frames a second divides neither 8 kHz nor 12 kHz.
    st, _, _, _ = modes.command(SET_REFRESH_RATE_CMD, struct.pack("<H", 7))
    assert st == 1
    # 0 is not a rate.
    st, _, _, _ = modes.command(SET_REFRESH_RATE_CMD, struct.pack("<H", 0))
    assert st == 1
    st, _, _, _ = modes.command(SET_METRONOME_CMD, bytes([2]))
    assert st == 1
    st, _, _, _ = modes.command(GET_ANALOG_SAMPLES_CMD, b"\x00\x00")
    assert st == 1
    assert _get_mode(modes) == before


def test_m6_counters_advance(modes):
    _set_mode(modes, mc.MODE_STANDARD)
    a = _counters(modes)
    t0 = time.monotonic()
    time.sleep(0.5)
    b = _counters(modes)
    dt = time.monotonic() - t0
    assert not b.sending and b.frames == a.frames, "no frame is sent while the display is stopped"
    assert b.ticks_lost == 0, f"{b.ticks_lost} metronome ticks were lost"
    rate = (b.ticks - a.ticks) / dt
    assert 0.9 * b.metronome_hz < rate < 1.1 * b.metronome_hz, f"tick rate {rate:.0f} /s"
    assert 900 * dt < b.samples - a.samples < 1100 * dt, "1 ms samples are stored with no display running"
    assert b.conversions > a.conversions


@pytest.mark.parametrize("mode", [mc.MODE_STANDARD, mc.MODE_DIM])
def test_m7_no_late_or_skipped_slots(modes, mode):
    row = _set_mode(modes, mode)
    _all_on_dim(modes)
    try:
        time.sleep(0.2)
        a = _clear(modes)
        t0 = time.monotonic()
        time.sleep(1.0)
        b = _counters(modes)
        dt = time.monotonic() - t0
    finally:
        modes.command(STOP_DISPLAY_CMD)
    assert b.sending and b.ticks_per_frame == row.ticks_per_frame
    frames = b.frames - a.frames
    assert 0.9 * row.refresh_hz * dt < frames < 1.1 * row.refresh_hz * dt, f"{frames} frames in {dt:.2f} s"
    assert b.skipped_frames == 0 and b.skipped_slots == 0, f"skipped: {b.skipped_frames} frames, {b.skipped_slots} slots"
    assert b.late_slots == 0, f"{b.late_slots} late slots"
    assert b.ticks_lost == 0, f"{b.ticks_lost} metronome ticks were lost"
    # The last pair goes out on tick floor((pairs - 1) * ticks / pairs) and takes
    # under two ticks: the frame-start output is high for that long.
    tick_us = 1e6 / b.metronome_hz
    last = mc.slot_tick(b.pairs - 1, b.ticks_per_frame, b.pairs) * tick_us
    assert last <= b.last_frame_us <= last + 2 * tick_us, f"frame took {b.last_frame_us} us, last slot at {last:.0f} us"
    _set_mode(modes, mc.MODE_STANDARD)


def test_m8_clear_counters(modes):
    before = _counters(modes)
    c = _clear(modes)
    assert c.frames == 0 and c.late_slots == 0 and c.skipped_slots == 0 and c.skipped_frames == 0
    assert c.conversions < 50 and c.conv_skipped == 0 and c.ticks_lost == 0
    assert c.ticks >= before.ticks, "the tick count and the sample numbers are not cleared"
    assert c.samples >= before.samples


def test_m9_samples_latest(modes):
    time.sleep(0.05)
    r = _samples(modes)
    assert len(r.samples) == mc.SAMPLES_MAX and r.first + len(r.samples) == r.next
    for s in r.samples:
        assert -11000 <= s.ai1_mv <= 11000 and -11000 <= s.ai2_mv <= 11000
        if not r.supply_present:
            assert s.flags & mc.SAMPLE_HELD_SUPPLY and s.supply_ma == 0
    assert len(_samples(modes, count=3).samples) == 3
    assert _samples(modes, first=r.next + 100000).samples == []      # ahead of the store: nothing yet


@pytest.mark.parametrize("display", ["stopped", "all-on"])
def test_m10_samples_continuous(modes, display):
    _set_mode(modes, mc.MODE_STANDARD)
    if display == "all-on":
        _all_on_dim(modes)
    try:
        r = _samples(modes, count=1)
        nxt, start = r.next, r.next
        t0 = time.monotonic()
        got, held = 0, 0
        while time.monotonic() - t0 < 1.0:
            r = _samples(modes, first=nxt)
            assert r.first == nxt, f"samples {nxt} to {r.first - 1} were overwritten before they were read"
            got += len(r.samples)
            held += sum(1 for s in r.samples if s.flags & (mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2))
            nxt = r.first + len(r.samples)
            if not r.samples:
                time.sleep(0.005)
        dt = time.monotonic() - t0
    finally:
        modes.command(STOP_DISPLAY_CMD)
    assert 950 * dt < nxt - start < 1050 * dt, f"{nxt - start} samples in {dt:.2f} s"
    assert got == nxt - start
    assert held <= got // 100, f"{held} of {got} samples had an input with no conversion ({display})"


def test_m11_two_photon_dark_on_error(modes):
    """Where the controller would show its error glyph, 2P imaging leaves the display dark."""
    missing = struct.pack("<H", 0xFFF0)          # no card holds this many patterns
    try:
        _set_mode(modes, mc.MODE_STANDARD)
        st, _, _, _ = modes.command(SET_PATTERN_ID_CMD, missing)
        assert st != 0, "a pattern that does not exist must be refused"
        assert _get_mode(modes).display_running, "Standard: the error glyph is showing (0.75 s)"
        modes.command(STOP_DISPLAY_CMD)
        assert _set_mode(modes, mc.MODE_TWO_PHOTON).dark_on_error
        st, _, _, _ = modes.command(SET_PATTERN_ID_CMD, missing)
        assert st != 0, "the error is still in the reply"
        assert not _get_mode(modes).display_running, "2P imaging: no glyph, the display is dark"
    finally:
        modes.command(STOP_DISPLAY_CMD)
        _set_mode(modes, mc.MODE_STANDARD)
