"""Panel identity, Triggered table and panel label: PANEL_INVENTORY_SCAN 0xD0 action 2,
GET_PANEL_BANK_WINDOWS 0xDC pages 1 and 2, GET_PANEL_IDENTITY 0xDE, SET_PANEL_TRIG_WINDOWS 0xDF,
SET_PANEL_INFO 0xD9 (src/PanelIdentity.h; 0xC2 feature bit 11).

The codec tests need nothing. The refusal tests need only a controller: nothing reaches a panel.
The panel tests need panels with the firmware release g6-panel-v0.9.0 or later (panel types). Name them:

    G6_ID_PANEL=3      one panel, 1-based: page reads, a session Triggered table, the sweep
    G6_ID_ALL=1        every responding panel runs that firmware: the sweep must read all of them in full
    G6_ID_STORE=1      also store and erase a Triggered table and a label on G6_ID_PANEL. This
                       writes the panel's flash; the tests put the panel back as it was. The
                       label test erases the label for a moment: the panel then has no type.

Every test that changes a panel restores what it found. The display is lit only with a dim frame
(gray level 1), never all-on. One limit of the panel protocol: a panel that runs the derived
Triggered table (nothing stored) can only be taken back to it with the erase action, so the session
test sends one erase to such a panel. It has no stored record, so nothing is lost.

Run this file alone against a bench controller:
    G6_ID_PANEL=3 G6_ID_ALL=1 pixi run pytest tests/test_panel_identity.py --transport=serial --port <device>
"""

import os
import time

import pytest

from . import panel_bank_codec as bank
from . import panel_identity_codec as ident
from .commands import (
    FEATURE_PANEL_IDENTITY,
    FEATURE_RANGE_BYTE,
    GET_ACTIVE_ROWS_CMD,
    GET_CONTROLLER_INFO_CMD,
    GET_PANEL_BANK_WINDOWS_CMD,
    GET_PANEL_IDENTITY_CMD,
    GET_PANEL_INVENTORY_CMD,
    PANEL_INVENTORY_SCAN_CMD,
    SET_PANEL_INFO_CMD,
    SET_PANEL_TRIG_WINDOWS_CMD,
    STOP_DISPLAY_CMD,
    STREAM_FRAME_CMD,
    controller_features,
)
from .test_stream_trigger import build_block, pack_gray_16
from .transport import build_frame

CE_DISPLAY_ACTIVE = 10
INVENTORY_FP_IN_PROGRESS = 0x04
INVENTORY_STATUS_PRESENT = 2   # per-panel status: 2 present, 3 match, 4 differs, 5 no reference (0, 1 = not there)
ACTION_SCAN_IDENTITY = 2
GOOD = (2000, 2500, 3000, 3500)
LABEL = (205, 0x00C0FFEE, 9850)   # type, serial, days since 2000-01-01


# ---- codec: no hardware -----------------------------------------------------

def test_config_checksum_known_value():
    """The tables of three types with their derived Triggered tables: values from the release notes of g6-panel-v0.9.0."""
    assert ident.config_checksum(1, (7700, 9900, 16100, 11300), True, (2567, 3300, 5367, 3767), 0, ident.DEAD_NS[205]) == 0x7BB8
    assert ident.config_checksum(1, (3200, 4500, 10200, 29900), True, (1067, 1500, 3400, 9967), 0, ident.DEAD_NS[204]) == 0x082A
    assert ident.config_checksum(0, (4200, 5500, 12700, 22500), True, (1400, 1833, 4233, 7500), 0, ident.DEAD_NS[103]) == 0xDB55
    # A table that is set, with either edge (computed by a second implementation, not read from a panel).
    assert ident.config_checksum(1, (7700, 9900, 16100, 11300), False, GOOD, 0, ident.DEAD_NS[205]) == 0x3967
    assert ident.config_checksum(1, (7700, 9900, 16100, 11300), False, GOOD, ident.TRIG_EDGE_RISING, ident.DEAD_NS[205]) == 0x18A3
    assert ident.crc16_ccitt_false(b"123456789") == 0x29B1


