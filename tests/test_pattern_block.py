"""HIL tests for GET_PATTERN_BLOCK (0x8C): read a pattern file in framed blocks.

Why the command exists: the 0x84 download streams the whole file as raw bytes.
A browser on macOS reads the port in a tty mode (PARMRK) whose kernel input
queue holds about 1 KB, so a fast stream loses bytes there, and lost bytes in
0xFF-rich data read as a serial break. With 0x8C the host asks for one block
at a time, so no more than one framed reply (at most 200 bytes) is ever in
flight.

Wire:
  request  [08 8C idx_lo idx_hi off_b0 off_b1 off_b2 off_b3 len]   idx 1-based
  reply    framed, payload = file size u32 LE, the request's offset u32 LE,
           pattern-list generation u16 LE, the request's index u16 LE, then up
           to min(len, 184) bytes

Indexes 0xFF00 and 0xFF01 are the card's /MANIFEST.bin and /MANIFEST.txt, read
the same way (status 5 when the file is not on the card). With them a host can
build the ZIP that GET_SD_ARCHIVE (0x8A) streams from block reads alone.

The echoed index and offset let a host refuse a reply that belongs to an
earlier request. The generation changes when a pattern file is added, deleted,
renamed or rewritten; a host that sees it change between two blocks starts
over.

Most tests do not write to the SD card: they use a pattern that is already on
it and skip when there is none. Two exceptions: one test turns the display on
for a moment (ALL_ON, like the 0x84 guard test), and
test_generation_changes_with_the_files uploads one small pattern, renames and
rewrites it, and deletes it again.

Run one file on a bench controller (never the whole serial suite there, it
formats the SD card):
    pixi run pytest tests/test_pattern_block.py --transport=serial
"""

import hashlib
import struct
import time
import zlib
from pathlib import Path

import pytest

from .commands import (
    ALL_ON_CMD,
    DELETE_PATTERN_FILE_CMD,
    FEATURE_PATTERN_BLOCK_READ,
    GET_CONTROLLER_INFO_CMD,
    GET_FILE_COUNT_CMD,
    GET_PATTERN_BLOCK_CMD,
    GET_PATTERN_FILE_CMD,
    GET_PATTERN_FILENAME_CMD,
    GET_PATTERN_INFO_CMD,
    GET_SD_ARCHIVE_CMD,
    STOP_DISPLAY_CMD,
    controller_features,
)

CE_SD_FILE_ERROR = 5         # ControllerError enum, src/constants.h
CE_DISPLAY_ACTIVE = 10
ROOT_FILE_BASE = 0xFF00      # CommandProcessor::kBlockRootFileBase
ROOT_FILES = ("MANIFEST.bin", "MANIFEST.txt")   # index ROOT_FILE_BASE + position
ARCHIVE_MAX_ENTRIES = 258    # CommandProcessor::kArchiveMaxEntries
GRATING_PAT = Path(__file__).parent / "data" / "G6_2x10_grating_rotation_20px_50pct.pat"   # ~81 KB
BLOCK_MAX = 184              # CommandProcessor::kBlockMaxBytes
BLOCK_HEADER = 12            # file size u32, offset u32, generation u16, index u16
MAX_TEST_FILE_BYTES = 2 * 1024 * 1024   # keep the whole-file comparison short
MAX_ARCHIVE_TEST_BYTES = 64 * 1024 * 1024   # whole card by blocks: about 1 s per 1 to 2 MB over USB serial


def _block(transport, idx: int, offset: int, length: int):
    """One 0x8C request. Returns (status, file_size or None, data, payload).
    Every good reply must echo the request's index and offset."""
    st, echo, payload, _ = transport.command(
        GET_PATTERN_BLOCK_CMD, struct.pack("<HIB", idx, offset, length), timeout=5.0,
    )
    assert echo == GET_PATTERN_BLOCK_CMD
    if st != 0:
        return st, None, b"", bytes(payload)
    assert len(payload) >= BLOCK_HEADER, f"short block reply: {bytes(payload).hex()}"
    file_size, got_offset, _, got_idx = struct.unpack_from("<IIHH", payload, 0)
    assert got_offset == offset, f"reply for offset {got_offset}, asked for {offset}"
    assert got_idx == idx, f"reply for index {got_idx}, asked for {idx}"
    return st, file_size, bytes(payload[BLOCK_HEADER:]), bytes(payload)


