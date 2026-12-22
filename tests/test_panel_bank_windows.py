"""Bank-window table of the panels: GET_PANEL_BANK_WINDOWS 0xDC, SET_PANEL_BANK_WINDOWS 0xDD.

The refusal tests need only a controller. The panel tests need panels whose
firmware has the panel commands 0x05/0x06 (panel main 9d9f5b4 or later); a
panel on older firmware shows an error glyph when it gets them. Name them:

    G6_BANK_PANEL=3        one panel, 1-based
    G6_BANK_RANGE=1-10     a range of panels that carry the same table
    G6_BANK_STORE=1        also store and erase on G6_BANK_PANEL. This writes the
                           panel's flash; the test puts the panel back as it was.

Every test that changes a table restores what it found.

Run this file alone against a bench controller:
    G6_BANK_PANEL=3 G6_BANK_RANGE=1-10 pixi run pytest tests/test_panel_bank_windows.py --transport=serial --port <device>
"""

import os
import time

import pytest

from . import panel_bank_codec as bank
from .commands import (
    ALL_ON_CMD,
    FEATURE_PANEL_BANK_WINDOWS,
    GET_ACTIVE_ROWS_CMD,
    GET_CONTROLLER_INFO_CMD,
    GET_PANEL_BANK_WINDOWS_CMD,
    GET_PANEL_IDENTITY_CMD,
    GET_PANEL_INVENTORY_CMD,
    GET_PANEL_REPLY_STATS_CMD,
    SET_PANEL_BANK_WINDOWS_CMD,
    SET_PANEL_REPLY_CHECK_CMD,
    STOP_DISPLAY_CMD,
    controller_features,
)
from .panel_reply_codec import SET_FLAG_CHECK, SET_FLAG_CLEAR, parse_summary

CE_DISPLAY_ACTIVE = 10
INVENTORY_FP_IN_PROGRESS = 0x04
GOOD = (4200, 5500, 12700, 22500)


def _wait_for_fingerprints(transport, timeout=120.0):
    deadline = time.monotonic() + timeout
    while bytes(transport.command(GET_PANEL_INVENTORY_CMD)[2])[2] & INVENTORY_FP_IN_PROGRESS:
        assert time.monotonic() < deadline, "the fingerprint sweep did not end"
        time.sleep(0.5)
    # A bench build starts an identity sweep after the boot fingerprints: it refuses panel queries too.
    while True:
        st, _, s, _ = transport.command(GET_PANEL_IDENTITY_CMD)
        if st != 0 or not bytes(s)[1] & 2:
            break
        assert time.monotonic() < deadline, "the identity sweep did not end"
        time.sleep(0.2)


@pytest.fixture
def stopped(transport):
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_PANEL_BANK_WINDOWS):
        pytest.skip("this firmware has no bank-window commands (0xC2 feature bit 10)")
    transport.command(STOP_DISPLAY_CMD)
    yield transport
    transport.command(STOP_DISPLAY_CMD)


def _panels(transport):
    rows = bytes(transport.command(GET_ACTIVE_ROWS_CMD)[2])
    return rows[0] * rows[2]


def _get(transport, panel):
    st, echo, payload, _ = transport.command(GET_PANEL_BANK_WINDOWS_CMD, bytes([panel]))
    assert (st, echo) == (0, GET_PANEL_BANK_WINDOWS_CMD), f"panel {panel}: {bytes(payload)!r}"
    b = bank.parse_get(payload)
    assert b.status == 0 and b.format == 1, f"panel {panel}: {b}"
    assert not b.flags & bank.FLAG_STORE_FAILED, f"panel {panel} reports a failed store: {b}"
    return b


def _set(transport, first, last, action, mode=0, windows=(0, 0, 0, 0)):
    st, echo, payload, _ = transport.command(
        SET_PANEL_BANK_WINDOWS_CMD, bank.build_set(first, last, action, mode, windows), timeout=10.0)
    assert (st, echo) == (0, SET_PANEL_BANK_WINDOWS_CMD), bytes(payload)
    r = bank.parse_set_reply(payload)
    assert (r.first, r.last) == (first, last)
    return r


def _shifted(active):
    """A valid table that differs from `active` and keeps its total where it can."""
    w = list(active)
    hi = max(range(4), key=lambda k: w[k])
    lo = min((k for k in range(4) if k != hi), key=lambda k: w[k])
    step = min(300, w[hi], bank.WINDOW_MAX_NS - w[lo])
    if step > 0:
        w[hi] -= step
        w[lo] += step
    else:               # all four windows 0: nothing to move
        w[0] = 300
    assert tuple(w) != tuple(active) and all(0 <= x <= bank.WINDOW_MAX_NS for x in w)
    assert sum(w) <= bank.WINDOW_TOTAL_MAX_NS
    return tuple(w)


