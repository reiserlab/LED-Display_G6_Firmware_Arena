"""GET_HEALTH (0xCA) — issue #50 controller health telemetry.

Read-only opcode a soak harness polls at ~1 Hz (and after a fault) to see
controller-side state during Mode-3 host streaming: loop timing, SD read
timing + SdFat error code, SPI frame/ISR counters, 0x70 count, ArenaState,
reset cause, and the previous boot's reset-surviving breadcrumb.

Nothing is clear-on-read: counters are cumulative since boot, so tests here
diff two samples rather than asserting absolute values.

NON-DESTRUCTIVE: the 0x70 counter test uses the session `pat` fixture (adds
one 'conftest.pat', deletes nothing) and skips without --pat.

Run:
    pixi run test-serial -- --port /dev/cu.usbmodemXXX
    ... -- --pat .../g6_2x10/patterns/004_frame2_h_ccw_200f.pat   # + 0x70 count
"""

import struct
import time
from collections import namedtuple

import pytest

from .commands import (
    GET_CONTROLLER_INFO_CMD,
    GET_FRAMES_SENT_CMD,
    GET_HEALTH_CMD,
    GET_PATTERN_INFO_CMD,
    SET_FRAME_POSITION_CMD,
    STOP_DISPLAY_CMD,
    TRIAL_PARAMS_CMD,
    FEATURE_MODES_METRONOME,
    controller_features,
)

# Payload layout — mirrors CommandProcessor::handleGetHealth() (all LE).
HEALTH_FMT = "<BBIIIIIIBIIIIBHIBIBBIBI" + "BIIIBBII" + "II" + "IIB" + "HHHH" + "HHHHHHHHIHHH"  # v1 66 + v2 23 + v3 8 + v4 9 + v5 8 + v6 26 B
HEALTH_LEN = struct.calcsize(HEALTH_FMT)  # 140
HEALTH_VER = 6

Health = namedtuple(
    "Health",
    [
        "ver", "flags", "uptime_ms", "loop_count", "loop_max_us", "loop_max_1s_us",
        "sd_reads", "sd_read_max_us", "sd_err", "sd_err_data",
        "frames_sent", "isr_count", "cmd70_count", "state", "cur_frame", "reset_cause",
        "prev_breadcrumb", "prev_breadcrumb_us", "prev_breadcrumb_arg",
        "prev_slow_op", "prev_slow_us", "slow_op", "slow_us",
        "prev_isr_last", "prev_isr_count", "prev_wdog_pc", "prev_wdog_lr",
        "wdog_flags", "breadcrumb_isr_last", "breadcrumb_isr_count", "wdog_kicks",
        "wdog_cs_boot", "wdog_cs_now", "wdog_tick_hz", "wdog_toval_now", "wdog_verify",
        "wdog_cnt_before_max", "wdog_cnt_after_min", "wdog_cnt_after_max", "wdog_cnt_now",
        "busy_permille", "busy_permille_max", "isr_permille",
        "load_input", "load_commands", "load_display", "load_background", "load_output",
        "loops_per_s", "load_window_ms", "load_windows", "load_windows_dropped",
    ],
)

# flags bits
FLAG_SD_MOUNTED = 0x01
FLAG_PATTERN_OPEN = 0x02
FLAG_DISPLAY_ACTIVE = 0x04
FLAG_BREADCRUMB_VALID = 0x08

# ArenaState (CommandProcessor.h)
STATE_ALL_OFF = 0
STATE_SHOW_FRAME = 4
STATE_MAX = 7  # ERROR_DISPLAY

# Health::LastOp
(OP_IDLE, OP_SD_READ, OP_SPI_FRAME, OP_USB_WRITE, OP_CMD, OP_SD_OPEN,
 OP_CMD_DISARM, OP_CMD_PRELOAD, OP_CMD_ARM, OP_CMD_RESPOND) = range(10)
