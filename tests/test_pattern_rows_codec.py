"""Offline tests of tests/pattern_rows.py (the pattern files the larger-pattern hardware test
uploads). No controller and no serial port.

    pixi run pytest tests/test_pattern_rows_codec.py
"""
import importlib
import struct
import sys
from pathlib import Path

import pytest

from . import pattern_rows as pr

PAT = Path(__file__).resolve().parent / "data" / "G6_2x10_grating_rotation_20px_range6.pat"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench-10-10-v2"))
pat_to_range = importlib.import_module("pat_to_range")


def test_more_rows_keeps_the_first_rows_and_is_a_sound_file():
    d = PAT.read_bytes()
    big = pr.reshape(d, 4, 10)
    assert pr.geometry(big) == (20, 4, 10)
    assert len(big) == 18 + 20 * (4 + 40 * 203 + 2)
    assert big[11:17] == bytes([0xFF] * 5 + [0x00])
    for f in (0, 7, 19):
        old, new = pr.frame_blocks(d, f), pr.frame_blocks(big, f)
        assert new[:20] == old                       # rows 1 and 2: the file's own
        assert new[20:30] == old[:10] and new[30:] == old[:10]
    # The converter checks header CRC, frame CRCs and the parity of every block.
    assert pat_to_range.convert(big, 6)[0] == big


def test_marked_rows_have_the_byte_and_a_good_parity():
    big = pr.reshape(PAT.read_bytes(), 3, 10, last_byte=200, last_byte_rows=(2,))
    blocks = pr.frame_blocks(big, 5)
    assert {b[-1] for b in blocks[:20]} == {6} and {b[-1] for b in blocks[20:]} == {200}
    out, frames, rows, cols, old = pat_to_range.convert(big, 6)     # sound but for the byte
    assert (rows, cols, old) == (3, 10, {6, 200})


def test_fewer_rows_and_fewer_columns():
    d = PAT.read_bytes()
    one = pr.reshape(d, 1, 10)
    assert pr.geometry(one) == (20, 1, 10) and pr.frame_blocks(one, 3) == pr.frame_blocks(d, 3)[:10]
    narrow = pr.reshape(d, 2, 9)
    old, new = pr.frame_blocks(d, 3), pr.frame_blocks(narrow, 3)
    assert new == old[0:9] + old[10:19]
    assert struct.unpack_from("<H", narrow, 6)[0] == 20 and pat_to_range.convert(narrow, 6)[0] == narrow


def test_refuses_too_many_panels():
    with pytest.raises(ValueError):
        pr.reshape(PAT.read_bytes(), 5, 10)
