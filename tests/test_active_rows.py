"""Active panel rows (GET_ACTIVE_ROWS 0xD2 / SET_ACTIVE_ROWS 0xD3, src/ArenaRows.h).

The setting is stored in the controller's EEPROM. Every test that changes it
restores the value it found. A change of the rows clears the controller's panel
list; the panels are scanned again at the end of the file (fixture panel_list).

Run one file against a bench controller:
    pixi run pytest tests/test_active_rows.py --transport=serial --port <device>
"""

import struct
import time

import pytest

from .commands import (
    ALL_ON_CMD,
    FEATURE_PANEL_IDENTITY,
    FEATURE_PANEL_INVENTORY,
    GET_ACTIVE_ROWS_CMD,
    GET_CONTROLLER_INFO_CMD,
    GET_FIRMWARE_VERSION_CMD,
    GET_PANEL_IDENTITY_CMD,
    SET_ACTIVE_ROWS_CMD,
    STOP_DISPLAY_CMD,
    STREAM_FRAME_CMD,
    controller_features,
)
from .panel_identity_codec import parse_summary as parse_identity_summary
from .test_panel_inventory import (
    FINGERPRINTED,
    FLAG_BOOT_SCAN_PENDING,
    FLAG_FP_IN_PROGRESS,
    FLAG_FP_VALID,
    PRESENT,
    read_all,
    read_page,
    scan,
)
from .transport import build_frame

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
    return transport.exchange(build_frame(STREAM_FRAME_CMD, frame), 5.0)[0]


def _panel_list(transport, has_identity, timeout_s=90.0):
    """(inventory header, status per panel, panels with a full identity) once no scan or sweep is due or running."""
    deadline = time.monotonic() + timeout_s
    while True:
        st, hdr, _ = read_page(transport, timeout=4.0)   # a scan or a sweep step can hold the reply for seconds
        assert st == 0
        busy, full = hdr["flags"] & (FLAG_BOOT_SCAN_PENDING | FLAG_FP_IN_PROGRESS), 0
        if not busy and has_identity:
            st, _, payload, _ = transport.command(GET_PANEL_IDENTITY_CMD, timeout=4.0)
            assert st == 0
            identity = parse_identity_summary(payload)
            busy, full = identity.active, identity.full
        if not busy:
            hdr, entries = read_all(transport)
            return hdr, [status for status, _ in entries], full
        assert time.monotonic() < deadline, "the panel scan or a sweep after it did not end"
        time.sleep(0.1)


@pytest.fixture(scope="module", autouse=True)
def panel_list(transport):
    """A change of the rows clears the panel list and the panels' identity: read them again at the end.

    Fails when a panel that answered before does not answer now, or lost its fingerprint or identity.
    The identity is read again only if every panel that answered had given it before; in another case
    it stays unread until a 0xD0 action 2.
    """
    st, _, payload, _ = transport.command(GET_CONTROLLER_INFO_CMD, timeout=4.0)
    assert st == 0
    features = controller_features(payload)
    if not features >> FEATURE_PANEL_INVENTORY & 1:
        yield
        return
    has_identity = bool(features >> FEATURE_PANEL_IDENTITY & 1)
    assert transport.command(STOP_DISPLAY_CMD, timeout=4.0)[0] == 0   # a sweep waits for as long as a display runs
    hdr, before, full = _panel_list(transport, has_identity)
    yield
    assert transport.command(STOP_DISPLAY_CMD, timeout=4.0)[0] == 0
    now_hdr, now, _ = _panel_list(transport, has_identity)
    if now_hdr["scan_id"] == hdr["scan_id"] or not any(before):   # the list was not touched, or there was none
        return
    assert scan(transport, 1 if hdr["flags"] & FLAG_FP_VALID else 0)[0] == 0
    _, now, now_full = _panel_list(transport, has_identity)
    asked, answers = False, [n for n, s in enumerate(now, 1) if s >= PRESENT]
    # Panel firmware without the identity query shows PE04 when asked: only when every panel that was there
    # gave its identity before, and no other panel has come since.
    if full and full == sum(s >= PRESENT for s in before) and all(before[n - 1] >= PRESENT for n in answers):
        assert scan(transport, 2)[0] == 0
        _, now, now_full = _panel_list(transport, has_identity)
        asked = True
    lost = [n for n, (b, s) in enumerate(zip(before, now, strict=True), 1)
            if (b >= PRESENT and s < PRESENT) or (b in FINGERPRINTED and s not in FINGERPRINTED)]
    assert not lost, f"panels that answered before and do not now, or lost their fingerprint: {lost}"
    assert not asked or now_full >= full, f"identity read from {now_full} panels, {full} before"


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