def test_parse_pages():
    trig = bytes.fromhex("02 07 00 3408 280a 1c0c 100e 00 3408 280a 1c0c 100e")
    t = ident.parse_trig_page(trig)
    assert t.active_ns == t.stored_ns == (2100, 2600, 3100, 3600) and t.stored_valid and not t.derived
    assert (t.active_edge, t.stored_edge) == (0, 0)
    rising = bytes.fromhex("02 07 01 3408 280a 1c0c 100e 01 3408 280a 1c0c 100e")
    t = ident.parse_trig_page(rising)
    assert (t.active_edge, t.stored_edge) == (ident.TRIG_EDGE_RISING, ident.TRIG_EDGE_RISING) and t.stored_valid
    derived = bytes.fromhex("02 09 00 070a e40c f714 b70e ff 0000 0000 0000 0000")
    t = ident.parse_trig_page(derived)
    assert t.derived and t.stored_ns is None and t.active_ns == (2567, 3300, 5367, 3767)
    assert (t.active_edge, t.stored_edge) == (0, None)
    info = bytes.fromhex("03 0f b3ea0a711f247dd4 cd00 d2040000 7a26 b87b")
    i = ident.parse_identity_page(info)
    assert i.chip_id.hex() == "b3ea0a711f247dd4" and i.label == (205, 1234, 9850) and i.config == 0x7BB8
    assert i.type_known and i.dead_ns == (39, 25, 26, 13)
    none = ident.parse_identity_page(bytes.fromhex("03 09 b3ea0a711f247dd4 0000 00000000 0000 b87b"))
    assert none.label is None and not none.type_known and none.dead_ns == (0, 0, 0, 0)
    unknown = ident.parse_identity_page(bytes.fromhex("03 0b b3ea0a711f247dd4 0500 d2040000 7a26 b87b"))
    assert unknown.label == (5, 1234, 9850) and not unknown.type_known and unknown.dead_ns == (0, 0, 0, 0)
    for page in ("03 03 b3ea0a711f247dd4 cd00 d2040000 7a26 9057",    # firmware from before the types
                 "03 0f b3ea0a711f247dd4 0500 d2040000 7a26 b87b"):   # a type that only the panel knows
        with pytest.raises(ValueError):
            ident.parse_identity_page(bytes.fromhex(page)).dead_ns
    with pytest.raises(ValueError):
        ident.parse_trig_page(info)
    with pytest.raises(ValueError):   # stored marker against the flags
        ident.parse_trig_page(bytes.fromhex("02 07 00 3408 280a 1c0c 100e ff 3408 280a 1c0c 100e"))


def test_builders_and_summary():
    assert ident.build_set_trig(3, 5, 1, GOOD) == bytes.fromhex("03 05 01 d007 c409 b80b ac0d")
    assert ident.build_set_trig(3, 5, 1, GOOD, edge=0) == bytes.fromhex("03 05 01 d007 c409 b80b ac0d 00")
    assert ident.build_set_trig(3, 5, 1, GOOD, edge=1) == bytes.fromhex("03 05 01 d007 c409 b80b ac0d 01")
    with pytest.raises(ValueError):
        ident.build_set_trig(3, 5, 1, GOOD, edge=2)
    assert ident.build_set_info(3, 3, 1, (205, 1234, 9850)) == bytes.fromhex("03 03 01 cd00 d2040000 7a26")
    s = ident.parse_summary(bytes([1, 1, 20, 20, 3, 0, 0x10, 0x27, 0, 0]))
    assert s.done and not s.active and (s.count, s.full, s.sweep_id, s.age_ms) == (20, 20, 3, 10000)
    r = ident.parse_record(bytes([0x0F, 3]) + bytes(60))
    assert r.complete and r.sweep_id == 3 and len(r.pages[2]) == 20
    with pytest.raises(ValueError):
        ident.parse_record(bytes(61))


# ---- fixtures and helpers ---------------------------------------------------

@pytest.fixture
def stopped(transport):
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_PANEL_IDENTITY):
        pytest.skip("this firmware has no panel identity commands (0xC2 feature bit 11)")
    if not controller_features(info) & (1 << FEATURE_RANGE_BYTE):
        pytest.skip("this firmware has no trigger edge in 0xDF (0xC2 feature bit 14)")
    transport.command(STOP_DISPLAY_CMD)
    _wait_idle(transport)
    yield transport
    transport.command(STOP_DISPLAY_CMD)


