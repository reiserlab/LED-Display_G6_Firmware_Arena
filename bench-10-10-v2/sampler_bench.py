"""Bench check of the analog sampler of the metronome builds. THIS SCRIPT OPENS THE SERIAL PORT
and changes Analog Out and the display (all-on at --range, Standard mode).

  pixi run python -u bench-10-10-v2/sampler_bench.py <port> --label paired [--range 4] [--no-cal-sample]

Cabling (the standard set-up without an instrument): Analog Out -> BNC tee -> Analog In 1 and
Analog In 2. Both inputs then see the same voltage, so their difference shows the two channels
and converters, not the source. Analog Out is no reference (0 to 5 V, it follows the 5 V rail).

What it does:
  1. reads the calibration record (0xA7) and the sampler flags;
  2. display stopped: Analog Out at 0 to 5 V in steps, 3 s of 1 ms samples (0x97) at each;
  3. display stopped, Analog Out 2.5 V: 10 s of samples, the supply window (0x9B), 0xA4, 0xA5, and
     one calibration sample of each input (0xA6, taken and discarded: nothing is stored);
  4. all-on at --range in Standard mode, Analog Out 2.5 V: 15 s of samples and the counters;
  5. Stop (which sets Analog Out to 0 V), mode as found.

Numbers are in ADC counts where the two inputs are compared (the mV of a sample are turned back
into counts with the calibration in force for that input), so that a calibrated and a not
calibrated input can be set side by side. A sample whose number is 1 more than a multiple of 7
has two supply conversions and 6 of each input; the table by (number mod 7) shows whether the
place of the slow slot leaves a mark.

Judged: every record complete (no sample lost by the reader) and taken at 1000 samples and
8000 ticks a second by the host's clock, no clipped or held samples, every conversion slot
taken, none skipped or missed, no lost tick, the tick interrupt under ISR_LIMIT_US, both inputs
follow Analog Out over the same span, the 0x9B window agrees with the 1 ms supply values in count
and mean, the calibration sample agrees with the 1 ms samples, with all-on the frames sent at the
mode's rate and more supply current than stopped, no frame sent in a stopped record, the display
in the state the record was meant for, the calibration record unchanged. The noise and offset figures are reported, not judged.

What it needs: a controller nobody else uses (the firmware also serves a network client, and
nothing reserves the controller for one host), with the display stopped. It refuses, after
reads only, a running display, a build without the supply current input, and a calibration
record it does not know. Until the first Stop it sends reads only, and nothing is sent at the
end of a run that was refused or that failed during those reads. One thing the reads do change:
on a bench build the first one (0xC2) ends a running LED scan. The firmware's list of reads
that a scan allows does not hold 0xC2, and no command that every build knows tells whether a
scan runs (0xDA, unknown to a build without the scan, would put the error glyph on its panels).
What it changes from the first Stop on: Stop (which also ends an Analog Out table, sets the
programmable digital outputs low and switches PWM off), Analog Out, the metronome counters
(cleared before every record, 0x94), Standard mode and all-on at --range (the range stays). It
takes one calibration sample per input and discards it (the main loop is held 200 ms for each:
on USB-C power a message of the source can go unanswered in that time); it leaves that out when
calibration points are waiting in the controller's memory, because the discard would take them
too. After a failed check nothing more is driven: the sweep ends, no calibration sample is
taken, nothing is lit. When another tool's display or settings turn up while this script has
the display stopped, nothing more is sent, not even Stop (Analog Out stays where it is). The
range is checked half a second after all-on is asked for, before the 15 s record. All-on
has no time limit in the firmware: if the host dies during the 17 s, the arena stays lit at
--range until the next Stop.
Not seen by this set-up: an input that returns the other input's value (the tee gives both the
same voltage), absolute accuracy, negative voltages.
Raw samples: logs/sampler_bench_<label>_<time>.csv, written record by record while the run goes
on, so an aborted run keeps what it had.
"""
import argparse
import collections
import csv
import math
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
from bench_session import LOG_DIR, BenchError, Session  # noqa: E402
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (ALL_ON_CMD, FEATURE_POWER_INPUT, FEATURE_RANGE_BYTE, GET_ANALOG_CAL_CMD, GET_ANALOG_IN_CMD,  # noqa: E402
                            GET_ANALOG_IN_RAW_CMD, GET_ANALOG_SAMPLES_CMD, GET_FIRMWARE_VERSION_CMD, GET_METRONOME_CMD,
                            GET_POWER_INPUT_CMD, SET_ANALOG_CAL_CMD, SET_AO_VOLTAGE_CMD, SET_METRONOME_CMD)