def test_shifted_helper():
    for t in ((12000, 12000, 12000, 12000), (0, 100, 0, 0), (0, 0, 0, 0), (45000, 0, 0, 0), GOOD):
        assert _shifted(t) != t


def _display_is_clean(transport):
    transport.command(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK | SET_FLAG_CLEAR]))
    try:
        assert transport.command(ALL_ON_CMD)[0] == 0
        time.sleep(1.0)
    finally:
        transport.command(STOP_DISPLAY_CMD)
    s = parse_summary(bytes(transport.command(GET_PANEL_REPLY_STATS_CMD)[2]))
    assert s.match > 0 and s.bad == 0, f"bad panel replies after the bank-window commands: {s}"


# ---- refusals: controller only, nothing reaches a panel ---------------------

def test_refused_while_the_display_runs(stopped):
    assert stopped.command(ALL_ON_CMD)[0] == 0
    st, echo, msg, _ = stopped.command(GET_PANEL_BANK_WINDOWS_CMD, bytes([1]))
    assert (st, echo) == (CE_DISPLAY_ACTIVE, GET_PANEL_BANK_WINDOWS_CMD)
    st, echo, msg, _ = stopped.command(SET_PANEL_BANK_WINDOWS_CMD, bank.build_set(1, 1, bank.ACTION_APPLY, 1, GOOD))
    assert (st, echo) == (CE_DISPLAY_ACTIVE, SET_PANEL_BANK_WINDOWS_CMD)
    assert bytes(msg).startswith(b"Stop display")


def test_get_panel_out_of_range(stopped):
    for panel in (0, _panels(stopped) + 1, 255):
        st, _, msg, _ = stopped.command(GET_PANEL_BANK_WINDOWS_CMD, bytes([panel]))
        assert st == 1 and bytes(msg).startswith(b"Panel number out of range"), f"panel {panel}"


@pytest.mark.parametrize("payload", [b"", bytes([1, 3]), bytes([1, 0, 0])])   # [panel, page 0..2] is valid
def test_get_wrong_length(stopped, payload):
    st, _, msg, _ = stopped.command(GET_PANEL_BANK_WINDOWS_CMD, payload)
    assert st == 1 and bytes(msg).startswith(b"Expected [02 DC panel]")


def test_set_wrong_length(stopped):
    for payload in (b"", bank.build_set(1, 1, 0, 1, GOOD)[:-1], bank.build_set(1, 1, 0, 1, GOOD) + b"\0"):
        st, _, msg, _ = stopped.command(SET_PANEL_BANK_WINDOWS_CMD, payload)
        assert st == 1 and bytes(msg).startswith(b"Expected [0D DD"), payload.hex()


def test_set_bad_arguments(stopped):
    n = _panels(stopped)
    cases = [
        (bank.build_set(0, 1, 0, 1, GOOD), b"Panel range"),
        (bank.build_set(2, 1, 0, 1, GOOD), b"Panel range"),
        (bank.build_set(1, n + 1, 0, 1, GOOD), b"Panel range"),
        (bank.build_set(1, 1, 3, 1, GOOD), b"Action"),
        (bank.build_set(1, 1, 0, 2, GOOD), b"Mode"),
        (bank.build_set(1, 1, 0, 1, (45001, 0, 0, 0)), b"A window"),
        (bank.build_set(1, 1, 1, 1, (12001, 12000, 12000, 12000)), b"The four windows"),
    ]
    for payload, reason in cases:
        st, _, msg, _ = stopped.command(SET_PANEL_BANK_WINDOWS_CMD, payload)
        assert st == 1 and bytes(msg).startswith(reason), f"{payload.hex()}: {bytes(msg)!r}"


# ---- one panel --------------------------------------------------------------

def _one_panel():
    panel = os.environ.get("G6_BANK_PANEL")
    if not panel:
        pytest.skip("set G6_BANK_PANEL to the 1-based position of a panel with the bank-window commands")
    return int(panel)


def test_one_panel_get(stopped):
    panel = _one_panel()
    _wait_for_fingerprints(stopped)
    a = _get(stopped, panel)
    b = _get(stopped, panel)
    assert a == b, "two reads in a row differ"
    assert a.active_mode in (0, 1)
    assert all(w <= bank.WINDOW_MAX_NS for w in a.active_ns) and sum(a.active_ns) <= bank.WINDOW_TOTAL_MAX_NS
    _display_is_clean(stopped)


