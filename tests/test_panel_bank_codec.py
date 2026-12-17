"""Offline tests of the bank-window codec (no hardware)."""

import struct

import pytest

from . import panel_bank_codec as c


def _reply(flags, amode, active, smode, stored, status=0):
    return bytes([status, 1, flags, amode]) + struct.pack("<4H", *active) + bytes([smode]) + struct.pack("<4H", *stored)


def test_get_without_stored_record():
    b = c.parse_get(_reply(c.FLAG_APPLIED | c.FLAG_MATCH_DEFAULT, 1, (4200, 5500, 12700, 22500), 0xFF, (0, 0, 0, 0)))
    assert b.active_mode == 1 and b.active_ns == (4200, 5500, 12700, 22500)
    assert not b.stored_valid and b.stored_mode is None and b.stored_ns is None


def test_get_with_stored_record():
    f = c.FLAG_APPLIED | c.FLAG_STORED_VALID | c.FLAG_MATCH_STORED
    b = c.parse_get(_reply(f, 1, (7700, 9900, 16100, 11300), 1, (7700, 9900, 16100, 11300)))
    assert b.stored_valid and b.stored_mode == 1 and b.stored_ns == b.active_ns


def test_get_wrong_length():
    with pytest.raises(ValueError):
        c.parse_get(bytes(20))


def test_build_set():
    assert c.build_set(1, 10, c.ACTION_STORE, 1, (4200, 5500, 12700, 22500)) == bytes.fromhex(
        "010a0101" "6810" "7c15" "9c31" "e457")
    assert len(c.build_set(3, 3, c.ACTION_ERASE)) == 12


def test_set_reply():
    r = c.parse_set_reply(bytes([11, 14, 3, 0, 0, 1, 0]))
    assert (r.first, r.last, r.ok) == (11, 14, 3) and not r.all_ok
    assert r.failed() == {13: "no valid reply"}
    with pytest.raises(ValueError):
        c.parse_set_reply(bytes([1, 4, 0, 0]))


def test_set_reply_count_must_match_results():
    with pytest.raises(ValueError):
        c.parse_set_reply(bytes([1, 1, 1, 3]))


def test_get_unknown_format():
    with pytest.raises(ValueError):
        c.parse_get(bytes([0, 2]) + bytes(19))
