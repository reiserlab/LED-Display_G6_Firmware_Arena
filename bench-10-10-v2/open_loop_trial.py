"""Bench request section 5b: frame sequence of timed open-loop trials, from telemetry.

    pixi run python -u bench-10-10-v2/open_loop_trial.py <device> [--pattern N] [--trials 20] [--backward]

In Standard, plays a pattern open loop at 400 frames/s for 250 ms (100 frames), `--trials` times
back to back, and reads the FRAME telemetry records. Every second trial is started while the
one before still shows (a trial change); the others start after the one before ended by itself.
Whether a trial ended by itself is read from telemetry (the display's change to ALL_OFF), not
from the host's timing; the records are read before the script sends Stop, so the Stop at the
end cannot stand in for the last trial's own end.

With --backward the pattern is played backward (-400 frames/s: 0, last, last-1, ...). Every frame
is then a read that does not follow the one before in the file, the slow kind for the SD card;
played forward only the wrap of the pattern is. Run both.

Passes when, for every trial: the frame indices follow each other from 0 with none repeated or
missing (modulo the pattern's frame count; a pattern with 100 frames or more gives 0 to 99),
every interval between records is 2.500 ms (the first one too), every record names the pattern,
`superseded` is 0 in every record, in every trial at least 9 in 10 frames after its first
were read from the card ahead of time (FRAME flags bit 2) and the first was not, and no SD
read failed (no sd_slow record with the error flag). A trial that ended by itself has exactly 100 records. A
trial that was replaced has as many records as fit between its first frame and the next trial's
command, give or take one. One exception: a trial that replaced a showing one may count 1 in
its first record (the replaced trial's next frame was read and never sent).

Without --pattern it takes the first pattern on the SD card that has the controller's geometry
and stores a range of 4 to 6. The script reads the telemetry ring empty and leaves the event
records on and the synthetic record source off (the state after boot). Not checked: when the
ALL_OFF record came (a trial held at its last frame and ended late, or stopped by another
tool, would count as ended by itself; its frame count and intervals are still checked). Ends with Stop and the mode as
found. Writes bench-10-10-v2/logs/open_loop_trial_<time>.txt. Exit status: 0 pass, 1 a check
failed, 2 aborted.
"""
import argparse
import struct
import sys
import time

from bench_session import BenchError, Session

sys.path.insert(0, ".")
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import SET_TELEMETRY_CMD, TRIAL_PARAMS_CMD  # noqa: E402
from tests.telemetry_codec import (  # noqa: E402
    REC_CMD, REC_FRAME, REC_STATE, SET_FLAG_EVENTS, ST_SD_SLOW, ST_STATE_CHANGE, build_set_telemetry)

RATE_HZ = 400
DURATION_TICKS = 25          # 10 ms each: 250 ms
FRAMES = 100
PERIOD_US = 2500
TOL_US = 20
FIRST_FRAME_MAX_US = 5000    # command record to first frame record: one frame period plus the load
READ_AHEAD_MIN = 0.9         # part of a trial's frames after the first that must have been read ahead
STATE_ALL_OFF = 0


def split_trials(records, pattern):
    """The records of a run -> one dict per trial command:
    t_cmd, frames [(idx, t_us, superseded or None, pattern, read ahead or None)], ended (the display
    went to ALL_OFF before the next trial command: the trial ran its whole duration)."""
    trials, cur = [], None
    for r in records:
        if r.type == REC_CMD and r.fields["cmd"] == TRIAL_PARAMS_CMD:
            cur = {"t_cmd": r.t_us, "frames": [], "ended": False}
            trials.append(cur)
        elif cur is None:
            continue
        elif r.type == REC_FRAME:
            cur["frames"].append((r.fields["idx"], r.t_us, r.fields.get("superseded"), r.fields.get("pattern"),
                                  r.fields.get("read_ahead")))
        elif r.type == REC_STATE and r.fields.get("kind") == ST_STATE_CHANGE and r.fields.get("code") == STATE_ALL_OFF:
            cur["ended"] = True
    return trials


