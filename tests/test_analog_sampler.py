"""Background analog-in sampling and logging: SET_ANALOG_IN_CONFIG 0x90,
GET_ANALOG_IN_CONFIG 0x91, telemetry STATE kind ain_sample (src/AinSampler.h).

Needs no signal on the BNCs: the tests check rates, counters, record shape and
that the sampled value agrees with a direct read. They leave the configuration
as at boot (no channel active, no logging). Nothing is written to EEPROM or the
SD card.

Metronome builds (0xC2 feature bit 15) sample from boot, whatever the mask: the
mask there only selects the channels that are logged, and the "sampling" flag is
always set.
"""
import struct
import time

import pytest

from .commands import (
    ALL_OFF_CMD,
    FEATURE_AI_SAMPLER,
    FEATURE_MODES_METRONOME,
    GET_ANALOG_IN_CMD,
    GET_ANALOG_IN_CONFIG_CMD,
    GET_ANALOG_IN_RAW_CMD,
    GET_CONTROLLER_INFO_CMD,
    GET_PANEL_INVENTORY_CMD,
    PANEL_INVENTORY_SCAN_CMD,
    SET_ANALOG_IN_CONFIG_CMD,
    controller_features,
)
from .telemetry_codec import REC_STATE, ST_AIN_SAMPLE
from .test_telemetry import NO_ACK, drain, enable, get_block

RECORD_LEN = 21
FLAG_SAMPLING, FLAG_RECORDING = 0x01, 0x02
LOG_RATES = (10, 50, 100, 250, 500)


def parse(payload):
    assert len(payload) == RECORD_LEN, f"expected the {RECORD_LEN}-byte record, got {len(payload)}B"
    ver, mask, sample_hz, log_hz, flags, samples, missed, log_lost, isr_max_us = struct.unpack(
        "<BBHHBIIIH", bytes(payload))
    return {"ver": ver, "mask": mask, "sample_hz": sample_hz, "log_hz": log_hz, "flags": flags,
            "samples": samples, "missed": missed, "log_lost": log_lost, "isr_max_us": isr_max_us}


def get(transport):
    st, echo, payload, _ = transport.command(GET_ANALOG_IN_CONFIG_CMD)
    assert st == 0 and echo == GET_ANALOG_IN_CONFIG_CMD
    return parse(payload)


def read_while_logging(transport, seconds):
    """Read telemetry blocks for `seconds` with one acknowledgement cursor.
    (drain() expects a quiet ring; here the controller keeps writing.)"""
    recs, ack = [], NO_ACK
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        _, got, _ = get_block(transport, ack)
        if got:
            ack = got[-1].seq
            recs += got
    if ack != NO_ACK:
        _, got, _ = get_block(transport, ack)
        recs += got
    return recs


def configure(transport, mask, log_hz=0):
    st, _, payload, _ = transport.command(SET_ANALOG_IN_CONFIG_CMD, bytes([mask]) + struct.pack("<H", log_hz))
    assert st == 0, f"SET_ANALOG_IN_CONFIG mask={mask} log={log_hz} refused"
    return parse(payload)


@pytest.fixture
def sampler(transport):
    st, _, info, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if not controller_features(info) & (1 << FEATURE_AI_SAMPLER):
        pytest.skip("firmware without the analog-in sampler (0xC2 feature bit 2 clear)")
    enable(transport, True)
    configure(transport, 0)
    yield transport
    transport.command(SET_ANALOG_IN_CONFIG_CMD, bytes([0, 0, 0]))


def test_off_at_start_and_record_shape(sampler):
    r = get(sampler)
    assert r["ver"] == 1 and r["sample_hz"] == 1000
    st, _, info, _ = sampler.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    # A metronome build samples from boot: no channel is active, and the sampling flag is set.
    always_on = bool(controller_features(info) & (1 << FEATURE_MODES_METRONOME))
    assert (r["mask"], r["log_hz"], r["flags"]) == (0, 0, FLAG_SAMPLING if always_on else 0)


