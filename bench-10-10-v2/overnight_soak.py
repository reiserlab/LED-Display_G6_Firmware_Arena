"""Soak: short trials of every display kind in random order, with checks after each one.

    pixi run python -u bench-10-10-v2/overnight_soak.py <port> --label L [--minutes 120] [--seed 1]
                    [--pattern N] [--kinds open,closed,show,stream,allon,mode] [--long 0]

THIS SCRIPT OPENS THE SERIAL PORT and starts displays. Bench it expects: Analog Out on a tee to
Analog In 1 and Analog In 2 (it sets Analog Out and reads it back on both inputs), a pattern on
the SD card with the controller's geometry that stores a range of 4 to 6. All-on and streamed
frames use range 4 to 6 only.

Each trial: Analog Out to a random voltage, the metronome counters cleared, then one of
  open     Mode 2 from the SD card at a random rate (forward and backward), frame position polled
  closed   Mode 4 on Analog In 1 (the pattern must move at volts x gain) or on the difference of
           the two inputs (on a tee: it must stand still)
  show     Mode 3, frames set with 0x70 and read back
  stream   frames streamed with 0x32
  allon    all-on at range 4 to 6
  mode     with the display stopped: the other operating mode (Standard / 2P imaging) selected
and one of four ends: Stop (0x30), all-off (0x00), the trial's own duration, or the next trial
started on top of it. --long N adds, every N trials, one run of 5 minutes.

After every trial: no restart (uptime), the arena state, the metronome counters (no tick lost,
no late or skipped slot, no skipped frame, interrupt under 40 us, no conversion missed, no 1 ms
sample held), frames sent at the mode's rate (Standard), the pattern moved as commanded, both
inputs follow Analog Out and agree with each other, the supply current, and that Stop turned
Analog Out off. Every 25 trials: the panel reply check counters.

One line per trial goes to <log>.csv. A failed check is counted and the run goes on; 40 failed
checks end it. `touch bench-10-10-v2/.soak_stop` ends it after the running trial. It ends with
Stop and the operating mode as found (bench_session.py).
Exit status: 0 pass, 1 a check failed, 2 aborted.
"""
import argparse
import csv
import pathlib
import random
import struct
import sys
import time

from bench_session import LOG_DIR, BenchError, Session

sys.path.insert(0, ".")
from stage1_checks import stream  # noqa: E402
from tests import metronome_codec as mc  # noqa: E402
from tests import panel_reply_codec as prc  # noqa: E402
from tests.commands import (ALL_OFF_CMD, ALL_ON_CMD, GET_ANALOG_SAMPLES_CMD, GET_AO_VOLTAGE_CMD,  # noqa: E402
                            GET_ANALOG_CAL_CMD, GET_FRAME_POSITION_CMD, GET_METRONOME_CMD, GET_PANEL_REPLY_STATS_CMD,
                            SET_AO_VOLTAGE_CMD, SET_FRAME_POSITION_CMD, SET_METRONOME_CMD, TRIAL_PARAMS_CMD)

ISR_LIMIT_US = 40
ST_OFF, ST_ON, ST_STREAM, ST_OPEN, ST_SHOW, ST_CLOSED = 0, 1, 2, 3, 4, 5
STATE_OF = {"open": ST_OPEN, "closed": ST_CLOSED, "show": ST_SHOW, "stream": ST_STREAM, "allon": ST_ON}
STOP_FILE = pathlib.Path("bench-10-10-v2/.soak_stop")
INPUT_AIN1, INPUT_DIFF = 0, 1
AI_TRACK_MV = 150        # an input against the commanded Analog Out, plus AI_TRACK_REL of it (nominal scale: 150 mV off at 0 V, 300 mV at 4.5 V)
AI_TRACK_REL = 0.08
AI_PAIR_MV = 25          # the two inputs against each other on the tee
DEADBAND_EDGE_MV = 8     # a closed-loop input this close to the deadband: either answer (0 or v x gain) is right
MAX_FAILS = 40
DIM_RANGES = (4, 5, 6)   # the only brightness ranges this script shows (6 is the dimmest)


def closed_loop_fps(volts, gain, deadband_mv):
    """Frames/s the firmware runs in Mode 4 (CommandProcessor.cpp, updateClosedLoop): 0 inside the
    deadband, else volts x gain / 10. None when the input is so close to the deadband's edge that
    the filtered value the firmware uses could be on either side."""
    mv = abs(volts) * 1000.0
    if deadband_mv and abs(mv - deadband_mv) < DEADBAND_EDGE_MV:
        return None
    return 0.0 if mv < deadband_mv else volts * gain / 10.0


