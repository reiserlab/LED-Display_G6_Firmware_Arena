"""Offline tests of the panel diagnostics record codec (no controller)."""

import struct

import pytest

from .panel_diag_codec import NO_SAMPLE, PAYLOAD_FMT, REPLY_LEN, parse_diag


def _reply(status=0, fmt=1, avg=312, last=315, samples=40, msgs=123456, drops=1, errors=2, skipped=3, us_max=9, faults=4):
    return bytes([status]) + struct.pack(PAYLOAD_FMT, fmt, avg, last, samples, msgs, drops, errors, skipped, us_max, faults)


def test_layout():
    assert struct.calcsize(PAYLOAD_FMT) == 20 and len(_reply()) == REPLY_LEN
    d = parse_diag(_reply())
    assert (d.status, d.format, d.temp_avg_c, d.temp_last_c) == (0, 1, 31.2, 31.5)
    assert (d.samples, d.msg_count, d.queue_drops, d.errors_shown) == (40, 123456, 1, 2)
    assert (d.frames_skipped, d.sample_us_max, d.scan_faults) == (3, 9, 4)


def test_no_sample_and_negative_temperature():
    d = parse_diag(_reply(avg=NO_SAMPLE, last=-25, samples=0))
    assert d.temp_avg_c is None and d.temp_last_c == -2.5


@pytest.mark.parametrize("bad", [b"", _reply()[:-1], _reply() + b"\x00", _reply(fmt=2)])
def test_rejects_wrong_length_or_format(bad):
    with pytest.raises(ValueError):
        parse_diag(bad)