def evaluate(trials, n_frames, pattern, sent, step=1):
    """Pure check of split_trials' output. Returns (problems, one line per trial, handovers):
    handovers = trials whose first record counts the replaced trial's unsent frame.
    step: 1 for a pattern played forward, -1 for one played backward."""
    problems, rows, handovers = [], [], []
    if len(trials) != sent:
        problems.append(f"{len(trials)} trial command records, {sent} trials were sent")
    for k, tr in enumerate(trials):
        fr = tr["frames"]
        notes = []
        last = k == len(trials) - 1
        replaced_one = k > 0 and not trials[k - 1]["ended"]      # this trial started while trial k-1 showed
        if not fr:
            notes.append("no frame record")
        idx = [f[0] for f in fr]
        want = [(i * step) % n_frames for i in range(len(fr))]
        if idx != want:
            first = next(i for i, g in enumerate(idx) if g != want[i])
            notes.append(f"index order breaks at record {first}: {idx[max(0, first - 2):first + 3]}")
        iv = [(b[1] - a[1]) & 0xFFFFFFFF for a, b in zip(fr, fr[1:])]
        off = [(i, v) for i, v in enumerate(iv) if abs(v - PERIOD_US) > TOL_US]
        if off:
            notes.append(f"{len(off)} intervals not 2500 us, first (interval number, us): {off[:5]}")
        if any(f[3] != pattern for f in fr):
            notes.append("a record names another pattern")
        if any(f[2] is None for f in fr):
            notes.append("a record has no superseded field (old telemetry format)")
        sup = [(i, f[2]) for i, f in enumerate(fr) if f[2]]
        handover = replaced_one and sup == [(0, 1)]
        if handover:
            handovers.append(k)
        elif sup:
            notes.append(f"superseded (record, count): {sup}")
        # Read ahead (FRAME flags bit 2; frames without the field, as the offline tests build them,
        # are not checked). The first frame of a trial is read by the trial command; every later
        # one should have been read ahead. Fewer than 9 in 10: the main loop did not get to the
        # read before the frame was due, in this trial.
        ahead = [f[4] for f in fr if len(f) > 4 and f[4] is not None]
        n_ahead = None
        if ahead and len(ahead) != len(fr):
            notes.append(f"{len(fr) - len(ahead)} records without the read-ahead flag among records that have it")
        if ahead and len(ahead) == len(fr):
            n_ahead = sum(1 for v in ahead[1:] if v)
            if ahead[0]:
                notes.append("the first frame is marked read ahead")
            if len(fr) > 1 and n_ahead < READ_AHEAD_MIN * (len(fr) - 1):
                notes.append(f"{n_ahead} of {len(fr) - 1} frames after the first were read ahead")
        first_delay = ((fr[0][1] - tr["t_cmd"]) & 0xFFFFFFFF) if fr else None
        if first_delay is not None and first_delay > FIRST_FRAME_MAX_US:
            notes.append(f"first frame record {first_delay} us after the command record")
        if tr["ended"] or last:
            if not tr["ended"]:
                notes.append("the last trial did not end by itself")
            if len(fr) != FRAMES:
                notes.append(f"{len(fr)} records, {FRAMES} wanted")
        elif fr:
            # Replaced: frames go out every 2.5 ms from the first one until the next trial's command.
            span = (trials[k + 1]["t_cmd"] - fr[0][1]) & 0xFFFFFFFF
            fit = span // PERIOD_US + 1
            if abs(len(fr) - fit) > 1 or len(fr) >= FRAMES:
                notes.append(f"{len(fr)} records, {fit} fit before the next trial's command")
        rows.append(f"  trial {k:2d} ({'whole' if tr['ended'] else 'replaced'}): {len(fr):3d} frames, last index "
                    f"{idx[-1] if idx else None}, interval {min(iv) if iv else 0}-{max(iv) if iv else 0} us, "
                    f"command record to first frame record {first_delay} us"
                    + (f", {n_ahead} read ahead" if n_ahead is not None else "")
                    + (", first record counts 1 unsent frame of the trial it replaced" if handover else "")
                    + ("  <-- " + "; ".join(notes) if notes else ""))
        problems.extend(f"trial {k}: {n}" for n in notes)
    return problems, rows, handovers


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--pattern", type=int)
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--backward", action="store_true", help="play the pattern backward (-400 frames/s)")
    a = ap.parse_args()
    if a.trials < 3:
        raise SystemExit("--trials must be 3 or more (with fewer no trial is replaced while it shows)")
    with Session(a.port, "open-loop timed trials", "open_loop_trial") as s:
        s.preflight()
        s.stop()
        m = s.select(mc.MODE_STANDARD)
        pat, info, name = s.find_pattern(a.pattern)
        s.say(f"pattern {pat} {name}: {info}; {m.pairs} pairs, {m.metronome_hz} Hz, "
              f"{a.trials} trials of {DURATION_TICKS * 10} ms at {'-' if a.backward else ''}{RATE_HZ} frames/s")
        s.cmd(SET_TELEMETRY_CMD, build_set_telemetry(SET_FLAG_EVENTS, 0))
        ack, hdr0 = s.discard_telemetry()
        records = []
        tp = bytes([2]) + struct.pack("<HhHhH", pat, -RATE_HZ if a.backward else RATE_HZ, 0, 0, DURATION_TICKS)
        for k in range(a.trials):
            s.cmd(TRIAL_PARAMS_CMD, tp, timeout=10.0)
            # Even trials are left to end by themselves, odd ones are replaced while they show.
            time.sleep(0.35 if k % 2 == 0 or k == a.trials - 1 else 0.15)
            got, ack, hdr = s.drain(ack)
            records.extend(got)
        time.sleep(0.4)
        got, ack, hdr = s.drain(ack)     # before any Stop: Stop writes the same ALL_OFF record as a trial's end
        records.extend(got)
        if hdr.dropped != hdr0.dropped:
            s.fail(f"the ring dropped {hdr.dropped - hdr0.dropped} records")
        if any(b.seq != a_.seq + 1 for a_, b in zip(records, records[1:])):
            s.fail("gap in the telemetry sequence numbers")
        trials = split_trials(records, pat)
        problems, rows, handovers = evaluate(trials, info["frames"], pat, a.trials, step=-1 if a.backward else 1)
        for r in rows:
            s.say(r)
        iv = [(b[1] - a_[1]) & 0xFFFFFFFF for tr in trials for a_, b in zip(tr["frames"], tr["frames"][1:])]
        if iv:
            s.say(f"intervals over all trials: min {min(iv)} max {max(iv)} us, {len(iv)} intervals")
        # A read ahead that failed is read again at the step and may work then: the frames look right.
        # Any failed read is a fault of the card or the file, whatever the frames did.
        bad_reads = [r for r in records if r.type == REC_STATE and r.fields.get("kind") == ST_SD_SLOW]
        for r in bad_reads:
            s.say(f"  sd_slow record: {r.fields}")
        if any(r.fields.get("read_error") for r in bad_reads):
            s.fail(f"{sum(1 for r in bad_reads if r.fields.get('read_error'))} SD reads failed (sd_slow records with the error flag)")
        n_fr = sum(len(tr["frames"]) for tr in trials)
        n_ahead = sum(1 for tr in trials for f in tr["frames"] if f[4])
        s.say(f"frames read from the card ahead of time: {n_ahead} of {n_fr} (the first of a trial never is: {len(trials)} trials)")
        changes = [k for k in range(1, len(trials)) if not trials[k - 1]["ended"]]
        gaps = [(trials[k]["frames"][0][1] - trials[k - 1]["frames"][-1][1]) & 0xFFFFFFFF
                for k in changes if trials[k]["frames"] and trials[k - 1]["frames"]]
        s.say(f"trial changes (a trial started while the one before showed): {len(changes)}; last frame of the old "
              f"trial to first frame of the new one: {min(gaps) if gaps else None}-{max(gaps) if gaps else None} us; "
              f"first record counts one unsent frame of the replaced trial in {len(handovers)} ({handovers})")
        if not changes:
            s.fail("no trial was replaced while it showed: the trial change was not tested")
        for p in problems:
            s.fail(p)
        s.finished()
    sys.exit(s.exit_code)


if __name__ == "__main__":
    main()