def _generation(transport, idx: int) -> int:
    """The pattern-list generation, from a block request for no bytes."""
    st, _, _, payload = _block(transport, idx, 0, 0)
    assert st == 0
    return struct.unpack_from("<H", payload, 8)[0]


def _file_count(transport) -> int:
    st, _, payload, _ = transport.command(GET_FILE_COUNT_CMD, timeout=5.0)
    assert st == 0
    return struct.unpack_from("<H", payload, 0)[0]


def _file_size(transport, idx: int):
    """File size from GET_PATTERN_INFO (u32 LE at payload offset 7), or None
    when the file has no valid pattern header."""
    st, _, payload, _ = transport.command(
        GET_PATTERN_INFO_CMD, struct.pack("<H", idx), timeout=5.0,
    )
    if st != 0 or len(payload) < 11:
        return None
    return struct.unpack_from("<I", payload, 7)[0]


@pytest.fixture(scope="module")
def sd_pattern(transport):
    """(index, size) of the smallest pattern already on the SD card."""
    transport.command(STOP_DISPLAY_CMD)
    best = None
    for idx in range(1, _file_count(transport) + 1):
        size = _file_size(transport, idx)
        if size is None or size == 0 or size > MAX_TEST_FILE_BYTES:
            continue
        if best is None or size < best[1]:
            best = (idx, size)
    if best is None:
        pytest.skip("no pattern file of a usable size on the SD card")
    return best


def test_feature_bit_is_reported(transport):
    """GET_CONTROLLER_INFO (0xC2) reports feature bit 13, which is how a host
    decides to use block reads (an unknown opcode shows an error on the arena,
    so hosts must not probe by sending 0x8C)."""
    st, _, payload, _ = transport.command(GET_CONTROLLER_INFO_CMD, timeout=5.0)
    assert st == 0
    assert controller_features(payload) & (1 << FEATURE_PATTERN_BLOCK_READ)


def test_blocks_equal_the_stream_download(transport, sd_pattern):
    """The file read block by block is the file 0x84 streams."""
    idx, size = sd_pattern
    got = bytearray()
    while len(got) < size:
        st, file_size, data, _ = _block(transport, idx, len(got), BLOCK_MAX)
        assert st == 0
        assert file_size == size
        assert 0 < len(data) <= BLOCK_MAX
        got += data
    assert len(got) == size

    st, echo, stream, _ = transport.download_file(idx, timeout=60.0)
    assert st == 0 and echo == GET_PATTERN_FILE_CMD
    assert bytes(got) == stream


