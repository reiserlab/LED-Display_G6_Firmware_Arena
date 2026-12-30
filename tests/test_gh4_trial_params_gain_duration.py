"""Widened gain (int16) + controller-run Duration tests for trial_params (0x08)
— GitHub issue #4 remaining scope (canonical re-layout: gain widen + init_pos/
gain swap + Duration auto-stop).

  T1  test_widened_gain_accepted       : gain beyond the old int8 ceiling (e.g.
                                          2000) is accepted in Mode 4
  T2  test_duration_zero_no_autostop   : duration=0 -> controller never reaches
                                          ALL_OFF on its own
  T3  test_duration_autostop           : duration=N -> controller reaches
                                          ALL_OFF on its own once N ticks elapse

  T4  the end time belongs to its trial: a trial stopped early or replaced
      (Stop, all-off, all-on) does not take a later display dark; a new trial
      keeps its own end; 0x70 inside a timed Mode 3 trial keeps the end
      (added 2026-12-30, these read the arena state from GET_HEALTH 0xCA)

Duration is AC::constants::duration_tick_ms (10 ms) ticks. T2 and T3 date
from before the health record reported the display state: they use
GET_SD_ARCHIVE_CMD (0x8A) as an indirect probe: it's gated on state_ ==
ArenaState::ALL_OFF (CommandProcessor.cpp) and refuses with CE_DISPLAY_ACTIVE
otherwise.

A full closed-loop fps-scaling readback isn't available on the wire today, so
T1 asserts acceptance + a sane response, not the resulting fps.

All require an SD pattern; pass --pat.

Run:
    pixi run test-serial -- --pat arena.pat
    pixi run test-tcp   -- --ip 10.0.0.x --pat arena.pat
"""

import time
import struct

import pytest

from .commands import (
    ALL_OFF_CMD,
    ALL_ON_CMD,
    GET_PATTERN_INFO_CMD,
    SET_FRAME_POSITION_CMD,
    STOP_DISPLAY_CMD,
    TRIAL_PARAMS_CMD,
)
from .test_health import read_health

STATE_ALL_OFF, STATE_ALL_ON, STATE_OPEN_LOOP, STATE_SHOW_FRAME, STATE_ERROR_DISPLAY = 0, 1, 3, 4, 7


def _trial_params(transport, mode: int, pat_id: int, frame_rate_hz: int = 0,
                  init_pos: int = 0, gain: int = 0, duration_ticks: int = 0):
    """Send a trial-params command using the post-relayout wire order:
    mode, pattern_id, frame_rate, init_pos, gain (int16), duration (uint16 ticks).
    """
    pat_bytes  = struct.pack("<H", pat_id)
    rate_bytes = struct.pack("<h", frame_rate_hz)
    pos_bytes  = struct.pack("<H", init_pos)
    gain_bytes = struct.pack("<h", gain)
    dur_bytes  = struct.pack("<H", duration_ticks)
    params = bytes([mode]) + pat_bytes + rate_bytes + pos_bytes + gain_bytes + dur_bytes
    return transport.command(TRIAL_PARAMS_CMD, params)


# ── T1: widened gain range ────────────────────────────────────────────────────

def test_widened_gain_accepted(transport, pat):
    """Mode 4 with gain well past the old int8 ceiling (127) must be accepted."""
    transport.command(ALL_OFF_CMD)

    st, _, _, _ = _trial_params(transport, mode=4, pat_id=pat, gain=2000)
    assert st == 0, f"trial-params (gain=2000, widened int16) rejected: status={st}"

    transport.command(ALL_OFF_CMD)


# ── T2: duration == 0 -> no auto-stop ────────────────────────────────────────

