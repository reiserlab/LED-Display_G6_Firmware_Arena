"""Does USB traffic put noise on the analog inputs? Display stopped, Analog Out at 2.5 V on a tee
to both inputs.

    pixi run python -u bench-10-10-v2/noise_usb.py <port> --label L [--rounds 12]

THIS SCRIPT OPENS THE SERIAL PORT (reads, Analog Out, Stop). Three ways of reading the 1 ms
samples (0x97), interleaved round by round so that a slow drift falls on all three alike:

  quiet   nothing is sent for 3.9 s, then the stored samples of that time are fetched in one
          burst (the controller keeps the last 4096). Only samples older than the burst count.
  poll4   a request every 4 ms without a gap (what sampler_bench.py does)
  poll20  a request every 20 ms without a gap

For each: the SD of each input and of their difference (the common signal drops out of the
difference), over all samples and by sample number modulo 7 (the 1 ms values of one group have
their supply-current conversion at the same place; group 1 has 6 conversions, the others 7).
The SD is taken within each round and averaged (root mean square), so that drift between rounds
does not count as noise. Output: a table and bench-10-10-v2/logs/noise_usb_<label>_<time>.csv
(every sample). No pass limits: this is a measurement. Ends with Stop.
"""
import argparse
import csv
import math
import struct
import sys
import time

from bench_session import LOG_DIR, BenchError, Session

sys.path.insert(0, ".")
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import GET_ANALOG_CAL_CMD, GET_ANALOG_SAMPLES_CMD, SET_AO_VOLTAGE_CMD  # noqa: E402

QUIET_S = 3.9
HELD = mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2
MV_PER_COUNT = 20000.0 / 4096      # nominal scale: -10 V to +10 V over 12 bits


def fetch(s, first):
    return mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first=first)))


def latest(s):
    return mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=1))).next


def take_quiet(s):
    time.sleep(QUIET_S)
    end = latest(s)                 # the first request after the silence: samples before `end` saw no traffic
    first = end - int(QUIET_S * 1000) + 150      # leave out the first 150 ms after the request before the silence
    out, nxt = [], first
    while nxt < end:
        r = fetch(s, nxt)
        if r.first != nxt:
            raise BenchError(f"quiet: asked for sample {nxt}, got {r.first} (the store no longer holds it)")
        for i, x in enumerate(r.samples):
            if r.first + i < end:
                out.append((r.first + i, x))
        nxt = r.first + len(r.samples)
        if not r.samples:
            break
    return out


def take_poll(s, period, seconds=QUIET_S):
    out, nxt = [], latest(s)
    t0 = time.monotonic()
    nxt_t = t0
    while time.monotonic() - t0 < seconds:
        r = fetch(s, nxt)
        if r.first != nxt:
            raise BenchError(f"poll: lost samples {nxt} to {r.first - 1}")
        out += [(r.first + i, x) for i, x in enumerate(r.samples)]
        nxt = r.first + len(r.samples)
        nxt_t += period
        d = nxt_t - time.monotonic()
        if d > 0:
            time.sleep(d)
        else:
            nxt_t = time.monotonic()
    return out


def sd(v):
    if len(v) < 2:
        return float("nan")
    m = sum(v) / len(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def rms(v):
    v = [x for x in v if not math.isnan(x)]
    return math.sqrt(sum(x * x for x in v) / len(v)) if v else float("nan")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--label", required=True)
    ap.add_argument("--rounds", type=int, default=12)
    ap.add_argument("--mv", type=int, default=2500)
    a = ap.parse_args()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / f"noise_usb_{a.label}_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    with open(path, "x", newline="") as f, Session(a.port, f"noise against USB traffic, {a.label}", f"noise_usb_{a.label}") as s:
        w = csv.writer(f)
        w.writerow(["condition", "round", "sample", "ai1_mv", "ai2_mv", "supply_ma", "flags"])
        before = s.preflight(expect_hz=mc.METRONOME_HZ)
        if before.display_running:
            s.read_only = True
            raise BenchError("a display runs: nothing but reads was sent")
        s.stop()
        # Counts come from the nominal scale. With a calibration in force the samples' mV are not
        # on that scale, so the table is then in mV.
        cal = s.cmd(GET_ANALOG_CAL_CMD)
        calibrated = bool(cal[4] or cal[19])
        unit, scale = ("mV (an input is calibrated: counts are not derived)", 1.0) if calibrated else \
                      ("ADC counts (1 count = 4.88 mV)", MV_PER_COUNT)
        held = {}
        s.cmd(SET_AO_VOLTAGE_CMD, struct.pack("<H", a.mv))
        time.sleep(1.0)
        conds = {"quiet": take_quiet, "poll4": lambda s: take_poll(s, 0.004), "poll20": lambda s: take_poll(s, 0.020)}
        # per condition: lists (one entry per round) of SDs; [all, group 0..6] for ai1, ai2, diff
        res = {c: {k: [[] for _ in range(8)] for k in ("ai1", "ai2", "diff")} for c in conds}
        n = {c: 0 for c in conds}
        for rnd in range(a.rounds):
            for c, take in conds.items():
                every = take(s)
                got = [(no, x) for no, x in every if not x.flags & HELD]
                held[c] = held.get(c, 0) + len(every) - len(got)
                n[c] += len(got)
                for no, x in got:
                    w.writerow([c, rnd, no, x.ai1_mv, x.ai2_mv, x.supply_ma, x.flags])
                series = {"ai1": [(no, x.ai1_mv) for no, x in got], "ai2": [(no, x.ai2_mv) for no, x in got],
                          "diff": [(no, x.ai2_mv - x.ai1_mv) for no, x in got]}
                for k, v in series.items():
                    res[c][k][0].append(sd([y for _, y in v]))
                    for g in range(7):
                        res[c][k][1 + g].append(sd([y for no, y in v if no % 7 == g]))
            f.flush()
            s.say(f"round {rnd + 1} of {a.rounds}: " + ", ".join(
                f"{c} diff sd {res[c]['diff'][0][-1] / scale:.2f}" for c in conds))
        s.say("")
        s.say(f"SD in {unit}, root mean square of the rounds; g0..g6 = sample number modulo 7")
        s.say("samples left out because an input was held (no conversion in that millisecond): "
              + ", ".join(f"{c} {held.get(c, 0)} of {n[c] + held.get(c, 0)}" for c in conds))
        s.say(f"{'':8s} {'':5s} {'n':>7s} {'all':>6s} " + " ".join(f"g{g:<5d}" for g in range(7)) + " max/min")
        for c in conds:
            for k in ("ai1", "ai2", "diff"):
                vals = [rms(x) / scale for x in res[c][k]]
                s.say(f"{c:8s} {k:5s} {n[c]:7d} {vals[0]:6.2f} " + " ".join(f"{v:6.2f}" for v in vals[1:])
                      + (f" {max(vals[1:]) / min(vals[1:]):6.2f}" if min(vals[1:]) > 0 else "    n/a"))
        for c in conds:
            s.check(f"{c}: samples with a fresh value of both inputs", n[c] > 0, f"{n[c]} (held: {held.get(c, 0)})")
        s.say(f"raw samples: {path}")
        s.finished()
    return s.exit_code


if __name__ == "__main__":
    sys.exit(main())
