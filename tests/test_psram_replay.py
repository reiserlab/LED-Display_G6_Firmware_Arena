"""PSRAM replay test command (DISPLAY_PSRAM_INDEX 0x3A).

The duty cycle is a required last byte of the command (issue 40): the
controller sends the panels the index-plus-duty block (panel opcodes 0x60 to
0x63). A command without the duty byte, or with extra bytes, is refused.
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
    FEATURE_PSRAM_DUTY,
    GET_CONTROLLER_INFO_CMD,
    GET_HEALTH_CMD,
    PSRAM_PLAY_REMOVED_CMD,
    STOP_DISPLAY_CMD,
    controller_features,
)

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
    if not controller_features(info) & (1 << FEATURE_PSRAM_DUTY):
        # Older firmware accepts the 3-byte command and ignores the duty: the
        # "accepted" tests would pass there without testing anything.
        pytest.skip("this firmware has no PSRAM replay with duty (0xC2 feature bit 5)")
    transport.command(STOP_DISPLAY_CMD)
    yield transport
    transport.command(STOP_DISPLAY_CMD)


@pytest.mark.parametrize("duty", [0, 1, 128, 255])
def test_index_with_duty_is_accepted(stopped, duty):
    st, echo, _, _ = stopped.command(DISPLAY_PSRAM_INDEX_CMD, struct.pack("<HB", 0, duty))
    assert (st, echo) == (0, DISPLAY_PSRAM_INDEX_CMD)
    assert _state(stopped) == STATE_PSRAM_PLAY


@pytest.mark.parametrize("cmd, payload", [
    (DISPLAY_PSRAM_INDEX_CMD, struct.pack("<H", 0)),               # the old form, no duty
    (DISPLAY_PSRAM_INDEX_CMD, struct.pack("<HBB", 0, 64, 0)),      # one byte too many
    (PSRAM_PLAY_REMOVED_CMD, struct.pack("<HHH", 0, 4, 20)),       # the removed command, old form
    (PSRAM_PLAY_REMOVED_CMD, struct.pack("<HHHB", 0, 4, 20, 64)),  # the removed command with a duty
])
def test_wrong_length_or_removed_command_is_refused(stopped, cmd, payload):
    st, echo, _, _ = stopped.command(cmd, payload)
    assert (st, echo) == (1, cmd), "0x3A without exactly one duty byte, and the removed 0x3B, must be refused"
    assert _state(stopped) == STATE_ERROR_DISPLAY, "the refusal shows an error glyph, not a stored frame"
    time.sleep(ERROR_HOLD_S)