def test_block_at_an_arbitrary_offset(transport, sd_pattern):
    """A block may start anywhere, in any order, and a short request returns
    exactly the bytes asked for."""
    idx, size = sd_pattern
    st, _, whole, _ = transport.download_file(idx, timeout=60.0)
    assert st == 0
    for offset, length in ((size - 1, 1), (0, 7), (size // 2, 50), (3, BLOCK_MAX)):
        st, file_size, data, _ = _block(transport, idx, offset, length)
        assert st == 0 and file_size == size
        assert data == whole[offset:offset + length]


def test_length_is_capped(transport, sd_pattern):
    """A request for more than 184 bytes returns at most 184: the framed reply
    has to fit the controller's 200-byte response buffer."""
    idx, size = sd_pattern
    st, file_size, data, _ = _block(transport, idx, 0, 255)
    assert st == 0 and file_size == size
    assert len(data) == min(BLOCK_MAX, size)


def test_end_of_file(transport, sd_pattern):
    """A block that crosses the end is short, offset == size returns the size
    alone, and an offset past the end is an error."""
    idx, size = sd_pattern
    tail = min(10, size)
    st, file_size, data, _ = _block(transport, idx, size - tail, BLOCK_MAX)
    assert st == 0 and file_size == size and len(data) == tail

    st, file_size, data, _ = _block(transport, idx, size, BLOCK_MAX)
    assert st == 0 and file_size == size and data == b""

    for offset in (size + 1, 0xFFFFFFFF):
        st, _, _, payload = _block(transport, idx, offset, BLOCK_MAX)
        assert st != 0
        assert b"Offset past the end" in payload


def test_zero_length_request(transport, sd_pattern):
    """len 0 returns the header alone: a cheap way to ask for the size."""
    idx, size = sd_pattern
    st, file_size, data, _ = _block(transport, idx, 0, 0)
    assert st == 0 and file_size == size and data == b""


def test_index_out_of_range(transport):
    count = _file_count(transport)
    for idx in (0, count + 1, ROOT_FILE_BASE - 1, ROOT_FILE_BASE + len(ROOT_FILES), 0xFFFF):
        st, _, _, payload = _block(transport, idx, 0, BLOCK_MAX)
        assert st != 0, f"index {idx} was accepted"
        assert b"Index out of range" in payload


def test_wrong_frame_length_is_refused(transport, sd_pattern):
    """The command takes exactly seven parameter bytes."""
    idx, size = sd_pattern
    for params in (struct.pack("<HI", idx, 0), struct.pack("<HIBB", idx, 0, 10, 0)):
        st, echo, _, _ = transport.command(GET_PATTERN_BLOCK_CMD, params, timeout=5.0)
        assert echo == GET_PATTERN_BLOCK_CMD
        assert st != 0
    st, file_size, _, _ = _block(transport, idx, 0, BLOCK_MAX)
    assert st == 0 and file_size == size, "a refused request broke the next good one"


def test_other_commands_between_blocks(transport, sd_pattern):
    """Any other command closes the open file; the next block reopens it and
    the read carries on from the offset the host asks for."""
    idx, size = sd_pattern
    st, _, first, _ = _block(transport, idx, 0, BLOCK_MAX)
    assert st == 0
    assert _file_count(transport) >= idx
    st, file_size, second, _ = _block(transport, idx, len(first), BLOCK_MAX)
    assert st == 0 and file_size == size

    st, _, whole, _ = transport.download_file(idx, timeout=60.0)
    assert st == 0
    assert first + second == whole[:len(first) + len(second)]


def test_read_resumes_after_the_idle_close(transport, sd_pattern):
    """The controller closes the file after 2 s without a block request. A host
    that pauses longer carries on from its offset all the same."""
    idx, size = sd_pattern
    st, _, whole, _ = transport.download_file(idx, timeout=60.0)
    assert st == 0
    st, _, first, _ = _block(transport, idx, 0, BLOCK_MAX)
    assert st == 0
    time.sleep(2.5)
    st, file_size, second, _ = _block(transport, idx, len(first), BLOCK_MAX)
    assert st == 0 and file_size == size
    assert first + second == whole[:len(first) + len(second)]


def test_two_files_in_turn(transport, sd_pattern):
    """Blocks of two files asked for in turn each come from the right file."""
    idx, size = sd_pattern
    other = next(
        (i for i in range(1, _file_count(transport) + 1)
         if i != idx and 0 < (_file_size(transport, i) or 0) <= MAX_TEST_FILE_BYTES),
        None,
    )
    if other is None:
        pytest.skip("needs two pattern files of a usable size on the SD card")
    head = {}
    for i in (idx, other):
        st, echo, data, _ = transport.download_file(i, timeout=120.0)
        assert st == 0
        head[i] = data[:2 * BLOCK_MAX]
    got = {idx: b"", other: b""}
    for _ in range(2):
        for i in (idx, other):
            st, _, data, _ = _block(transport, i, len(got[i]), BLOCK_MAX)
            assert st == 0
            got[i] += data
    for i in (idx, other):
        assert got[i] == head[i][:len(got[i])]


def test_generation_is_stable_without_changes(transport, sd_pattern):
    """Reading, and commands that change no file, leave the generation alone."""
    idx, _ = sd_pattern
    g0 = _generation(transport, idx)
    st, _, _, _ = _block(transport, idx, 0, BLOCK_MAX)
    assert st == 0
    assert _file_count(transport) >= idx
    assert _file_size(transport, idx) is not None
    st, _, _, _ = transport.download_file(idx, timeout=60.0)
    assert st == 0
    assert _generation(transport, idx) == g0


def test_generation_changes_with_the_files(transport, sd_pattern):
    """Every change that can make an index name other bytes changes the
    generation: a new file, a rename, a rewrite in place, a staging upload, a
    delete, and a rewrite of the manifest files alone. Writes one small file to the SD card and removes it again."""
    idx, _ = sd_pattern
    data = GRATING_PAT.read_bytes()
    seen = [_generation(transport, idx)]

    def changed(what):
        g = _generation(transport, 1)
        assert g != seen[-1], f"{what} did not change the generation"
        seen.append(g)

    new_idx = None
    try:
        st, _, _, _ = transport.upload_file(0, data, timeout=120.0)
        assert st == 0
        changed("an upload to the staging file")
        st, _, payload, _ = transport.rename_file(0, "blkgen_a.pat")
        assert st == 0
        new_idx = struct.unpack_from("<H", payload, 0)[0]
        changed("a new file")
        st, _, payload, _ = transport.rename_file(new_idx, "blkgen_b.pat")
        assert st == 0
        new_idx = struct.unpack_from("<H", payload, 0)[0]
        changed("a rename")
        st, _, _, _ = transport.upload_file(new_idx, data, timeout=120.0)
        assert st == 0
        changed("a rewrite in place")
    finally:
        if new_idx is not None:
            st, _, _, _ = transport.command(
                DELETE_PATTERN_FILE_CMD, struct.pack("<H", new_idx), timeout=10.0,
            )
            assert st == 0, "could not delete the test file blkgen_*.pat"
    changed("a delete")
    # Deleting the staging file changes no pattern, but it rewrites the manifest
    # files, which a host may be reading in blocks.
    st, _, _, _ = transport.upload_file(0, data, timeout=120.0)
    assert st == 0
    changed("a second upload to the staging file")
    st, _, _, _ = transport.command(DELETE_PATTERN_FILE_CMD, struct.pack("<H", 0), timeout=10.0)
    assert st == 0, "could not delete the staging file"
    changed("deleting the staging file")


def test_block_refused_while_display_active(transport, sd_pattern):
    """Same guard as the 0x84 download: no SD read while a display runs."""
    idx, size = sd_pattern
    try:
        st_on, _, _, _ = transport.command(ALL_ON_CMD)
        assert st_on == 0
        st, _, data, _ = _block(transport, idx, 0, BLOCK_MAX)
        assert st == CE_DISPLAY_ACTIVE, f"expected CE_DISPLAY_ACTIVE, got status={st}"
        assert data == b""
    finally:
        transport.command(STOP_DISPLAY_CMD)
    st, file_size, _, _ = _block(transport, idx, 0, BLOCK_MAX)
    assert st == 0 and file_size == size


# ---------------------------------------------------------------------------
# Manifest files and the archive built from blocks
# ---------------------------------------------------------------------------

def store_zip(entries) -> bytes:
    """The ZIP that GET_SD_ARCHIVE streams, built from (name, bytes) pairs in
    order: stored entries with data descriptors, all dates and attributes zero
    (CommandProcessor::serviceArchive). webDisplayTools builds the same bytes in
    js/arena-wire-g6.js (buildSdArchiveZip); STORE_ZIP_GOLDEN ties the two."""
    out = bytearray()
    central = bytearray()
    for name, data in entries:
        raw = name.encode("latin-1")   # one byte per character, as the card gives the name
        crc = zlib.crc32(data) & 0xFFFFFFFF
        offset = len(out)
        out += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0x0008, 0, 0, 0, 0, 0, 0, len(raw), 0) + raw
        out += data
        out += struct.pack("<IIII", 0x08074B50, crc, len(data), len(data))
        central += struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50, 20, 20, 0x0008, 0, 0, 0, crc, len(data), len(data),
            len(raw), 0, 0, 0, 0, 0, offset,
        ) + raw
    cd_offset = len(out)
    out += central
    out += struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries), len(central), cd_offset, 0)
    return bytes(out)


