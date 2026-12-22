"""Bench request section 3, the long run: Standard, a pattern from the SD card open loop at
400 frames/s, with this script polling the 1 ms samples (0x97) 40 times a second.

    pixi run python -u bench-10-10-v2/pattern_run.py <device> --label 8k [--seconds 600] [--pattern N]

Clears the metronome counters (0x94), starts the trial (Mode 2; the controller ends it by itself
10 s after the planned end, so a lost host does not leave it playing), polls, reads the frame
position (0x72) about four times a second (every 263.7 ms, at its own times: a period that is no
multiple of the pattern's cycle, so a moving pattern gives a new position at nearly every read), and reads the counters (0x95), the mode record (0x1E) and the
health record (0xCA) at the end, then Stop. Without --pattern it takes the first pattern on the
SD card with the controller's geometry that stores a range of 4 to 6 (frame 0, panel 0 as
0x88 reports it; a brighter pattern is refused, also when named).

Known gap in the firmware (also on main): Stop does not cancel the trial's own end, so for up to
10 s after this script (longer after an interrupted run) a display started by another tool goes
dark when that old deadline passes. Wait, or start a trial (a new trial sets its own end).

Passes when: no late slot, no skipped slot or frame, no lost tick, no missed conversion, under
1 % of the 1 ms samples with a held input (counted over this run only), no sample lost by the
poller and at least 98 % of the run covered by samples, the metronome at 8 kHz, the longest tick
interrupt under 40 us, frames within 1 % of 400 times the run time, the frame position
moving for the whole run (never the same value for 10 s), and the controller still playing in
Standard at the end. Writes
bench-10-10-v2/logs/pattern_run_<label>_<time>.txt. Exit status: 0 pass, 1 a limit not met,
2 aborted.
"""
import argparse
import struct
import sys
import time

from bench_session import BenchError, Session

sys.path.insert(0, ".")
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (GET_ANALOG_SAMPLES_CMD, GET_FRAME_POSITION_CMD, GET_METRONOME_CMD, SET_METRONOME_CMD,  # noqa: E402
                            TRIAL_PARAMS_CMD)

RATE_HZ = 400
ISR_LIMIT_US = 40            # longest tick interrupt, of the 125 us tick
POLL_S = 0.025
POS_S = 0.2637               # frame position read period: 105.48 frames at 400 frames/s
STALL_READS = 38             # this many equal positions in a row (10 s) = the pattern stands still
STATE_OPEN_LOOP = 3
HELD_ANY = mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2


