"""A pattern with more panel rows than the controller drives is played: rows 1..driven are
sent, the others skipped (feature bit 17, src/PatternFit.h). HARDWARE test.

    pixi run pytest tests/test_larger_pattern.py --transport=serial --port <device> \
        --pat tests/data/G6_2x10_grating_rotation_20px_range6.pat

`--pat` must be a 16-level pattern that stores a range and has the controller's columns; the
test makes its own files from it (tests/pattern_rows.py), uploads them (names lgpat_*.pat)
and deletes them again after each test; it writes the upload staging file (pattern.temp), reads
the telemetry ring empty and turns the telemetry event records on. The tests with a
larger pattern need room for one more row: (active rows + 1) x columns must be 48 panels or
fewer, so on a 4 x 10 or 4 x 12 build set fewer active rows first (0xD3); the refusal tests run
at any setting. What the test cannot see is which panels light up, and it does not measure
frame timing (tests/test_lab385_open_loop_frames.py does, with a larger pattern as --pat it
would measure this path). It proves that the rows that are not driven are not looked at for
the range (their blocks hold a byte the controller would refuse in a row it sends), that
their bytes are still covered by the frame CRC, that the frames advance, and that telemetry
marks the open (sd_layout bit 4).
"""
import struct
import time

import pytest

from . import pattern_rows as pr
from .commands import (DELETE_PATTERN_FILE_CMD, FEATURE_LARGER_PATTERN, GET_ACTIVE_ROWS_CMD, GET_CONTROLLER_INFO_CMD,
                       GET_FILE_COUNT_CMD, GET_FRAME_POSITION_CMD, GET_PATTERN_FILENAME_CMD, GET_PATTERN_INFO_CMD,
                       GET_TELEMETRY_BLOCK_CMD, SET_PATTERN_ID_CMD, SET_TELEMETRY_CMD, STOP_DISPLAY_CMD,
                       TRIAL_PARAMS_CMD, controller_features)
from .telemetry_codec import (NO_ACK, SET_FLAG_EVENTS, ST_ERROR_GLYPH, ST_SD_LAYOUT, build_get_block,
                              build_set_telemetry, parse_block)

CE_FRAME_CRC = 7    # constants.h ControllerError

BAD_BYTE = 200      # a duty, not a range: refused in a block that is sent


def _trial(transport, pat_id, rate=100, duration_ticks=100):
    return transport.command(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", pat_id, rate, 0, 0, duration_ticks),
                             timeout=10.0)


def _name(transport, idx):
    st, _, q, _ = transport.command(GET_PATTERN_FILENAME_CMD, struct.pack("<H", idx))
    return bytes(q)[1:].decode("ascii", "replace") if st == 0 else None


def _drain(transport, ack=NO_ACK):
    """Every telemetry record from `ack` on, acknowledged: (records, ack)."""
    recs = []
    for _ in range(4096):
        st, _, p, _ = transport.command(GET_TELEMETRY_BLOCK_CMD, build_get_block(ack))
        assert st == 0
        hdr, r = parse_block(bytes(p))
        recs.extend(r)
        if r:
            ack = r[-1].seq
        if not hdr.more:
            if ack != NO_ACK:
                transport.command(GET_TELEMETRY_BLOCK_CMD, build_get_block(ack, 0))
            return recs, ack
    raise AssertionError("the telemetry ring never emptied")


@pytest.fixture(scope="module")
def arena(transport, pat_data):
    if pat_data is None:
        pytest.skip("--pat not provided")
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    if st != 0 or not controller_features(bytes(info)) & (1 << FEATURE_LARGER_PATTERN):
        pytest.skip("this firmware does not play larger patterns (feature bit 17)")
    st, _, p, _ = transport.command(GET_ACTIVE_ROWS_CMD)
    assert st == 0
    rows, cols = p[0], p[2]
    frames, prow, pcol = pr.geometry(pat_data)
    if pcol != cols or prow < 1:
        pytest.skip(f"--pat is {prow} x {pcol} panels, the controller has {cols} columns")
    transport.command(STOP_DISPLAY_CMD)
    return rows, cols