from tests.test_health import HEALTH_VER  # noqa: E402

ISR_LIMIT_US = 40
FULL_SCALE = 4095
ACTION_SAMPLE_A, ACTION_DISCARD = 0, 4
AO_STEPS_MV = (0, 1000, 2000, 3000, 4000, 5000)
AO_MID_MV = 2500
CAL_PENDING_FLAGS = 0x1E   # 0xA7 flags: a sampled point of either input is waiting for its commit
MIN_SWEEP_SPAN = 900       # counts between Analog Out 0 V and 5 V (1061 measured; Analog Out follows the 5 V rail)
SPAN_RATIO = (0.9, 1.1)    # span of Analog In 2 over that of Analog In 1: on a tee they are the same
RATE_TOL = 0.02            # samples and ticks a second against the host's clock
WINDOW_TOL = 0.03          # 0x9B window values against the 1 ms values that fell into the window
POLL_SLEEP_S = 0.004       # between two 0x97 requests when the reader has caught up (--poll-ms)
SUPPLY_MA_PER_COUNT = 3300 / 4095 / 0.492   # supply current input: 0.492 V per A (kImonVoltsPerAmp, src/PowerInput.cpp)
WINDOW_MEAN_TOL = 0.02     # 0x9B window mean against the 1 ms supply values of the same second
CAL_SAMPLE_TOL = 3         # counts: a 0xA6 sample against the 1 ms samples of the same voltage
LIT_MIN_MA = 5             # all-on must draw this much more than the stopped arena
LIT_SHIFT_TOL = 20         # counts an input may move when the arena is lit (Analog Out follows the 5 V rail: 2 measured)
STATE_ALL_OFF, STATE_ALL_ON = 0, 1   # health record: arena state


def parse_cal(p):
    p = bytes(p)
    if len(p) != 34:
        raise BenchError(f"calibration record is {len(p)} B, 34 expected")
    ch = []
    for i in range(2):
        valid, raw_a, mv_a, raw_b, mv_b, deadband, t = struct.unpack("<BHhHhHI", p[4 + 15 * i: 19 + 15 * i])
        if valid and (raw_a == raw_b or mv_a == mv_b):
            raise BenchError(f"calibration record: Analog In {i + 1} is valid with two equal points")
        ch.append(dict(valid=valid, raw_a=raw_a / 16, mv_a=mv_a, raw_b=raw_b / 16, mv_b=mv_b, deadband=deadband, time=t))
    return dict(version=p[0], adc_bits=p[1], source=p[2], flags=p[3], ch=ch)


def counts_of(mv, cal_ch):
    """ADC counts behind a sample's mV: the inverse of the conversion in force for that input."""
    if cal_ch["valid"]:
        return cal_ch["raw_a"] + (mv - cal_ch["mv_a"]) * (cal_ch["raw_b"] - cal_ch["raw_a"]) / (cal_ch["mv_b"] - cal_ch["mv_a"])
    return (mv / 20000.0 + 0.5) * FULL_SCALE


def stats(v):
    if not v:
        return float("nan"), float("nan")
    m = sum(v) / len(v)
    return m, (sum((x - m) ** 2 for x in v) / len(v)) ** 0.5


def record(s, seconds, hdr, sink=None):
    """`seconds` of 1 ms samples without a gap: (samples, numbers, lost, batch, per_s). batch[i]
    is the number of the 0x97 request that returned sample i: the requests themselves may disturb
    the conversions, and the raw file then shows where each one fell. per_s is the rate at which
    the controller made samples, by the host's clock. `sink(first, samples, request)` gets every
    reply as it comes, so that an aborted record is not lost. `hdr` is the sampler's flags
    (calibrated 1, calibrated 2, supply present) as found before the run: every reply has them."""
    def checked(r):
        if (r.ai1_calibrated, r.ai2_calibrated, r.supply_present) != hdr:
            raise BenchError("the sampler's flags (calibrated, supply present) are not those found before the run")
        if r.first + len(r.samples) > r.next:
            raise BenchError(f"0x97 reply: samples {r.first} to {r.first + len(r.samples) - 1}, and the next one to be stored is {r.next}")
        return r

    r = checked(mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=1))))
    t0 = t1 = time.monotonic()
    n0 = n1 = nxt = r.next
    samples, numbers, lost, batch, k = [], [], 0, [], 0
    want = int(seconds * 1000)
    while len(samples) < want and time.monotonic() - t0 < seconds + 5:
        r = checked(mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first=nxt))))
        t1, n1 = time.monotonic(), r.next
        if r.first < nxt or r.next < nxt:
            s.lost_control = True       # the settings found belong to the session before the restart
            raise BenchError(f"sample number went back ({nxt} -> {r.first}): the controller restarted")
        lost += r.first - nxt
        samples += r.samples
        numbers += range(r.first, r.first + len(r.samples))
        batch += [k] * len(r.samples)
        if sink:
            sink(r.first, r.samples, k)
        k += 1
        nxt = r.first + len(r.samples)
        if len(r.samples) < mc.SAMPLES_MAX:
            time.sleep(POLL_SLEEP_S)
    per_s = (n1 - n0) / (t1 - t0) if t1 > t0 else float("nan")
    return samples, numbers, lost, batch, per_s


