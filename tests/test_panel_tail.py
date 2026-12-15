"""Panel reply tail snapshot (GET_PANEL_TAIL 0xD8, src/PanelReply.h "REPLY TAIL").

0xD8 reads what the controller remembers of every panel's reply tail
(temperature, status flags, error event). It sends nothing to the panels and is
allowed while the display runs. These tests need a controller with its panels
powered. A panel whose firmware sends no tail reports "no value" and does not
fail a test; the tests that need a reporting panel skip when there is none.

Every test leaves the reply check on, the temperature log period at its boot
default (1 Hz) and the display stopped.

Run this file alone against a bench controller:
    pixi run pytest tests/test_panel_tail.py --transport=serial --port <device>
"""

import time

import pytest

from .commands import (
    ALL_ON_CMD,
    FEATURE_PANEL_TAIL,
    GET_CONTROLLER_INFO_CMD,
    GET_PANEL_REPLY_STATS_CMD,
    GET_PANEL_TAIL_CMD,
    SET_PANEL_REPLY_CHECK_CMD,
    STOP_DISPLAY_CMD,
    controller_features,
)
from .panel_reply_codec import SET_FLAG_CHECK, SET_FLAG_CLEAR, parse_summary
from .panel_tail_codec import ONE_PANEL_LEN, TABLE_HEADER_LEN, TABLE_RECORD_LEN, parse_one, parse_table

RUN_S = 1.5   # a panel reports its temperature 10 times a second


def _table(transport):
    st, echo, payload, _ = transport.command(GET_PANEL_TAIL_CMD)
    assert (st, echo) == (0, GET_PANEL_TAIL_CMD), f"GET_PANEL_TAIL failed: {st} {bytes(payload)!r}"
    return parse_table(payload)


def _one(transport, panel):
    st, echo, payload, _ = transport.command(GET_PANEL_TAIL_CMD, bytes([panel]))
    assert (st, echo) == (0, GET_PANEL_TAIL_CMD), f"GET_PANEL_TAIL panel {panel} failed: {st} {bytes(payload)!r}"
    assert len(bytes(payload)) == ONE_PANEL_LEN
    return parse_one(payload)


@pytest.fixture
def tail(transport):
    """Display stopped, reply check on, counters cleared, period 1 Hz; the same afterwards."""
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_PANEL_TAIL):
        pytest.skip("this firmware has no panel_tail feature (0xC2 feature bit 8)")
    transport.command(STOP_DISPLAY_CMD)
    assert transport.command(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK | SET_FLAG_CLEAR, 10]))[0] == 0
    yield
    transport.command(STOP_DISPLAY_CMD)
    transport.command(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK, 10]))


def _run_all_on(transport, seconds=RUN_S):
    assert transport.command(ALL_ON_CMD)[0] == 0
    time.sleep(seconds)


def test_table_layout(transport, tail):
    st, _, payload, _ = transport.command(GET_PANEL_TAIL_CMD)
    assert st == 0
    t = parse_table(payload)
    assert len(bytes(payload)) == TABLE_HEADER_LEN + TABLE_RECORD_LEN * t["panels_max"]
    summary = parse_summary(transport.command(GET_PANEL_REPLY_STATS_CMD)[2])
    assert (t["panels"], t["panels_max"]) == (summary.panels, summary.panels_max)
    assert t["check_on"] and t["temp_period"] == 10
    for row in t["rows"]:
        # A temperature and its age come and go together.
        assert (row["temp_c"] is None) == (row["temp_age_s"] is None), row


def test_period_is_reported(transport, tail):
    for period in (1, 0, 10):
        assert transport.command(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK, period]))[0] == 0
        assert _table(transport)["temp_period"] == period


def test_allowed_while_the_display_runs(transport, tail):
    _run_all_on(transport, 0.3)
    t = _table(transport)
    assert _one(transport, 1)["panel"] == 1
    assert t["check_on"]


def test_running_panels_report_a_fresh_temperature(transport, tail):
    _run_all_on(transport)
    t = _table(transport)
    reporting = [r for r in t["rows"][: t["panels"]] if r["temp_c"] is not None]
    if not reporting:
        pytest.skip("no panel sends a reply tail (panel firmware without it)")
    for r in reporting:
        assert 5.0 <= r["temp_c"] <= 90.0, r
        assert r["temp_age_s"] <= 0.5, f"panel {r['panel']}: temperature is {r['temp_age_s']} s old while the display runs"


def test_one_panel_record_agrees_with_the_table(transport, tail):
    _run_all_on(transport)
    transport.command(STOP_DISPLAY_CMD)
    time.sleep(0.2)
    t = _table(transport)
    reporting = [r for r in t["rows"][: t["panels"]] if r["temp_c"] is not None]
    if not reporting:
        pytest.skip("no panel sends a reply tail (panel firmware without it)")
    for r in reporting:
        one = _one(transport, r["panel"])
        assert one["addressed"] and not one["absent"]
        # The display is stopped: nothing new arrives between the two reads.
        assert (one["temp_c"], one["flags"]) == (r["temp_c"], r["flags"]), (r, one)
        assert one["temp_age_ms"] is not None and one["temp_age_ms"] >= 150
        assert one["accepted"] >= 5, one            # about 10 temperatures a second for RUN_S
        assert one["match"] > one["accepted"]       # most replies carry no message
        assert one["rejected"] == 0, one


def test_ages_grow_while_stopped(transport, tail):
    _run_all_on(transport)
    transport.command(STOP_DISPLAY_CMD)
    t = _table(transport)
    reporting = [r["panel"] for r in t["rows"][: t["panels"]] if r["temp_c"] is not None]
    if not reporting:
        pytest.skip("no panel sends a reply tail (panel firmware without it)")
    a = _one(transport, reporting[0])
    time.sleep(1.0)
    b = _one(transport, reporting[0])
    assert b["temp_c"] == a["temp_c"]
    assert 900 <= b["temp_age_ms"] - a["temp_age_ms"] <= 1500
    assert _table(transport)["rows"][reporting[0] - 1]["temp_age_s"] >= 1.0


def test_clear_zeroes_the_counts_and_keeps_the_values(transport, tail):
    _run_all_on(transport)
    transport.command(STOP_DISPLAY_CMD)
    time.sleep(0.2)
    t = _table(transport)
    reporting = [r["panel"] for r in t["rows"][: t["panels"]] if r["temp_c"] is not None]
    if not reporting:
        pytest.skip("no panel sends a reply tail (panel firmware without it)")
    before = _one(transport, reporting[0])
    assert before["accepted"] > 0
    assert transport.command(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK | SET_FLAG_CLEAR]))[0] == 0
    after = _one(transport, reporting[0])
    assert (after["accepted"], after["rejected"], after["stale"], after["unknown"], after["error_events"]) == (0, 0, 0, 0, 0)
    assert after["temp_c"] == before["temp_c"]


def test_bad_requests_are_refused(transport, tail):
    panels_max = _table(transport)["panels_max"]
    for arg in (bytes([0]), bytes([panels_max + 1]), bytes([1, 1])):
        st, echo, _, _ = transport.command(GET_PANEL_TAIL_CMD, arg)
        assert (st, echo) == (1, GET_PANEL_TAIL_CMD), arg
