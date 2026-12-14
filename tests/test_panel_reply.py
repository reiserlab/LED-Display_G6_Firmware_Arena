"""Panel reply check (GET_PANEL_REPLY_STATS 0xD4 / SET_PANEL_REPLY_CHECK 0xD5, src/PanelReply.h).

The controller compares what every panel answers on every frame with the
block it sent that panel one transaction earlier, and counts the result. These
tests need a controller with its panels powered. A panel position that the
panel inventory's presence scan found empty is counted as `absent` and does not
fail a test; an empty position the inventory does not know about counts `none`
replies and fails test_all_on_frames_are_confirmed, which names the positions.
SET_ACTIVE_ROWS (0xD3) discards the inventory when it changes the panel count:
run a presence scan (PANEL_INVENTORY_SCAN 0xD0, action 0) after it, or a partly
populated arena fails that test.

Every test leaves the check switched on (the boot default) and the display
stopped.

Run this file alone against a bench controller:
    pixi run pytest tests/test_panel_reply.py --transport=serial --port <device>
"""

import struct
import time
import warnings

import pytest

from .commands import (
    ALL_ON_CMD,
    FEATURE_PANEL_REPLY_CHECK,
    FEATURE_PANEL_TAIL,
    GET_CONTROLLER_INFO_CMD,
    GET_PANEL_REPLY_STATS_CMD,
    GET_SPI_CLOCK_CMD,
    SET_PANEL_REPLY_CHECK_CMD,
    SET_SPI_CLOCK_CMD,
    STOP_DISPLAY_CMD,
    controller_features,
)
from .panel_reply_codec import (
    CLASS_NAMES,
    SET_FLAG_CHECK,
    SET_FLAG_CLEAR,
    SUMMARY_VER,
    parse_panel,
    parse_summary,
)


def _summary(transport):
    st, echo, payload, _ = transport.command(GET_PANEL_REPLY_STATS_CMD)
    assert st == 0 and echo == GET_PANEL_REPLY_STATS_CMD, f"GET_PANEL_REPLY_STATS failed: {st} {bytes(payload)!r}"
    return parse_summary(payload)


def _set(transport, flags):
    st, echo, payload, _ = transport.command(SET_PANEL_REPLY_CHECK_CMD, bytes([flags]))
    assert st == 0 and echo == SET_PANEL_REPLY_CHECK_CMD, f"SET_PANEL_REPLY_CHECK failed: {st} {bytes(payload)!r}"
    return parse_summary(payload)


def _bad_report(s):
    rows = [f"panel {i + 1}: {n}" for i, n in enumerate(s.bad_per_panel) if n]
    last = ""
    if s.last_bad_panel is not None:
        last = (f"; last: panel {s.last_bad_panel + 1} {CLASS_NAMES.get(s.last_bad_class)} "
                f"got {s.last_bad_raw.hex()} expected {s.last_bad_exp.hex()}")
    return f"empty={s.empty} none={s.none} mismatch={s.mismatch} ({', '.join(rows)}){last}"


CHECKED_CLOCKS_MHZ = (20, 25)   # SPI clocks at which the check reads replies correctly


@pytest.fixture
def check(transport):
    """Display stopped, check on, counters cleared; the same again afterwards."""
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_PANEL_REPLY_CHECK):
        pytest.skip("this firmware has no panel reply check (0xC2 feature bit 3)")
    transport.command(STOP_DISPLAY_CMD)
    # The zero-bad-reply assertions hold only where the return path is read
    # correctly: 20 and 25 MHz (README, Known limits).
    st, _, clock, _ = transport.command(GET_SPI_CLOCK_CMD)
    assert st == 0
    mhz0 = struct.unpack("<H", bytes(clock)[:2])[0]
    if mhz0 not in CHECKED_CLOCKS_MHZ:
        assert transport.command(SET_SPI_CLOCK_CMD, struct.pack("<H", 25))[0] == 0
    yield _set(transport, SET_FLAG_CHECK | SET_FLAG_CLEAR)
    transport.command(STOP_DISPLAY_CMD)
    if mhz0 not in CHECKED_CLOCKS_MHZ:
        transport.command(SET_SPI_CLOCK_CMD, struct.pack("<H", mhz0))
    _set(transport, SET_FLAG_CHECK)


def test_summary_layout_and_clear(transport, check):
    s = check
    assert s.ver == SUMMARY_VER and s.check_on
    assert 0 < s.panels <= s.panels_max and len(s.bad_per_panel) == s.panels_max
    assert (s.checked, s.match, s.bad, s.psram, s.absent, s.unchecked, sum(s.shift)) == (0, 0, 0, 0, 0, 0, 0)
    assert s.last_bad_panel is None and sum(s.bad_per_panel) == 0


