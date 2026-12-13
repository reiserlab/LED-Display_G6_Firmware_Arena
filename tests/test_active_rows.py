"""Active panel rows (GET_ACTIVE_ROWS 0xD2 / SET_ACTIVE_ROWS 0xD3, src/ArenaRows.h).

The setting is stored in the controller's EEPROM. Every test that changes it
restores the value it found, so the controller is left as it was.

Run one file against a bench controller:
    pixi run pytest tests/test_active_rows.py --transport=serial --port <device>
"""

import struct

import pytest

from .commands import (
    ALL_ON_CMD,
    GET_ACTIVE_ROWS_CMD,
    GET_FIRMWARE_VERSION_CMD,
    SET_ACTIVE_ROWS_CMD,
    STOP_DISPLAY_CMD,
    STREAM_FRAME_CMD,
)

from .transport import parse_response

_BLOCK_GS2 = 53
_BLOCK_GS16 = 203
_STREAM_PREFIX = 4


def _get(transport):
    st, echo, payload, _ = transport.command(GET_ACTIVE_ROWS_CMD)
    assert st == 0 and echo == GET_ACTIVE_ROWS_CMD, f"GET_ACTIVE_ROWS failed: {st} {bytes(payload)!r}"
    assert len(payload) == 4, f"expected 4 bytes, got {len(payload)}"
    return tuple(bytes(payload))  # (active, max, cols, source)


def _set(transport, rows):
    return transport.command(SET_ACTIVE_ROWS_CMD, bytes([rows]))


def _stream(transport, n_panels, block=_BLOCK_GS2):
    """One dark streamed frame of n_panels blocks. Returns the status byte."""
    def blk():
        b = bytearray(block)
        b[0], b[1] = 0x01, 0x10 if block == _BLOCK_GS2 else 0x30
        ones = bin(b[0] & 0x7F).count("1") + sum(bin(x).count("1") for x in b[1:])
        if ones & 1:
            b[0] |= 0x80
        return bytes(b)
    frame = b"FR\x00\x00" + blk() * n_panels
    n = len(frame)
    transport._send(bytes([STREAM_FRAME_CMD, n & 0xFF, (n >> 8) & 0xFF]) + frame)
    return parse_response(transport._recv_raw(5.0))[0]


@pytest.fixture
def rows(transport):
    """(active, max, cols, source) at test start; restores the active rows afterwards."""
    transport.command(STOP_DISPLAY_CMD)
    before = _get(transport)
    yield before
    transport.command(STOP_DISPLAY_CMD)
    # source 0 = nothing was stored: erase again (rows 0), do not store a value.
    st, _, payload, _ = _set(transport, before[0] if before[3] == 1 else 0)
    assert st == 0, f"could not restore active rows {before}: {bytes(payload)!r}"
    if before[3] != 2:
        assert _get(transport) == before


def test_get_reports_a_valid_setting(transport, rows):
    active, max_rows, cols, source = rows
    assert 1 <= active <= max_rows
    assert cols > 0
    assert source in (0, 1, 2)
    st, _, v, _ = transport.command(GET_FIRMWARE_VERSION_CMD)
    assert st == 0 and bytes(v)[0] >= 2 and bytes(v)[1] == active


def test_out_of_range_is_refused_and_changes_nothing(transport, rows):
    active, max_rows, _, _ = rows
    for bad in (max_rows + 1, 255):
        st, _, _, _ = _set(transport, bad)
        assert st != 0, f"rows={bad} must be refused"
    st, _, _, _ = transport.command(SET_ACTIVE_ROWS_CMD, b"")
    assert st != 0, "a frame without the rows byte must be refused"
    assert _get(transport)[0] == active


def test_refused_while_the_display_runs(transport, rows):
    active = rows[0]
    st, _, _, _ = transport.command(ALL_ON_CMD)
    assert st == 0
    try:
        st, _, _, _ = _set(transport, active)
        assert st != 0, "SET_ACTIVE_ROWS must be refused while the display runs"
    finally:
        transport.command(STOP_DISPLAY_CMD)


def test_set_applies_and_the_version_reply_follows(transport, rows):
    active, max_rows, cols, _ = rows
    for want in list(range(1, max_rows + 1)) + [active]:
        st, _, payload, _ = _set(transport, want)
        assert st == 0, f"rows={want}: {bytes(payload)!r}"
        assert tuple(bytes(payload)) == (want, max_rows, cols, 1)
        assert _get(transport) == (want, max_rows, cols, 1)
        st, _, v, _ = transport.command(GET_FIRMWARE_VERSION_CMD)
        assert st == 0 and bytes(v)[1] == want and bytes(v)[2] == cols


def test_stream_frame_size_follows_the_setting(transport, rows):
    active, max_rows, cols, _ = rows
    if max_rows < 2:
        pytest.skip("needs a build with at least 2 rows")
    try:
        for want in (max_rows - 1, max_rows):
            assert _set(transport, want)[0] == 0
            assert _stream(transport, want * cols) == 0, f"{want}-row frame must be accepted"
            assert _stream(transport, want * cols, _BLOCK_GS16) == 0
            transport.command(STOP_DISPLAY_CMD)
            other = max_rows if want != max_rows else max_rows - 1
            assert _stream(transport, other * cols) != 0, f"{other}-row frame must be refused at {want} rows"
            transport.command(STOP_DISPLAY_CMD)
    finally:
        transport.command(STOP_DISPLAY_CMD)


def test_rows_zero_erases_the_setting(transport, rows):
    _, max_rows, cols, _ = rows
    assert _set(transport, 1)[0] == 0
    assert _get(transport) == (1, max_rows, cols, 1)
    st, _, payload, _ = _set(transport, 0)
    assert st == 0, bytes(payload)
    assert tuple(bytes(payload)) == (max_rows, max_rows, cols, 0)
    assert _get(transport) == (max_rows, max_rows, cols, 0)