OP_MAX = OP_CMD_RESPOND
ISR_NONE, ISR_REFRESH, ISR_DMA, ISR_WDOG, ISR_USB, ISR_SDHC, ISR_LPSPI, ISR_PIT = range(8)
ISR_MAX = ISR_PIT
WDOG_ARMED, WDOG_PREV_RESET, WDOG_PREV_PC, WDOG_COMPILED, WDOG_SUSPENDED, WDOG_STARVING, WDOG_CONFIG_FAILED = (
    0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40)

CAP_HEALTH = 0x80  # GET_CONTROLLER_INFO capability bit 7


def read_health(transport) -> Health:
    st, echo, payload, _ = transport.command(GET_HEALTH_CMD)
    assert st == 0, f"GET_HEALTH failed status={st}"
    assert echo == GET_HEALTH_CMD
    assert len(payload) == HEALTH_LEN, f"expected {HEALTH_LEN}B payload, got {len(payload)}B"
    return Health._make(struct.unpack(HEALTH_FMT, bytes(payload)))


# ── shape + capability ────────────────────────────────────────────────────────

def test_health_reply_shape(transport):
    h = read_health(transport)
    assert h.ver == HEALTH_VER
    assert h.uptime_ms > 0
    assert h.loop_count > 0
    assert h.state <= STATE_MAX
    assert h.slow_op <= OP_MAX
    assert h.prev_breadcrumb <= OP_MAX
    assert h.prev_slow_op <= OP_MAX
    assert h.breadcrumb_isr_last <= ISR_MAX and h.prev_isr_last <= ISR_MAX
    # A live loop has measured at least one iteration by the time a host talks to it.
    assert h.loop_max_us > 0


def test_controller_info_advertises_health(transport):
    st, echo, payload, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0 and echo == GET_CONTROLLER_INFO_CMD
    assert len(payload) >= 2
    assert payload[1] & CAP_HEALTH, "capability bit 7 (health) must be set when 0xCA exists"


# ── counters are live, cumulative, never cleared by a read ────────────────────

def test_uptime_and_loop_count_advance(transport):
    a = read_health(transport)
    time.sleep(0.25)
    b = read_health(transport)
    assert b.uptime_ms > a.uptime_ms
    assert b.uptime_ms - a.uptime_ms >= 200, "uptime should track wall clock (~250 ms elapsed)"
    assert b.loop_count > a.loop_count
    # Cumulative maxima never decrease between reads (no clear-on-read).
    assert b.loop_max_us >= a.loop_max_us
    assert b.sd_read_max_us >= a.sd_read_max_us
    assert b.sd_reads >= a.sd_reads
    assert b.slow_us >= a.slow_us


def test_loop_max_1s_window_is_populated(transport):
    # The rolling window publishes the max of the last COMPLETED 1 s window; after
    # >1 s of uptime it is non-zero and bounded by the since-boot max.
    h = read_health(transport)
    if h.uptime_ms < 1500:
        time.sleep(1.5)
        h = read_health(transport)
    assert h.loop_max_1s_us > 0
    assert h.loop_max_1s_us <= h.loop_max_us


def test_cpu_load_is_populated_and_consistent(transport):
    """v6 CPU load: an idle controller (display stopped) is mostly idle."""
    st, _, _, _ = transport.command(STOP_DISPLAY_CMD)
    assert st == 0
    time.sleep(2.2)  # two completed ~1 s windows with nothing but this poll
    h = read_health(transport)
    sections = (h.load_input, h.load_commands, h.load_display, h.load_background, h.load_output)
    assert h.loops_per_s > 1000, f"loop() must spin freely when idle, got {h.loops_per_s}/s"
    assert 0 <= h.busy_permille <= 1000 and h.busy_permille <= h.busy_permille_max <= 1000
    assert abs(sum(sections) - h.busy_permille) <= len(sections), "sections must add up to the total"
    assert h.isr_permille <= 1000
    assert h.load_windows >= 2, "two windows must have completed"
    assert 900 <= h.load_window_ms <= 1200, f"idle window should be about 1 s, got {h.load_window_ms} ms"
    assert h.busy_permille < 300, f"idle controller reports {h.busy_permille / 10:.1f} % busy"
    print(f"\nidle: busy {h.busy_permille / 10:.1f} % (max {h.busy_permille_max / 10:.1f} %), "
          f"isr {h.isr_permille / 10:.1f} %, sections {sections}, {h.loops_per_s} loops/s")


