"""An incomplete command on USB serial must not hold the parser.

Before this fix a stream frame (or any command) that arrived short left the
parser waiting for the missing bytes with no timeout: the controller sent no
reply, and every later command was swallowed as the payload of the broken one
until a reboot. Now a command still incomplete 250 ms after its last byte is
dropped without a reply, and input is discarded until the host has been quiet
for 20 ms.
"""

import time

import pytest

from .commands import ALL_OFF_CMD
from .transport import parse_response

pytestmark = pytest.mark.serial_only

STREAM_FRAME_CMD = 0x32
GET_HEALTH_CMD = 0xCA


def _alive(transport):
    st, echo, _, _ = transport.command(GET_HEALTH_CMD)
    assert (st, echo) == (0, GET_HEALTH_CMD)


def test_short_stream_frame_is_dropped(transport):
    transport.command(ALL_OFF_CMD)
    claimed = 1000
    # Header claims 1000 bytes; only 100 follow. No reply is expected.
    transport._send(bytes([STREAM_FRAME_CMD, claimed & 0xFF, claimed >> 8]) + bytes(100))
    with pytest.raises(RuntimeError):
        transport._recv_raw(timeout=0.5)
    _alive(transport)


def test_short_binary_command_is_dropped(transport):
    # Length byte claims 5 more bytes; only 2 follow. No reply is expected.
    transport._send(bytes([5, GET_HEALTH_CMD, 0]))
    time.sleep(0.5)
    _alive(transport)


def test_unframeable_byte_does_not_block_later_commands(transport):
    transport._send(bytes([0xF3]))      # not a length byte and not an opcode-first command
    time.sleep(0.1)
    _alive(transport)


def test_command_split_by_a_short_pause_still_works(transport):
    frame = bytes([1, GET_HEALTH_CMD])
    transport._send(frame[:1])
    time.sleep(0.05)
    transport._send(frame[1:])
    st, echo, _, _ = parse_response(transport._recv_raw(timeout=1.0))
    assert (st, echo) == (0, GET_HEALTH_CMD)
