"""The host link on a controller: damaged, cut and foreign input, order of replies, counters.

The parser itself is tested on the host with the shared vectors
(tests/test_serial_framing_host.py). Here it is the whole path, with a controller's USB in it.
No SD card access and no display: `pixi run pytest tests/test_host_link.py --transport=serial`
"""

import struct
import time

import pytest

from .commands import (FEATURE_FRAMED_LINK, GET_CONTROLLER_INFO_CMD, GET_HEALTH_CMD, GET_LINK_COUNTERS_CMD,
                       GET_REFRESH_RATE_CMD, STOP_DISPLAY_CMD, STREAM_FRAME_CMD, UPLOAD_CHUNK_CMD, controller_features)
from .transport import build_frame, encode_frame

NAMES = ("frames_run", "bad", "unfinished", "refused", "dropped", "replies", "replies_dropped")


def counters(transport):
    st, _, p, _ = transport.command(GET_LINK_COUNTERS_CMD)
    assert st == 0 and len(p) == 29 and p[0] == 2
    return dict(zip(NAMES, struct.unpack("<7I", p[1:])))


def change(transport, before):
    """What the counters gained since `before`, without the read-outs themselves."""
    now = counters(transport)
    d = {k: (now[k] - before[k]) & 0xFFFFFFFF for k in NAMES}
    d["frames_run"] -= 1
    d["replies"] -= 1
    return d


def no_reply(transport, timeout=0.4):
    with pytest.raises(RuntimeError, match="timeout"):
        transport._next_reply(timeout)


@pytest.fixture(autouse=True)
def quiet(transport):
    transport.command(STOP_DISPLAY_CMD)
    transport.drop_input()


def test_the_build_names_the_link(transport):
    st, _, p, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0 and controller_features(p) & (1 << FEATURE_FRAMED_LINK)


def test_a_reply_carries_the_request_number(transport):
    for request in (1, 7, 0xF5, 0xF6, 255):
        transport._send(encode_frame(request, GET_REFRESH_RATE_CMD))
        got, st, echo, p, _ = transport._next_reply(1.0)
        assert (got, st, echo, len(p)) == (request, 0, GET_REFRESH_RATE_CMD, 2)


def test_commands_in_one_write_are_answered_in_order(transport):
    before = counters(transport)
    requests = range(1, 201)
    transport._send(b"".join(encode_frame(r, GET_HEALTH_CMD) for r in requests))
    assert [transport._next_reply(2.0)[0] for _ in requests] == list(requests)
    assert change(transport, before) == dict.fromkeys(NAMES, 0) | {"frames_run": 200, "replies": 200}


def test_a_damaged_frame_is_not_run_and_the_next_one_is(transport):
    before = counters(transport)
    good = encode_frame(9, GET_HEALTH_CMD)
    for at in range(3, len(good)):          # request, opcode, check sum: N is the next test's
        bad = bytearray(good)
        bad[at] ^= 0x10
        transport._send(bytes(bad) + encode_frame(10, GET_REFRESH_RATE_CMD))
        assert transport._next_reply(1.0)[0] == 10
    d = change(transport, before)
    assert d["bad"] == len(good) - 3 and d["refused"] == 0
    no_reply(transport, 0.1)


def test_a_stop_behind_a_cut_frame_runs_at_once(transport):
    """The fault this link was made for: the start of a stream frame, then Stop."""
    before = counters(transport)
    frame = encode_frame(3, STREAM_FRAME_CMD, b"FR\x00\x00" + bytes(8119) + b"\xF5")
    for keep in (1, 2, 3, 5, 700, len(frame) - 3, len(frame) - 1):
        for wait in (0, 0.02):
            transport._send(frame[:keep])
            time.sleep(wait)
            t0 = time.monotonic()
            transport._send(encode_frame(4, STOP_DISPLAY_CMD))
            got, st, echo, _, _ = transport._next_reply(1.0)
            assert (got, st, echo) == (4, 0, STOP_DISPLAY_CMD), f"{keep} bytes kept"
            assert time.monotonic() - t0 < 0.1, f"{keep} bytes kept"
    d = change(transport, before)
    assert (d["frames_run"], d["unfinished"], d["bad"]) == (14, 14, 0)


