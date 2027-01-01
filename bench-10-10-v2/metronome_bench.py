"""Metronome bench run: Analog In noise, late and skipped slots and conversions, per operating mode.

Request: debug/metronome-modes-bench-request-2026-12-21.md. Needs firmware with feature bit 15
(a non-blocking build of branch claude/fw-modes-range-54bd3d). THIS SCRIPT OPENS THE SERIAL PORT
and starts displays: run it only on the arena the bench session owns.

  pixi run python -u bench-10-10-v2/metronome_bench.py <port> --label 8k
  pixi run python -u bench-10-10-v2/metronome_bench.py <port> --label terminated --seconds 60 --range 4 --raw

For "stopped" and then for each operating mode (Standard, 2P imaging) it
  1. selects the mode with the display stopped,
  2. shows all-on at --range (not for "stopped"; 2P imaging shows light only with a trigger),
  3. clears the metronome counters and reads --seconds of 1 ms samples with 0x97, without a gap,
  4. reads the counters and stops the display.
It prints one line per condition and writes a CSV (one row per condition) and, with --raw, every
sample. Exit status 1 when a pass limit of the request is not met (limits: --help).

What it leaves behind: the display stopped, and the operating mode, panel display mode and
refresh rate as found. Stop (0x30) also turns every output off (Analog Out 0 V, Digital IO low,
PWM off), and the all-on range stays at --range.

Put both analog inputs at a quiet, known level first (the request says how). The numbers mean
nothing with open inputs: an open input sits at the positive end of the ADC range.
"""
import argparse
import csv
import math
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (ALL_ON_CMD, FEATURE_MODES_METRONOME, GET_ANALOG_SAMPLES_CMD,  # noqa: E402
                            GET_CONTROLLER_INFO_CMD, GET_HEALTH_CMD, GET_METRONOME_CMD, GET_OPERATING_MODE_CMD,
                            SET_METRONOME_CMD, SET_OPERATING_MODE_CMD, SET_PANEL_DISPLAY_MODE_CMD,
                            SET_REFRESH_RATE_CMD, STOP_DISPLAY_CMD, controller_features)
from tests.test_health import HEALTH_FMT, HEALTH_LEN, HEALTH_VER, Health  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402

# What is on display: `state` of the GET_HEALTH (0xCA) record (ArenaState, src/CommandProcessor.h).
STATE_ALL_OFF, STATE_ALL_ON = 0, 1

CONDITIONS = [("stopped", None), ("Standard", mc.MODE_STANDARD), ("2P imaging", mc.MODE_TWO_PHOTON)]
ISR_LIMIT_US = 40            # longest tick interrupt, of the 125 us tick


def cmd(t, op, args=b"", what=""):
    st, echo, payload, _ = t.command(op, args)
    if echo != op:
        # A late reply to an earlier command is not this command's answer.
        raise SystemExit(f"{what or hex(op)}: got the reply to 0x{echo:02X}")
    if st != 0:
        raise SystemExit(f"{what or hex(op)} refused (status {st}): {bytes(payload)!r}")
    return bytes(payload)