def test_duration_zero_no_autostop(transport, pat):
    """duration=0 must never auto-stop; GET_SD_ARCHIVE stays rejected (display active)."""
    transport.command(ALL_OFF_CMD)

    st, _, _, _ = _trial_params(transport, mode=2, pat_id=pat, frame_rate_hz=5,
                                duration_ticks=0)
    assert st == 0, f"trial-params (duration=0) failed: status={st}"

    time.sleep(2.0)  # well past any plausible trial length

    st2, _, _, _ = transport.get_sd_archive()
    assert st2 != 0, (
        f"GET_SD_ARCHIVE_CMD succeeded (status={st2}) — controller auto-stopped "
        "despite duration=0"
    )

    transport.command(ALL_OFF_CMD)


# ── T3: duration=N -> auto-stop ──────────────────────────────────────────────

def test_duration_autostop(transport, pat):
    """A short duration must cause the controller to revert to ALL_OFF on its own."""
    transport.command(ALL_OFF_CMD)

    DURATION_TICKS = 100  # 100 * 10 ms = 1 s
    st, _, _, _ = _trial_params(transport, mode=2, pat_id=pat, frame_rate_hz=5,
                                duration_ticks=DURATION_TICKS)
    assert st == 0, f"trial-params (duration={DURATION_TICKS}) failed: status={st}"

    time.sleep(1.5)  # past the 1 s trial length

    st2, _, _, _ = transport.get_sd_archive()
    assert st2 == 0, (
        f"GET_SD_ARCHIVE_CMD rejected (status={st2}) — controller did not reach "
        "ALL_OFF on its own after duration elapsed"
    )



# ── T4: the trial's end belongs to the trial ─────────────────────────────────

def _state(transport):
    return read_health(transport).state


@pytest.mark.parametrize("ender", [STOP_DISPLAY_CMD, ALL_OFF_CMD, None])
def test_old_trial_end_does_not_stop_a_later_display(transport, pat, ender):
    """A timed trial that is stopped early (Stop, all-off) or replaced by all-on must not take
    the display that follows it dark when its own end time passes. Before the fix, Stop left the
    deadline armed. All-on at range 6 (the dimmest)."""
    transport.command(STOP_DISPLAY_CMD)
    try:
        st, _, _, _ = _trial_params(transport, mode=2, pat_id=pat, frame_rate_hz=5, duration_ticks=100)  # 1 s
        assert st == 0
        time.sleep(0.2)
        assert _state(transport) == STATE_OPEN_LOOP
        if ender is not None:
            assert transport.command(ender)[0] == 0
            assert _state(transport) == STATE_ALL_OFF
        st, _, _, _ = transport.command(ALL_ON_CMD, bytes([6]))
        assert st == 0
        time.sleep(1.5)     # past the stopped trial's end
        assert _state(transport) == STATE_ALL_ON, "the display went dark at the end time of a trial that was already over"
    finally:
        transport.command(STOP_DISPLAY_CMD)


def test_new_trial_keeps_its_own_end(transport, pat):
    """The other side of the same rule: a trial that replaces a timed one ends at its OWN time."""
    transport.command(STOP_DISPLAY_CMD)
    try:
        assert _trial_params(transport, mode=2, pat_id=pat, frame_rate_hz=5, duration_ticks=300)[0] == 0   # 3 s
        time.sleep(0.2)
        assert _trial_params(transport, mode=2, pat_id=pat, frame_rate_hz=5, duration_ticks=80)[0] == 0    # 0.8 s
        time.sleep(0.4)
        assert _state(transport) == STATE_OPEN_LOOP
        time.sleep(0.8)
        assert _state(transport) == STATE_ALL_OFF, "the second trial did not end at its own time"
    finally:
        transport.command(STOP_DISPLAY_CMD)