def _room(arena):
    rows, cols = arena
    if (rows + 1) * cols > 48:
        pytest.skip(f"no room for a pattern with {rows + 1} rows: set fewer active rows (0xD3)")


def _names(transport):
    st, _, p, _ = transport.command(GET_FILE_COUNT_CMD)
    assert st == 0
    return {i: _name(transport, i) for i in range(1, struct.unpack_from("<H", bytes(p))[0] + 1)}


@pytest.fixture
def upload(transport, arena):
    """upload(data, name) -> pattern index. The controller may store the file under another
    name (X001_<name> when <name> exists). After each test the files that were not on the card
    before it and whose names end in the test's own names are deleted, each looked up again by
    name (an index moves when the list changes). A file that was there before is never deleted."""
    before = set(_names(transport).values())
    asked = []

    def _upload(data, name):
        asked.append(name)
        st, _, _, _ = transport.upload_file(0, data, timeout=120.0)
        assert st == 0, f"upload of {name} failed"
        st, _, payload, _ = transport.rename_file(0, name)
        assert st == 0, f"rename to {name} failed"
        idx = struct.unpack_from("<H", bytes(payload[:2]))[0]
        stored = _name(transport, idx)
        assert stored is not None and stored.endswith(name), f"index {idx} is {stored!r}, not the file just stored"
        return idx

    yield _upload
    transport.command(STOP_DISPLAY_CMD)
    for _ in range(len(asked) + 1):
        mine = [(i, n) for i, n in _names(transport).items()
                if n not in before and n is not None and any(n.endswith(a) for a in asked)]
        if not mine:
            break
        st, _, _, _ = transport.command(DELETE_PATTERN_FILE_CMD, struct.pack("<H", mine[0][0]), timeout=10.0)
        assert st == 0, f"could not delete {mine[0][1]}"


@pytest.fixture(scope="module", autouse=True)
def events_on(transport, arena):
    """The layout and error records this file reads need the event records (the state after boot)."""
    st, _, _, _ = transport.command(SET_TELEMETRY_CMD, build_set_telemetry(SET_FLAG_EVENTS, 0))
    assert st == 0


@pytest.fixture(autouse=True)
def stop_after(transport):
    yield
    transport.command(STOP_DISPLAY_CMD)
    time.sleep(0.05)


def test_more_rows_is_played_and_the_other_rows_are_not_looked_at(transport, arena, upload, pat_data):
    _room(arena)
    rows, cols = arena
    if pr.geometry(pat_data)[0] < 3:
        pytest.skip("--pat has fewer than 3 frames: the frame position cannot show playback")
    # Rows 1..driven as in --pat; the row behind them holds a byte the controller refuses when it sends it.
    data = pr.reshape(pat_data, rows + 1, cols, last_byte=BAD_BYTE, last_byte_rows=(rows,))
    idx = upload(data, "lgpat_more.pat")
    st, _, p, _ = transport.command(GET_PATTERN_INFO_CMD, struct.pack("<H", idx))
    f = struct.unpack("<HBBBBBIBB", bytes(p))
    assert st == 0 and (f[2], f[3]) == (rows + 1, cols), f"0x88 must report the file's size, got {f}"
    _, ack = _drain(transport)
    st, _, p, _ = _trial(transport, idx)
    assert st == 0, f"a pattern with one more row was refused: {bytes(p)!r}"
    seen = set()
    for _ in range(30):
        st, _, p, _ = transport.command(GET_FRAME_POSITION_CMD)
        cur, count = struct.unpack_from("<HH", bytes(p))
        assert st == 0 and count == pr.geometry(data)[0] and cur < count
        seen.add(cur)
        time.sleep(0.013)
    assert len(seen) >= 3, f"the frame position did not move: {sorted(seen)}"
    transport.command(STOP_DISPLAY_CMD)
    layout = [r.fields for r in _drain(transport, ack)[0] if r.fields.get("kind") == ST_SD_LAYOUT]
    assert layout and layout[-1]["rows_skipped"], f"telemetry does not say that rows were skipped: {layout}"
    st, _, p, _ = transport.command(SET_PATTERN_ID_CMD, struct.pack("<H", idx))
    assert st == 0, f"0x03 refused the larger pattern: {bytes(p)!r}"