def test_cpu_load_rises_with_streamed_frames(transport, pat):
    """Known work must show up: host-streamed frames (SD read + SPI per frame)
    raise the busy share above the idle value, in the commands and display sections."""
    st, _, payload, _ = transport.command(GET_PATTERN_INFO_CMD, struct.pack("<H", pat))
    assert st == 0
    frame_count = struct.unpack_from("<H", bytes(payload))[0]
    if frame_count < 2:
        pytest.skip(f"--pat has only {frame_count} frame(s); need >= 2")
    transport.command(STOP_DISPLAY_CMD)
    time.sleep(2.2)
    idle = read_health(transport)

    tp = (bytes([3]) + struct.pack("<H", pat) + struct.pack("<h", 0)
          + struct.pack("<H", 0) + struct.pack("<h", 0) + struct.pack("<H", 0))
    st, _, _, _ = transport.command(TRIAL_PARAMS_CMD, tp, timeout=10.0)
    assert st == 0, "TRIAL_PARAMS (mode 3) failed"
    try:
        t_end, i = time.monotonic() + 2.5, 0
        while time.monotonic() < t_end:   # as fast as the link allows
            i += 1
            st, _, _, _ = transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", i % frame_count))
            assert st == 0
        busy = read_health(transport)
    finally:
        transport.command(STOP_DISPLAY_CMD)
    print(f"\nidle {idle.busy_permille / 10:.1f} % -> streaming {i / 2.5:.0f} frames/s: "
          f"{busy.busy_permille / 10:.1f} % (commands {busy.load_commands / 10:.1f} %, "
          f"display {busy.load_display / 10:.1f} %, isr {busy.isr_permille / 10:.1f} %), "
          f"{busy.loops_per_s} loops/s, window {busy.load_window_ms} ms")
    assert busy.load_windows > idle.load_windows, "a window must have completed while streaming"
    assert busy.busy_permille > idle.busy_permille, "streamed frames must raise the busy share"
    assert busy.load_commands + busy.load_display > idle.load_commands + idle.load_display
    assert busy.loops_per_s < idle.loops_per_s, "work must slow the loop down"


def test_frames_sent_matches_get_frames_sent(transport):
    # Both read the same SpiManager counter; with the display stopped (no
    # refresh traffic) two consecutive reads must agree exactly.
    st, _, _, _ = transport.command(STOP_DISPLAY_CMD)
    assert st == 0
    h = read_health(transport)
    st, echo, payload, _ = transport.command(GET_FRAMES_SENT_CMD)
    assert st == 0 and echo == GET_FRAMES_SENT_CMD
    (frames_sent,) = struct.unpack("<I", bytes(payload[:4]))
    assert h.frames_sent == frames_sent
    assert h.isr_count >= 0  # exists; value depends on how long refresh ran


def test_sd_healthy(transport):
    h = read_health(transport)
    assert h.flags & FLAG_SD_MOUNTED, "SD card must be mounted for the HIL suite"
    assert h.sd_err == 0, f"SdFat card errorCode={h.sd_err:#x} data={h.sd_err_data:#x}"


def test_state_all_off_after_stop(transport):
    st, _, _, _ = transport.command(STOP_DISPLAY_CMD)
    assert st == 0
    h = read_health(transport)
    assert h.state == STATE_ALL_OFF
    assert not (h.flags & FLAG_DISPLAY_ACTIVE)


def test_reset_cause_is_plausible(transport):
    # SRC_SRSR: some cause bit is always set after any reset (POR, pin, or
    # LOCKUP_SYSRESETREQ for the 0x01 software reset). The defined flags are
    # bits 0..8 (imxrt.h SRC_SRSR_*); the firmware clears the register after
    # capture, so a value here is THIS boot's cause, not an accumulation.
    h = read_health(transport)
    assert h.reset_cause & 0x1FF, f"no defined SRSR cause bit set: {h.reset_cause:#x}"