def test_rejects_bad_args(sampler):
    for body in (bytes([4, 0, 0]),                      # unknown channel bit
                 bytes([1]) + struct.pack("<H", 123),   # rate not in the list
                 bytes([1]) + struct.pack("<H", 1000),  # the sample rate is not a log rate
                 bytes([0]) + struct.pack("<H", 100),   # logging with no active channel
                 bytes([1, 0])):                        # short
        st, _, _, _ = sampler.command(SET_ANALOG_IN_CONFIG_CMD, body)
        assert st != 0, f"{body.hex()} must be refused"
    assert get(sampler)["mask"] == 0, "a refused request changes nothing"


def test_samples_at_1khz_without_misses(sampler):
    r = configure(sampler, 0x03)
    assert r["flags"] & FLAG_SAMPLING and not r["flags"] & FLAG_RECORDING
    time.sleep(0.05)
    a, ta = get(sampler), time.monotonic()
    time.sleep(1.0)
    b, tb = get(sampler), time.monotonic()
    rate = (b["samples"] - a["samples"]) / (tb - ta)
    assert 950 < rate < 1050, f"sample rate {rate:.0f} Hz, expected 1000"
    assert b["missed"] == 0, "no conversion may still be running at the next tick"
    assert b["isr_max_us"] < 100, f"sampler interrupt took {b['isr_max_us']} us"


def test_sampled_value_agrees_with_direct_read(sampler):
    def read():
        st, _, mv, _ = sampler.command(GET_ANALOG_IN_CMD)
        assert st == 0
        st, _, raw, _ = sampler.command(GET_ANALOG_IN_RAW_CMD)
        assert st == 0
        return struct.unpack_from("<hh", bytes(mv)), struct.unpack("<HH", bytes(raw))

    direct_mv, direct_raw = read()
    configure(sampler, 0x03)
    time.sleep(0.05)
    sampled_mv, sampled_raw = read()
    for ch in (0, 1):
        # An open input sits at the top of the range and is noisy (about 65 mV): allow for it.
        assert abs(sampled_mv[ch] - direct_mv[ch]) < 300, f"Analog In {ch + 1}: {sampled_mv[ch]} vs {direct_mv[ch]} mV"
        assert abs(sampled_raw[ch] - direct_raw[ch]) < 60


@pytest.mark.parametrize("log_hz", LOG_RATES)
def test_logging_rate_and_record_shape(sampler, log_hz):
    drain(sampler)
    r = configure(sampler, 0x03, log_hz)
    t0 = time.monotonic()
    assert r["flags"] & FLAG_RECORDING
    recs = read_while_logging(sampler, 1.5)
    stopped = configure(sampler, 0)
    elapsed = time.monotonic() - t0
    recs += drain(sampler)[0]          # the ring is quiet now; queued samples were still delivered
    recs = list({x.seq: x for x in recs}.values())   # a block not yet acknowledged is delivered again
    ain = [x for x in recs if x.type == REC_STATE and x.fields["kind"] == ST_AIN_SAMPLE]
    want = 1_000_000 // log_hz
    for ch in (1, 2):
        mine = [x for x in ain if x.fields["channel"] == ch]
        assert 0.9 * log_hz * elapsed - 2 <= len(mine) <= log_hz * elapsed + 2, \
            f"Analog In {ch}: {len(mine)} records in {elapsed:.2f} s at {log_hz} Hz"
        steps = {(b.t_us - a.t_us) & 0xFFFFFFFF for a, b in zip(mine, mine[1:])}
        assert all(abs(s - want) < 300 for s in steps), f"log intervals {sorted(steps)[:5]} us, expected {want}"
    assert stopped["log_lost"] == 0, "a stop keeps the counters of the run"
    assert stopped["samples"] > 1000


def test_only_active_channels_are_logged(sampler):
    drain(sampler)
    configure(sampler, 0x02, 100)
    time.sleep(0.3)
    configure(sampler, 0)
    ain = [x for x in drain(sampler)[0] if x.type == REC_STATE and x.fields["kind"] == ST_AIN_SAMPLE]
    assert ain and {x.fields["channel"] for x in ain} == {2}


