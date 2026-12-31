"""File uploads in chunks: 0x87 begin, 0x89 chunk, 0x8B commit, 0x8D cancel (src/FileUpload.h).

Writes one small file, hil_upload.pat, and the staging file to the SD card and deletes both. The
panel firmware target is not written: only its refusals are tested here.
    pixi run pytest tests/test_file_upload.py --transport=serial
"""

import binascii
import random
import struct
import time

import pytest

from .commands import (ALL_OFF_CMD, ALL_ON_CMD, DELETE_PATTERN_FILE_CMD, GET_FILE_COUNT_CMD, GET_HEALTH_CMD,
                       GET_PATTERN_FILENAME_CMD, SET_PATTERN_FILENAME_CMD, SET_REFRESH_RATE_CMD, STOP_DISPLAY_CMD, STREAM_FRAME_CMD,
                       TRIAL_PARAMS_CMD, UPLOAD_BEGIN_CMD, UPLOAD_CANCEL_CMD, UPLOAD_CHUNK_CMD, UPLOAD_COMMIT_CMD)
from .transport import CHUNK, UPLOAD_FIRMWARE

WRONG_OFFSET, CE_SD_NOT_PRESENT, CE_FRAME_CRC, CE_DISPLAY_ACTIVE, CE_NO_UPLOAD, CE_UPLOAD_OPEN = 2, 4, 7, 10, 13, 15
NAME = "hil_upload.pat"
DATA = random.Random(1).randbytes(2 * CHUNK + 777)


def begin(t, target, data, size=None, crc=None):
    return t.command(UPLOAD_BEGIN_CMD, struct.pack("<HII", target, len(data) if size is None else size,
                                                   binascii.crc32(data) if crc is None else crc), 5.0)[0]


def chunk(t, at, data):
    """(status, next offset or text)"""
    st, _, p, _ = t.command(UPLOAD_CHUNK_CMD, struct.pack("<I", at) + data, 5.0)
    return st, struct.unpack("<I", p)[0] if st in (0, WRONG_OFFSET) else p


def commit(t):
    return t.command(UPLOAD_COMMIT_CMD, timeout=10.0)[0]


def send_all(t, data):
    for at in range(0, len(data), CHUNK):
        part = data[at:at + CHUNK]
        assert chunk(t, at, part) == (0, at + len(part))


def names(t):
    n = struct.unpack("<H", t.command(GET_FILE_COUNT_CMD, timeout=5.0)[2])[0]
    return [t.command(GET_PATTERN_FILENAME_CMD, struct.pack("<H", i + 1), 5.0)[2][1:].decode() for i in range(n)]


def delete(t, idx):
    return t.command(DELETE_PATTERN_FILE_CMD, struct.pack("<H", idx), 10.0)[0]


@pytest.fixture(autouse=True)
def card(transport):
    transport.command(STOP_DISPLAY_CMD)
    if begin(transport, 0, b"") == CE_SD_NOT_PRESENT:   # the card is asked for before the size
        pytest.skip("no SD card")
    transport.command(UPLOAD_CANCEL_CMD, timeout=5.0)
    yield
    transport.command(STOP_DISPLAY_CMD)
    transport.command(UPLOAD_CANCEL_CMD, timeout=5.0)
    delete(transport, 0)


@pytest.fixture
def pattern(transport):
    """The index of NAME on the card, holding DATA."""
    assert NAME not in names(transport), f"{NAME} is on the card already"
    assert transport.upload_file(0, DATA)[0] == 0
    st, _, p, _ = transport.rename_file(0, NAME)
    assert st == 0
    yield struct.unpack("<H", p)[0]
    transport.command(UPLOAD_CANCEL_CMD, timeout=5.0)
    assert delete(transport, names(transport).index(NAME) + 1) == 0


@pytest.mark.parametrize("size", [1, 511, 512, 513, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK, 70001])
def test_round_trip(transport, pattern, size):
    data = random.Random(size).randbytes(size)
    assert transport.upload_file(pattern, data)[0] == 0
    st, _, got, _ = transport.download_file(pattern)
    assert st == 0 and got == data


@pytest.mark.parametrize("length", [1000, 1024, 3])
def test_shorter_chunks(transport, pattern, length):
    data = DATA[:300 * length][:len(DATA)]
    assert transport.upload_file(pattern, data, chunk=length)[0] == 0
    assert transport.download_file(pattern)[2] == data


def test_the_old_file_stays_until_the_commit(transport, pattern):
    """Also: other commands and block reads work between two chunks."""
    new = DATA[::-1]
    assert begin(transport, pattern, new) == 0
    for at in range(0, len(new), CHUNK):
        assert chunk(transport, at, new[at:at + CHUNK])[0] == 0
        assert transport.command(GET_HEALTH_CMD)[0] == 0
        assert transport.download_file(pattern)[2] == DATA
    assert commit(transport) == 0
    assert transport.download_file(pattern)[2] == new


def test_cancel_and_a_new_begin_leave_the_old_file(transport, pattern):
    assert begin(transport, pattern, DATA[::-1]) == 0 and chunk(transport, 0, b"abc") == (0, 3)
    assert transport.command(UPLOAD_CANCEL_CMD)[0] == 0
    assert chunk(transport, 3, b"d")[0] == CE_NO_UPLOAD and commit(transport) == CE_NO_UPLOAD
    assert begin(transport, pattern, b"abc") == 0 and chunk(transport, 0, b"ab") == (0, 2)
    assert begin(transport, pattern, b"xyz") == 0 and chunk(transport, 0, b"x") == (0, 1)     # from the start again
    assert transport.command(UPLOAD_CANCEL_CMD)[0] == 0
    assert transport.command(UPLOAD_CANCEL_CMD)[0] == 0          # nothing open: no error
    assert transport.download_file(pattern)[2] == DATA