def _panels(transport):
    rows = bytes(transport.command(GET_ACTIVE_ROWS_CMD)[2])
    return rows[0] * rows[2]


def _summary(transport):
    st, echo, payload, _ = transport.command(GET_PANEL_IDENTITY_CMD)
    assert (st, echo) == (0, GET_PANEL_IDENTITY_CMD), bytes(payload)
    return ident.parse_summary(payload)


def _wait_idle(transport, timeout=120.0):
    """No fingerprint sweep and no identity sweep: both refuse the panel commands while they run."""
    deadline = time.monotonic() + timeout
    while (bytes(transport.command(GET_PANEL_INVENTORY_CMD)[2])[2] & INVENTORY_FP_IN_PROGRESS
           or _summary(transport).active):
        assert time.monotonic() < deadline, "the fingerprint or identity sweep did not end"
        time.sleep(0.2)


def _dim_frame(transport):
    """Light every panel at gray level 1 (a few tens of mA): the display is then not stopped."""
    n = _panels(transport)
    block = build_block(0x31, pack_gray_16([[1] * 20 for _ in range(20)], 0))
    frame = b"FR\x00\x00" + block * n
    st, echo, payload, _ = transport.exchange(build_frame(STREAM_FRAME_CMD, frame), 4.0)
    assert (st, echo) == (0, STREAM_FRAME_CMD), bytes(payload)


def _page(transport, panel, page):
    st, echo, payload, _ = transport.command(GET_PANEL_BANK_WINDOWS_CMD, bytes([panel, page]))
    assert (st, echo) == (0, GET_PANEL_BANK_WINDOWS_CMD), f"panel {panel} page {page}: {bytes(payload)!r}"
    return bytes(payload)


def _std(transport, panel):
    b = bank.parse_get(_page(transport, panel, ident.PAGE_STANDARD))
    assert b.status == 0, f"panel {panel}: {b}"
    return b


def _trig(transport, panel):
    status, t = ident.parse_get(_page(transport, panel, ident.PAGE_TRIG))
    assert status == 0 and isinstance(t, ident.TrigTable), f"panel {panel}: {t}"
    assert not t.flags & ident.TRIG_FLAG_STORE_FAILED, f"panel {panel} reports a failed store: {t}"
    return t


def _info(transport, panel):
    status, i = ident.parse_get(_page(transport, panel, ident.PAGE_IDENTITY))
    assert status == 0 and isinstance(i, ident.Identity), f"panel {panel}: {i}"
    assert i.flags & ident.INFO_FLAG_TYPE_TABLE, f"panel {panel}: its firmware is older than g6-panel-v0.9.0: {i}"
    assert not i.flags & ident.INFO_FLAG_STORE_FAILED, f"panel {panel} reports a failed store: {i}"
    return i


def _checksum(std, trig, info):
    """What the panel must report for these tables and its type."""
    return ident.config_checksum(std.active_mode, std.active_ns, trig.derived, trig.active_ns, trig.active_edge, info.dead_ns)


def _need_type(transport, panel):
    info = _info(transport, panel)
    if not info.type_known:
        pytest.skip(f"panel {panel} has no known type (label {info.label}): it takes no table")
    return info


def _set(transport, opcode, args):
    st, echo, payload, _ = transport.command(opcode, args, timeout=10.0)
    assert (st, echo) == (0, opcode), bytes(payload)
    r = bank.parse_set_reply(payload)   # same reply shape as 0xDD
    assert (r.first, r.last) == (args[0], args[1])
    return r


def _set_trig(transport, panel, action, windows=(0, 0, 0, 0), edge=None):
    return _set(transport, SET_PANEL_TRIG_WINDOWS_CMD, ident.build_set_trig(panel, panel, action, windows, edge))


def _set_info(transport, panel, action, label=(0, 0, 0)):
    return _set(transport, SET_PANEL_INFO_CMD, ident.build_set_info(panel, panel, action, label))


def _restore_session_trig(transport, panel, before):
    """After a session-only change: the active table back, without touching a stored record."""
    if before.derived:   # nothing stored (asserted by the caller): the erase only drops the session table
        r = _set_trig(transport, panel, bank.ACTION_ERASE)
    else:
        r = _set_trig(transport, panel, bank.ACTION_APPLY, before.active_ns, before.active_edge)
    assert r.all_ok, r.failed()
    assert _trig(transport, panel) == before