def test_the_largest_frames(transport):
    """8125 bytes of opcode and body, every byte doubled by the escape. Refused by the display
    code (it is no picture), so nothing lights up."""
    before = counters(transport)
    for fill in (0xF5, 0xF6):                # as a range byte neither is allowed
        st, echo, _, _ = transport.command(STREAM_FRAME_CMD, bytes([fill]) * 8124, 2.0)
        assert (st, echo) == (1, STREAM_FRAME_CMD)
    d = change(transport, before)
    assert (d["frames_run"], d["dropped"]) == (2, 0)


def test_a_frame_in_two_parts_is_run(transport):
    frame = encode_frame(5, GET_HEALTH_CMD)
    for at in range(1, len(frame)):
        transport._send(frame[:at])
        time.sleep(0.05 if at > 1 else 1.5)      # no time limit
        transport._send(frame[at:])
        assert transport._next_reply(1.0)[:3] == (5, 0, GET_HEALTH_CMD)


def test_bytes_that_are_no_frame_are_dropped(transport):
    """Among them commands in the form of earlier firmware: nothing runs, no reply."""
    before = counters(transport)
    old = bytes([1, GET_HEALTH_CMD]) + bytes([1, STOP_DISPLAY_CMD]) + bytes([STREAM_FRAME_CMD, 4, 0]) + b"FR\0\0"
    transport._send(old)
    no_reply(transport)
    transport._send(bytes(range(200)) * 50 + build_frame(GET_HEALTH_CMD))
    assert transport._next_reply(1.0)[1:3] == (0, GET_HEALTH_CMD)
    d = change(transport, before)
    assert d["frames_run"] == 1 and d["dropped"] == len(old) + 10000


def test_request_zero_is_not_run(transport):
    before = counters(transport)
    transport._send(encode_frame(0, GET_HEALTH_CMD))
    no_reply(transport, 0.2)
    d = change(transport, before)
    assert (d["frames_run"], d["refused"]) == (0, 1)


def test_a_command_longer_than_its_opcode_allows_is_refused(transport):
    before = counters(transport)
    st, echo, p, _ = transport.command(GET_HEALTH_CMD, bytes(254))     # N = 255 is the most
    assert (st, echo) == (0, GET_HEALTH_CMD)
    for n in (255, 1000, 8124):
        st, echo, p, _ = transport.command(GET_HEALTH_CMD, bytes(n))
        assert (st, echo, p) == (1, GET_HEALTH_CMD, b"Command too long"), n
    assert change(transport, before)["refused"] == 3


def test_a_length_above_the_limit_is_no_frame(transport):
    transport._send(encode_frame(6, STREAM_FRAME_CMD, bytes(8125)) + encode_frame(7, GET_HEALTH_CMD))
    assert transport._next_reply(1.0)[0] == 7


def test_a_command_waits_for_the_reply_before_it(transport):
    """A host that does not read is stopped, and loses no reply: what it wrote runs once it reads."""
    before = counters(transport)
    n = 600                                  # 600 health replies are far more than the USB buffers hold
    transport._send(b"".join(encode_frame(1 + i % 255, GET_HEALTH_CMD) for i in range(n)))
    time.sleep(0.5)                          # after 1 s replies are dropped: the next test
    got = [transport._next_reply(2.0)[0] for _ in range(n)]
    assert got == [1 + i % 255 for i in range(n)]
    d = change(transport, before)
    assert (d["replies"], d["replies_dropped"]) == (n, 0)


def test_a_stop_runs_although_the_host_reads_nothing(transport):
    before = counters(transport)
    n = 12000                                # their replies are 1.8 MB; macOS took 1 MB of them unread (2026-12-31)
    transport._send(b"".join(encode_frame(1 + i % 255, GET_HEALTH_CMD) for i in range(n)) + encode_frame(9, STOP_DISPLAY_CMD))
    time.sleep(3.0)
    transport.drop_input()
    d = change(transport, before)
    assert d["frames_run"] == n + 1 and d["replies_dropped"] > 0
    assert d["replies"] + d["replies_dropped"] == n + 1


def test_a_chunk_without_an_upload_is_refused(transport):
    st, echo, _, _ = transport.command(UPLOAD_CHUNK_CMD, struct.pack("<I", 0) + b"x")
    assert (st, echo) == (13, UPLOAD_CHUNK_CMD)