def evaluate(c0, c1, n_samples, n_held, lost, elapsed, positions, playing, n_frames=None):
    """Pure check of one run. c0, c1: metronome counters at the start and the end; n_samples,
    n_held: 1 ms samples read and those with a held analog input; lost: samples the poller
    missed; positions: frame indices read every POS_S (each below n_frames, the pattern's frame
    count, when that is given); playing: still in Standard, open loop,
    sending. Returns the list of limits not met."""
    bad = []
    frames = c1.frames - c0.frames
    if c1.late_slots:
        bad.append(f"{c1.late_slots} late slots")
    if c1.skipped_slots or c1.skipped_frames:
        bad.append(f"{c1.skipped_slots} skipped slots, {c1.skipped_frames} skipped frames")
    if c1.ticks_lost:
        bad.append(f"{c1.ticks_lost} ticks lost")
    if c1.conv_missed:
        bad.append(f"{c1.conv_missed} conversions missed")
    stored = c1.samples - c0.samples          # `samples` counts from boot; the clear does not reset it
    if stored <= 0:
        bad.append("the controller stored no sample during the run")
    elif (c1.samples_held - c0.samples_held) >= 0.01 * stored:
        bad.append(f"{c1.samples_held - c0.samples_held} of {stored} stored samples held")
    if n_samples and n_held >= 0.01 * n_samples:
        bad.append(f"{n_held} of {n_samples} samples read have a held input")
    if lost:
        bad.append(f"{lost} samples lost by the poller")
    if n_samples < 0.98 * elapsed * 1000:
        bad.append(f"only {n_samples} samples read in {elapsed:.1f} s")
    if abs(stored / 1000.0 - elapsed) > 0.01 * elapsed + 0.1:
        bad.append(f"the controller stored {stored / 1000.0:.2f} s of samples in {elapsed:.2f} s")
    # preflight() refuses another rate before anything is changed; this is the same check on the
    # two counter records the verdict is made from.
    for when, c in (("start", c0), ("end", c1)):
        if c.metronome_hz != mc.METRONOME_HZ:
            bad.append(f"metronome at {c.metronome_hz} Hz at the {when}, not {mc.METRONOME_HZ} Hz: the limits are for that rate")
        elif c.ticks_per_frame != mc.METRONOME_HZ // RATE_HZ:
            bad.append(f"{c.ticks_per_frame} ticks per frame at the {when}, not {mc.METRONOME_HZ // RATE_HZ}")
    if c1.isr_max_us >= ISR_LIMIT_US:
        bad.append(f"longest tick interrupt {c1.isr_max_us} us (limit {ISR_LIMIT_US} us)")
    if abs(frames - RATE_HZ * elapsed) > 0.01 * RATE_HZ * elapsed:
        bad.append(f"{frames} frames in {elapsed:.1f} s")
    run = longest = 0
    for a, b in zip([None] + list(positions), positions):
        run = run + 1 if a == b else 1
        longest = max(longest, run)
    if n_frames is not None and any(p >= n_frames for p in positions):
        bad.append(f"a frame position outside the pattern's {n_frames} frames: {max(positions)}")
    if len(positions) < 0.5 * elapsed / POS_S:
        bad.append(f"the frame position was read only {len(positions)} times in {elapsed:.1f} s")
    elif len(set(positions)) < 3 or longest >= STALL_READS:
        bad.append(f"the frame position did not move ({len(set(positions))} values in {len(positions)} reads, "
                   f"the same value {longest} times in a row)")
    if not playing:
        bad.append("not playing in Standard at the end")
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--label", required=True)
    ap.add_argument("--seconds", type=float, default=600.0)
    ap.add_argument("--pattern", type=int)
    a = ap.parse_args()
    if not 2 <= a.seconds <= 640:
        raise SystemExit("--seconds must be 2 to 640 (the trial's own duration is a 16-bit count of 10 ms)")
    with Session(a.port, f"pattern run {a.label}, {a.seconds:.0f} s", f"pattern_run_{a.label}") as s:
        s.preflight(expect_hz=mc.METRONOME_HZ)
        s.stop()
        m = s.select(mc.MODE_STANDARD)
        pat, info, name = s.find_pattern(a.pattern)
        s.say(f"pattern {pat} {name}: {info}; {m.pairs} pairs, metronome {m.metronome_hz} Hz, {m.ticks_per_frame} ticks per frame")

        s.cmd(SET_METRONOME_CMD, bytes([1]))
        duration_ticks = int((a.seconds + 10) * 100)
        s.cmd(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", pat, RATE_HZ, 0, 0, duration_ticks), timeout=10.0)
        t0 = time.monotonic()
        c0 = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
        r = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=1)))
        nxt, samples, lost, polls, positions = r.next, [], 0, 0, []
        next_poll, next_pos = t0, t0 + POS_S

        def read_samples():
            nonlocal nxt, lost
            r = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first=nxt)))
            if r.first < nxt:
                s.lost_control = True
                raise BenchError(f"sample number went back ({nxt} -> {r.first}): the controller restarted")
            lost += r.first - nxt
            samples.extend(r.samples)
            nxt = r.first + len(r.samples)
            return len(r.samples)

        while time.monotonic() - t0 < a.seconds:
            # Two timers: the sample poll and the frame position, each at its own times (a position
            # read tied to the 25 ms poll would always land on the same frames of a 20-frame pattern).
            now = time.monotonic()
            if now >= next_pos:
                positions.append(struct.unpack_from("<H", s.cmd(GET_FRAME_POSITION_CMD))[0])
                next_pos += POS_S
            if now >= next_poll:
                read_samples()
                polls += 1
                next_poll += POLL_S
                if next_poll < time.monotonic():
                    next_poll = time.monotonic()
            d = min(next_poll, next_pos) - time.monotonic()
            if d > 0:
                time.sleep(d)
        c1 = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
        elapsed = time.monotonic() - t0
        m1 = s.mode()
        wrong = mc.mode_row_mismatch(m1, mc.MODE_STANDARD)
        if wrong:
            s.lost_control = True        # another tool changed the mode: its settings are not overwritten at the end
        h = s.health()
        for _ in range(400):                 # what the controller still holds
            if read_samples() < mc.SAMPLES_MAX:
                break
        s.stop()

        playing = not wrong and h.state == STATE_OPEN_LOOP and c1.sending and m1.display_running
        if not playing:
            s.lost_control = True        # another tool, an error or a restart: the settings are not put back
            s.say(f"at the end: {wrong}, arena state {h.state}, sending {c1.sending}, display running {m1.display_running}")
        st = mc.summarize_samples(samples)
        n_held = sum(1 for x in samples if x.flags & HELD_ANY)
        s.say(f"ran {elapsed:.1f} s, {polls} polls ({polls / elapsed:.1f} per second), {len(samples)} samples, {lost} lost by the poller")
        s.say(f"counters at the start: {c0}")
        s.say(f"counters at the end:   {c1}")
        s.say(f"frames {c1.frames - c0.frames} ({(c1.frames - c0.frames) / elapsed:.2f} per second), late slots {c1.late_slots}, "
              f"skipped slots {c1.skipped_slots}, skipped frames {c1.skipped_frames}, ticks lost {c1.ticks_lost}, "
              f"conversions missed {c1.conv_missed}, skipped {c1.conv_skipped}, samples held {c1.samples_held - c0.samples_held} "
              f"of {c1.samples - c0.samples} stored ({n_held} of {len(samples)} read), longest tick interrupt {c1.isr_max_us} us, "
              f"last frame {c1.last_frame_us} us")
        s.say(f"frame position, every {POS_S * 1000:.1f} ms: {len(positions)} reads, {len(set(positions))} different values of {info['frames']} frames")
        for k in ("ai1", "ai2"):
            s.say(f"{k}: mean {st[k]['mean']:.1f} mV, sd {st[k]['sd']:.2f} mV, peak to peak {st[k]['pp']:.0f} mV, "
                  f"held {100 * st[k]['held']:.3f} %, clipped {100 * st[k]['clipped']:.3f} %")
        s.say(f"supply: mean {st['supply']['mean']:.0f} mA, sd {st['supply']['sd']:.1f} mA")
        s.say(f"health at the end: arena state {h.state}, uptime {h.uptime_ms / 1000:.1f} s, loop max since boot {h.loop_max_us} us, "
              f"sd reads {h.sd_reads}, sd read max {h.sd_read_max_us} us, sd errors {h.sd_err}")
        for b in evaluate(c0, c1, len(samples), n_held, lost, elapsed, positions, playing, info["frames"]):
            s.fail(b)
        s.finished()
    sys.exit(s.exit_code)


if __name__ == "__main__":
    main()