@pytest.mark.parametrize("ender", [STOP_DISPLAY_CMD, ALL_OFF_CMD])
def test_old_trial_end_does_not_stop_a_frame_shown_after_stop(transport, pat, ender):
    """The same rule on the path that has nothing but Stop / all-off between the trial and the
    next display: a frame of the still-open pattern, shown with 0x70 after the stop, stays up
    past the stopped trial's end time. (All-on drops the old end time by itself.)"""
    transport.command(STOP_DISPLAY_CMD)
    try:
        assert _trial_params(transport, mode=2, pat_id=pat, frame_rate_hz=5, duration_ticks=100)[0] == 0   # 1 s
        time.sleep(0.2)
        assert transport.command(ender)[0] == 0
        assert _state(transport) == STATE_ALL_OFF
        if _frames(transport, pat) < 2:
            pytest.skip("--pat has one frame: frame 1 cannot be shown")
        st, _, _, _ = transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", 1))
        assert st == 0, "0x70 on the open pattern was refused after the stop"
        assert _state(transport) == STATE_SHOW_FRAME
        time.sleep(1.5)
        assert _state(transport) == STATE_SHOW_FRAME, "the frame went dark at the end time of the stopped trial"
    finally:
        transport.command(STOP_DISPLAY_CMD)


def _frames(transport, pat):
    st, _, info, _ = transport.command(GET_PATTERN_INFO_CMD, struct.pack("<H", pat))
    assert st == 0
    return struct.unpack_from("<H", bytes(info))[0]


def test_frame_position_in_an_open_loop_trial_keeps_the_trial_s_end(transport, pat):
    """0x70 while a timed Mode 2 trial runs is part of that trial: the display goes on as
    SHOW_FRAME and ends at the trial's time."""
    transport.command(STOP_DISPLAY_CMD)
    try:
        assert _trial_params(transport, mode=2, pat_id=pat, frame_rate_hz=5, duration_ticks=100)[0] == 0   # 1 s
        time.sleep(0.3)
        assert transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", 0))[0] == 0
        assert _state(transport) == STATE_SHOW_FRAME
        time.sleep(0.4)
        assert _state(transport) == STATE_SHOW_FRAME, "the frame went dark before the trial's end time"
        time.sleep(0.7)
        assert _state(transport) == STATE_ALL_OFF, "0x70 in a timed Mode 2 trial took its end time away"
    finally:
        transport.command(STOP_DISPLAY_CMD)


def test_old_trial_end_does_not_cut_the_error_glyph_short(transport, pat):
    """A refused 0x70 shows the error glyph for its own 750 ms. The end time of the trial it
    replaced (here 0.3 s after the glyph starts) must not take the glyph down early."""
    transport.command(STOP_DISPLAY_CMD)
    try:
        assert _trial_params(transport, mode=3, pat_id=pat, duration_ticks=100)[0] == 0   # 1 s
        time.sleep(0.7)
        assert transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", 0xFFFF))[0] == 1
        assert _state(transport) == STATE_ERROR_DISPLAY
        time.sleep(0.45)                                   # 1.15 s: past the old end, inside the glyph's hold
        assert _state(transport) == STATE_ERROR_DISPLAY, "the old trial end took the error glyph down early"
        time.sleep(0.6)                                    # 1.75 s: the glyph's own 750 ms are over
        assert _state(transport) == STATE_ALL_OFF
    finally:
        transport.command(STOP_DISPLAY_CMD)


def test_frame_positions_keep_a_timed_show_frame_trial_s_end(transport, pat):
    """0x70 inside a timed Mode 3 trial is part of that trial: its end time stays."""
    if _frames(transport, pat) < 2:
        pytest.skip("--pat has one frame")
    transport.command(STOP_DISPLAY_CMD)
    try:
        assert _trial_params(transport, mode=3, pat_id=pat, duration_ticks=100)[0] == 0   # 1 s
        t0 = time.monotonic()
        k = 0
        while time.monotonic() - t0 < 0.6:
            assert transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", k % 2))[0] == 0
            k += 1
            time.sleep(0.05)
        assert _state(transport) == STATE_SHOW_FRAME
        time.sleep(0.8)
        assert _state(transport) == STATE_ALL_OFF, "a timed Mode 3 trial with 0x70 commands did not end at its time"
    finally:
        transport.command(STOP_DISPLAY_CMD)