def test_one_panel_set_in_ram_and_restore(stopped):
    panel = _one_panel()
    _wait_for_fingerprints(stopped)
    before = _get(stopped, panel)
    other = _shifted(before.active_ns)
    try:
        r = _set(stopped, panel, panel, bank.ACTION_APPLY, before.active_mode, other)
        assert r.all_ok, r.failed()
        now = _get(stopped, panel)
        assert now.active_ns == other and now.active_mode == before.active_mode
        assert (now.stored_mode, now.stored_ns) == (before.stored_mode, before.stored_ns), "a RAM set changed the stored record"
        _display_is_clean(stopped)
        assert _get(stopped, panel).active_ns == other, "the table did not survive a display run"
    finally:
        stopped.command(STOP_DISPLAY_CMD)
        r = _set(stopped, panel, panel, bank.ACTION_APPLY, before.active_mode, before.active_ns)
    assert r.all_ok, r.failed()
    assert _get(stopped, panel) == before


def test_one_panel_zero_window(stopped):
    """One window at 0 and its time given to another: the spectrometer check's request."""
    panel = _one_panel()
    _wait_for_fingerprints(stopped)
    before = _get(stopped, panel)
    w = list(before.active_ns)
    give = min(w[0], bank.WINDOW_MAX_NS - w[3])
    w[3] += give
    w[0] = 0
    try:
        r = _set(stopped, panel, panel, bank.ACTION_APPLY, before.active_mode, tuple(w))
        assert r.all_ok, r.failed()
        assert _get(stopped, panel).active_ns == tuple(w)
    finally:
        stopped.command(STOP_DISPLAY_CMD)
        r = _set(stopped, panel, panel, bank.ACTION_APPLY, before.active_mode, before.active_ns)
    assert r.all_ok, r.failed()
    assert _get(stopped, panel) == before


def test_one_panel_store_and_erase(stopped):
    panel = _one_panel()
    if os.environ.get("G6_BANK_STORE") != "1":
        pytest.skip("set G6_BANK_STORE=1 to store and erase on the panel (writes its flash)")
    _wait_for_fingerprints(stopped)
    before = _get(stopped, panel)
    other = _shifted(before.active_ns)
    try:
        r = _set(stopped, panel, panel, bank.ACTION_STORE, before.active_mode, other)
        assert r.all_ok, r.failed()
        now = _get(stopped, panel)
        assert now.stored_valid and now.stored_ns == other and now.active_ns == other
        assert now.flags & bank.FLAG_MATCH_STORED
        _display_is_clean(stopped)
        r = _set(stopped, panel, panel, bank.ACTION_ERASE)
        assert r.all_ok, r.failed()
        now = _get(stopped, panel)
        assert not now.stored_valid and now.flags & bank.FLAG_MATCH_DEFAULT
    finally:
        # Back to what the panel had: its stored record (or none), then its
        # active table, the second even if the first raises.
        stopped.command(STOP_DISPLAY_CMD)
        r1 = r2 = None
        try:
            if before.stored_valid:
                r1 = _set(stopped, panel, panel, bank.ACTION_STORE, before.stored_mode, before.stored_ns)
            else:
                r1 = _set(stopped, panel, panel, bank.ACTION_ERASE)
        finally:
            r2 = _set(stopped, panel, panel, bank.ACTION_APPLY, before.active_mode, before.active_ns)
            print(f"panel {panel} restore: stored {r1 and r1.results}, active {r2 and r2.results}; "
                  f"it had active {before.active_ns}, stored {before.stored_ns}")
    assert r1.all_ok and r2.all_ok, (r1.failed(), r2.failed())
    assert _get(stopped, panel) == before
    _display_is_clean(stopped)


# ---- a range ----------------------------------------------------------------

def test_range_set_in_ram_and_restore(stopped):
    rng = os.environ.get("G6_BANK_RANGE")
    if not rng:
        pytest.skip("set G6_BANK_RANGE=first-last to panels with the bank-window commands and one common table")
    first, last = (int(x) for x in rng.split("-"))
    _wait_for_fingerprints(stopped)
    before = {p: _get(stopped, p) for p in range(first, last + 1)}
    ref = before[first]
    assert all((b.active_mode, b.active_ns) == (ref.active_mode, ref.active_ns) for b in before.values()), \
        f"the panels of the range carry different tables: { {p: b.active_ns for p, b in before.items()} }"
    other = _shifted(ref.active_ns)
    try:
        r = _set(stopped, first, last, bank.ACTION_APPLY, ref.active_mode, other)
        assert r.all_ok, r.failed()
        for p in range(first, last + 1):
            assert _get(stopped, p).active_ns == other, f"panel {p}"
        _display_is_clean(stopped)
    finally:
        stopped.command(STOP_DISPLAY_CMD)
        r = _set(stopped, first, last, bank.ACTION_APPLY, ref.active_mode, ref.active_ns)
    assert r.all_ok, r.failed()
    for p in range(first, last + 1):
        assert _get(stopped, p) == before[p], f"panel {p}"
