"""PWM on "Digital IO 3/4 (5V)" (GET_DIO34_PWM 0x92 / SET_DIO34_PWM 0x93, src/DioPair.h "PWM").

Instrument-free: the frequency is checked with the firmware's count of started
periods against the host clock, and the duty by reading the pin level
(GET_DIO34 0xAF) many times at unrelated moments. Both check what the
controller drives, not what arrives at the BNC: for that, put a scope or a
logic analyzer on the BNC.

NOTHING should be connected to the two BNCs that must not be switched: the
tests drive both ports. Boards without the ports and firmware without feature
bit 9 skip the file. Every test leaves the pair as inputs (the boot state) and
the period at 1000 us. The file is part of the ordinary suite: do not run the
suite with a load on these BNCs that must stay off.

Run this file alone against a bench controller:
    pixi run pytest tests/test_dio34_pwm.py --transport=serial --port <device>
"""

import random
import struct
import time

import pytest

from .commands import (
    FEATURE_DIO34_PWM,
    GET_CONTROLLER_INFO_CMD,
    GET_DIO34_CMD,
    GET_DIO34_PWM_CMD,
    SET_DIGITAL_OUT_CMD,
    SET_DIO34_CMD,
    SET_DIO34_PWM_CMD,
    controller_features,
)

MODE_INPUTS, MODE_OUTPUTS = 0, 1
FLAG_PRESENT, FLAG_OUTPUTS, FLAG_RUNNING = 0x01, 0x02, 0x04
DEFAULT_PERIOD_US = 1000
REPLY_LEN = 14


def parse(payload):
    payload = bytes(payload)
    assert len(payload) == REPLY_LEN, f"expected {REPLY_LEN} bytes, got {len(payload)}"
    ver, flags, duty3, duty4, period_us, periods = struct.unpack("<BBHHII", payload)
    assert ver == 1
    return {"present": bool(flags & FLAG_PRESENT), "outputs": bool(flags & FLAG_OUTPUTS),
            "running": bool(flags & FLAG_RUNNING), "duty": {3: duty3, 4: duty4},
            "period_us": period_us, "periods": periods}


def get(transport):
    st, echo, payload, _ = transport.command(GET_DIO34_PWM_CMD)
    assert (st, echo) == (0, GET_DIO34_PWM_CMD), f"GET_DIO34_PWM failed: {st} {bytes(payload)!r}"
    return parse(payload)


def set_duty(transport, channel, duty):
    return transport.command(SET_DIO34_PWM_CMD, struct.pack("<BH", channel, duty))


def set_period(transport, period_us):
    return transport.command(SET_DIO34_PWM_CMD, struct.pack("<I", period_us))


def set_both(transport, channel, duty, period_us):
    return transport.command(SET_DIO34_PWM_CMD, struct.pack("<BHI", channel, duty, period_us))


def levels(transport):
    st, _, payload, _ = transport.command(GET_DIO34_CMD)
    assert st == 0
    return payload[3], payload[4]


def high_fraction(transport, samples=1200):
    """Fraction of level reads that were HIGH, per port, at unrelated moments."""
    rng = random.Random(1234)
    n3 = n4 = 0
    for _ in range(samples):
        time.sleep(rng.uniform(0.0, 0.003))
        l3, l4 = levels(transport)
        n3 += l3
        n4 += l4
    return n3 / samples, n4 / samples


@pytest.fixture
def pwm(transport):
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_DIO34_PWM):
        pytest.skip("firmware without PWM on Digital IO 3/4 (0xC2 feature bit 9)")
    if not get(transport)["present"]:
        pytest.skip("this board has no Digital IO 3/4")
    assert transport.command(SET_DIO34_CMD, bytes([MODE_INPUTS, 0]))[0] == 0
    assert transport.command(SET_DIO34_CMD, bytes([MODE_OUTPUTS, 0]))[0] == 0
    assert set_period(transport, DEFAULT_PERIOD_US)[0] == 0
    try:
        yield transport
    finally:
        # Inputs FIRST: that stops PWM whatever else fails. Then the period.
        stopped = transport.command(SET_DIO34_CMD, bytes([MODE_INPUTS, 0]))[0]
        try:
            transport.command(SET_DIO34_CMD, bytes([MODE_OUTPUTS, 0]))
            set_period(transport, DEFAULT_PERIOD_US)
        finally:
            stopped_again = transport.command(SET_DIO34_CMD, bytes([MODE_INPUTS, 0]))[0]
        assert stopped == 0 and stopped_again == 0, "could not return Digital IO 3/4 to inputs: PWM may still run"


def test_state_after_entering_output_mode(pwm):
    s = get(pwm)
    assert s["outputs"] and not s["running"]
    assert s["duty"] == {3: 0, 4: 0} and s["period_us"] == DEFAULT_PERIOD_US
    assert levels(pwm) == (0, 0)


def test_refused_while_the_pair_is_inputs(pwm):
    assert pwm.command(SET_DIO34_CMD, bytes([MODE_INPUTS, 0]))[0] == 0
    assert set_duty(pwm, 3, 500)[0] == 1
    assert set_period(pwm, 2000)[0] == 1
    s = get(pwm)
    assert not s["outputs"] and not s["running"] and s["duty"] == {3: 0, 4: 0}