def _restore_trig(transport, panel, before):
    """After a store or erase (G6_ID_STORE=1): the stored record first (or none), then what was active."""
    if before.stored_valid:
        r = _set_trig(transport, panel, bank.ACTION_STORE, before.stored_ns, before.stored_edge)
    else:
        r = _set_trig(transport, panel, bank.ACTION_ERASE)
    assert r.all_ok, r.failed()
    if not before.derived and (before.active_ns, before.active_edge) != (before.stored_ns, before.stored_edge):
        r = _set_trig(transport, panel, bank.ACTION_APPLY, before.active_ns, before.active_edge)
        assert r.all_ok, r.failed()
    assert _trig(transport, panel) == before


def _one_panel():
    panel = os.environ.get("G6_ID_PANEL")
    if not panel:
        pytest.skip("set G6_ID_PANEL to the 1-based position of a panel with g6-panel-v0.9.0 or later")
    return int(panel)


def _sweep(transport):
    st, echo, payload, _ = transport.command(PANEL_INVENTORY_SCAN_CMD, bytes([ACTION_SCAN_IDENTITY]), timeout=10.0)
    assert (st, echo) == (0, PANEL_INVENTORY_SCAN_CMD), bytes(payload)
    deadline = time.monotonic() + 60
    while True:
        s = _summary(transport)
        if s.done and not s.active:
            return s
        assert time.monotonic() < deadline, f"the identity sweep did not finish: {s}"
        time.sleep(0.1)


def _record(transport, panel):
    st, echo, payload, _ = transport.command(GET_PANEL_IDENTITY_CMD, bytes([panel]))
    assert (st, echo) == (0, GET_PANEL_IDENTITY_CMD), bytes(payload)
    return ident.parse_record(payload)


# ---- refusals: controller only, nothing reaches a panel ---------------------

def test_refused_while_the_display_runs(stopped):
    _dim_frame(stopped)
    for opcode, args in ((GET_PANEL_BANK_WINDOWS_CMD, bytes([1, ident.PAGE_TRIG])),
                         (SET_PANEL_TRIG_WINDOWS_CMD, ident.build_set_trig(1, 1, bank.ACTION_APPLY, GOOD)),
                         (SET_PANEL_INFO_CMD, ident.build_set_info(1, 1, bank.ACTION_ERASE)),
                         (PANEL_INVENTORY_SCAN_CMD, bytes([ACTION_SCAN_IDENTITY]))):
        st, echo, msg, _ = stopped.command(opcode, args)
        assert (st, echo) == (CE_DISPLAY_ACTIVE, opcode), f"0x{opcode:02X}: {st} {bytes(msg)!r}"
    # The stored sweep is still readable while the display runs: it causes no panel traffic.
    assert stopped.command(GET_PANEL_IDENTITY_CMD)[0] == 0
    # A panel without a known type answers the frame with PE06. For those 3 s a sweep does not find it.
    stopped.command(STOP_DISPLAY_CMD)
    time.sleep(3.2)


@pytest.mark.parametrize("opcode,payload,expect", [
    (SET_PANEL_TRIG_WINDOWS_CMD, b"", b"Expected [0C DF"),
    (SET_PANEL_TRIG_WINDOWS_CMD, bytes(10), b"Expected [0C DF"),
    (SET_PANEL_TRIG_WINDOWS_CMD, bytes(13), b"Expected [0C DF"),
    (SET_PANEL_INFO_CMD, b"", b"Expected [0C D9"),
    (SET_PANEL_INFO_CMD, bytes(12), b"Expected [0C D9"),
    (GET_PANEL_IDENTITY_CMD, bytes([1, 0]), b"Expected [01 DE]"),
    (GET_PANEL_BANK_WINDOWS_CMD, bytes([1, 3]), b"Expected [02 DC panel]"),
])
def test_wrong_length_or_page(stopped, opcode, payload, expect):
    st, echo, msg, _ = stopped.command(opcode, payload)
    assert (st, echo) == (1, opcode) and bytes(msg).startswith(expect), bytes(msg)