def window(s):
    p = s.cmd(GET_POWER_INPUT_CMD, bytes([2]))
    if len(p) < 12:
        raise BenchError(f"0x9B window reply of {len(p)} B, 12 expected")
    n, total, lo, hi = struct.unpack_from("<IIHH", p, 0)
    return n, total, lo, hi


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--label", default="run")
    ap.add_argument("--range", type=int, default=4, help="all-on range 4 (default) to 6; brighter is refused")
    ap.add_argument("--no-cal-sample", action="store_true", help="leave out the 0xA6 sample")
    ap.add_argument("--no-display", action="store_true", help="leave out the all-on part")
    ap.add_argument("--poll-ms", type=float, default=4.0, help="pause between two 0x97 requests when caught up (default 4)")
    ap.add_argument("--supply-per-ms", type=float, default=8 / 7,
                    help="supply conversions a millisecond the 0x9B window must hold: 8/7 (default, every seventh tick is "
                         "a slow slot); 1 for firmware before 84ddb2f")
    a = ap.parse_args()
    global POLL_SLEEP_S
    if not (math.isfinite(a.poll_ms) and 0 <= a.poll_ms <= 50):
        raise SystemExit("--poll-ms is 0 to 50")
    if not (math.isfinite(a.supply_per_ms) and 0.5 <= a.supply_per_ms <= 8):
        raise SystemExit("--supply-per-ms is 0.5 to 8")
    POLL_SLEEP_S = a.poll_ms / 1000.0
    if not 4 <= a.range <= 6:
        raise SystemExit("--range is 4 to 6 on this board")
    # The raw file exists before the controller is touched and is written record by record.
    out = LOG_DIR / f"sampler_bench_{a.label}_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with out.open("x", newline="") as f:
        raw = Raw(f)
        try:
            code = run(a, raw)
        finally:
            f.flush()
            print(f"wrote {out} ({raw.n} samples)")
    sys.exit(code)


class Raw:
    """The raw samples file: (condition, number, ai1_mv, ai2_mv, supply_ma, flags, request)."""

    def __init__(self, f):
        self.f, self.w, self.n = f, csv.writer(f), 0
        self.w.writerow(["condition", "sample_no", "ai1_mv", "ai2_mv", "supply_ma", "flags", "request"])
        f.flush()

    def add(self, name, first, samples, request):
        self.w.writerows((name, first + i, x.ai1_mv, x.ai2_mv, x.supply_ma, x.flags, request) for i, x in enumerate(samples))
        self.n += len(samples)


def d32(now, then):
    """Difference of two readings of a 32-bit counter that runs on over a clear and wraps."""
    return (now - then) & 0xFFFFFFFF


