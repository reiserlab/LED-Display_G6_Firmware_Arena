"""How long before its frame boundary is a frame of an open-loop pattern handed to the send?

Plays one timed open-loop trial (400 frames/s by default, forward or backward) and reads the
FRAME records while it runs, with the 1 ms samples polled 40 times a second as a host would.
It is not the check of a trial's frames (order, count, superseded frames): that is
`bench-10-10-v2/open_loop_trial.py`. `req_age_us` of a record is the time from the playback step (the frame asked for) to the
frame's first pair on the wire: the playback clock's lead less what the main loop was busy
with before it got to the step. Its smallest value says how much lead is to spare.
With --trials N the trial is repeated: each start puts the frame clock at another phase
against the main loop's periodic work (the power-input poll of a v2 board, every 250 ms), so
many short trials find a phase that one long trial may never have.
Opens the serial port; ends with Stop.

    pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/lead_probe.py <port> [--seconds 60] [--rate 400] [--pattern N]
"""
import argparse
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
from bench_session import Session  # noqa: E402
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (GET_ANALOG_SAMPLES_CMD, GET_METRONOME_CMD, SET_AO_MODE_CMD, SET_METRONOME_CMD,  # noqa: E402
                            SET_TELEMETRY_CMD, TRIAL_PARAMS_CMD)
from tests.telemetry_codec import REC_FRAME, SET_FLAG_EVENTS, build_set_telemetry  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("port")
p.add_argument("--seconds", type=float, default=60.0)
p.add_argument("--rate", type=int, default=400)
p.add_argument("--pattern", type=int)
p.add_argument("--ao", action="store_true", help="Analog Out follows the frame number: one write of the converter (about 0.1 ms) in every step")
p.add_argument("--trials", type=int, default=1, help="so many trials of --seconds each: every trial starts its frame clock at another phase of the main loop's periodic work")
a = p.parse_args()
if a.trials < 1 or a.seconds < 0.5 or a.rate == 0 or 400 % abs(a.rate):
    sys.exit("--trials 1 or more, --seconds 0.5 or more, --rate a divisor of 400 (the interval check is for those)")

with Session(a.port, "lead probe", "lead_probe") as s:
    s.preflight()
    s.stop()
    s.select(mc.MODE_STANDARD)
    pat, info, name = s.find_pattern(a.pattern)
    ticks = int(a.seconds * 100)
    s.say(f"pattern {pat} {name}: {info}; {a.rate} frames/s, {a.trials} trial(s) of {a.seconds:g} s")
    s.cmd(SET_TELEMETRY_CMD, build_set_telemetry(SET_FLAG_EVENTS, 0))
    ack, hdr0 = s.discard_telemetry()
    s.cmd(SET_METRONOME_CMD, bytes([1]))
    s.cmd(SET_AO_MODE_CMD, bytes([1 if a.ao else 0]))
    s.say(f"Analog Out: {'frame number (a write in every step)' if a.ao else 'programmable (no write in the step)'}")
    period = 1_000_000 // abs(a.rate)
    age, iv, mins, n_frames, n_ahead, late_trials = [], [], [], 0, 0, 0
    for trial in range(a.trials):
        s.cmd(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", pat, a.rate, 0, 0, ticks), timeout=10.0)
        nxt = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=1))).next
        frames, t0, t_drain = [], time.perf_counter(), 0.0
        while time.perf_counter() - t0 < a.seconds + 0.5:
            nxt = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first=nxt))).next
            if time.perf_counter() - t_drain > 0.25:
                t_drain = time.perf_counter()
                recs, ack, hdr = s.drain(ack)
                frames += [r for r in recs if r.type == REC_FRAME]
            time.sleep(0.02)
        recs, ack, hdr = s.drain(ack)
        frames += [r for r in recs if r.type == REC_FRAME]
        fr = frames[1:]                      # the first frame of the trial is not a step of the playback clock
        if len(frames) <= 0.9 * abs(a.rate) * a.seconds:
            s.fail(f"trial {trial + 1}: {len(frames)} frame records")
            continue
        t_iv = [(b.t_us - x.t_us) & 0xFFFFFFFF for x, b in zip(frames, frames[1:])]   # the first interval too
        t_age = [r.fields["req_age_us"] for r in fr]
        n_late = sum(1 for v in t_iv if v > period + 100)
        if n_late:
            late_trials += 1
            s.say(f"  trial {trial + 1}: {n_late} intervals over {period + 100} us (longest {max(t_iv)}), smallest request age {min(t_age)} us")
        iv += t_iv
        age += t_age
        mins.append(min(t_age))
        n_frames += len(fr)
        n_ahead += sum(1 for r in fr if r.fields.get("read_ahead"))
    c = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
    s.stop()
    s.cmd(SET_AO_MODE_CMD, bytes([0]))
    if not age:
        s.fail("no trial gave enough frame records")
        s.finished()
        sys.exit(s.exit_code)
    if hdr.dropped != hdr0.dropped:
        s.fail(f"the telemetry ring dropped {hdr.dropped - hdr0.dropped} records")
    age.sort()
    n = len(age)
    s.check(f"frames {n_frames}, read ahead {n_ahead}; intervals {min(iv)} to {max(iv)} us, over {period + 100} us: "
            f"{sum(1 for v in iv if v > period + 100)} (in {late_trials} of {a.trials} trials)", late_trials == 0)
    s.say(f"request age (us): min {age[0]}, 0.01 % {age[n // 10000]}, 0.1 % {age[n // 1000]}, 1 % {age[n // 100]}, "
          f"median {age[n // 2]}, 99 % {age[n * 99 // 100]}, max {age[-1]}")
    s.say("smallest ten: " + ", ".join(str(v) for v in age[:10]))
    if a.trials > 1:
        mins.sort()
        s.say(f"smallest request age of each trial (us), sorted: " + ", ".join(str(v) for v in mins))
    bins = {}
    for v in age:
        bins[v // 100 * 100] = bins.get(v // 100 * 100, 0) + 1
    s.say("histogram (100 us bins, count): " + ", ".join(f"{k}: {bins[k]}" for k in sorted(bins)))
    s.say(f"frames sent {c.frames}, late slots {c.late_slots}, skipped frames {c.skipped_frames}, conversions skipped {c.conv_skipped}, missed {c.conv_missed}")
    s.stop()
    s.finished()
sys.exit(s.exit_code)