def test_bad_ranges_and_actions(stopped):
    n = _panels(stopped)
    for first, last in ((0, 1), (2, 1), (1, n + 1), (n + 1, n + 1)):
        for opcode, args in ((SET_PANEL_TRIG_WINDOWS_CMD, ident.build_set_trig(first, last, bank.ACTION_APPLY, GOOD)),
                             (SET_PANEL_INFO_CMD, ident.build_set_info(first, last, bank.ACTION_ERASE))):
            st, _, msg, _ = stopped.command(opcode, args)
            assert st == 1 and bytes(msg).startswith(b"Panel range out of range"), (first, last, bytes(msg))
    st, _, msg, _ = stopped.command(SET_PANEL_TRIG_WINDOWS_CMD, ident.build_set_trig(1, 1, 3, GOOD))
    assert st == 1 and bytes(msg).startswith(b"Action must be 0"), bytes(msg)
    for action in (0, 3):   # a label has no session form
        st, _, msg, _ = stopped.command(SET_PANEL_INFO_CMD, ident.build_set_info(1, 1, action, LABEL))
        assert st == 1 and bytes(msg).startswith(b"Action must be 1"), bytes(msg)
    if n >= 2:              # one serial number must not go to a range of panels
        st, _, msg, _ = stopped.command(SET_PANEL_INFO_CMD, ident.build_set_info(1, 2, bank.ACTION_STORE, LABEL))
        assert st == 1 and bytes(msg).startswith(b"A label is stored on one panel"), bytes(msg)


@pytest.mark.parametrize("windows,expect", [
    ((bank.WINDOW_MAX_NS + 1, 0, 0, 0), b"A window is longer"),
    ((0, 0, 0, 65535), b"A window is longer"),
    ((20000, 20000, 5000, 4000), b"The four windows total more"),
])
def test_window_limits(stopped, windows, expect):
    for action in (bank.ACTION_APPLY, bank.ACTION_STORE):
        st, _, msg, _ = stopped.command(SET_PANEL_TRIG_WINDOWS_CMD, ident.build_set_trig(1, 1, action, windows))
        assert st == 1 and bytes(msg).startswith(expect), bytes(msg)


def test_summary_and_record_shape(stopped):
    n = _panels(stopped)
    s = _summary(stopped)
    assert s.version == 1 and s.count <= n and s.full <= s.count and not s.active
    for panel in (0, n + 1, 255):
        st, _, msg, _ = stopped.command(GET_PANEL_IDENTITY_CMD, bytes([panel]))
        assert st == 1 and bytes(msg).startswith(b"Expected [01 DE]"), f"panel {panel}"
    r = _record(stopped, 1)
    assert r.sweep_id == s.sweep_id


# ---- one panel --------------------------------------------------------------

def test_one_panel_pages(stopped):
    panel = _one_panel()
    std, trig, info = _std(stopped, panel), _trig(stopped, panel), _info(stopped, panel)
    assert (_trig(stopped, panel), _info(stopped, panel)) == (trig, info), "two reads in a row differ"
    assert any(info.chip_id) and info.chip_id != b"\xff" * 8
    assert all(w <= bank.WINDOW_MAX_NS for w in trig.active_ns) and sum(trig.active_ns) <= bank.WINDOW_TOTAL_MAX_NS
    if trig.derived:
        assert trig.active_ns == tuple(int(w / 3 + 0.5) for w in std.active_ns), "derived is standard / 3"
    assert info.config == _checksum(std, trig, info)
    # An explicit page 0 is the two-byte request's reply.
    st, _, two, _ = stopped.command(GET_PANEL_BANK_WINDOWS_CMD, bytes([panel]))
    assert st == 0 and bytes(two) == _page(stopped, panel, ident.PAGE_STANDARD)


