"""Open-loop playback sends every frame once, in order (LAB-385).

Invariant: with the frame rate equal to the refresh rate and a load the build
can sustain, the FRAME records of a Mode 2 trial start at index 0, step the
index by exactly +1, and none reports a frame that was replaced before it was
sent (superseded == 0).

What this test is and is not:
  * It checks the invariant on the build under test. It is NOT a reproduction
    of the LAB-385 fault on the blocking frame send: bench runs without the
    hold in serviceOpenLoop() also pass (5 minutes at 300 fps on a 10-14 arena,
    2026-12-11). The fault was seen with a non-blocking frame send and a busy
    main loop, where about 3 % of frames were replaced unseen.
  * The offset between the frame clock (micros) and the refresh timer (PIT) is
    set at trial start and is not controlled here. One run samples the offsets
    that the clocks drift through in LAB385_SECONDS.
  * A FRAME record means the controller sent the frame to the panels. It does
    not prove that a panel showed it.

Environment:
    LAB385_RATE_HZ   frame rate == refresh rate (default 200; every arena build
                     sustains it with a 16-level pattern)
    LAB385_SECONDS   playback time (default 20)

The test sets the refresh rate and puts the old value back. A SET makes the
rate "explicit" on the controller until the next reboot, so later trials no
longer pick the format default by themselves.

Needs --pat with at least 3 frames. The `pat` fixture uploads it as
'conftest.pat' and leaves it on the SD card.

Run:
    pixi run pytest tests/test_lab385_open_loop_frames.py --transport=serial \
        --port /dev/cu.usbmodemXXX --pat <multi-frame .pat for this arena>
"""

import os
import struct
import time

import pytest

from .commands import (
    GET_PATTERN_INFO_CMD,
    GET_REFRESH_RATE_CMD,
    GET_TELEMETRY_BLOCK_CMD,
    SET_REFRESH_RATE_CMD,
    SET_TELEMETRY_CMD,
    STOP_DISPLAY_CMD,
    TRIAL_PARAMS_CMD,
)
from .telemetry_codec import (
    NO_ACK,
    REC_FRAME,
    SET_FLAG_EVENTS,
    build_get_block,
    build_set_telemetry,
    parse_block,
)

RATE_HZ = int(os.environ.get("LAB385_RATE_HZ", "200"))
SECONDS = float(os.environ.get("LAB385_SECONDS", "20"))


def _drain(transport, ack, deadline=None):
    """Read the ring until it is empty (or the deadline passes).

    Returns (records, new ack, last header).
    """
    records = []
    hdr = None
    for _ in range(4096):  # 4096 blocks > the whole 64 KiB ring
        st, _, payload, _ = transport.command(GET_TELEMETRY_BLOCK_CMD, build_get_block(ack))
        assert st == 0
        hdr, recs = parse_block(bytes(payload))
        records.extend(recs)
        if recs:
            ack = recs[-1].seq
        if not hdr.more or (deadline is not None and time.monotonic() > deadline):
            return records, ack, hdr
    pytest.fail("telemetry drain did not end: `more` never cleared")


def test_open_loop_sends_every_frame_in_order(transport, pat):
    assert RATE_HZ > 0 and SECONDS > 0, "LAB385_RATE_HZ and LAB385_SECONDS must be positive"

    st, _, payload, _ = transport.command(GET_PATTERN_INFO_CMD, struct.pack("<H", pat))
    assert st == 0
    frame_count = struct.unpack_from("<H", bytes(payload))[0]
    if frame_count < 3:
        pytest.skip(f"--pat has {frame_count} frame(s); need >= 3 to tell a skip from a wrap")

    st, _, _, _ = transport.command(STOP_DISPLAY_CMD)
    assert st == 0
    # Record events, synthetic producer off (rate 0).
    st, _, _, _ = transport.command(SET_TELEMETRY_CMD, build_set_telemetry(SET_FLAG_EVENTS, 0))
    assert st == 0

    st, _, payload, _ = transport.command(GET_REFRESH_RATE_CMD)
    assert st == 0
    refresh_before = struct.unpack_from("<H", bytes(payload))[0]
    st, _, _, _ = transport.command(SET_REFRESH_RATE_CMD, struct.pack("<H", RATE_HZ))
    assert st == 0

    records = []
    try:
        _, ack, hdr0 = _drain(transport, NO_ACK)  # empty the ring; what was in it is not ours
        tp = bytes([2]) + struct.pack("<HhHhH", pat, RATE_HZ, 0, 0, 0)
        st, _, _, _ = transport.command(TRIAL_PARAMS_CMD, tp, timeout=10.0)
        assert st == 0, "TRIAL_PARAMS (mode 2) failed"
        end = time.monotonic() + SECONDS
        while time.monotonic() < end:
            got, ack, hdr = _drain(transport, ack, deadline=end)
            records.extend(got)
        elapsed = SECONDS + (time.monotonic() - end)
        st, _, _, _ = transport.command(STOP_DISPLAY_CMD)
        assert st == 0
        got, ack, hdr = _drain(transport, ack)
        records.extend(got)
    finally:
        try:
            transport.command(STOP_DISPLAY_CMD)
        finally:
            st, _, _, _ = transport.command(SET_REFRESH_RATE_CMD, struct.pack("<H", refresh_before))
    assert st == 0, "could not put the refresh rate back"

    # The observation must be complete before the frame order means anything.
    assert hdr.dropped == hdr0.dropped, f"ring dropped {hdr.dropped - hdr0.dropped} records during the run"
    assert hdr.boot_count == hdr0.boot_count, "controller rebooted during the run"
    for a, b in zip(records, records[1:]):
        assert b.seq == a.seq + 1, f"telemetry sequence gap: {a.seq} -> {b.seq}"

    frames = [r for r in records if r.type == REC_FRAME]
    assert len(frames) >= 0.9 * RATE_HZ * SECONDS, (
        f"{len(frames)} FRAME records in {elapsed:.1f} s at {RATE_HZ} fps: "
        "the build cannot sustain this rate with this pattern, or playback stopped"
    )
    assert all(r.fields["pattern"] == pat for r in frames)
    assert frames[0].fields["idx"] == 0, f"the trial must start at frame 0, got {frames[0].fields['idx']}"

    bad = []
    for a, b in zip(frames, frames[1:]):
        step = (b.fields["idx"] - a.fields["idx"]) % frame_count
        if step != 1 or b.fields["superseded"]:
            bad.append((b.seq, a.fields["idx"], b.fields["idx"], b.fields["superseded"],
                        (b.t_us - a.t_us) & 0xFFFFFFFF, b.fields["sd_load_us"]))
    assert not bad, (
        f"{len(bad)} of {len(frames)} frames out of order or replaced before they were sent; "
        f"first 10 (seq, from idx, to idx, superseded, interval us, sd load us): {bad[:10]}"
    )