# SHA-256 of store_zip(STORE_ZIP_SAMPLE). The same sample and hash are in
# webDisplayTools tests/test-pattern-block-read.js, so the two builders agree.
STORE_ZIP_SAMPLE = (
    ("MANIFEST.bin", bytes([2, 0, 0, 0, 0, 0])),
    ("MANIFEST.txt", b"Pattern Set\n"),
    ("patterns/a.pat", bytes(range(256)) * 3),
    ("patterns/empty.pat", b""),
)
STORE_ZIP_GOLDEN = "9a58610a070061001022025493a0fe988f97614575a7b29803ef2119ef2d553d"


def test_store_zip_matches_the_shared_sample():
    """No hardware: the builder used below is the one the web page mirrors."""
    assert hashlib.sha256(store_zip(STORE_ZIP_SAMPLE)).hexdigest() == STORE_ZIP_GOLDEN


def _read_blocks(transport, idx: int):
    """A whole file by blocks. Returns (status, bytes, generation)."""
    got = bytearray()
    size = None
    generation = None
    while size is None or len(got) < size:
        st, file_size, data, payload = _block(transport, idx, len(got), BLOCK_MAX)
        if st != 0:
            # Only the first request may say "not on the card": a file that goes
            # away after it gave bytes is an error, never a file to leave out.
            assert size is None, f"index {idx:#x}: status {st} after {len(got)} bytes"
            return st, b"", None
        gen = struct.unpack_from("<H", payload, 8)[0]
        if size is None:
            size, generation = file_size, gen
        assert file_size == size and gen == generation
        if size == 0:
            break
        assert 0 < len(data) <= BLOCK_MAX
        got += data
    return 0, bytes(got), generation


