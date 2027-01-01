"""PSRAM replay test command (DISPLAY_PSRAM_INDEX 0x3A).

The brightness range (0 to 6) is a required last byte of the command: the
controller sends the panels the index-plus-range block (panel opcodes 0x60 to
0x63). A command without the range byte, with extra bytes, or with a range
above 6 is refused, and nothing is sent.
PSRAM_PLAY (0x3B) was removed and answers as an unknown command.

These tests need a controller; the panels need not hold any stored frames.
Every test leaves the display stopped.

Run this file alone against a bench controller:
    pixi run pytest tests/test_psram_replay.py --transport=serial --port <device>
"""

import struct
import time

import pytest

from .commands import (
    DISPLAY_PSRAM_INDEX_CMD,
    FEATURE_PANEL_REPLY_CHECK,
    FEATURE_RANGE_BYTE,
    GET_CONTROLLER_INFO_CMD,
    GET_HEALTH_CMD,
    GET_PANEL_REPLY_STATS_CMD,
    PSRAM_PLAY_REMOVED_CMD,
    RANGE_MAX,
    SET_PANEL_REPLY_CHECK_CMD,
    STOP_DISPLAY_CMD,
    controller_features,
)
from .panel_reply_codec import SET_FLAG_CHECK, SET_FLAG_CLEAR, parse_summary

STATE_OFFSET = 43        # GET_HEALTH payload: ArenaState
STATE_PSRAM_PLAY = 6
STATE_ERROR_DISPLAY = 7
ERROR_HOLD_S = 1.0       # longer than the 750 ms error glyph hold


def _state(transport):
    st, _, payload, _ = transport.command(GET_HEALTH_CMD)
    assert st == 0
    return bytes(payload)[STATE_OFFSET]


@pytest.fixture
def stopped(transport):
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_RANGE_BYTE):
        # Older firmware takes a duty byte (or none) here: these tests would
        # pass or fail there without testing the range byte.
        pytest.skip("this firmware has no range byte (0xC2 feature bit 14)")
    transport.command(STOP_DISPLAY_CMD)
    yield transport
    transport.command(STOP_DISPLAY_CMD)


@pytest.mark.parametrize("range_byte", range(RANGE_MAX + 1))
def test_index_with_range_is_accepted(stopped, range_byte):
    st, echo, _, _ = stopped.command(DISPLAY_PSRAM_INDEX_CMD, struct.pack("<HB", 0, range_byte))
    assert (st, echo) == (0, DISPLAY_PSRAM_INDEX_CMD)
    assert _state(stopped) == STATE_PSRAM_PLAY


@pytest.mark.parametrize("range_byte", [RANGE_MAX + 1, 64, 255])
def test_range_above_the_largest_is_refused(stopped, range_byte):
    st, echo, _, _ = stopped.command(DISPLAY_PSRAM_INDEX_CMD, struct.pack("<HB", 0, range_byte))
    assert (st, echo) == (1, DISPLAY_PSRAM_INDEX_CMD)
    assert _state(stopped) == STATE_ERROR_DISPLAY, "the refusal shows an error glyph, not a stored frame"
    time.sleep(ERROR_HOLD_S)


@pytest.mark.parametrize("cmd, payload", [
    (DISPLAY_PSRAM_INDEX_CMD, struct.pack("<H", 0)),               # the old form, no range byte
    (DISPLAY_PSRAM_INDEX_CMD, struct.pack("<HBB", 0, 2, 0)),       # one byte too many
    (PSRAM_PLAY_REMOVED_CMD, struct.pack("<HHH", 0, 4, 20)),       # the removed command, old form
    (PSRAM_PLAY_REMOVED_CMD, struct.pack("<HHHB", 0, 4, 20, 64)),  # the removed command with a last byte
])
def test_wrong_length_or_removed_command_is_refused(stopped, cmd, payload):
    st, echo, _, _ = stopped.command(cmd, payload)
    assert (st, echo) == (1, cmd), "0x3A without exactly one range byte, and the removed 0x3B, must be refused"
    assert _state(stopped) == STATE_ERROR_DISPLAY, "the refusal shows an error glyph, not a stored frame"
    time.sleep(ERROR_HOLD_S)


def test_stop_after_replay_leaves_no_bad_reply(stopped):
    """The dark frames of a stop reach every panel, at any moment of the refresh period.

    A frame of 5-byte blocks is so short that a dark frame sent right after it
    reached the first panel sets while they still handled their PSRAM block:
    one missing and one stale reply per panel (bench, 2026-12-13). The stop
    path now waits before its first dark frame. Needs panels that confirm the
    PSRAM blocks (stored frames 0 to 7); skipped where they do not.
    """
    st, _, info, _ = stopped.command(GET_CONTROLLER_INFO_CMD)
    if not controller_features(info) & (1 << FEATURE_PANEL_REPLY_CHECK):
        pytest.skip("this firmware has no panel reply check (0xC2 feature bit 3)")

    def summary(cmd=GET_PANEL_REPLY_STATS_CMD, params=b""):
        st, echo, payload, _ = stopped.command(cmd, params)
        assert (st, echo) == (0, cmd)
        return parse_summary(payload)

    summary(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK | SET_FLAG_CLEAR]))
    for n in range(40):
        st, _, _, _ = stopped.command(DISPLAY_PSRAM_INDEX_CMD, struct.pack("<HB", n % 8, 2))
        assert st == 0
        time.sleep(0.05 + 0.0003 * n)            # move the stop through the refresh period
        running = summary()
        if running.bad or running.psram:
            stopped.command(STOP_DISPLAY_CMD)
            pytest.skip(f"the panels do not confirm PSRAM blocks cleanly here ({running.psram} PSRAM-class, "
                        f"{running.bad} other bad replies while replay ran): no stored frames, or panel "
                        "firmware that misses short blocks")
        stopped.command(STOP_DISPLAY_CMD)
        after = summary()
        assert (after.bad, after.psram) == (0, 0), (
            f"round {n}: the stop after PSRAM replay left bad replies: empty={after.empty} none={after.none} "
            f"mismatch={after.mismatch} psram_empty={after.psram_empty} psram_none={after.psram_none} "
            f"psram_mismatch={after.psram_mismatch}, last bad panel "
            f"{None if after.last_bad_panel is None else after.last_bad_panel + 1}")
    assert after.match > 0, "no panel confirmed a frame"