def test_bad_requests_are_refused_and_change_nothing(pwm):
    assert set_both(pwm, 3, 300, 2000)[0] == 0
    before = get(pwm)
    bad = [struct.pack("<BH", 2, 100), struct.pack("<BH", 5, 100), struct.pack("<BH", 3, 1001),
           struct.pack("<I", 99), struct.pack("<I", 1000001),
           struct.pack("<BHI", 4, 500, 99),      # good duty, bad period: the duty is not applied
           struct.pack("<BHI", 4, 1001, 5000),   # bad duty, good period: the period is not applied
           b"", bytes([3]), bytes([3, 0]), bytes(5), bytes(6), bytes(8)]
    for arg in bad:
        st, echo, _, _ = pwm.command(SET_DIO34_PWM_CMD, arg)
        assert (st, echo) == (1, SET_DIO34_PWM_CMD), arg.hex()
    after = get(pwm)
    assert (after["duty"], after["period_us"], after["running"]) == (before["duty"], before["period_us"], True)


def test_duty_0_and_1000_are_static_levels(pwm):
    assert parse(set_duty(pwm, 3, 1000)[2])["running"] is False
    assert parse(set_duty(pwm, 4, 0)[2])["running"] is False
    assert all(levels(pwm) == (1, 0) for _ in range(50))
    assert set_duty(pwm, 3, 0)[0] == 0 and set_duty(pwm, 4, 1000)[0] == 0
    assert all(levels(pwm) == (0, 1) for _ in range(50))
    assert get(pwm)["duty"] == {3: 0, 4: 1000}


@pytest.mark.parametrize("period_us", [100, 1000, 20000])
def test_frequency(pwm, period_us):
    """The firmware's period count against the host clock: 2 % (the host timing, not the timer)."""
    assert parse(set_both(pwm, 3, 500, period_us)[2])["running"]
    time.sleep(0.2)
    t0 = time.monotonic(); a = get(pwm)["periods"]
    time.sleep(2.0)
    t1 = time.monotonic(); b = get(pwm)["periods"]
    rate = ((b - a) & 0xFFFFFFFF) / (t1 - t0)
    assert rate == pytest.approx(1e6 / period_us, rel=0.02), f"{rate:.1f} periods/s at {period_us} us"


@pytest.mark.parametrize("duty3,duty4", [(250, 800), (50, 950), (500, 0)])
def test_duty_seen_on_the_pins(pwm, duty3, duty4):
    assert set_period(pwm, 20000)[0] == 0            # 50 Hz: slow against the read jitter
    assert set_duty(pwm, 3, duty3)[0] == 0 and set_duty(pwm, 4, duty4)[0] == 0
    f3, f4 = high_fraction(pwm)
    assert f3 == pytest.approx(duty3 / 1000, abs=0.05), f"port 3: {f3:.3f} high at duty {duty3}"
    assert f4 == pytest.approx(duty4 / 1000, abs=0.05), f"port 4: {f4:.3f} high at duty {duty4}"


def test_duty_at_1_khz(pwm):
    assert set_duty(pwm, 3, 300)[0] == 0 and set_duty(pwm, 4, 700)[0] == 0
    f3, f4 = high_fraction(pwm)
    assert f3 == pytest.approx(0.3, abs=0.06) and f4 == pytest.approx(0.7, abs=0.06), (f3, f4)


def test_set_digital_out_ends_pwm_on_that_port(pwm):
    assert set_duty(pwm, 3, 400)[0] == 0 and set_duty(pwm, 4, 600)[0] == 0
    assert pwm.command(SET_DIGITAL_OUT_CMD, bytes([3, 1]))[0] == 0
    s = get(pwm)
    assert s["duty"] == {3: 1000, 4: 600} and s["running"]
    assert all(levels(pwm)[0] == 1 for _ in range(50))
    assert pwm.command(SET_DIGITAL_OUT_CMD, bytes([4, 0]))[0] == 0
    s = get(pwm)
    assert s["duty"] == {3: 1000, 4: 0} and not s["running"]
    assert all(levels(pwm) == (1, 0) for _ in range(20))


def test_going_back_to_inputs_stops_pwm(pwm):
    assert set_both(pwm, 3, 500, 5000)[0] == 0
    assert pwm.command(SET_DIO34_CMD, bytes([MODE_INPUTS, 0]))[0] == 0
    s = get(pwm)
    assert not s["running"] and s["duty"] == {3: 0, 4: 0} and s["period_us"] == 5000
    a = s["periods"]
    time.sleep(0.2)
    assert get(pwm)["periods"] == a, "the timer still counts periods with the pair as inputs"
    # Outputs again: both LOW, no PWM, until a duty is set.
    assert pwm.command(SET_DIO34_CMD, bytes([MODE_OUTPUTS, 0]))[0] == 0
    assert levels(pwm) == (0, 0) and not get(pwm)["running"]


def test_period_and_duty_in_one_request(pwm):
    """[08 93 ...] with duty 0 ends PWM: the new period never runs with the old duty."""
    assert set_both(pwm, 3, 900, 1000)[0] == 0
    s = parse(set_both(pwm, 3, 0, 1000000)[2])       # 1 s period: an old-duty pulse would be HIGH for 0.9 s
    assert s["duty"][3] == 0 and s["period_us"] == 1000000 and not s["running"]
    assert all(levels(pwm)[0] == 0 for _ in range(200))
    assert set_both(pwm, 4, 1000, 1000)[0] == 0
    assert all(levels(pwm) == (0, 1) for _ in range(50))


def test_period_change_keeps_the_duty(pwm):
    assert set_both(pwm, 4, 250, 1000)[0] == 0
    s = parse(set_period(pwm, 50000)[2])
    assert s["duty"][4] == 250 and s["period_us"] == 50000 and s["running"]
    _, f4 = high_fraction(pwm, 800)
    assert f4 == pytest.approx(0.25, abs=0.05), f4