def test_breadcrumb_consistency(transport):
    # A breadcrumb harvested from the previous boot must be self-consistent;
    # without one (power-on), all prev_* fields must read as zero.
    h = read_health(transport)
    if h.flags & FLAG_BREADCRUMB_VALID:
        assert h.prev_slow_op <= OP_MAX
        if h.prev_breadcrumb not in (OP_CMD, OP_CMD_DISARM, OP_CMD_PRELOAD, OP_CMD_ARM, OP_CMD_RESPOND):
            assert h.prev_breadcrumb_arg == 0  # only dispatch + 0x70 sub-ops carry an opcode
        if h.prev_breadcrumb == OP_CMD_DISARM:
            # arg 0 = the STOP/ALL_OFF-path disarm of the free-running builds; 0x70 = a record
            # left by a pre-free-running build (e.g. wedge #5 on 4860fef). Both are valid.
            assert h.prev_breadcrumb_arg in (0, 0x70), f"unexpected OP_CMD_DISARM arg {h.prev_breadcrumb_arg:#04x}"
    else:
        assert h.prev_breadcrumb == 0
        assert h.prev_breadcrumb_us == 0
        assert h.prev_breadcrumb_arg == 0
        assert h.prev_slow_op == 0
        assert h.prev_slow_us == 0


# ── watchdog (v2 tail) ────────────────────────────────────────────────────────

def test_watchdog_armed_and_kicked(transport):
    a = read_health(transport)
    assert a.wdog_flags & WDOG_COMPILED, "this branch compiles the RTWDOG in"
    assert a.wdog_flags & WDOG_ARMED, "watchdog is armed by default at the end of setup()"
    assert not (a.wdog_flags & WDOG_CONFIG_FAILED), \
        f"RTWDOG reconfigure failed: cs_boot={a.wdog_cs_boot:#06x} cs_now={a.wdog_cs_now:#06x}"
    # Live CS must show what we programmed: EN (bit7), CMD32EN (bit13), PRES (bit12),
    # UPDATE (bit5), INT (bit6), CLK=LPO (bits 8-9 = 01); FLG (bit14) clear.
    cs = a.wdog_cs_now
    assert cs & 0x0080, f"EN not set: {cs:#06x}"
    assert cs & 0x2000 and cs & 0x1000 and cs & 0x0020 and cs & 0x0040, f"CS mode bits: {cs:#06x}"
    assert (cs >> 8) & 0x3 == 1, f"CLK must be LPO: {cs:#06x}"
    assert not (cs & 0x4000), f"FLG set (timeout pending?): {cs:#06x}"
    assert a.wdog_cs_boot & 0x0020, f"reset default must have UPDATE=1 or we could never reconfigure: {a.wdog_cs_boot:#06x}"
    # Timing: TOVAL = tick_hz * s + 190 offset ticks (two-point bench calibration,
    # Health.h). With the measured ~127 Hz: 444 = 2.0 s normally, 4000 in a long-op window.
    assert not (a.wdog_verify & 0x06), f"EN/TOVAL readback mismatch: verify={a.wdog_verify:#04x}"
    assert not (a.wdog_verify & 0x08) and 100 <= a.wdog_tick_hz <= 160, \
        f"CNT tick-rate measurement failed/implausible: {a.wdog_tick_hz} Hz (expect ~127)"
    secs = 2 if not (a.wdog_flags & WDOG_SUSPENDED) else 30
    expected = a.wdog_tick_hz * secs + 190
    assert abs(a.wdog_toval_now - expected) <= 2, f"TOVAL {a.wdog_toval_now}, expected {expected}"
    # Kick-path CNT diagnostics: the loop kicks every few us, so CNT just before a
    # refresh should stay small; report (not assert) the after-refresh readings —
    # they are the data that explains the ~190-tick anomaly.
    assert a.wdog_cnt_before_max < expected, "a kick gap longer than the timeout would have reset us"
    print(f"wdog CNT: before_max={a.wdog_cnt_before_max} after_min={a.wdog_cnt_after_min} "
          f"after_max={a.wdog_cnt_after_max} now={a.wdog_cnt_now} tick_hz={a.wdog_tick_hz}")
    assert not (a.wdog_flags & (WDOG_SUSPENDED | WDOG_STARVING))
    time.sleep(0.2)
    b = read_health(transport)
    assert b.wdog_kicks > a.wdog_kicks, "loop() kicks the watchdog every iteration"
    assert b.breadcrumb_isr_count >= a.breadcrumb_isr_count
    if b.wdog_flags & WDOG_PREV_RESET:
        assert b.reset_cause & 0x80, "SRSR wdog3_rst_b"
    if b.wdog_flags & WDOG_PREV_PC:
        assert b.prev_wdog_pc != 0