def test_one_panel_session_table_and_restore(stopped):
    panel = _one_panel()
    info = _need_type(stopped, panel)
    std, before = _std(stopped, panel), _trig(stopped, panel)
    assert not (before.derived and before.stored_valid), f"derived with a stored table: {before}"
    other = GOOD if before.active_ns != GOOD else (2100, 2600, 3100, 3600)
    try:
        r = _set_trig(stopped, panel, bank.ACTION_APPLY, other)
        assert r.all_ok, r.failed()
        now = _trig(stopped, panel)
        assert now.active_ns == other and not now.derived
        assert now.stored_ns == before.stored_ns, "a session set changed the stored table"
        assert _std(stopped, panel) == std, "a Triggered set changed the standard table"
        now_info = _info(stopped, panel)
        assert now_info.config == _checksum(std, now, now_info)
        assert now_info.config != info.config and now_info.chip_id == info.chip_id
        r = _set_trig(stopped, panel, bank.ACTION_APPLY, other, edge=ident.TRIG_EDGE_RISING)
        assert r.all_ok, r.failed()
        now, rising = _trig(stopped, panel), _info(stopped, panel)
        assert now.active_edge == ident.TRIG_EDGE_RISING and now.active_ns == other and not now.derived
        assert rising.config == _checksum(std, now, rising) != now_info.config
        zero = _set_trig(stopped, panel, bank.ACTION_APPLY, (0, 0, 0, 0))   # all banks dark is a valid table
        assert zero.all_ok and _trig(stopped, panel).active_ns == (0, 0, 0, 0)
    finally:
        stopped.command(STOP_DISPLAY_CMD)
        _restore_session_trig(stopped, panel, before)
    assert _info(stopped, panel) == info


def test_one_panel_store_and_erase(stopped):
    panel = _one_panel()
    if os.environ.get("G6_ID_STORE") != "1":
        pytest.skip("set G6_ID_STORE=1 to store and erase on the panel (writes its flash)")
    _need_type(stopped, panel)
    before = _trig(stopped, panel)
    other = GOOD if before.stored_ns != GOOD else (2100, 2600, 3100, 3600)
    try:
        r = _set_trig(stopped, panel, bank.ACTION_STORE, other)
        assert r.all_ok, r.failed()
        now = _trig(stopped, panel)
        assert now.stored_valid and now.stored_ns == other and now.active_ns == other
        assert now.flags & ident.TRIG_FLAG_MATCH_STORED and not now.derived
        r = _set_trig(stopped, panel, bank.ACTION_ERASE)
        assert r.all_ok, r.failed()
        now = _trig(stopped, panel)
        assert not now.stored_valid and now.derived
    finally:
        stopped.command(STOP_DISPLAY_CMD)
        _restore_trig(stopped, panel, before)


def test_one_panel_label_store_and_erase(stopped):
    panel = _one_panel()
    if os.environ.get("G6_ID_STORE") != "1":
        pytest.skip("set G6_ID_STORE=1 to store and erase on the panel (writes its flash)")
    before, std, trig = _info(stopped, panel), _std(stopped, panel), _trig(stopped, panel)
    # Without a type a panel runs no table of its own; else the stored one, if there is one.
    own_std, own_trig = before.type_known and std.stored_valid, before.type_known and trig.stored_valid
    if not (std.flags & (bank.FLAG_MATCH_STORED if own_std else bank.FLAG_MATCH_DEFAULT)
            and (trig.flags & ident.TRIG_FLAG_MATCH_STORED if own_trig else trig.derived)):
        pytest.skip(f"panel {panel} runs a table that it has not stored: it would lose it with its type")
    # The type says which LEDs the panel has, so it stays. 900 is safe on every panel.
    label = (before.label[0] if before.type_known else 900,) + LABEL[1:]
    if before.label == label:
        label = (label[0], 0x00BADA55, 9851)
    try:
        r = _set_info(stopped, panel, bank.ACTION_STORE, label)
        assert r.all_ok, r.failed()
        now = _info(stopped, panel)
        assert now.label == label and now.chip_id == before.chip_id and now.type_known
        if before.type_known:
            assert now.config == before.config and (_std(stopped, panel), _trig(stopped, panel)) == (std, trig)
        assert now.config == _checksum(_std(stopped, panel), _trig(stopped, panel), now)
        r = _set_info(stopped, panel, bank.ACTION_ERASE)
        assert r.all_ok, r.failed()
        now, now_std, now_trig = _info(stopped, panel), _std(stopped, panel), _trig(stopped, panel)
        assert now.label is None and not now.type_known
        assert now_std.active_mode == 1 and now_std.active_ns == (8000,) * 4
        assert now_trig.derived and now_trig.active_ns == (2667,) * 4 and now_trig.active_edge == 0
        # What is stored waits for a type.
        assert (now_std.stored_ns, now_trig.stored_ns) == (std.stored_ns, trig.stored_ns)
        assert now.config == _checksum(now_std, now_trig, now)
    finally:                # checked in here: a panel that is left without its label shows no frame
        stopped.command(STOP_DISPLAY_CMD)
        if before.label is not None:
            r = _set_info(stopped, panel, bank.ACTION_STORE, before.label)
        else:
            r = _set_info(stopped, panel, bank.ACTION_ERASE)
        assert r.all_ok, f"panel {panel}, chip {before.chip_id.hex()}: PUT ITS LABEL BACK BY HAND: {before.label}"
        assert (_info(stopped, panel), _std(stopped, panel), _trig(stopped, panel)) == (before, std, trig), \
            f"panel {panel}, chip {before.chip_id.hex()} is not as it was. Its label was {before.label}"


