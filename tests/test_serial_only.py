"""USB-CDC-specific tests.

Skipped automatically when --transport=tcp is selected.
"""

import pytest

from .commands import ALL_OFF_CMD, SET_DIAG_OUTPUT_CMD

pytestmark = pytest.mark.serial_only


def test_settle_not_confused(transport):
    """First command after CDC open responds correctly (settle done in fixture)."""
    st, echo, _, _ = transport.command(ALL_OFF_CMD)
    assert st == 0
    assert echo == ALL_OFF_CMD


def test_diag_lines_emitted_when_enabled(transport):
    # The text exists only in a DEBUG_SERIAL build (build record 0xCB, flags bit 1).
    st, _, build, _ = transport.command(0xCB)
    if st == 0 and len(build) >= 4 and not bytes(build)[3] & 0x02:
        pytest.skip("not a DEBUG_SERIAL build: there is no diagnostic text to turn on")
    transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x01]))
    _, _, _, diag = transport.command(ALL_OFF_CMD)
    assert any("[cmd]" in d for d in diag), f"no [cmd] diag line in: {diag!r}"
    transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x00]))  # restore


def test_diag_off_no_lines(transport):
    transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x00]))
    _, _, _, diag = transport.command(ALL_OFF_CMD)
    assert not diag, f"unexpected diag lines: {diag!r}"


# ── SET_DIAG_OUTPUT_CMD argument handling ─────────────────────────────────────

def test_diag_arg_zero_turns_off(transport):
    st, echo, payload, _ = transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x00]))
    assert st == 0
    assert echo == SET_DIAG_OUTPUT_CMD
    assert payload == b"diag off"


def test_diag_arg_one_turns_on(transport):
    transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x00]))
    st, echo, payload, _ = transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x01]))
    assert st == 0
    assert echo == SET_DIAG_OUTPUT_CMD
    assert payload == b"diag on"


def test_diag_nonzero_arg_turns_on(transport):
    transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x00]))
    st, echo, payload, _ = transport.command(SET_DIAG_OUTPUT_CMD, bytes([0xFF]))
    assert st == 0
    assert payload == b"diag on"


def test_diag_missing_arg_defaults_on(transport):
    transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x00]))
    st, echo, payload, _ = transport.command(SET_DIAG_OUTPUT_CMD)
    assert st == 0
    assert payload == b"diag on"


def test_diag_all_off_preserves_diag_state(transport):
    transport.command(SET_DIAG_OUTPUT_CMD, bytes([0x00]))
    transport.command(ALL_OFF_CMD)
    _, _, _, diag = transport.command(ALL_OFF_CMD)
    assert not diag, f"diag leaked on: {diag!r}"