def test_crashreport_passthrough(transport):
    from .commands import GET_CRASHREPORT_CMD
    st, echo, payload, _ = transport.command(GET_CRASHREPORT_CMD)
    assert st == 0 and echo == GET_CRASHREPORT_CMD
    assert len(payload) == 128
    length = struct.unpack_from("<I", bytes(payload), 0)[0]
    assert length in (0, 11), f"arm_fault_info_struct.len is 0 (none) or 11 words (44 B), got {length}"
    # len 0: none (the firmware zeroes a garbage record at boot; the core's own clear, after the
    # DEBUG_SERIAL banner printed a record, leaves temp and time). len 11: a record; its CRC tells
    # a complete one from a damaged one, and the firmware keeps both.
    words = struct.unpack_from("<11I", bytes(payload), 0)
    if length == 0:
        assert not any(words[1:8]) and words[10] == 0, "an empty record has no fault fields and no CRC"
    st2, _, payload2, _ = transport.command(GET_CRASHREPORT_CMD)
    assert bytes(payload2) == bytes(payload), "reading must not clear the record"


# ── 0x70 counter (needs a pattern open) ──────────────────────────────────────

def test_cmd70_count_increments_per_set_frame_position(transport, pat):
    st, _, payload, _ = transport.command(GET_PATTERN_INFO_CMD, struct.pack("<H", pat))
    assert st == 0, "GET_PATTERN_INFO failed"
    frame_count = struct.unpack_from("<H", bytes(payload))[0]
    if frame_count < 2:
        pytest.skip(f"--pat has only {frame_count} frame(s); need >= 2")

    # Mode 3, no auto-advance, no duration auto-stop: park on frame 0.
    tp = (bytes([3]) + struct.pack("<H", pat) + struct.pack("<h", 0)
          + struct.pack("<H", 0) + struct.pack("<h", 0) + struct.pack("<H", 0))
    st, _, _, _ = transport.command(TRIAL_PARAMS_CMD, tp, timeout=10.0)
    assert st == 0, "TRIAL_PARAMS (mode 3) failed"
    try:
        before = read_health(transport)
        assert before.flags & FLAG_PATTERN_OPEN
        assert before.state == STATE_SHOW_FRAME
        assert before.flags & FLAG_DISPLAY_ACTIVE

        n = 20
        # Start at index 1: the trial parked on frame 0, and a 0x70 for the index
        # already in the frame buffer skips the SD read (SD fast path B, 2026-09-13).
        for i in range(n):
            st, _, _, _ = transport.command(SET_FRAME_POSITION_CMD,
                                            struct.pack("<H", (i + 1) % frame_count))
            assert st == 0, f"SET_FRAME_POSITION #{i} failed"

        after = read_health(transport)
        assert after.cmd70_count - before.cmd70_count == n
        assert after.sd_reads - before.sd_reads >= n, "each index-changing 0x70 reads one frame from SD"
        assert after.sd_read_max_us > 0
        assert after.cur_frame == n % frame_count
        assert after.sd_err == 0

        # Same index again, three times: counted as commands, but no SD read.
        for _ in range(3):
            st, _, _, _ = transport.command(SET_FRAME_POSITION_CMD,
                                            struct.pack("<H", n % frame_count))
            assert st == 0
        again = read_health(transport)
        assert again.cmd70_count - after.cmd70_count == 3
        assert again.sd_reads == after.sd_reads, "a repeated index must not touch the SD card"
        assert again.cur_frame == n % frame_count
    finally:
        transport.command(STOP_DISPLAY_CMD)


