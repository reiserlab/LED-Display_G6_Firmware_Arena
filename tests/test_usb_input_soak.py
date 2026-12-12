"""Opt-in soak: USB serial input must stay in step with the host under load.

Two faults in the Teensy core's USB serial receive path have made the
controller answer a command with the reply to an older one and then read its
input out of step with the host:

- usb_serial_read() can be interrupted by the USB receive interrupt during a
  multi-packet read (worked around by usbRead() in SerialManager.cpp);
- the CPU can read a stale cached copy of a receive buffer (worked around by
  the uncached DMA window in DmaCache.cpp).

The soak sends multi-packet stream frames at a 400 Hz refresh, one at a time,
and every 8 frames reads the controller health and drains the telemetry ring,
as a host does during an experiment. It stops at the first missing or wrong
reply.

It is opt-in because it is a timing soak, not a functional test: set
USB_SOAK_SECONDS to run it, for example

    USB_SOAK_SECONDS=3600 pytest tests/test_usb_input_soak.py --transport=serial -s

Sensitivity, bench 2026-12-12 (arena 10-14, blocking performance build): without
the first workaround it failed about once in 16 minutes; with the first only,
once in 53 minutes; with both, not in 60 minutes. A short run proves little:
use an hour.

The soak acknowledges (frees) the telemetry records it drains, and it leaves
the refresh rate restored but latched as explicit until reboot. After a
failure the controller's input may be out of step: power-cycle it before
running other tests.
"""

import os
import struct
import time

import pytest

from . import test_stream_trigger as st_helpers
from .commands import (
    ALL_OFF_CMD,
    GET_ACTIVE_ROWS_CMD,
    GET_HEALTH_CMD,
    GET_REFRESH_RATE_CMD,
    GET_TELEMETRY_BLOCK_CMD,
    SET_REFRESH_RATE_CMD,
    SET_TELEMETRY_CMD,
    STOP_DISPLAY_CMD,
    STREAM_FRAME_CMD,
)
from .telemetry_codec import NO_ACK, build_get_block, parse_block
from .test_health import read_health
from .transport import parse_response

SECONDS = float(os.environ.get("USB_SOAK_SECONDS", "0"))

pytestmark = [
    pytest.mark.serial_only,
    pytest.mark.skipif(SECONDS <= 0, reason="opt-in soak: set USB_SOAK_SECONDS"),
]

REFRESH_HZ = 400
BURST = 8          # stream frames between two rounds of short commands


def _stream_frame(panels, grid):
    block = st_helpers.build_block(st_helpers.PANEL_CMD_GS16_ONESHOT,
                                   st_helpers.pack_gray_16(grid, 128))
    frame = bytes([ord("F"), ord("R"), 0, 0]) + block * panels
    return bytes([STREAM_FRAME_CMD, len(frame) & 0xFF, len(frame) >> 8]) + frame


def _probe(transport):
    """After a missing reply: is the next command answered correctly?"""
    transport._send(bytes([1, GET_HEALTH_CMD]))
    try:
        st, echo, _, _ = parse_response(transport._recv_raw(timeout=2.0))
    except (RuntimeError, ValueError) as exc:
        return f"the next GET_HEALTH got no usable reply ({exc}); cause unknown, input may be out of step"
    if (st, echo) == (0, GET_HEALTH_CMD):
        return "the next GET_HEALTH was answered correctly, so one reply was lost and input is in step"
    return f"the next GET_HEALTH was answered with status {st}, echo {echo:#x}: replies are out of step"


def test_usb_input_stays_in_step(transport):
    st, echo, payload, _ = transport.command(GET_ACTIVE_ROWS_CMD)
    assert (st, echo) == (0, GET_ACTIVE_ROWS_CMD)
    rows = bytes(payload)
    panels = rows[0] * rows[2]
    frames = [_stream_frame(panels, st_helpers.make_grid(name))
              for name in ("checker", "cross", "border", "all_on")]
    assert len(frames[0]) > 1024, "the frame must span several USB packets"

    st, _, payload, _ = transport.command(GET_REFRESH_RATE_CMD)
    assert st == 0
    refresh_before = struct.unpack("<H", bytes(payload))[0]

    ack = NO_ACK
    sent = 0
    polls = 0
    t0 = time.monotonic()
    h0 = None
    try:
        transport.command(STOP_DISPLAY_CMD)
        st, _, _, _ = transport.command(SET_TELEMETRY_CMD, struct.pack("<BH", 1, 0))
        assert st == 0
        st, _, _, _ = transport.command(SET_REFRESH_RATE_CMD, struct.pack("<H", REFRESH_HZ))
        assert st == 0
        t0 = time.monotonic()
        while time.monotonic() - t0 < SECONDS:
            transport._send(frames[sent % len(frames)])
            try:
                st, echo, _, _ = parse_response(transport._recv_raw(timeout=4.0))
            except RuntimeError:
                at = time.monotonic() - t0
                pytest.fail(f"no reply to stream frame {sent} after {at:.1f} s: {_probe(transport)}")
            assert (st, echo) == (0, STREAM_FRAME_CMD), \
                f"stream frame {sent} after {time.monotonic() - t0:.1f} s: reply status {st}, echo {echo:#x}"
            sent += 1
            if sent % BURST:
                continue
            health = read_health(transport)
            if h0 is None:
                h0, th0 = health, time.monotonic()
            deadline = time.monotonic() + 2.0
            while True:                         # drain the telemetry ring
                st, echo, payload, _ = transport.command(GET_TELEMETRY_BLOCK_CMD, build_get_block(ack))
                assert (st, echo) == (0, GET_TELEMETRY_BLOCK_CMD), \
                    f"after stream frame {sent}: telemetry reply status {st}, echo {echo:#x}"
                hdr, records = parse_block(bytes(payload))
                polls += 1
                if records:
                    ack = records[-1].seq
                if not hdr.more or time.monotonic() > deadline:
                    break
        # The load the soak is meant to run under was really there.
        assert h0 is not None, "the soak ended before the first health reading"
        h1 = read_health(transport)
        dt = time.monotonic() - th0
        isr_rate = ((h1.isr_count - h0.isr_count) & 0xFFFFFFFF) / dt
        assert h1.reset_cause == h0.reset_cause and h1.uptime_ms > h0.uptime_ms, "the controller reset"
        assert 0.9 * REFRESH_HZ < isr_rate < 1.1 * REFRESH_HZ, \
            f"refresh interrupt ran at {isr_rate:.0f}/s, expected {REFRESH_HZ}"
        elapsed = time.monotonic() - t0
        print(f"\nusb soak: {sent} stream frames ({len(frames[0])} B each) in {elapsed:.0f} s = "
              f"{sent / elapsed:.0f}/s, {polls} telemetry polls, refresh interrupt {isr_rate:.0f}/s")
        assert sent / elapsed > 100, f"only {sent / elapsed:.0f} stream frames/s: not a soak"
    finally:
        try:
            transport.command(STOP_DISPLAY_CMD)
            transport.command(ALL_OFF_CMD)
            transport.command(SET_REFRESH_RATE_CMD, struct.pack("<H", refresh_before))
        except Exception:       # input may be out of step: do not hide the real failure
            pass