def test_the_last_chunk_once_more(transport, pattern):
    """Its reply was lost: the host sends it again, and the file is right all the same."""
    new = DATA[::-1]
    assert begin(transport, pattern, new) == 0
    for at in range(0, len(new), CHUNK):
        part = new[at:at + CHUNK]
        assert chunk(transport, at, part) == chunk(transport, at, part) == (0, at + len(part))
    assert commit(transport) == 0
    assert transport.download_file(pattern)[2] == new


def test_a_wrong_offset_names_the_right_one(transport, pattern):
    new = DATA[::-1]
    assert begin(transport, pattern, new) == 0
    assert chunk(transport, 5, new[5:50]) == (WRONG_OFFSET, 0)
    assert chunk(transport, 0, new[:100]) == (0, 100)
    for at in (0, 50, 101, 0xFFFFFFFF):
        assert chunk(transport, at, b"abc") == (WRONG_OFFSET, 100)
    assert chunk(transport, 100, new[100:200]) == (0, 200)
    assert chunk(transport, 100, new[100:200]) == (0, 200)
    for at in range(200, len(new), CHUNK):
        assert chunk(transport, at, new[at:at + CHUNK])[0] == 0
    assert commit(transport) == 0
    assert transport.download_file(pattern)[2] == new


def test_a_wrong_crc_or_size_changes_nothing(transport, pattern):
    assert begin(transport, pattern, b"abc", crc=1) == 0 and chunk(transport, 0, b"abc") == (0, 3)
    assert commit(transport) == CE_FRAME_CRC and commit(transport) == CE_NO_UPLOAD
    assert begin(transport, pattern, b"abc", size=4) == 0 and chunk(transport, 0, b"abc") == (0, 3)
    assert chunk(transport, 3, b"de")[0] == 1                    # more than the begin named
    assert commit(transport) == CE_FRAME_CRC
    assert transport.download_file(pattern)[2] == DATA


def test_refused_begins(transport):
    n = len(names(transport))
    assert begin(transport, n + 1, b"abc") == 1 and begin(transport, 0xFF00, b"abc") == 1
    assert begin(transport, 0, b"") == 1 and begin(transport, UPLOAD_FIRMWARE, b"") == 1
    assert transport.command(UPLOAD_BEGIN_CMD, bytes(9))[0] == 1
    assert begin(transport, 0, b"abc") == 0
    assert transport.command(UPLOAD_CHUNK_CMD, bytes(4))[0] == 1                  # no data
    assert transport.command(UPLOAD_CHUNK_CMD, bytes(4 + CHUNK + 1))[0] == 1      # too much


def test_only_stop_and_reads_run_during_an_upload(transport, pattern):
    """Everything else is refused, changes nothing and leaves the upload open."""
    new = DATA[:3 * 100]
    before = names(transport)
    assert begin(transport, pattern, new) == 0 and chunk(transport, 0, new[:100]) == (0, 100)
    for cmd, args in ((ALL_ON_CMD, bytes([6])), (ALL_OFF_CMD, b""), (DELETE_PATTERN_FILE_CMD, struct.pack("<H", pattern)),
                      (SET_PATTERN_FILENAME_CMD, struct.pack("<HB", pattern, 5) + b"x.pat"), (SET_REFRESH_RATE_CMD, b"\x90\x01"),
                      (TRIAL_PARAMS_CMD, bytes(11)), (STREAM_FRAME_CMD, b"FR\0\0" + bytes(1060)), (0x84, b"\x01\0")):
        assert transport.command(cmd, args, 5.0)[:2] == (CE_UPLOAD_OPEN, cmd)
    assert transport.command(STOP_DISPLAY_CMD)[0] == 0 and transport.command(GET_HEALTH_CMD)[0] == 0
    assert names(transport) == before
    assert chunk(transport, 100, new[100:200]) == (0, 200) and chunk(transport, 200, new[200:]) == (0, 300)
    assert commit(transport) == 0
    assert transport.command(ALL_OFF_CMD)[0] == 0
    assert transport.download_file(pattern)[2] == new


def test_a_commit_sent_again_is_answered(transport, pattern):
    """Its reply was lost."""
    new = DATA[::-1]
    assert transport.upload_file(pattern, new)[0] == 0
    st, _, p, _ = transport.command(UPLOAD_COMMIT_CMD, timeout=10.0)
    assert (st, struct.unpack("<I", p)[0]) == (0, binascii.crc32(new))
    assert begin(transport, pattern, b"") == 1 and commit(transport) == CE_NO_UPLOAD
    assert transport.download_file(pattern)[2] == new


def test_a_running_display_refuses_the_begin(transport, pattern):
    try:
        assert transport.command(ALL_ON_CMD, bytes([6]))[0] == 0      # the dimmest range
        assert begin(transport, pattern, b"abc") == CE_DISPLAY_ACTIVE
    finally:
        transport.command(STOP_DISPLAY_CMD)
    assert transport.download_file(pattern)[2] == DATA


def test_an_upload_left_alone_ends_after_30_s(transport, pattern):
    assert begin(transport, pattern, b"abc") == 0 and chunk(transport, 0, b"a") == (0, 1)
    time.sleep(27)
    assert chunk(transport, 1, b"b") == (0, 2)       # a chunk starts the time again
    time.sleep(32)
    assert commit(transport) == CE_NO_UPLOAD
    assert transport.download_file(pattern)[2] == DATA