def test_recording_flag_follows_telemetry(sampler):
    configure(sampler, 0x01, 100)
    assert get(sampler)["flags"] & FLAG_RECORDING
    enable(sampler, False)
    try:
        assert not get(sampler)["flags"] & FLAG_RECORDING
        time.sleep(0.3)
        assert get(sampler)["log_lost"] == 0, "samples nobody records are dropped quietly, not counted as lost"
    finally:
        enable(sampler, True)


def test_no_misses_during_a_fingerprint_sweep(sampler):
    """The panel fingerprint sweep reprograms the watchdog twice per panel. That used to hold
    interrupts off long enough to delay a sampler tick (bench 2026-12-14: 10 missed pairs in
    15 sweeps of 20 panels). Skips on a controller with no panels (the sweep has nothing to do).
    A blocking build must miss nothing; a metronome build has a few milliseconds without a
    sample per panel by design (bench 2026-12-30: 141 ms in 3 sweeps of 20 panels), and that
    must end with the sweep."""
    from .test_health import WDOG_ARMED, WDOG_CONFIG_FAILED, WDOG_SUSPENDED, read_health
    from .test_panel_inventory import FLAG_FP_IN_PROGRESS, PRESENT, _parse_page, read_all

    t = sampler
    st, _, _, _ = t.command(ALL_OFF_CMD)             # the scan is refused while the display runs
    assert st == 0
    armed = read_health(t).wdog_flags & WDOG_ARMED   # a disarmed watchdog is not reprogrammed
    before = configure(t, 3)
    assert before["flags"] & FLAG_SAMPLING
    t0 = time.monotonic()
    present = 0
    for _ in range(3):
        st, _, _, _ = t.command(PANEL_INVENTORY_SCAN_CMD, bytes([1]), timeout=15.0)
        assert st == 0
        deadline = time.monotonic() + 120
        while True:
            # One step on a panel that stops answering blocks the main loop for up to 3.4 s.
            st, _, page, _ = t.command(GET_PANEL_INVENTORY_CMD, timeout=6.0)
            _, hdr, _ = _parse_page(st, bytes(page))
            assert st == 0
            if not hdr["flags"] & FLAG_FP_IN_PROGRESS:
                break
            assert time.monotonic() < deadline, "fingerprint sweep did not end"
            time.sleep(0.1)
        _, entries = read_all(t)
        present = sum(1 for status, _crc in entries if status >= PRESENT)
        if present == 0:
            break
    elapsed = time.monotonic() - t0
    r = get(t)
    h = read_health(t)
    if present == 0:
        pytest.skip("no panels answered the presence scan")
    if not armed:
        pytest.skip("watchdog disarmed: the sweep did not reprogram it")
    assert r["flags"] & FLAG_SAMPLING, "sampling stopped during the sweeps"
    assert r["samples"] - before["samples"] >= 0.95 * 1000 * elapsed - 50, \
        f"only {r['samples'] - before['samples']} sample pairs in {elapsed:.1f} s"
    st, _, info, _ = t.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    if controller_features(info) & (1 << FEATURE_MODES_METRONOME):
        # Metronome builds: `missed` counts the milliseconds with no conversion of either input
        # (Metronome.cpp, closeWindow). No conversion is started while a blocking panel exchange
        # holds the bus, and the sweep is made of such exchanges, so each panel costs a few
        # milliseconds of samples (the display is stopped for a sweep). What must hold: the loss
        # is of that size, and it ends with the sweep.
        sweeps = 3
        assert r["missed"] <= 6 * present * sweeps, \
            f"{r['missed']} ms without a sample during {sweeps} fingerprint sweeps of {present} panels (expected a few per panel)"
        time.sleep(1.0)
        after = get(t)
        assert after["missed"] == r["missed"], \
            f"{after['missed'] - r['missed']} ms without a sample in the second after the sweeps (nothing blocks then)"
        print(f"\n{r['missed']} ms without a sample in {sweeps} sweeps of {present} panels ({elapsed:.1f} s)")
    else:
        assert r["missed"] == 0, f"{r['missed']} sample pairs missed during 3 fingerprint sweeps of {present} panels"
    assert h.wdog_flags & WDOG_ARMED and not h.wdog_flags & (WDOG_SUSPENDED | WDOG_CONFIG_FAILED), \
        f"watchdog not back to normal after the sweeps: flags {h.wdog_flags:#04x}"