def test_frame_read_ahead_is_for_the_playback_step_only(transport, pat):
    """Open-loop playback reads the frame that is due next ahead of time (metronome builds). That
    copy is for the playback's own next step: a 0x70 for the same frame reads the card, and so
    does a 0x70 after Stop. A metronome build (feature bit 15) must have read ahead before that;
    a blocking build has no read-ahead and the same counts hold without it."""
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    reads_at_start = 2 if controller_features(info) & (1 << FEATURE_MODES_METRONOME) else 1
    st, _, payload, _ = transport.command(GET_PATTERN_INFO_CMD, struct.pack("<H", pat))
    assert st == 0, "GET_PATTERN_INFO failed"
    frame_count = struct.unpack_from("<H", bytes(payload))[0]
    if frame_count < 4:
        pytest.skip(f"--pat has only {frame_count} frame(s); need >= 4")
    # Open loop at 2 frames/s from frame 0: frame 1 is due after 500 ms and is read ahead at once.
    slow = bytes([2]) + struct.pack("<HhHhH", pat, 2, 0, 0, 0)
    try:
        start = read_health(transport)
        st, _, _, _ = transport.command(TRIAL_PARAMS_CMD, slow, timeout=10.0)
        assert st == 0, "TRIAL_PARAMS (mode 2) failed"
        time.sleep(0.15)
        before = read_health(transport)
        assert before.cur_frame == 0, "the playback stepped already: the host was too slow for this test"
        assert before.sd_reads - start.sd_reads == reads_at_start, \
            "frame 0, and on a metronome build frame 1 read ahead"
        st, _, _, _ = transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", 1))
        assert st == 0
        after = read_health(transport)
        assert after.cur_frame == 1
        assert after.sd_reads - before.sd_reads == 1, "0x70 for the frame that was read ahead must read the card itself"

        # The same after Stop: the pattern stays open, the copy must not.
        start = read_health(transport)
        st, _, _, _ = transport.command(TRIAL_PARAMS_CMD, slow, timeout=10.0)
        assert st == 0
        time.sleep(0.15)
        st, _, _, _ = transport.command(STOP_DISPLAY_CMD)
        assert st == 0, "Stop failed"
        before = read_health(transport)
        assert before.state == STATE_ALL_OFF, "Stop did not end the display"
        assert before.sd_reads - start.sd_reads == reads_at_start, "frame 0 again, and frame 1 read ahead"
        st, _, _, _ = transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", 1))
        assert st == 0
        after = read_health(transport)
        assert after.sd_reads - before.sd_reads == 1, "0x70 after Stop must read the card, not a copy from the stopped playback"
        assert after.sd_err == 0

        # The playback itself takes the copy: a timed trial of 20 frames (100 frames/s, 200 ms) that
        # ends by itself reads 20 frames, each once, or one more (a read ahead that the end of the
        # trial left unused). Read every frame twice and this would be near 40.
        transport.command(STOP_DISPLAY_CMD)
        start = read_health(transport)
        st, _, _, _ = transport.command(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", pat, 100, 0, 0, 20),
                                        timeout=10.0)
        assert st == 0
        time.sleep(0.5)
        end = read_health(transport)
        assert end.state == STATE_ALL_OFF, "the timed trial did not end by itself"
        assert 19 <= end.sd_reads - start.sd_reads <= 21, "one card read per frame shown"
    finally:
        transport.command(STOP_DISPLAY_CMD)