def record(t, seconds):
    """Read `seconds` of 1 ms samples. Returns (samples, numbers, lost): numbers are the
    controller's sample numbers, so a gap (samples the store had already overwritten) keeps its
    place in the raw file."""
    r = mc.parse_analog_samples(cmd(t, GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=1)))
    nxt, samples, numbers, lost = r.next, [], [], 0
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        r = mc.parse_analog_samples(cmd(t, GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first=nxt)))
        if r.first < nxt:
            # Sample numbers only go up: the controller restarted during the run.
            raise SystemExit(f"sample number went back ({nxt} -> {r.first}): the controller restarted")
        lost += r.first - nxt
        samples += r.samples
        numbers += range(r.first, r.first + len(r.samples))
        nxt = r.first + len(r.samples)
        if len(r.samples) < mc.SAMPLES_MAX:
            time.sleep(0.004)
    # Take what the controller still holds, so the end of the run is in the record too.
    for _ in range(400):
        r = mc.parse_analog_samples(cmd(t, GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first=nxt)))
        if r.first < nxt:
            raise SystemExit(f"sample number went back ({nxt} -> {r.first}): the controller restarted")
        lost += r.first - nxt
        samples += r.samples
        numbers += range(r.first, r.first + len(r.samples))
        nxt = r.first + len(r.samples)
        if len(r.samples) < mc.SAMPLES_MAX:
            break
    return samples, numbers, lost


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--label", required=True, help="goes into the file name and every row, e.g. 8k or terminated")
    ap.add_argument("--seconds", type=float, default=30.0, help="record length per condition")
    ap.add_argument("--range", type=int, default=4, help="all-on range 0 (full) to 6 (1/64); default 4")
    ap.add_argument("--raw", action="store_true", help="also write every 1 ms sample")
    ap.add_argument("--out", help="CSV path (default bench-10-10-v2/logs/metronome_<label>_<time>.csv)")
    ap.add_argument("--sd-factor", type=float, default=1.5,
                    help="pass limit: SD with a display running <= this x SD stopped (default 1.5) ...")
    ap.add_argument("--sd-floor-mv", type=float, default=2.0, help="... or <= this many mV (default 2), whichever is larger")
    ap.add_argument("--held-max", type=float, default=0.01, help="pass limit: fraction of samples with a held input must be under this (default 0.01)")
    a = ap.parse_args()
    if not 0 <= a.range <= 6:
        raise SystemExit("--range is 0 to 6")
    if not (math.isfinite(a.seconds) and a.seconds >= 1.0):
        raise SystemExit("--seconds must be 1 or more")
    out = Path(a.out or time.strftime(f"bench-10-10-v2/logs/metronome_{a.label}_%Y%m%d_%H%M%S.csv"))
    raw_path = out.with_name(out.stem + "_raw.csv")   # never the summary's own path, whatever its extension
    if raw_path == out:
        raise SystemExit(f"--out {out} would also be the raw file: choose another name")
    out.parent.mkdir(parents=True, exist_ok=True)

    t = SerialTransport(a.port)
    t.open()
    failures, rows = [], []
    lost_control = False   # another tool changed the display or its settings: cleanup then only stops
    before = None      # set once this firmware is known to have the modes: only then is anything changed or stopped
    try:
        if not controller_features(cmd(t, GET_CONTROLLER_INFO_CMD)) & (1 << FEATURE_MODES_METRONOME):
            raise SystemExit("this firmware has no operating modes (feature bit 15); nothing was changed")
        try:
            found = mc.parse_operating_mode(cmd(t, GET_OPERATING_MODE_CMD))
        except ValueError as e:
            raise SystemExit(f"{e}: this script is for the two-mode firmware; only 0xC2 and 0x1E were sent") from None
        if found.metronome_hz != mc.METRONOME_HZ:
            # Raised with `before` still unset: the cleanup below then sends nothing.
            raise SystemExit(f"metronome at {found.metronome_hz} Hz: the rate is fixed at {mc.METRONOME_HZ} Hz and the limits "
                             "are for that rate; only 0xC2 and 0x1E were sent")
        before = found
        cmd(t, STOP_DISPLAY_CMD)
        print(f"metronome {before.metronome_hz} Hz, {before.pairs} panel pairs, all-on range {a.range}, {a.seconds:g} s per condition")
        raw = open(raw_path, "w", newline="") if a.raw else None
        raw_w = csv.writer(raw) if raw else None
        if raw_w:
            raw_w.writerow(["label", "condition", "sample_no", "ai1_mv", "ai2_mv", "supply_ma", "flags"])
        sd_stopped = {}

        def control_problems(name, mode, m_end, c0, c, state_end):
            """What shows that this run no longer controls the display: another tool's 0x1B, 0x16,
            0xD3, Stop or display during the record makes it a record of something else. Then
            nothing more is lit and no setting is written: the run ends there."""
            control = []
            if mode is not None:
                wrong = mc.mode_row_mismatch(m_end, mode)
                if wrong:
                    control.append(f"{name}: the settings changed during the record ({'; '.join(wrong)})")
                if state_end != STATE_ALL_ON or not m_end.display_running or not c.sending:
                    control.append(f"{name}: all-on was not on display at the end of the record (arena state "
                                   f"{state_end}, display running {int(m_end.display_running)}, sending {int(c.sending)})")
                if m_end.all_on_range != a.range:
                    control.append(f"{name}: all-on range {m_end.all_on_range}, {a.range} was asked for")
            else:
                if state_end != STATE_ALL_OFF or m_end.display_running or c.sending:
                    control.append(f"{name}: a display was running in the stopped condition (arena state {state_end}, "
                                   f"display running {int(m_end.display_running)}, sending {int(c.sending)})")
                found = (before.mode, before.selected, before.panel_disp_mode, before.refresh_hz)
                now = (m_end.mode, m_end.selected, m_end.panel_disp_mode, m_end.refresh_hz)
                if now != found:
                    control.append(f"{name}: the settings changed during the record (mode, selected, panel display "
                                   f"mode, refresh: {found} -> {now})")
            geometry = (before.pairs, before.metronome_hz, before.board_id)
            if ((m_end.pairs, m_end.metronome_hz, m_end.board_id) != geometry or (c.pairs, c.metronome_hz) != geometry[:2]
                    or (c0.pairs, c0.metronome_hz) != geometry[:2]):
                control.append(f"{name}: panel pairs, metronome rate or board changed during the run "
                               f"({geometry} -> {(m_end.pairs, m_end.metronome_hz, m_end.board_id)}, counters at the start "
                               f"{(c0.pairs, c0.metronome_hz)}, at the end {(c.pairs, c.metronome_hz)})")
            if mode is not None:
                want_tpf = before.metronome_hz // mc.MODE_TABLE[mode][1]
                if (m_end.ticks_per_frame, c0.ticks_per_frame, c.ticks_per_frame) != (want_tpf, want_tpf, want_tpf):
                    control.append(f"{name}: {m_end.ticks_per_frame} / {c0.ticks_per_frame} / {c.ticks_per_frame} ticks per frame "
                                   f"while running (mode record, counters at the start and at the end), {want_tpf} expected")
            return control

        # Any command that fails or is refused inside a condition leaves the controller in a state
        # this run does not know (another tool may have started a display): the cleanup then stops
        # the display and writes no setting.
        try:
            for name, mode in CONDITIONS:
                if mode is not None:
                    m = mc.parse_operating_mode(cmd(t, SET_OPERATING_MODE_CMD, bytes([mode]), f"select {name}"))
                    wrong = mc.mode_row_mismatch(m, mode)
                    if (m.pairs, m.metronome_hz, m.board_id) != (before.pairs, before.metronome_hz, before.board_id):
                        wrong.append(f"panel pairs, metronome rate or board changed since the start: "
                                     f"{(before.pairs, before.metronome_hz, before.board_id)} -> {(m.pairs, m.metronome_hz, m.board_id)}")
                    if m.ticks_per_frame != m.metronome_hz // mc.MODE_TABLE[mode][1]:
                        wrong.append(f"{m.ticks_per_frame} ticks per frame")
                    if wrong:
                        # Nothing is lit in another mode or geometry than the one asked for.
                        lost_control = True
                        raise SystemExit(f"{name}: the controller is not in that mode ({'; '.join(wrong)}); all-on was not sent")
                    cmd(t, ALL_ON_CMD, bytes([a.range]), "all-on")
                    time.sleep(0.5)
                c0 = mc.parse_metronome(cmd(t, SET_METRONOME_CMD, bytes([1])))
                h0 = time.monotonic()
                try:
                    samples, numbers, lost = record(t, a.seconds)
                except BaseException:
                    # A restart, a lost link or an interrupt during the record: this run no longer knows
                    # the controller's state. The cleanup then stops the display and writes no setting.
                    lost_control = True
                    raise
                # End of the record. Whatever goes wrong from here: Stop is still sent, the samples are
                # still written, and a display or settings this run no longer controls are not written
                # to again (lost_control is set before Stop; the cleanup reads it).
                c = m_end = None
                c_raw = health = b""
                state_end, problem, control = -1, None, []
                try:
                    c_raw = cmd(t, GET_METRONOME_CMD)
                    c = mc.parse_metronome(c_raw)
                    host_s = time.monotonic() - h0
                    # The settings in force at the end of the record, while the display still runs.
                    m_end = mc.parse_operating_mode(cmd(t, GET_OPERATING_MODE_CMD))
                    health = cmd(t, GET_HEALTH_CMD)
                    if len(health) == HEALTH_LEN:
                        hh = Health._make(struct.unpack(HEALTH_FMT, health))
                        state_end = hh.state if hh.ver == HEALTH_VER else -1   # -1 = a health record this script does not know
                    control = control_problems(name, mode, m_end, c0, c, state_end)
                except (Exception, SystemExit) as e:  # noqa: BLE001 - a timeout, a refusal, a record that does not parse
                    problem = f"{name}: the reads at the end of the record failed ({e})"
                if problem or control:
                    lost_control = True
                try:
                    cmd(t, STOP_DISPLAY_CMD)
                except (Exception, SystemExit) as e:  # noqa: BLE001
                    problem = problem or f"{name}: Stop after the record failed ({e})"
                if raw_w:
                    for no, smp in zip(numbers, samples):
                        raw_w.writerow([a.label, name, no, smp.ai1_mv, smp.ai2_mv, smp.supply_ma, smp.flags])
                    raw.flush()
                if c is None or m_end is None or not health:
                    # No summary row without the counters and the mode; the raw samples are kept (with --raw).
                    problem = problem or f"{name}: a record was empty at the end of the condition (0x95, 0x1E or 0xCA)"
                    failures.append(problem)
                    raise SystemExit(problem)
                s = mc.summarize_samples(samples)
                held_either = (sum(1 for x in samples if x.flags & (mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2)) / len(samples)
                               if samples else 1.0)
                row = {"label": a.label, "condition": name, "mode_record_version": m_end.version,
                       "arena_state": state_end, "mode": m_end.mode, "mode_selected": m_end.selected,
                       "panel_disp_mode": m_end.panel_disp_mode, "refresh_hz": m_end.refresh_hz,
                       "dark_on_error": int(m_end.dark_on_error), "display_running": int(m_end.display_running),
                       "all_on_range": m_end.all_on_range, "board_id": m_end.board_id,
                       "metronome_hz": c.metronome_hz, "ticks_per_frame": c.ticks_per_frame,
                       "pairs": c.pairs, "samples": s["n"], "samples_lost_by_reader": lost,
                       "ai1_mean_mv": s["ai1"]["mean"], "ai1_sd_mv": s["ai1"]["sd"], "ai1_pp_mv": s["ai1"]["pp"],
                       "ai1_held": s["ai1"]["held"], "ai1_clipped": s["ai1"]["clipped"],
                       "ai2_mean_mv": s["ai2"]["mean"], "ai2_sd_mv": s["ai2"]["sd"], "ai2_pp_mv": s["ai2"]["pp"],
                       "ai2_held": s["ai2"]["held"], "ai2_clipped": s["ai2"]["clipped"], "held_either": held_either,
                       "supply_mean_ma": s["supply"]["mean"], "supply_sd_ma": s["supply"]["sd"],
                       "frames": c.frames, "late_slots": c.late_slots, "skipped_slots": c.skipped_slots,
                       "skipped_frames": c.skipped_frames, "conversions": c.conversions, "conv_skipped": c.conv_skipped,
                       "conv_missed": c.conv_missed, "samples_held": c.samples_held, "ticks_lost": c.ticks_lost,
                       "isr_max_us": c.isr_max_us,
                       "last_frame_us": c.last_frame_us,
                       # The whole records, for a run that fails a limit; "not_met" is filled in below.
                       "metronome_record_hex": c_raw.hex(), "health_record_hex": health.hex(),
                       "not_met": "not judged yet"}
                rows.append(row)
                n_before = len(failures)

                def write_summary():
                    # Rewritten after every condition, so a run that dies keeps what it has.
                    with open(out, "w", newline="") as f:
                        w = csv.DictWriter(f, fieldnames=list(rows[0]))
                        w.writeheader()
                        w.writerows(rows)

                write_summary()
                print(f"{name:16s} AI1 {s['ai1']['mean']:8.1f} mV sd {s['ai1']['sd']:6.2f} pp {s['ai1']['pp']:6.0f} | "
                      f"AI2 {s['ai2']['mean']:8.1f} mV sd {s['ai2']['sd']:6.2f} pp {s['ai2']['pp']:6.0f} | "
                      f"supply {s['supply']['mean']:6.0f} mA | frames {c.frames} late {c.late_slots} skipped {c.skipped_slots} | "
                      f"conv {c.conversions} skipped {c.conv_skipped} missed {c.conv_missed} held {s['ai1']['held']:.3%} | "
                      f"tick isr max {c.isr_max_us} us, frame {c.last_frame_us} us")
                # Pass limits (the request, section "What passes"). No evidence is a failure, not a pass.
                failures += control
                if len(samples) < 0.98 * a.seconds * 1000:
                    failures.append(f"{name}: only {len(samples)} samples in {a.seconds:g} s (1000 a second expected)")
                if held_either >= a.held_max:
                    failures.append(f"{name}: an input was held in {held_either:.2%} of the samples")
                for ch in ("ai1", "ai2"):
                    if s[ch]["clipped"] > 0:
                        failures.append(f"{name}: {ch} clipped: the input is open or out of range, the noise figures are void")
                    if not math.isfinite(s[ch]["sd"]):
                        failures.append(f"{name}: {ch} has no measured sample: no noise figure")
                    elif mode is None:
                        sd_stopped[ch] = s[ch]["sd"]
                    elif ch not in sd_stopped:
                        failures.append(f"{name}: {ch} has no figure for the stopped display to compare with")
                    elif s[ch]["sd"] > max(a.sd_factor * sd_stopped[ch], a.sd_floor_mv):
                        failures.append(f"{name}: {ch} sd {s[ch]['sd']:.2f} mV, stopped {sd_stopped[ch]:.2f} mV")
                if lost:
                    failures.append(f"{name}: the reader lost {lost} samples (poll faster, or the link stalled)")
                if c.skipped_frames or c.skipped_slots or c.late_slots:
                    failures.append(f"{name}: late {c.late_slots}, skipped slots {c.skipped_slots}, skipped frames {c.skipped_frames}")
                if c.conv_missed:
                    failures.append(f"{name}: {c.conv_missed} conversions missed")
                if c.ticks_lost:
                    failures.append(f"{name}: {c.ticks_lost} metronome ticks lost (255 = or more)")
                if c.isr_max_us >= ISR_LIMIT_US:
                    failures.append(f"{name}: longest tick interrupt {c.isr_max_us} us (limit {ISR_LIMIT_US} us)")
                # The controller's clock against the host's: its 1 ms samples over the same span.
                span_s = (c.samples - c0.samples) / 1000.0
                if abs(span_s - host_s) > 0.01 * host_s + 0.05:
                    failures.append(f"{name}: the controller stored {span_s:.3f} s of samples in {host_s:.3f} s")
                if mode is not None:
                    # Frames against the 1 ms samples the controller stored between the clear and this
                    # read: the span on the controller's own clock.
                    want = (c.samples - c0.samples) * mc.MODE_TABLE[mode][1] / 1000.0
                    if not 0.99 * want - 2 <= c.frames <= 1.01 * want + 2:
                        failures.append(f"{name}: {c.frames} frames, {want:.0f} expected (1 % allowed)")
                elif c.frames:
                    failures.append(f"{name}: {c.frames} frames were sent with the display stopped")
                if problem:
                    failures.append(problem)
                row["not_met"] = " | ".join(failures[n_before:])
                write_summary()
                if problem:
                    raise SystemExit(problem)
                if control:
                    print(f"{name}: this run no longer controls the display; the remaining conditions are not run", flush=True)
                    break
        except BaseException:
            lost_control = True
            raise
        if raw:
            raw.close()
        print(f"wrote {out}" + (f" and {raw_path}" if a.raw else ""))
    finally:
        try:
            if before is not None:
                # Stop first, and restore the settings only once the display is known to be stopped:
                # 0x1B on a display that still runs changes its light (Triggered to Persistent).
                def attempt(what, op, args=b""):
                    try:
                        st, echo, payload, _ = t.command(op, args)
                        if echo != op:
                            # A late reply to an earlier command is not this command's answer.
                            st, payload = -2, f"reply to 0x{echo:02X}, not to 0x{op:02X}".encode()
                    except Exception as e:  # noqa: BLE001 - report it and go on
                        st, payload = -1, repr(e).encode()
                    if st != 0:
                        # Printed here: after an exception nothing below this block runs.
                        msg = f"cleanup: could not {what} (status {st}): {bytes(payload)[:60]!r}"
                        print("NOT MET:", msg, flush=True)
                        failures.append(msg)
                    return st, bytes(payload)

                stopped = False
                for _ in range(3):
                    attempt("stop the display", STOP_DISPLAY_CMD)      # status 1 = stopped, Analog Out did not answer
                    st, payload = attempt("read the mode after Stop", GET_OPERATING_MODE_CMD)
                    try:
                        stopped = st == 0 and not mc.parse_operating_mode(payload).display_running
                    except ValueError:
                        stopped = False
                    if stopped:
                        break
                if not stopped:
                    msg = "cleanup: the display could not be confirmed stopped; the settings were NOT restored"
                    print("NOT MET:", msg, "- THE DISPLAY MAY STILL BE ON", flush=True)
                    failures.append(msg)
                elif lost_control:
                    # Something else is using the controller: Stop was sent, and no setting is written.
                    msg = "cleanup: stopped; the settings were NOT restored (another tool changed them during the run)"
                    print("NOT MET:", msg, flush=True)
                    failures.append(msg)
                else:
                    st, _ = attempt("restore the operating mode", SET_OPERATING_MODE_CMD, bytes([before.selected]))
                    if st != 0:
                        # Refused (a display runs after all, or the link is gone): nothing more is
                        # sent, because 0x1B and 0x16 act on a running display.
                        msg = "cleanup: the operating mode was not restored; panel display mode and refresh rate were left alone"
                        print("NOT MET:", msg, flush=True)
                        failures.append(msg)
                    elif before.mode == mc.MODE_CUSTOM:
                        # A mode changed with 0x1B / 0x16 gets those values back.
                        attempt("restore the panel display mode", SET_PANEL_DISPLAY_MODE_CMD, bytes([before.panel_disp_mode]))
                        attempt("restore the refresh rate", SET_REFRESH_RATE_CMD, struct.pack("<H", before.refresh_hz))
        finally:
            t.close()
    for f in failures:
        if not f.startswith("cleanup:"):
            print("NOT MET:", f)
    print("all limits met" if not failures else f"{len(failures)} limits not met")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