def test_all_on_frames_are_confirmed(transport, check):
    """Every panel confirms every frame of a second of ALL_ON, and of the dark frames of the stop."""
    st, _, _, _ = transport.command(ALL_ON_CMD)
    assert st == 0
    # Read the counters while the display runs. The stop sends a few frames on
    # the blocking path, so counters read only after it would also rise on a build
    # whose refresh path (non-blocking in the async performance build) checks nothing.
    time.sleep(0.3)
    early = _summary(transport)
    deadline = time.monotonic() + 5.0        # enough for two frames at any refresh rate from 1 Hz up
    while True:
        time.sleep(0.2)
        late = _summary(transport)
        if late.checked - early.checked >= 2 * late.panels or time.monotonic() > deadline:
            break
    assert late.bad == 0, f"bad panel replies while the display runs: {_bad_report(late)}"
    assert late.checked - early.checked >= 2 * late.panels, (
        f"only {late.checked - early.checked} replies were checked in {late.panels} positions while the "
        "display ran: is the refresh path checked?")
    assert late.match > early.match, "no panel confirmed a frame while the display ran"
    assert (late.match + late.absent) - (early.match + early.absent) == late.checked - early.checked
    transport.command(STOP_DISPLAY_CMD)
    s = _summary(transport)
    assert s.checked > 0, "no reply was checked: is the display sending frames?"
    assert s.checked % s.panels == 0, "replies are counted one panel set at a time"
    assert s.checked == s.match + s.bad + s.psram + s.absent
    assert sum(s.shift) == s.match
    assert s.psram == 0, "no PSRAM block was sent"
    assert s.bad == 0, f"bad panel replies: {_bad_report(s)}"
    assert s.match + s.absent == s.checked
    assert s.match > 0, "no panel confirmed a frame"
    if s.absent:
        # Not a failure of the check, but only correct if those positions are meant to be empty.
        warnings.warn(f"{s.absent} replies came from positions the panel inventory found absent; "
                      "read GET_PANEL_INVENTORY (0xD1) and compare with the arena you expect")
    # Only panels the controller addresses are counted.
    assert all(n == 0 for n in s.bad_per_panel[s.panels:])


def test_the_first_reply_after_switching_on_is_not_judged(transport, check):
    off = _set(transport, 0)
    assert not off.check_on
    transport.command(ALL_ON_CMD)
    time.sleep(0.3)
    transport.command(STOP_DISPLAY_CMD)
    still = _summary(transport)
    assert (still.checked, still.unchecked) == (off.checked, off.unchecked), "nothing is counted while the check is off"

    on = _set(transport, SET_FLAG_CHECK)
    assert on.check_on
    transport.command(ALL_ON_CMD)
    time.sleep(0.3)
    transport.command(STOP_DISPLAY_CMD)
    s = _summary(transport)
    assert s.unchecked - on.unchecked == s.panels, "exactly one reply per addressed panel is skipped"
    assert s.checked > on.checked
    assert s.bad == 0, f"bad panel replies: {_bad_report(s)}"


def test_one_panel_detail(transport, check):
    transport.command(ALL_ON_CMD)
    time.sleep(0.3)
    transport.command(STOP_DISPLAY_CMD)
    s = _summary(transport)
    st, _, payload, _ = transport.command(GET_PANEL_REPLY_STATS_CMD, bytes([1]))
    assert st == 0
    d = parse_panel(payload)
    assert d.panel == 1 and d.addressed and d.known
    assert d.checked == s.checked // s.panels
    if s.panels < s.panels_max:
        st, _, payload, _ = transport.command(GET_PANEL_REPLY_STATS_CMD, bytes([s.panels_max]))
        assert st == 0
        d = parse_panel(payload)
        assert not d.addressed and not d.known
        assert d.checked == 0, "a row above the active rows is never checked"


def test_bad_requests_are_refused(transport, check):
    for params in (bytes([0]), bytes([check.panels_max + 1]), bytes([1, 2])):
        st, _, _, _ = transport.command(GET_PANEL_REPLY_STATS_CMD, params)
        assert st != 0, f"GET_PANEL_REPLY_STATS {params.hex()} must be refused"
    # A third byte is the panel temperature log period (feature bit 8,
    # panel_tail); firmware without that feature takes exactly one byte.
    for params in (b"", bytes([0x04]), bytes([0x04, 0]), bytes([1, 1, 1])):
        st, _, _, _ = transport.command(SET_PANEL_REPLY_CHECK_CMD, params)
        assert st != 0, f"SET_PANEL_REPLY_CHECK {params.hex()} must be refused"
    assert _summary(transport).check_on


def test_temperature_period_byte_is_accepted(transport, check):
    """[03 D5 flags period]: accepted with the same reply as the 2-byte form (feature bit 8)."""
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    if st != 0 or not controller_features(info) & (1 << FEATURE_PANEL_TAIL):
        pytest.skip("firmware has no panel_tail feature (0xC2 feature bit 8)")
    try:
        for period in (1, 10, 255):
            st, echo, payload, _ = transport.command(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK, period]))
            assert (st, echo) == (0, SET_PANEL_REPLY_CHECK_CMD)
            assert parse_summary(payload).check_on
    finally:
        transport.command(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK, 10]))   # back to the boot default, 1 Hz
