"""Digital IO 3/4 pair (SET_DIO34 0xAE / GET_DIO34 0xAF) and input edge logging.

Ports 3 and 4 share one direction line, so they are both inputs (boot default)
or both programmable outputs. Selected input edges are written to the
telemetry ring as STATE kind 15 (dio_edge), stamped with the time of the edge.
See src/DioPair.h.

Instrument-free except `test_edge_logging_loopback`, which needs a BNC cable
from "Digital IO 1 (5V)" to "Digital IO 3 (5V)" and is skipped unless
DIO34_LOOPBACK=1 is set. Boards without the ports (present = 0) skip the file.

NON-DESTRUCTIVE: touches only DIO state and the telemetry ring, and restores
the boot configuration afterwards.
"""

import os
import struct

import pytest

from .commands import (
    GET_DIO34_CMD,
    GET_FIRMWARE_VERSION_CMD,
    SET_DIGITAL_OUT_CMD,
    SET_DIO34_CMD,
    SET_DIO_ROLE_CMD,
)
from .telemetry_codec import REC_STATE, ST_DIO_EDGE
from .test_telemetry import drain, enable

MODE_INPUTS, MODE_OUTPUTS = 0, 1
EDGE_OFF, EDGE_RISING, EDGE_FALLING, EDGE_BOTH = 0, 1, 2, 3
FLAG_DIO34 = 0x80
ROLE_OUT_PROGRAMMABLE = 2


def _get(transport):
    st, echo, payload, _ = transport.command(GET_DIO34_CMD)
    assert st == 0 and echo == GET_DIO34_CMD
    assert len(payload) == 7, f"expected 7 bytes, got {len(payload)}"
    flags, mode, edges, l3, l4 = payload[:5]
    (overflow,) = struct.unpack("<H", bytes(payload[5:7]))
    return flags & 1, mode, edges, l3, l4, overflow


def _set(transport, mode, edges):
    return transport.command(SET_DIO34_CMD, bytes([mode, edges]))


@pytest.fixture
def dio34(transport):
    st, _, payload, _ = transport.command(GET_FIRMWARE_VERSION_CMD)
    assert st == 0
    if not payload[3] & FLAG_DIO34:
        pytest.skip("firmware without SET_DIO34 / GET_DIO34 (0xCB flags bit 7 clear)")
    if not _get(transport)[0]:
        pytest.skip("this board has no Digital IO 3/4")
    enable(transport, True)                      # telemetry events on
    assert _set(transport, MODE_INPUTS, 0)[0] == 0  # every test starts from the boot state
    yield transport
    _set(transport, MODE_INPUTS, 0)


def test_readback_shape_and_roundtrip(dio34):
    for mode, edges in ((MODE_INPUTS, 0), (MODE_INPUTS, EDGE_BOTH | (EDGE_RISING << 2)),
                        (MODE_OUTPUTS, 0), (MODE_INPUTS, 0)):
        st, _, payload, _ = _set(dio34, mode, edges)
        assert st == 0, f"SET_DIO34({mode}, {edges:#x}) refused: {bytes(payload)!r}"
        present, m, e, l3, l4, _ = _get(dio34)
        assert (present, m, e) == (1, mode, edges)
        assert l3 in (0, 1) and l4 in (0, 1)


def test_rejects_bad_args(dio34):
    assert _set(dio34, 2, 0)[0] != 0, "mode 2 must be rejected"
    assert _set(dio34, MODE_INPUTS, 0x10)[0] != 0, "reserved edges bits 7:4 must be rejected"
    assert _set(dio34, MODE_OUTPUTS, EDGE_RISING)[0] != 0, "edge logging needs input mode"
    assert dio34.command(SET_DIO34_CMD, bytes([0]))[0] != 0, "short command must be rejected"
    assert _get(dio34)[1:3] == (MODE_INPUTS, 0), "a refused command must change nothing"


def test_recording_flag_follows_telemetry(dio34):
    st, _, payload, _ = dio34.command(GET_DIO34_CMD)
    assert payload[0] & 0x02, "telemetry events on: edges are recorded"
    enable(dio34, False)
    try:
        st, _, payload, _ = dio34.command(GET_DIO34_CMD)
        assert not payload[0] & 0x02, "telemetry events off: flag must clear"
    finally:
        enable(dio34, True)


def test_output_mode_starts_low_after_a_high_session(dio34):
    """Final-state check only: a glitch on the BNC needs a scope."""
    assert _set(dio34, MODE_OUTPUTS, 0)[0] == 0
    assert dio34.command(SET_DIGITAL_OUT_CMD, bytes([3, 1]))[0] == 0
    assert _set(dio34, MODE_INPUTS, 0)[0] == 0
    assert _set(dio34, MODE_OUTPUTS, 0)[0] == 0
    assert _get(dio34)[3] == 0, "a new output session must start LOW"


def test_outputs_drive_and_read_back(dio34):
    assert _set(dio34, MODE_OUTPUTS, 0)[0] == 0
    for port in (3, 4):
        for state in (1, 0):
            st, _, payload, _ = dio34.command(SET_DIGITAL_OUT_CMD, bytes([port, state]))
            assert st == 0, f"0xAA channel {port} refused: {bytes(payload)!r}"
            assert _get(dio34)[port] == state, f"port {port} data pin must read {state}"


def test_0xaa_refuses_while_inputs(dio34):
    assert _set(dio34, MODE_INPUTS, 0)[0] == 0
    st, _, payload, _ = dio34.command(SET_DIGITAL_OUT_CMD, bytes([3, 1]))
    assert st != 0, "0xAA channel 3 must refuse in input mode (no auto-promote)"
    assert b"SET_DIO34" in bytes(payload), f"error must name the remedy: {bytes(payload)!r}"
    assert _get(dio34)[1] == MODE_INPUTS


@pytest.mark.skipif(os.environ.get("DIO34_LOOPBACK") != "1",
                    reason="needs a BNC cable Digital IO 1 -> Digital IO 3; set DIO34_LOOPBACK=1")
def test_edge_logging_loopback(dio34):
    dio34.command(SET_DIO_ROLE_CMD, bytes([1, ROLE_OUT_PROGRAMMABLE]))
    dio34.command(SET_DIGITAL_OUT_CMD, bytes([1, 0]))
    assert _set(dio34, MODE_INPUTS, EDGE_BOTH)[0] == 0
    drain(dio34)
    n = 5
    for _ in range(n):
        dio34.command(SET_DIGITAL_OUT_CMD, bytes([1, 1]))
        dio34.command(SET_DIGITAL_OUT_CMD, bytes([1, 0]))
    recs, _ = drain(dio34)
    edges = [r for r in recs if r.type == REC_STATE and r.fields["kind"] == ST_DIO_EDGE]
    assert not any(r.fields.get("overflow") for r in edges)
    assert [r.fields["port"] for r in edges] == [3] * (2 * n)
    assert [r.fields["level"] for r in edges] == [1, 0] * n
    counts = [r.fields["edge_count"] for r in edges]
    assert all((b - a) & 0xFFFF == 1 for a, b in zip(counts, counts[1:])), "accepted-edge counts are consecutive"
    times = [r.t_us for r in edges]
    assert all((b - a) & 0xFFFFFFFF < 1_000_000 for a, b in zip(times, times[1:])), "edge times in order"
    assert _get(dio34)[5] == 0, "no overflow episode in a slow loopback"
    dio34.command(SET_DIO_ROLE_CMD, bytes([1, ROLE_OUT_PROGRAMMABLE]))
    dio34.command(SET_DIGITAL_OUT_CMD, bytes([1, 0]))
