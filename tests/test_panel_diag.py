"""GET_PANEL_DIAG (0xD6): the diagnostics record of one panel.

The refusal tests need only a controller. The query test needs a panel whose
firmware answers the query (panel protocol header 0x03, opcode 0x02): name its
1-based position in the environment variable G6_DIAG_PANEL. It is skipped
otherwise, because a panel on older firmware shows the PE04 glyph when
queried.

Run this file alone against a bench controller:
    G6_DIAG_PANEL=7 pixi run pytest tests/test_panel_diag.py --transport=serial --port <device>
"""

import os
import time

import pytest

from .commands import (
    ALL_ON_CMD,
    FEATURE_PANEL_DIAG,
    GET_ACTIVE_ROWS_CMD,
    GET_CONTROLLER_INFO_CMD,
    GET_PANEL_DIAG_CMD,
    GET_PANEL_INVENTORY_CMD,
    GET_PANEL_REPLY_STATS_CMD,
    SET_PANEL_REPLY_CHECK_CMD,
    STOP_DISPLAY_CMD,
    controller_features,
)
from .panel_diag_codec import parse_diag
from .panel_reply_codec import SET_FLAG_CHECK, SET_FLAG_CLEAR, parse_summary

CE_DISPLAY_ACTIVE = 10
INVENTORY_FP_IN_PROGRESS = 0x04


def _wait_for_fingerprints(transport, timeout=120.0):
    """The query is refused while the inventory's background fingerprint sweep runs."""
    deadline = time.monotonic() + timeout
    while bytes(transport.command(GET_PANEL_INVENTORY_CMD)[2])[2] & INVENTORY_FP_IN_PROGRESS:
        assert time.monotonic() < deadline, "the fingerprint sweep did not end"
        time.sleep(0.5)


@pytest.fixture
def stopped(transport):
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_PANEL_DIAG):
        pytest.skip("this firmware has no panel diagnostics query (0xC2 feature bit 6)")
    transport.command(STOP_DISPLAY_CMD)
    yield transport
    transport.command(STOP_DISPLAY_CMD)


def _panels(transport):
    st, _, rows, _ = transport.command(GET_ACTIVE_ROWS_CMD)
    assert st == 0
    rows = bytes(rows)
    return rows[0] * rows[2]


def test_refused_while_the_display_runs(stopped):
    assert stopped.command(ALL_ON_CMD)[0] == 0
    st, echo, msg, _ = stopped.command(GET_PANEL_DIAG_CMD, bytes([1]))
    assert (st, echo) == (CE_DISPLAY_ACTIVE, GET_PANEL_DIAG_CMD)
    assert bytes(msg).startswith(b"Stop display")


def test_panel_number_out_of_range_is_refused(stopped):
    for panel in (0, _panels(stopped) + 1, 255):
        st, echo, msg, _ = stopped.command(GET_PANEL_DIAG_CMD, bytes([panel]))
        assert (st, echo) == (1, GET_PANEL_DIAG_CMD), f"panel {panel}"
        assert bytes(msg).startswith(b"Panel number out of range"), "refused before any panel traffic"


@pytest.mark.parametrize("payload", [b"", bytes([1, 0])])
def test_wrong_length_is_refused(stopped, payload):
    st, echo, msg, _ = stopped.command(GET_PANEL_DIAG_CMD, payload)
    assert (st, echo) == (1, GET_PANEL_DIAG_CMD)
    assert bytes(msg).startswith(b"Expected [02 D6 panel]"), "refused before any panel traffic"


def test_panel_answers_the_query(stopped):
    panel = os.environ.get("G6_DIAG_PANEL")
    if not panel:
        pytest.skip("set G6_DIAG_PANEL to the 1-based position of a panel whose firmware answers the query")
    _wait_for_fingerprints(stopped)
    first = None
    for _ in range(3):
        st, echo, payload, _ = stopped.command(GET_PANEL_DIAG_CMD, bytes([int(panel)]))
        assert (st, echo) == (0, GET_PANEL_DIAG_CMD), f"query failed: {bytes(payload)!r}"
        d = parse_diag(payload)
        assert d.status == 0
        if d.temp_last_c is not None:
            assert -20.0 < d.temp_last_c < 120.0, f"implausible panel temperature {d.temp_last_c} C"
        if first is not None:
            assert d.msg_count >= first.msg_count, "the message count must not run backward"
        first = first or d
    # The display works afterward: the panel takes frames again and nothing
    # is counted as a bad reply.
    stopped.command(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK | SET_FLAG_CLEAR]))
    assert stopped.command(ALL_ON_CMD)[0] == 0
    time.sleep(1.0)
    stopped.command(STOP_DISPLAY_CMD)
    s = parse_summary(bytes(stopped.command(GET_PANEL_REPLY_STATS_CMD)[2]))
    assert s.match > 0 and s.bad == 0, f"bad panel replies after a diagnostics query: {s}"