def run(a, raw):
    # read_only until the first Stop: whatever goes wrong before it (a refusal, a lost reply, a
    # broken pipe on the terminal), the end of the session sends nothing to the controller.
    with Session(a.port, f"sampler bench [{a.label}]", f"sampler_bench_{a.label}", read_only=True) as s:
        before = s.preflight(expect_hz=mc.METRONOME_HZ)
        try:
            if before.display_running:
                raise BenchError("a display is running: stop it first")
            if not s.has(FEATURE_RANGE_BYTE):
                raise BenchError("this firmware has no brightness range byte (feature bit 14): all-on at a range cannot be asked for")
            if not s.has(FEATURE_POWER_INPUT):
                raise BenchError("this build has no supply current input (feature bit 16): the script is for the arena_10-10 v2")
            fw = s.cmd(GET_FIRMWARE_VERSION_CMD)
            cal_raw = s.cmd(GET_ANALOG_CAL_CMD)
            cal = parse_cal(cal_raw)
            if (cal["version"], cal["adc_bits"] & 0x7F) != (2, 12):
                raise BenchError(f"calibration record version {cal['version']}, {cal['adc_bits'] & 0x7F} bits: this script knows "
                                 "version 2, 12 bits")
            hdr = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=1)))
            if not hdr.supply_present:
                raise BenchError("the sampler reports no supply current input")
            h0 = s.health()
            if h0.ver != HEALTH_VER or h0.state != STATE_ALL_OFF:
                raise BenchError(f"health record version {h0.ver}, arena state {h0.state}: version {HEALTH_VER} and state "
                                 f"{STATE_ALL_OFF} (all off) are needed")
        except (BenchError, ValueError) as e:
            raise BenchError(f"{e} (only reads were sent)") from None
        if len(fw) >= 46:
            s.say("firmware: sha " + fw[4:12].split(b"\0")[0].decode("ascii", "replace") + ", date "
                  + fw[12:22].split(b"\0")[0].decode("ascii", "replace") + ", branch "
                  + fw[22:46].split(b"\0")[0].decode("ascii", "replace"))
        s.say(f"calibration record: version {cal['version']}, adc_bits 0x{cal['adc_bits']:02X}, source {cal['source']}, flags 0x{cal['flags']:02X}")
        for i, c in enumerate(cal["ch"], 1):
            s.say(f"  Analog In {i}: valid {c['valid']}, A {c['raw_a']:.1f} counts = {c['mv_a']} mV, B {c['raw_b']:.1f} counts = {c['mv_b']} mV, "
                  f"deadband {c['deadband']} mV, time {c['time']}")
        s.say(f"0x97 header: Analog In 1 calibrated {hdr.ai1_calibrated}, Analog In 2 calibrated {hdr.ai2_calibrated}, supply present {hdr.supply_present}")
        s.check("0x97 calibrated flags agree with the record",
                (hdr.ai1_calibrated, hdr.ai2_calibrated) == (bool(cal["ch"][0]["valid"]), bool(cal["ch"][1]["valid"])))
        uptime = [h0.uptime_ms]
        hdr0 = (hdr.ai1_calibrated, hdr.ai2_calibrated, hdr.supply_present)
        found = (before.mode, before.selected, before.panel_disp_mode, before.refresh_hz)

        def control(name, c, lit, frames=0):
            """The controller is in the state the record was meant for, and it is the one that was
            found: no restart, the display stopped, no frame sent and the settings as found (or
            all-on at --range in Standard mode), nothing else sending. If not, another tool or a
            restart took the controller and the settings found are not written back over the
            other tool's. With all-on the session still sends its Stop: the light may be this
            script's. With the display stopped this script lit nothing, so a display is somebody
            else's: the session sends nothing from the first sign of it, also when one of the
            reads below fails."""
            if not lit:
                s.read_only = True
            wrong = []
            if not lit and (c.sending or frames):
                wrong.append(f"frames were sent with the display stopped (sending {int(c.sending)}, {frames} frames)")
            mode_now = s.mode()
            hh = s.health()
            if hh.uptime_ms < uptime[0]:
                wrong.append(f"the controller restarted (uptime {uptime[0]} -> {hh.uptime_ms} ms)")
            uptime[0] = hh.uptime_ms
            state = hh.state if hh.ver == HEALTH_VER else -1
            if lit:
                wrong += mc.mode_row_mismatch(mode_now, mc.MODE_STANDARD)
                if state != STATE_ALL_ON or not mode_now.display_running or not c.sending:
                    wrong.append(f"all-on was not on display (arena state {state}, display running "
                                 f"{int(mode_now.display_running)}, sending {int(c.sending)})")
                if mode_now.all_on_range != a.range:
                    wrong.append(f"all-on range {mode_now.all_on_range}, {a.range} was asked for")
            else:
                if state != STATE_ALL_OFF or mode_now.display_running:
                    wrong.append(f"a display was running (arena state {state}, display running {int(mode_now.display_running)})")
                now = (mode_now.mode, mode_now.selected, mode_now.panel_disp_mode, mode_now.refresh_hz)
                if now != found:
                    wrong.append(f"the settings changed (mode, selected, panel display mode, refresh: {found} -> {now})")
            if (mode_now.pairs, mode_now.metronome_hz, c.pairs, c.metronome_hz) != (before.pairs, before.metronome_hz) * 2:
                wrong.append("panel pairs or metronome rate changed")
            if wrong:
                s.lost_control = True
                raise BenchError(f"{name}: " + "; ".join(wrong) + ("" if lit else "; nothing more is sent, Analog Out stays at its last level"))
            if not lit:
                s.read_only = False

        def measure(name, seconds, by_phase=False, frames_hz=None):
            def sink(first, smp, k):
                raw.add(name, first, smp, k)

            c0 = mc.parse_metronome(s.cmd(SET_METRONOME_CMD, bytes([1])))
            t0 = time.monotonic()
            try:
                samples, numbers, lost, batch, per_s = record(s, seconds, hdr0, sink)
            finally:
                raw.f.flush()
            c1 = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
            t1 = time.monotonic()
            ticks, frames = d32(c1.ticks, c0.ticks), d32(c1.frames, c0.frames)
            late, skipped = d32(c1.late_slots, c0.late_slots), d32(c1.skipped_slots, c0.skipped_slots)
            control(name, c1, frames_hz is not None, frames)
            ok = [(n, x) for n, x in zip(numbers, samples) if not x.flags & (mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2)]
            c1v = [counts_of(x.ai1_mv, cal["ch"][0]) for _, x in ok]
            c2v = [counts_of(x.ai2_mv, cal["ch"][1]) for _, x in ok]
            dv = [b - a_ for a_, b in zip(c1v, c2v)]
            sup = [x.supply_ma for x in samples if not x.flags & mc.SAMPLE_HELD_SUPPLY]
            m1, sd1 = stats(c1v)
            m2, sd2 = stats(c2v)
            md, sdd = stats(dv)
            ms, sds = stats(sup)
            held = sum(1 for x in samples if x.flags & (mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2))
            held_sup = sum(1 for x in samples if x.flags & mc.SAMPLE_HELD_SUPPLY)
            clip = sum(1 for x in samples if x.flags & (mc.SAMPLE_CLIP_1 | mc.SAMPLE_CLIP_2))
            ticks_per_s = ticks / (t1 - t0) if t1 > t0 else float("nan")
            sizes = sorted(collections.Counter(batch).values())
            s.say(f"{name}: {len(samples)} samples ({lost} lost by the reader; {len(sizes)} requests"
                  + (f", median {sizes[len(sizes) // 2]} samples each" if sizes else "") + ")")
            if not s.check(f"{name}: the record is complete", lost == 0 and len(samples) >= int(seconds * 1000) and ok and ticks > 0,
                           f"{len(samples)} of {int(seconds * 1000)} samples, {lost} lost, {ticks} ticks"):
                # No measurement: nothing further is driven (the sweep does not go on to higher levels).
                raise BenchError(f"{name}: the record is not complete")
            s.check(f"{name}: 1000 samples and {c1.metronome_hz} ticks a second by the host's clock ({RATE_TOL:.0%})",
                    abs(per_s / 1000 - 1) <= RATE_TOL and abs(ticks_per_s / c1.metronome_hz - 1) <= RATE_TOL,
                    f"{per_s:.1f} samples/s, {ticks_per_s:.0f} ticks/s")
            # The last sample of a reply and the first of the next one stand in for the time of the
            # request (which is not recorded): the nearest to its USB traffic.
            edge = [i for i in range(1, len(samples)) if batch[i] != batch[i - 1]]
            near = set(edge) | {i - 1 for i in edge}
            s.say(f"  Analog In 1 {m1:8.2f} counts (SD {sd1:.3f}) = {stats([x.ai1_mv for _, x in ok])[0]:8.1f} mV | "
                  f"Analog In 2 {m2:8.2f} counts (SD {sd2:.3f}) = {stats([x.ai2_mv for _, x in ok])[0]:8.1f} mV | "
                  f"In 2 - In 1 {md:+.3f} counts (SD {sdd:.3f})")
            s.say(f"  supply {ms:.1f} mA (SD {sds:.1f}); held: inputs {held}, supply {held_sup}; clipped {clip}")
            if len(near) > 20 and len(samples) - len(near) > 20:
                nn = [counts_of(x.ai1_mv, cal["ch"][0]) for i, x in enumerate(samples) if i in near]
                ff = [counts_of(x.ai1_mv, cal["ch"][0]) for i, x in enumerate(samples) if i not in near]
                s.say(f"  Analog In 1, the last sample of each reply and the first of the next: SD {stats(nn)[1]:.3f} counts ({len(nn)}); "
                      f"the others: SD {stats(ff)[1]:.3f} ({len(ff)})")
            held_ctr = c1.samples_held - c0.samples_held
            s.say(f"  counters: {ticks} ticks, {c1.conversions - c0.conversions} conversion slots taken, "
                  f"{c1.conv_skipped - c0.conv_skipped} skipped, {c1.conv_missed - c0.conv_missed} missed, "
                  f"{held_ctr} samples held, {c1.ticks_lost} ticks lost, tick interrupt max {c1.isr_max_us} us, "
                  f"frames {frames}, late slots {late}, skipped slots {skipped}")
            s.check(f"{name}: no sample held or clipped", held == 0 and held_sup == 0 and clip == 0 and held_ctr == 0,
                    f"held {held}, supply held {held_sup}, clipped {clip}, held by the counter {held_ctr}")
            taken = c1.conversions - c0.conversions
            s.check(f"{name}: every conversion slot taken", abs(taken - ticks) <= 2 and c1.conv_skipped == c0.conv_skipped
                    and c1.conv_missed == c0.conv_missed, f"{taken} of {ticks}")
            s.check(f"{name}: no tick lost, tick interrupt under {ISR_LIMIT_US} us", c1.ticks_lost == 0 and c1.isr_max_us < ISR_LIMIT_US,
                    f"{c1.ticks_lost} lost, {c1.isr_max_us} us")
            if frames_hz:
                # The load the record is meant to be taken under: frames at the mode's rate, none late.
                expect = ticks * frames_hz / c1.metronome_hz
                s.check(f"{name}: frames at {frames_hz} per second, no late or skipped slot",
                        abs(frames - expect) <= 2 and late == 0 and skipped == 0
                        and c1.skipped_frames == c0.skipped_frames, f"{frames} frames, {expect:.0f} expected")
            if by_phase:
                s.say("  by sample number mod 7 (1 = two supply conversions and 6 of each input; 2 = the conversion after a slow slot twice):")
                s.say("    mod   n    In 1 counts  SD     In 2 counts  SD     In2-In1  SD     supply mA  SD")
                for r in range(7):
                    idx = [i for i, (n, _) in enumerate(ok) if n % 7 == r]
                    a1, s1 = stats([c1v[i] for i in idx])
                    a2, s2 = stats([c2v[i] for i in idx])
                    ad, sd = stats([dv[i] for i in idx])
                    asup, ssup = stats([x.supply_ma for n, x in zip(numbers, samples) if n % 7 == r and not x.flags & mc.SAMPLE_HELD_SUPPLY])
                    s.say(f"    {r}  {len(idx):5d}  {a1:9.3f}  {s1:.3f}  {a2:9.3f}  {s2:.3f}  {ad:+.3f}  {sd:.3f}  {asup:8.2f}  {ssup:.2f}")
            return dict(m1=m1, m2=m2, md=md, sd1=sd1, sd2=sd2, sdd=sdd, supply=ms)

        def supply_window(name, lit, seconds=1.0):
            # The window expires 2 s after the last query: stay well under that.
            label = f"{name}; 0x9B window"
            c0 = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
            window(s)                               # arms and empties it
            t0 = time.monotonic()
            try:
                samples, numbers, lost, _, per_s = record(s, seconds, hdr0, lambda first, smp, k: raw.add(label, first, smp, k))
            finally:
                raw.f.flush()
            n, total, lo, hi = window(s)
            el = time.monotonic() - t0
            c1 = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
            control(label, c1, lit, d32(c1.frames, c0.frames))
            flagged = sum(1 for x in samples if x.flags)
            want = el * 1000 * a.supply_per_ms
            mean = total / n if n else float("nan")
            # The window weighs every 1 ms value with its conversions: two in a millisecond that
            # holds two slow slots, one in the others. On the old schedule every value has 8.
            slow = abs(a.supply_per_ms - 8 / 7) < 0.01
            w = [len(mc.slow_slots(no)) if slow else 1 for no in numbers]
            ref = sum(x.supply_ma * k for x, k in zip(samples, w)) / sum(w) if samples and sum(w) else float("nan")
            s.say(f"{name}: 0x9B window after {el:.2f} s: count {n} ({n / (el * 1000):.3f} per ms; 8/7 = 1.143 when every 1 ms value is taken), "
                  f"mean {mean:.2f} counts = {mean * SUPPLY_MA_PER_COUNT:.1f} mA, min {lo}, max {hi}; the 1 ms samples of that time, "
                  f"weighed by their conversions: {ref:.1f} mA")
            s.check(f"{name}: the 0x9B window has the count of the 1 ms supply values ({WINDOW_TOL:.0%})",
                    abs(n / want - 1) <= WINDOW_TOL and lost == 0 and flagged == 0 and abs(per_s / 1000 - 1) <= RATE_TOL,
                    f"count {n}, {want:.0f} expected; samples in that time: {lost} lost, {flagged} held or clipped, {per_s:.1f} a second")
            s.check(f"{name}: the 0x9B window has the mean of the 1 ms supply values ({WINDOW_MEAN_TOL:.0%}), between its min and max",
                    n > 0 and ref > 0 and abs(mean * SUPPLY_MA_PER_COUNT / ref - 1) <= WINDOW_MEAN_TOL and 0 < lo <= mean <= hi,
                    f"{mean * SUPPLY_MA_PER_COUNT:.1f} mA against {ref:.1f} mA")

        def gate(what):
            """After a failed check nothing more is driven, sampled for calibration or lit."""
            if s.failed:
                raise BenchError(f"a check failed: {what} left out")

        def set_ao(mv):
            s.cmd(SET_AO_VOLTAGE_CMD, struct.pack("<H", mv))
            time.sleep(0.4)

        # ---- 2. display stopped: Analog Out steps -------------------------------------------
        s.read_only = False     # from here on the session ends with Stop and the mode as found
        s.stop()
        sweep = []
        for mv in AO_STEPS_MV:
            set_ao(mv)
            sweep.append(measure(f"stopped; Analog Out {mv} mV", 3))
            gate("the rest of the run is")
        # The two inputs against each other over the sweep: offset and slope.
        xs = [r["m1"] for r in sweep]
        x2 = [r["m2"] for r in sweep]
        ys = [r["md"] for r in sweep]
        span1, span2 = max(xs) - min(xs), max(x2) - min(x2)
        rising = all(b > a_ for a_, b in zip(xs, xs[1:])) and all(b > a_ for a_, b in zip(x2, x2[1:]))
        ratio = span2 / span1 if span1 > 0 else float("nan")
        if not s.check("both inputs follow Analog Out over the same span (is the tee fitted?)",
                       span1 >= MIN_SWEEP_SPAN and span2 >= MIN_SWEEP_SPAN and rising and SPAN_RATIO[0] <= ratio <= SPAN_RATIO[1],
                       f"Analog In 1 spans {span1:.0f} counts, Analog In 2 {span2:.0f} over 0 to 5 V out; {MIN_SWEEP_SPAN} or more "
                       f"expected of each, and a ratio of {SPAN_RATIO[0]} to {SPAN_RATIO[1]}"):
            raise BenchError("the inputs do not follow Analog Out: the rest of the run would measure nothing")
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
        s.say(f"sweep: In 2 - In 1 = {my:+.3f} counts at {mx:.0f} counts, slope {slope * 1000:+.3f} counts per 1000 counts "
              f"(span {min(xs):.0f} to {max(xs):.0f} counts)")

        # ---- 3. display stopped, mid level ---------------------------------------------------
        set_ao(AO_MID_MV)
        mid = measure(f"stopped; Analog Out {AO_MID_MV} mV; 10 s", 10, by_phase=True)
        supply_window("stopped", lit=False)
        # 0xA5 gives one whole-count value per request: the mean of 50 of them, over half a second.
        direct = []
        for _ in range(50):
            direct.append(struct.unpack("<HH", s.cmd(GET_ANALOG_IN_RAW_CMD)))
            time.sleep(0.01)
        r1, r2 = stats([r[0] for r in direct])[0], stats([r[1] for r in direct])[0]
        v1, v2, fl = struct.unpack("<hhB", s.cmd(GET_ANALOG_IN_CMD))
        s.say(f"0xA5 raw, mean of 50: {r1:.2f}, {r2:.2f} counts; 0xA4: {v1} mV, {v2} mV, flags 0x{fl:02X}")
        s.check("0xA5 agrees with the samples (2 counts)", abs(r1 - mid["m1"]) <= 2 and abs(r2 - mid["m2"]) <= 2,
                f"{r1:.2f} against {mid['m1']:.2f}, {r2:.2f} against {mid['m2']:.2f}")

        def cal_sample(ch, ref):
            """One calibration sample: 1024 direct conversions with averaging 16 on the converter
            that samples the input. Held in the controller's memory and discarded: nothing is
            stored. The discard takes every waiting point of the input, so the record is read
            again first and the sample is left out when a point waits."""
            flags = parse_cal(s.cmd(GET_ANALOG_CAL_CMD))["flags"]
            if flags & CAL_PENDING_FLAGS:
                s.say(f"0xA6 sample of Analog In {ch} left out: calibration points are waiting in the controller "
                      f"(flags 0x{flags:02X}); the discard after the sample would take them too")
                return False
            try:
                st, p = s.ask(SET_ANALOG_CAL_CMD, bytes([ch, ACTION_SAMPLE_A]) + struct.pack("<h", AO_MID_MV), timeout=3.0)
                if st != 0:
                    s.fail(f"0xA6 sample of Analog In {ch} refused: {p[:70]!r}")
                elif len(p) < 12:
                    s.fail(f"0xA6 sample of Analog In {ch}: reply of {len(p)} B")
                else:
                    rch, rpt, mean_x16, sd_x16, lo, hi, n = struct.unpack("<BBHHHHH", p[:12])
                    s.check(f"0xA6 sample of Analog In {ch}: the reply names this input, point A, 1024 conversions",
                            (rch, rpt, n) == (ch, 0, 1024), f"input {rch}, point {rpt}, n {n}")
                    s.say(f"0xA6 sample, Analog In {ch}: mean {mean_x16 / 16:.2f} counts (SD {sd_x16 / 16:.2f}, min {lo}, max {hi}, n {n}); "
                          f"the 1 ms samples gave {ref:.2f}: direct - sampler = {mean_x16 / 16 - ref:+.2f} counts")
                    s.check(f"0xA6 sample of Analog In {ch} agrees with the 1 ms samples ({CAL_SAMPLE_TOL} counts)",
                            abs(mean_x16 / 16 - ref) <= CAL_SAMPLE_TOL and lo <= mean_x16 / 16 <= hi)
            finally:
                # Whatever the reply was, and also when none came (the controller keeps the point
                # before it answers): the point this script asked for never stays.
                try:
                    s.cmd(SET_ANALOG_CAL_CMD, bytes([ch, ACTION_DISCARD]))
                except Exception as e:  # noqa: BLE001 - reported; the first error goes on
                    s.fail(f"0xA6 discard of Analog In {ch} not confirmed ({e}): a sampled point may wait in the controller's "
                           "memory (it is not stored; a discard or a restart clears it)")
            return True

        if not a.no_cal_sample:
            done = []
            for ch, ref in ((1, mid["m1"]), (2, mid["m2"])):
                gate(f"the calibration sample of Analog In {ch} and all-on are")
                done.append(cal_sample(ch, ref))
            if any(done):
                time.sleep(0.3)
                after = measure("stopped; after the calibration samples; 2 s", 2)
                s.check("the sampler runs again after the calibration samples (1 count)",
                        abs(after["m1"] - mid["m1"]) <= 1 and abs(after["m2"] - mid["m2"]) <= 1, f"{after['m1']:.2f}, {after['m2']:.2f}")
        s.check("calibration record unchanged", s.cmd(GET_ANALOG_CAL_CMD) == cal_raw)

        # ---- 4. all-on, Standard --------------------------------------------------------------
        if not a.no_display:
            gate("all-on is")
            # Still stopped, with the settings found? Until the mode is selected the session sends
            # nothing at its end: a display that turns up here, or that makes the firmware refuse
            # the mode, is somebody else's.
            control("before all-on", mc.parse_metronome(s.cmd(GET_METRONOME_CMD)), lit=False)
            s.read_only = True
            m = s.select(mc.MODE_STANDARD)
            s.read_only = False
            s.cmd(ALL_ON_CMD, bytes([a.range]))
            time.sleep(0.5)
            # At once, not after the record: a range other than the one asked for must not stay lit.
            control("all-on, before the record", mc.parse_metronome(s.cmd(GET_METRONOME_CMD)), lit=True)
            on = measure(f"all-on range {a.range}; Standard; {m.pairs} pairs; Analog Out {AO_MID_MV} mV; 15 s", 15,
                         by_phase=True, frames_hz=m.refresh_hz)
            supply_window("all-on", lit=True)
            s.check(f"all-on draws more supply current than the stopped arena ({LIT_MIN_MA} mA or more)",
                    on["supply"] - mid["supply"] >= LIT_MIN_MA, f"{on['supply']:.1f} mA against {mid['supply']:.1f} mA")
            s.check(f"both inputs stay at the level of the stopped record when the arena is lit ({LIT_SHIFT_TOL} counts)",
                    abs(on["m1"] - mid["m1"]) <= LIT_SHIFT_TOL and abs(on["m2"] - mid["m2"]) <= LIT_SHIFT_TOL,
                    f"{on['m1']:.2f} and {on['m2']:.2f} against {mid['m1']:.2f} and {mid['m2']:.2f}")
            s.say(f"common signal: SD of an input {on['sd1']:.3f} / {on['sd2']:.3f} counts, of the difference {on['sdd']:.3f} counts "
                  f"(stopped: {mid['sd1']:.3f} / {mid['sd2']:.3f}, difference {mid['sdd']:.3f})")
            s.stop()
        s.check("calibration record unchanged at the end", s.cmd(GET_ANALOG_CAL_CMD) == cal_raw)
        s.finished()
    return s.exit_code


if __name__ == "__main__":
    main()
