"""Mode 4 loop input: trial-params (0x08) param[12] selects Analog In 1 (0, or
absent) or Analog In 1 minus Analog In 2 (1). docs/analog-in-sampling.md.

Needs an SD pattern (--pat) with more than a few frames. The motion tests
need BOTH analog inputs left open (nothing connected): an open input reads
about +9.7 V, so Analog In 1 alone drives the pattern fast while the
difference of the two is near zero. Set CLOSED_LOOP_OPEN_INPUTS=1 to run them.
"""
import os
import struct
import time

import pytest

from .commands import (
    ALL_OFF_CMD,
    FEATURE_MODE4_INPUT,
    GET_CONTROLLER_INFO_CMD,
    GET_FRAME_POSITION_CMD,
    SET_ANALOG_IN_CONFIG_CMD,
    TRIAL_PARAMS_CMD,
    controller_features,
)
from .telemetry_codec import REC_STATE, ST_LOOP_CONFIG
from .test_analog_sampler import FLAG_SAMPLING, configure
from .test_telemetry import drain, enable

INPUT_AIN1, INPUT_DIFF = 0, 1
OPEN_INPUTS = os.environ.get("CLOSED_LOOP_OPEN_INPUTS") == "1"


def trial(transport, pat, gain, loop_input=None, range_param=0):
    params = bytes([4]) + struct.pack("<HhHhH", pat, 0, 0, gain, 0)
    if loop_input is not None:
        params += bytes([range_param, loop_input])
    return transport.command(TRIAL_PARAMS_CMD, params)


def position(transport):
    st, _, payload, _ = transport.command(GET_FRAME_POSITION_CMD)
    assert st == 0
    return struct.unpack("<HH", bytes(payload))


def frames_moved(transport, seconds):
    """Net frames moved in `seconds`, taken from polls close enough together
    that a wrap around the pattern cannot be missed."""
    idx, n = position(transport)
    moved = 0
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        nxt, _ = position(transport)
        step = (nxt - idx) % n
        if step > n // 2:
            step -= n
        moved += step
        idx = nxt
    return moved, n


@pytest.fixture
def loop(transport, pat):
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_MODE4_INPUT):
        pytest.skip("firmware without the Mode 4 loop input byte (0xC2 feature bit 4 clear)")
    transport.command(ALL_OFF_CMD)
    assert configure(transport, 0)["mask"] == 0
    enable(transport, True)
    yield transport
    transport.command(ALL_OFF_CMD)
    transport.command(SET_ANALOG_IN_CONFIG_CMD, bytes([0, 0, 0]))


def test_loop_input_values(loop, pat):
    for value in (INPUT_AIN1, INPUT_DIFF):
        assert trial(loop, pat, gain=0, loop_input=value)[0] == 0, f"loop input {value} must be accepted"
        loop.command(ALL_OFF_CMD)
    assert trial(loop, pat, gain=0)[0] == 0, "the byte is optional"
    loop.command(ALL_OFF_CMD)
    assert trial(loop, pat, gain=0, loop_input=2)[0] != 0, "an unknown loop input must be refused"
    time.sleep(1.5)   # the error glyph clears itself
    loop.command(ALL_OFF_CMD)


def test_sampler_config_refused_during_trial(loop, pat):
    assert trial(loop, pat, gain=0, loop_input=INPUT_AIN1)[0] == 0
    st, _, _, _ = loop.command(SET_ANALOG_IN_CONFIG_CMD, bytes([3, 0, 0]))
    assert st != 0, "the sampler cannot be reconfigured under a closed-loop trial"


@pytest.mark.skipif(not OPEN_INPUTS, reason="needs both analog inputs open; set CLOSED_LOOP_OPEN_INPUTS=1")
@pytest.mark.parametrize("mask", [0, 1, 2, 3], ids=["sampler-off", "ain1-active", "ain2-active", "both-active"])
def test_single_input_moves_and_difference_holds(loop, pat, mask):
    r = configure(loop, mask)
    assert r["mask"] == mask and bool(r["flags"] & FLAG_SAMPLING) == bool(mask)
    time.sleep(0.05)
    # Open input: about +9.7 V. gain 20 = 2 fps/V, so about 19 fps.
    assert trial(loop, pat, gain=20, loop_input=INPUT_AIN1)[0] == 0
    moved, n = frames_moved(loop, 1.0)
    assert n > 4, "the pattern needs more than a few frames"
    assert 14 <= moved <= 25, f"Analog In 1 alone: {moved} frames in 1 s, expected about 19"
    loop.command(ALL_OFF_CMD)

    assert trial(loop, pat, gain=-20, loop_input=INPUT_AIN1)[0] == 0
    moved, _ = frames_moved(loop, 1.0)
    assert -25 <= moved <= -14, f"negative gain: {moved} frames in 1 s, expected about -19"
    loop.command(ALL_OFF_CMD)

    # Both open: the difference is near zero (each input is noisy, about 65 mV).
    assert trial(loop, pat, gain=20, loop_input=INPUT_DIFF)[0] == 0
    moved, _ = frames_moved(loop, 1.0)
    assert abs(moved) <= 2, f"Analog In 1 - Analog In 2 with both open: moved {moved} frames, expected about 0"
    loop.command(ALL_OFF_CMD)

    # The loop input is per trial: a trial that omits the byte is Analog In 1 again.
    assert trial(loop, pat, gain=20)[0] == 0
    moved, _ = frames_moved(loop, 1.0)
    assert 14 <= moved <= 25, f"after a difference trial, a trial without the byte moved {moved} frames"


def test_trial_writes_loop_config_record(loop, pat):
    drain(loop)
    assert trial(loop, pat, gain=-250, loop_input=INPUT_DIFF)[0] == 0
    loop.command(ALL_OFF_CMD)
    cfg = [r for r in drain(loop)[0] if r.type == REC_STATE and r.fields["kind"] == ST_LOOP_CONFIG]
    assert len(cfg) == 1
    assert (cfg[0].fields["loop_input"], cfg[0].fields["gain"]) == (INPUT_DIFF, -250)
