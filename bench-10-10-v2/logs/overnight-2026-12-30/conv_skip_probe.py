"""When are analog conversions skipped while a display runs? (0x95 `conv_skipped`)

All-on at range 4 in Standard mode, the metronome counters cleared, then four phases of
--seconds each, with the counters (0x95) read at the phase's own rate and other traffic as named:

  slow      counters every 2 s, nothing else
  counters  counters every 50 ms
  samples   the 1 ms samples (0x97) 40 times a second, counters every 2 s
  health    health (0xCA) 40 times a second, counters every 2 s

Prints, per phase, the skipped conversions per second and how they came in time (how many
counter reads saw an increase, the largest one). Opens the serial port; ends with Stop.

    pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/conv_skip_probe.py <port> [--seconds 30]
"""
import argparse
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
from bench_session import Session  # noqa: E402
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (ALL_ON_CMD, GET_ANALOG_SAMPLES_CMD, GET_HEALTH_CMD, GET_METRONOME_CMD,  # noqa: E402
                            SET_METRONOME_CMD)

p = argparse.ArgumentParser()
p.add_argument("port")
p.add_argument("--seconds", type=float, default=30.0)
p.add_argument("--range", type=int, default=4, choices=[4, 5, 6])
a = p.parse_args()

PHASES = [("slow", 2.0, None), ("counters", 0.05, None), ("samples", 2.0, "samples"), ("health", 2.0, "health")]

with Session(a.port, "conversion skip probe", "conv_skip_probe") as s:
    s.preflight()
    s.stop()
    s.select(mc.MODE_STANDARD)
    s.cmd(ALL_ON_CMD, bytes([a.range]))
    time.sleep(1.0)
    for name, period, extra in PHASES:
        s.cmd(SET_METRONOME_CMD, bytes([1]))
        c_prev = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
        c0 = c_prev
        nxt = None
        if extra == "samples":
            nxt = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=1))).next
        t0 = time.perf_counter()
        t_counter = t0 + period
        t_extra = t0
        steps = []          # (seconds since the phase began, increase of conv_skipped)
        n_extra = 0
        while True:
            now = time.perf_counter()
            if now - t0 >= a.seconds:
                break
            if extra and now >= t_extra:
                t_extra += 0.025
                if extra == "samples":
                    r = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first=nxt)))
                    nxt = r.next
                else:
                    s.cmd(GET_HEALTH_CMD)
                n_extra += 1
            if now >= t_counter:
                t_counter += period
                c = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
                d = c.conv_skipped - c_prev.conv_skipped
                if d:
                    steps.append((now - t0, d))
                c_prev = c
            time.sleep(0.002)
        c1 = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
        dt = time.perf_counter() - t0
        if c1.conv_skipped != c_prev.conv_skipped:      # the time since the last counter read
            steps.append((dt, c1.conv_skipped - c_prev.conv_skipped))
        skipped = c1.conv_skipped - c0.conv_skipped
        s.say(f"{name:9s} {dt:5.1f} s: conversions {c1.conversions - c0.conversions}, skipped {skipped} "
              f"({skipped / dt:.2f} per second), missed {c1.conv_missed - c0.conv_missed}, late slots {c1.late_slots - c0.late_slots}, "
              f"other commands {n_extra}; counter reads with an increase: {len(steps)}, largest {max([d for _, d in steps], default=0)}")
        if steps:
            s.say("          at (s: +n): " + ", ".join(f"{t:.2f}: +{d}" for t, d in steps[:40]) + (" ..." if len(steps) > 40 else ""))
    s.stop()
    s.finished()
sys.exit(s.exit_code)     # a refused command or a failed check is not a pass