def test_a_bad_byte_in_a_row_that_is_sent_is_still_refused(transport, arena, upload, pat_data):
    _room(arena)
    rows, cols = arena
    data = pr.reshape(pat_data, rows + 1, cols, last_byte=BAD_BYTE, last_byte_rows=(rows - 1,))
    idx = upload(data, "lgpat_bad.pat")
    st, _, p, _ = _trial(transport, idx)
    assert st == 1 and b"duty" in bytes(p), f"expected the old-file refusal, got status {st} {bytes(p)!r}"
    time.sleep(1.0)


def test_a_damaged_row_that_is_not_sent_is_still_refused(transport, arena, upload, pat_data):
    _room(arena)
    rows, cols = arena
    data = bytearray(pr.reshape(pat_data, rows + 1, cols))
    # One pixel byte of frame 0 in the row behind the driven ones, the frame's CRC left as it was.
    data[pr.HEADER + pr.PREFIX + rows * cols * pr.BLOCK + 20] ^= 0x01
    idx = upload(bytes(data), "lgpat_crc.pat")
    _, ack = _drain(transport)
    st, _, p, _ = _trial(transport, idx)
    assert st == 1 and b"load failed" in bytes(p), f"a frame with a wrong CRC was played: status {st} {bytes(p)!r}"
    glyphs = [r.fields["code"] for r in _drain(transport, ack)[0] if r.fields.get("kind") == ST_ERROR_GLYPH]
    assert glyphs == [CE_FRAME_CRC], f"refused, but not for the frame CRC: error records {glyphs}"
    time.sleep(1.0)


def test_exact_size_has_no_rows_skipped_flag(transport, arena, upload, pat_data):
    rows, cols = arena
    idx = upload(pr.reshape(pat_data, rows, cols), "lgpat_same.pat")
    _, ack = _drain(transport)
    st, _, p, _ = _trial(transport, idx)
    assert st == 0, f"a pattern of the controller's own size was refused: {bytes(p)!r}"
    transport.command(STOP_DISPLAY_CMD)
    layout = [r.fields for r in _drain(transport, ack)[0] if r.fields.get("kind") == ST_SD_LAYOUT]
    assert layout and not layout[-1]["rows_skipped"], layout


def test_other_columns_are_refused_with_both_sizes(transport, arena, upload, pat_data):
    rows, cols = arena
    idx = upload(pr.reshape(pat_data, rows, cols - 1), "lgpat_cols.pat")
    st, _, p, _ = _trial(transport, idx)
    text = bytes(p).decode("ascii", "replace")
    assert st == 1 and "load failed" in text and f"{rows} x {cols - 1} panels" in text and f"drives {rows} x {cols}" in text, text
    time.sleep(1.0)


def test_fewer_rows_are_refused_with_both_sizes(transport, arena, upload, pat_data):
    rows, cols = arena
    if rows < 2:
        pytest.skip("the controller drives one row: no pattern has fewer")
    idx = upload(pr.reshape(pat_data, rows - 1, cols), "lgpat_less.pat")
    st, _, p, _ = _trial(transport, idx)
    text = bytes(p).decode("ascii", "replace")
    assert st == 1 and f"{rows - 1} x {cols} panels" in text and f"drives {rows} x {cols}" in text, text
    time.sleep(1.0)