def _pattern_name(transport, idx: int) -> str:
    st, _, payload, _ = transport.command(GET_PATTERN_FILENAME_CMD, struct.pack("<H", idx), timeout=5.0)
    assert st == 0
    return bytes(payload[1:1 + payload[0]]).decode("latin-1")


def _block_size(transport, idx: int):
    """The size of a file from a block request for no bytes (None: not on the card)."""
    st, file_size, _, payload = _block(transport, idx, 0, 0)
    if st == CE_SD_FILE_ERROR:
        return None
    assert st == 0, f"index {idx:#x}: status {st}, {payload!r}"
    return file_size


def test_manifest_index_reads_the_manifest(transport):
    """0xFF00 / 0xFF01 answer with the manifest or with 'not on the card'."""
    transport.command(STOP_DISPLAY_CMD)
    seen = 0
    for pos, name in enumerate(ROOT_FILES):
        st, file_size, _, payload = _block(transport, ROOT_FILE_BASE + pos, 0, BLOCK_MAX)
        if st == 0:
            seen += 1
            assert file_size is not None
        else:
            assert st == CE_SD_FILE_ERROR, f"{name}: status {st}, {payload!r}"
            assert b"File not found" in payload
    if seen == 0:
        pytest.skip("no manifest file on the SD card")
    # MANIFEST.bin is [pattern count u16 LE][timestamp u32 = 0]: what the block
    # read returns is that file, not just a well-formed reply.
    st, data, _ = _read_blocks(transport, ROOT_FILE_BASE)
    if st == 0:
        assert len(data) == 6
        assert struct.unpack_from("<H", data, 0)[0] == _file_count(transport)


def test_blocks_rebuild_the_archive(transport):
    """Both manifests and every pattern, read in blocks and packed by
    store_zip(), are byte for byte the ZIP that 0x8A streams."""
    transport.command(STOP_DISPLAY_CMD)
    count = _file_count(transport)
    if count == 0:
        pytest.skip("no pattern on the SD card (or no card): nothing to compare")
    # The real sizes, from block requests for no bytes (GET_PATTERN_INFO gives none
    # for a file whose header it cannot read), manifests included.
    sizes = [_block_size(transport, ROOT_FILE_BASE + pos) for pos in range(len(ROOT_FILES))]
    sizes += [_block_size(transport, idx) for idx in range(1, count + 1)]
    total = sum(n or 0 for n in sizes)
    if count > ARCHIVE_MAX_ENTRIES - len(ROOT_FILES) or total > MAX_ARCHIVE_TEST_BYTES:
        pytest.skip(f"SD card too large for this comparison ({count} files, {total} bytes)")

    entries = []
    generations = set()
    for pos, name in enumerate(ROOT_FILES):
        st, data, gen = _read_blocks(transport, ROOT_FILE_BASE + pos)
        if st == CE_SD_FILE_ERROR:
            continue
        assert st == 0
        entries.append((name, data))
        generations.add(gen)
    for idx in range(1, count + 1):
        st, data, gen = _read_blocks(transport, idx)
        assert st == 0
        entries.append(("patterns/" + _pattern_name(transport, idx), data))
        generations.add(gen)
    assert len(generations) == 1, f"the generation moved during the read: {generations}"
    assert _file_count(transport) == count, "the pattern list changed during the read"

    st, echo, stream, diag = transport.get_sd_archive(timeout=120.0)
    assert st == 0 and echo == GET_SD_ARCHIVE_CMD, f"GET_SD_ARCHIVE failed: {st}, {diag}"
    built = store_zip(entries)
    assert len(built) == len(stream)
    assert built == bytes(stream)