def reply_faults(d):
    """What is wrong in the panel reply counters since the start (a dict of differences), as text,
    or '' when they are clean. No checked reply at all is a fault too: the check was off."""
    bad = [f"{d[k]} {k}" for k in ("mismatch", "empty", "none") if d[k]]
    if d["checked"] == 0:
        bad.append("no reply was checked")
    elif d["match"] == 0:
        bad.append("no panel reply matched (the count of checks includes panels the inventory found absent)")
    return ", ".join(bad)


class Soak:
    def __init__(self, s, rng, pat, n_frames, writer):
        self.s, self.rng, self.pat, self.n = s, rng, pat, n_frames
        self.w = writer
        self.running = None          # kind of the display that still runs (a trial to be replaced)
        self.uptime = s.health().uptime_ms
        self.supply_off = None
        self.count = 0
        self.kinds = {}
        self.reply0 = None
        self.reply_seen = {}
        self.move = {"open": [0, 0], "closed": [0, 0]}      # trials [movement not checked, checked]
        self.deadband_mv = 20
        self.trial_range = 5

    # ---- small commands ----------------------------------------------------------------------
    def counters(self):
        return mc.parse_metronome(self.s.cmd(GET_METRONOME_CMD))

    def latest(self, n=mc.SAMPLES_MAX):
        return mc.parse_analog_samples(self.s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=n))).samples

    def position(self):
        return struct.unpack_from("<HH", self.s.cmd(GET_FRAME_POSITION_CMD))

    def trial(self, mode, rate=0, init=0, gain=0, ticks=0, loop_input=None):
        # Every trial names its range (wire value = range + 1): the brightness does not hang on
        # what the pattern file stores in its later frames.
        args = bytes([mode]) + struct.pack("<HhHhH", self.pat, rate, init, gain, ticks) + bytes([self.trial_range + 1])
        if loop_input is not None:
            args += bytes([loop_input])
        self.s.cmd(TRIAL_PARAMS_CMD, args, timeout=10.0)

    def moved(self, seconds):
        """Net frames the pattern moved in `seconds` (host clock), and the longest gap between two reads."""
        idx, n = self.position()
        t0 = last = time.monotonic()
        moved, gap = 0, 0.0
        while True:
            now = time.monotonic()
            if now - t0 >= seconds:
                break
            nxt, _ = self.position()
            now = time.monotonic()
            gap = max(gap, now - last)
            last = now
            step = (nxt - idx) % n
            if step > n // 2:
                step -= n
            moved += step
            idx = nxt
        return moved, last - t0, gap

    # ---- one trial ---------------------------------------------------------------------------
    def one(self, kind, dur):
        s, rng = self.s, self.rng
        row = {"n": self.count, "time": time.strftime("%H:%M:%S"), "kind": kind, "seconds": round(dur, 2), "note": ""}
        fails0 = len(s.failed)
        replaced = self.running
        if kind == "mode":
            if self.running:
                s.stop()
                self.running = None
            m = s.mode()
            other = mc.MODE_TWO_PHOTON if m.selected == mc.MODE_STANDARD else mc.MODE_STANDARD
            s.select(other)
            row["note"] = f"selected {mc.MODE_NAMES[other]}"
            self.after(row, fails0, None, None, ST_OFF, None)
            return

        ao = rng.choice(range(500, 4501, 250))
        s.cmd(SET_AO_VOLTAGE_CMD, struct.pack("<H", ao))
        s.cmd(SET_METRONOME_CMD, bytes([1]))
        ticks = 0
        end = rng.choice(["stop", "stop", "alloff", "replace", "own"])
        if end == "own" and kind not in ("open", "closed", "show"):
            end = "stop"
        if end == "own":
            ticks = max(20, int(dur * 100))
        elif kind in ("open", "closed", "show") and rng.random() < 0.5:
            ticks = int(dur * 100) + rng.choice([150, 400, 900])      # a duration that the end comes before
        row.update(ao=ao, end=end, replaced=replaced or "", ticks=ticks)
        expect_moved = None
        tol = 0.0
        t_cmd = time.monotonic()
        self.trial_range = rng.choice(DIM_RANGES)
        if kind == "open":
            rate = rng.choice([5, 20, 50, 100, 200, 400, -20, -100, -400])
            self.trial(2, rate=rate, init=rng.randrange(self.n), ticks=ticks)
            row["param"] = rate
        elif kind == "closed":
            loop_input = rng.choice([INPUT_AIN1, INPUT_AIN1, INPUT_DIFF])
            gain = rng.choice([50, 100, 250, -100, -250])            # tenths of frames/s per volt
            self.trial(4, gain=gain, init=rng.randrange(self.n), ticks=ticks, loop_input=loop_input)
            row["param"] = f"{'ain1' if loop_input == INPUT_AIN1 else 'diff'} gain {gain}"
        elif kind == "show":
            self.trial(3, init=rng.randrange(self.n), ticks=ticks)
        elif kind == "stream":
            rng_range = rng.choice(DIM_RANGES)
            st, p = stream(s, [rng_range] * s.panels)
            if st != 0:
                s.fail(f"trial {self.count}: the first streamed frame was refused: {p[:60]!r}")
            row["param"] = f"range {rng_range}"
        elif kind == "allon":
            rng_range = rng.choice(DIM_RANGES)
            s.cmd(ALL_ON_CMD, bytes([rng_range]))
            row["param"] = f"range {rng_range}"
        c0 = self.counters()
        self.running = kind

        run = max(0.3, dur - (0.4 if end == "own" else 0.0))
        if kind == "open":
            moved, span, gap = self.moved(run)
            if gap * abs(rate) < self.n / 2 - 1:
                expect_moved, tol = rate * span, abs(rate * span) * 0.02 + 2 + abs(rate) * gap
            row.update(moved=moved, gap_ms=round(gap * 1000, 1))
        elif kind == "closed":
            moved, span, gap = self.moved(run)
            smp = self.latest()
            if loop_input == INPUT_AIN1:
                volts = sum(x.ai1_mv for x in smp) / len(smp) / 1000.0
            else:
                volts = sum(x.ai1_mv - x.ai2_mv for x in smp) / len(smp) / 1000.0
            fps = closed_loop_fps(volts, gain, self.deadband_mv)
            if fps is None:
                row["note"] = f"input {volts * 1000:.0f} mV at the deadband's edge: movement not checked"
            elif gap * abs(fps) < self.n / 2 - 1:
                expect_moved, tol = fps * span, abs(fps * span) * 0.03 + 3 + abs(fps) * gap
            row.update(moved=moved, gap_ms=round(gap * 1000, 1))
        elif kind == "show":
            t0 = time.monotonic()
            bad = 0
            sets = 0
            while time.monotonic() - t0 < run:
                idx = rng.randrange(self.n)
                s.cmd(SET_FRAME_POSITION_CMD, struct.pack("<H", idx))
                sets += 1
                if self.position()[0] != idx:
                    bad += 1
                time.sleep(rng.choice([0.0, 0.002, 0.02]))
            if bad:
                s.fail(f"trial {self.count}: {bad} of {sets} frame positions did not read back")
            row["param"] = f"{sets} positions"
        elif kind == "stream":
            t0 = time.monotonic()
            sent = refused = 0
            while time.monotonic() - t0 < run:
                st, _ = stream(s, [rng_range] * s.panels)
                sent += 1
                refused += st != 0
                time.sleep(rng.choice([0.0, 0.005, 0.02]))
            if refused:
                s.fail(f"trial {self.count}: {refused} of {sent} streamed frames refused")
            row["param"] += f", {sent} frames"
        else:
            time.sleep(run)

        c1 = self.counters()
        smp = self.latest()
        m = s.mode()
        state = s.health().state
        if state != STATE_OF[kind]:
            s.fail(f"trial {self.count} ({kind}, started {time.monotonic() - t_cmd:.1f} s ago, after {replaced or 'a stop'}): "
                   f"arena state {state}, expected {STATE_OF[kind]}")
        if kind in ("open", "closed"):
            self.move[kind][expect_moved is not None] += 1
        if expect_moved is not None:
            row["expected"] = round(expect_moved, 1)
            if abs(moved - expect_moved) > tol:
                s.fail(f"trial {self.count} ({kind} {row['param']}): the pattern moved {moved} frames, expected "
                       f"{expect_moved:.1f} +- {tol:.1f}")

        # the end
        if end == "own":
            time.sleep(max(0.0, t_cmd + ticks / 100.0 + 0.25 - time.monotonic()))
            st = s.health().state
            if st != ST_OFF:
                s.fail(f"trial {self.count} ({kind}): arena state {st} after the trial's own {ticks / 100:.2f} s")
                s.stop()
            self.running = None
        elif end == "stop":
            s.stop()
            self.running = None
            mv = struct.unpack_from("<H", s.cmd(GET_AO_VOLTAGE_CMD))[0]
            if mv != 0:
                s.fail(f"trial {self.count}: Analog Out reads {mv} mV after Stop")
        elif end == "alloff":
            s.cmd(ALL_OFF_CMD)
            self.running = None
        self.after(row, fails0, c0, c1, ST_OFF if self.running is None else STATE_OF[kind], smp, m, ao)

    def after(self, row, fails0, c0, c1, want_state, smp, m=None, ao=None):
        s = self.s
        h = s.health()
        if h.uptime_ms < self.uptime:
            s.lost_control = True
            raise BenchError(f"trial {self.count}: the controller restarted (uptime {self.uptime} -> {h.uptime_ms} ms, "
                             f"reset cause 0x{h.reset_cause:X})")
        self.uptime = h.uptime_ms
        if h.state != want_state:
            s.fail(f"trial {self.count} ({row['kind']}, end {row.get('end')}): arena state {h.state} at the end, expected {want_state}")
        if c1 is not None:
            secs = ((c1.ticks - c0.ticks) & 0xFFFFFFFF) / c1.metronome_hz
            frames = c1.frames - c0.frames
            row.update(ctrl_s=round(secs, 3), frames=frames, isr_us=c1.isr_max_us, conv_skipped=c1.conv_skipped,
                       conv_missed=c1.conv_missed, held=c1.samples_held - c0.samples_held, mode=m.mode,
                       loop_max_us=h.loop_max_1s_us, busy=h.busy_permille)
            bad = []
            if c1.ticks_lost:
                bad.append(f"{c1.ticks_lost} ticks lost")
            if c1.late_slots or c1.skipped_slots or c1.skipped_frames:
                bad.append(f"late slots {c1.late_slots}, skipped slots {c1.skipped_slots}, skipped frames {c1.skipped_frames}")
            if c1.isr_max_us >= ISR_LIMIT_US:
                bad.append(f"tick interrupt {c1.isr_max_us} us")
            if c1.conv_missed:
                bad.append(f"{c1.conv_missed} conversions missed")
            if c1.samples_held - c0.samples_held:
                bad.append(f"{c1.samples_held - c0.samples_held} samples held")
            if m.mode == mc.MODE_STANDARD and secs > 0.2:
                want = m.refresh_hz * secs
                if abs(frames - want) > 0.005 * want + 3:
                    bad.append(f"{frames} frames in {secs:.3f} s, {want:.0f} expected at {m.refresh_hz}/s")
            if bad:
                s.fail(f"trial {self.count} ({row['kind']} {row.get('param', '')}): " + "; ".join(bad))
        if smp is not None:
            ok = [x for x in smp if not x.flags & (mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2)]
            if ok:
                a1 = sum(x.ai1_mv for x in ok) / len(ok)
                a2 = sum(x.ai2_mv for x in ok) / len(ok)
                sup = sum(x.supply_ma for x in ok) / len(ok)
                row.update(ai1=round(a1, 1), ai2=round(a2, 1), supply=round(sup))
                lim = AI_TRACK_MV + AI_TRACK_REL * ao
                if abs(a1 - ao) > lim or abs(a2 - ao) > lim:
                    s.fail(f"trial {self.count}: Analog Out {ao} mV, the inputs read {a1:.0f} and {a2:.0f} mV")
                if abs(a1 - a2) > AI_PAIR_MV:
                    s.fail(f"trial {self.count}: the two inputs differ by {a1 - a2:.1f} mV on the tee")
            else:
                s.fail(f"trial {self.count}: every one of the last {len(smp)} samples has a held input")
        row["fails"] = len(s.failed) - fails0
        self.w.writerow(row)
        k = self.kinds.setdefault(row["kind"], [0, 0])
        k[0] += 1
        k[1] += row["fails"] > 0
        self.count += 1

    def replies(self, final=False):
        """Panel reply check counters: a mismatch or an empty reply is a fault on the SPI lines."""
        r = prc.parse_summary(self.s.cmd(GET_PANEL_REPLY_STATS_CMD))
        if self.reply0 is None:
            self.reply0 = r
            return
        d = {k: (getattr(r, k) - getattr(self.reply0, k)) & 0xFFFFFFFF          # the counters are 32 bits
             for k in ("checked", "match", "empty", "none", "mismatch", "absent")}
        self.s.say(f"  panel replies since the start: {d}")
        grew = any(d[k] > self.reply_seen.get(k, 0) for k in ("mismatch", "empty", "none"))
        if not final and self.reply_seen and d["match"] == self.reply_seen["match"]:
            self.s.fail("panel replies: none matched since the last check (the check stopped, or the panels did)")
        if grew or (final and (d["checked"] == 0 or d["match"] == 0)):   # each new fault once; "nothing answered" at the end
            self.s.fail(f"panel replies since the start: {reply_faults(d)}")
        self.reply_seen = d


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--label", required=True)
    ap.add_argument("--minutes", type=float, default=120.0)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--pattern", type=int)
    ap.add_argument("--kinds", default="open,closed,show,stream,allon,mode")
    ap.add_argument("--long", type=int, default=0)
    a = ap.parse_args()
    kinds = a.kinds.split(",")
    weights = {"open": 5, "closed": 4, "show": 2, "stream": 2, "allon": 2, "mode": 1}
    rng = random.Random(a.seed)
    if STOP_FILE.exists():
        print(f"{STOP_FILE} exists (it ends a run): remove it first")
        return 2
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = LOG_DIR / f"overnight_soak_{a.label}_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    fields = ["n", "time", "kind", "param", "seconds", "end", "replaced", "ticks", "ao", "ctrl_s", "frames", "moved", "expected",
              "gap_ms", "isr_us", "conv_skipped", "conv_missed", "held", "mode", "loop_max_us", "busy", "ai1", "ai2", "supply",
              "fails", "note"]
    with open(csv_path, "x", newline="") as f, \
            Session(a.port, f"soak {a.label}, {a.minutes:.0f} min, seed {a.seed}", f"overnight_soak_{a.label}") as s:
        w = csv.DictWriter(f, fieldnames=fields, restval="")
        w.writeheader()
        before = s.preflight(expect_hz=mc.METRONOME_HZ)
        if before.display_running:
            s.read_only = True
            raise BenchError("a display runs: nothing but reads was sent")
        s.stop()
        pat, info, name = s.find_pattern(a.pattern)
        s.say(f"pattern {pat} {name}: {info}; csv {csv_path}")
        k = Soak(s, rng, pat, info["frames"], w)
        cal = s.cmd(GET_ANALOG_CAL_CMD)          # [version, bits, source, flags, 2 x 15 B]: deadband of Analog In 1 at byte 13
        k.deadband_mv = struct.unpack_from("<H", cal, 13)[0]
        s.say(f"closed-loop deadband {k.deadband_mv} mV (Analog In 1's, used for either loop input)")
        k.replies()
        t0 = time.monotonic()
        while time.monotonic() - t0 < a.minutes * 60 and not STOP_FILE.exists():
            kind = rng.choices(kinds, [weights[x] for x in kinds])[0]
            dur = rng.choice([0.5, 1.0, 2.0, 3.0, 5.0, 8.0])
            if a.long and k.count and k.count % a.long == 0:
                kind, dur = rng.choice([x for x in kinds if x in ("open", "closed", "allon")] or ["open"]), 300.0
            k.one(kind, dur)
            f.flush()
            if k.count % 25 == 0:
                s.say(f"{time.strftime('%H:%M:%S')} {k.count} trials, {len(s.failed)} failed checks; "
                      + ", ".join(f"{x} {v[0]} ({v[1]} bad)" for x, v in sorted(k.kinds.items())))
                k.replies()
            if len(s.failed) >= MAX_FAILS:
                raise BenchError(f"{len(s.failed)} failed checks: the run ends here")
        s.stop()
        k.replies(final=True)
        for kind, (skipped, checked) in k.move.items():
            if skipped + checked:
                s.say(f"pattern movement checked in {checked} of {skipped + checked} {kind} trials "
                      "(not checked: the reads came too far apart to count the frames, or the input sat at the deadband's edge)")
                s.check(f"movement checked in at least half of the {kind} trials", checked >= skipped)
        s.say(f"{k.count} trials in {(time.monotonic() - t0) / 60:.1f} min; "
              + ", ".join(f"{x} {v[0]} ({v[1]} bad)" for x, v in sorted(k.kinds.items())))
        s.finished()
    return s.exit_code


if __name__ == "__main__":
    sys.exit(main())