# ---- the sweep ---------------------------------------------------------------

def test_sweep_matches_live_pages(stopped):
    panel = _one_panel()
    old = _summary(stopped)
    s = _sweep(stopped)
    assert s.sweep_id != old.sweep_id and s.count == _panels(stopped) and s.in_progress == 0
    r = _record(stopped, panel)
    assert r.sweep_id == s.sweep_id and r.state & ident.STATE_ASKED and r.complete, f"state 0x{r.state:02X}"
    for page in (ident.PAGE_STANDARD, ident.PAGE_TRIG, ident.PAGE_IDENTITY):
        assert r.pages[page] == _page(stopped, panel, page)[1:], f"page {page} differs from a live read"
    assert _summary(stopped).sweep_id == s.sweep_id, "a page read moved the sweep on"


def test_sweep_reads_every_panel(stopped):
    if os.environ.get("G6_ID_ALL") != "1":
        pytest.skip("set G6_ID_ALL=1 when every responding panel has g6-panel-v0.9.0 or later")
    s = _sweep(stopped)
    records = {p: _record(stopped, p) for p in range(1, s.count + 1)}
    asked = {p: r for p, r in records.items() if r.state & ident.STATE_ASKED}
    assert asked, "the sweep asked no panel"
    # The panels the sweep must have asked: those the presence inventory (0xD1) reports as responding.
    present = set()
    first = 0
    while True:
        page = bytes(stopped.command(GET_PANEL_INVENTORY_CMD, bytes([first]), timeout=3.0)[2])
        count, n = page[1], page[4]
        for k in range(n):
            if page[18 + 5 * k] >= INVENTORY_STATUS_PRESENT:
                present.add(first + k + 1)
        first += n
        if n == 0 or first >= count:
            break
    assert present, "the inventory reports no panel"
    assert set(asked) == present, f"asked {sorted(asked)}, the inventory has {sorted(present)}"
    assert all(r.sweep_id == s.sweep_id for r in records.values())
    incomplete = {p: f"0x{r.state:02X}" for p, r in asked.items() if not r.complete}
    assert not incomplete, f"panels not read in full: {incomplete}"
    assert s.full == len(asked)
    chips = {}
    for p, r in asked.items():
        info = ident.parse_identity_page(r.pages[2])
        std = bank.parse_get(b"\x00" + r.pages[0])
        trig = ident.parse_trig_page(r.pages[1])
        assert info.config == _checksum(std, trig, info), \
            f"panel {p}: checksum {info.config:04X} is not that of its tables"
        chips.setdefault(info.chip_id, []).append(p)
    shared = {c.hex(): ps for c, ps in chips.items() if len(ps) > 1}
    assert not shared, f"chip ids seen on more than one panel: {shared}"


def test_panel_commands_refused_during_a_sweep(stopped):
    panel = _one_panel()
    st = stopped.command(PANEL_INVENTORY_SCAN_CMD, bytes([ACTION_SCAN_IDENTITY]), timeout=10.0)[0]
    assert st == 0
    st, _, msg, _ = stopped.command(GET_PANEL_BANK_WINDOWS_CMD, bytes([panel, ident.PAGE_TRIG]))
    if st == 0:
        s = _summary(stopped)
        assert s.done and not s.active, "a panel query was accepted while the sweep still ran"
        pytest.skip("the sweep ended before the next command arrived")
    assert st == 1 and b"sweep in progress" in bytes(msg), bytes(msg)
    _wait_idle(stopped)
    assert _summary(stopped).done
