"""Metronome bench run: Analog In noise, late and skipped slots and conversions, per operating mode.

Request: debug/metronome-modes-bench-request-2026-12-21.md. Needs firmware with feature bit 15
(a non-blocking build of branch claude/fw-modes-range-54bd3d). THIS SCRIPT OPENS THE SERIAL PORT
and starts displays: run it only on the arena the bench session owns.

  pixi run python -u bench-10-10-v2/metronome_bench.py <port> --label 8k
  pixi run python -u bench-10-10-v2/metronome_bench.py <port> --label 12k --seconds 60 --range 4

For "stopped" and then for each operating mode (Standard, Dim, High brightness, 2P imaging) it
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
                            GET_CONTROLLER_INFO_CMD, GET_METRONOME_CMD, GET_OPERATING_MODE_CMD,
                            SET_METRONOME_CMD, SET_OPERATING_MODE_CMD, SET_PANEL_DISPLAY_MODE_CMD,
                            SET_REFRESH_RATE_CMD, STOP_DISPLAY_CMD, controller_features)
from tests.transport import SerialTransport  # noqa: E402

CONDITIONS = [("stopped", None), ("Standard", mc.MODE_STANDARD), ("Dim", mc.MODE_DIM),
              ("High brightness", mc.MODE_HIGH_BRIGHTNESS), ("2P imaging", mc.MODE_TWO_PHOTON)]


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
    ap.add_argument("--label", required=True, help="goes into the file name and every row, e.g. 8k or 12k")
    ap.add_argument("--seconds", type=float, default=30.0, help="record length per condition")
    ap.add_argument("--range", type=int, default=4, help="all-on range 0 (full) to 6 (1/64); default 4")
    ap.add_argument("--raw", action="store_true", help="also write every 1 ms sample")
    ap.add_argument("--out", help="CSV path (default bench-10-10-v2/logs/metronome_<label>_<time>.csv)")
    ap.add_argument("--sd-factor", type=float, default=1.5,
                    help="pass limit: SD with a display running <= this x SD stopped (default 1.5) ...")
    ap.add_argument("--sd-floor-mv", type=float, default=2.0, help="... or <= this many mV (default 2), whichever is larger")
    ap.add_argument("--held-max", type=float, default=0.01, help="pass limit: fraction of samples with a held input (default 0.01)")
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
    before = None      # set once this firmware is known to have the modes: only then is anything changed or stopped
    try:
        if not controller_features(cmd(t, GET_CONTROLLER_INFO_CMD)) & (1 << FEATURE_MODES_METRONOME):
            raise SystemExit("this firmware has no operating modes (feature bit 15); nothing was changed")
        before = mc.parse_operating_mode(cmd(t, GET_OPERATING_MODE_CMD))
        cmd(t, STOP_DISPLAY_CMD)
        print(f"metronome {before.metronome_hz} Hz, {before.pairs} panel pairs, all-on range {a.range}, {a.seconds:g} s per condition")
        raw = open(raw_path, "w", newline="") if a.raw else None
        raw_w = csv.writer(raw) if raw else None
        if raw_w:
            raw_w.writerow(["label", "condition", "sample_no", "ai1_mv", "ai2_mv", "supply_ma", "flags"])
        sd_stopped = {}
        for name, mode in CONDITIONS:
            if mode is not None:
                cmd(t, SET_OPERATING_MODE_CMD, bytes([mode]), f"select {name}")
                cmd(t, ALL_ON_CMD, bytes([a.range]), "all-on")
                time.sleep(0.5)
            c0 = mc.parse_metronome(cmd(t, SET_METRONOME_CMD, bytes([1])))
            h0 = time.monotonic()
            samples, numbers, lost = record(t, a.seconds)
            c = mc.parse_metronome(cmd(t, GET_METRONOME_CMD))
            host_s = time.monotonic() - h0
            cmd(t, STOP_DISPLAY_CMD)
            s = mc.summarize_samples(samples)
            held_either = (sum(1 for x in samples if x.flags & (mc.SAMPLE_HELD_1 | mc.SAMPLE_HELD_2)) / len(samples)
                           if samples else 1.0)
            row = {"label": a.label, "condition": name, "metronome_hz": c.metronome_hz, "ticks_per_frame": c.ticks_per_frame,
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
                   "last_frame_us": c.last_frame_us}
            rows.append(row)
            # The summary is rewritten after every condition, so a run that dies keeps what it has.
            with open(out, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
            if raw_w:
                for no, smp in zip(numbers, samples):
                    raw_w.writerow([a.label, name, no, smp.ai1_mv, smp.ai2_mv, smp.supply_ma, smp.flags])
                raw.flush()
            print(f"{name:16s} AI1 {s['ai1']['mean']:8.1f} mV sd {s['ai1']['sd']:6.2f} pp {s['ai1']['pp']:6.0f} | "
                  f"AI2 {s['ai2']['mean']:8.1f} mV sd {s['ai2']['sd']:6.2f} pp {s['ai2']['pp']:6.0f} | "
                  f"supply {s['supply']['mean']:6.0f} mA | frames {c.frames} late {c.late_slots} skipped {c.skipped_slots} | "
                  f"conv {c.conversions} skipped {c.conv_skipped} missed {c.conv_missed} held {s['ai1']['held']:.3%} | "
                  f"tick isr max {c.isr_max_us} us, frame {c.last_frame_us} us")
            # Pass limits (the request, section "What passes"). No evidence is a failure, not a pass.
            if len(samples) < 0.98 * a.seconds * 1000:
                failures.append(f"{name}: only {len(samples)} samples in {a.seconds:g} s (1000 a second expected)")
            if held_either > a.held_max:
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
            isr_limit = 40 if c.metronome_hz <= 8000 else 30
            if c.isr_max_us >= isr_limit:
                failures.append(f"{name}: longest tick interrupt {c.isr_max_us} us (limit {isr_limit} us)")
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
        if raw:
            raw.close()
        print(f"wrote {out}" + (f" and {raw_path}" if a.raw else ""))
    finally:
        try:
            if before is not None:
                # Stop, then the mode as found; a mode changed with 0x1B / 0x16 gets those values back.
                steps = [("stop the display", STOP_DISPLAY_CMD, b""),
                         ("restore the operating mode", SET_OPERATING_MODE_CMD, bytes([before.selected]))]
                if before.mode == mc.MODE_CUSTOM:
                    steps += [("restore the panel display mode", SET_PANEL_DISPLAY_MODE_CMD, bytes([before.panel_disp_mode])),
                              ("restore the refresh rate", SET_REFRESH_RATE_CMD, struct.pack("<H", before.refresh_hz))]
                for what, op, args in steps:
                    try:
                        st, echo, payload, _ = t.command(op, args)
                        if echo != op:
                            # A late reply to an earlier command is not this command's answer.
                            st, payload = -2, f"reply to 0x{echo:02X}, not to 0x{op:02X}".encode()
                    except Exception as e:  # noqa: BLE001 - report it and go on with the other steps
                        st, payload = -1, repr(e).encode()
                    if st != 0:
                        # Printed here: after an exception nothing below this block runs.
                        msg = f"cleanup: could not {what} (status {st}): {bytes(payload)[:60]!r}"
                        print("NOT MET:", msg, "- THE DISPLAY MAY STILL BE ON" if op == STOP_DISPLAY_CMD else "", flush=True)
                        failures.append(msg)
        finally:
            t.close()
    for f in failures:
        if not f.startswith("cleanup:"):
            print("NOT MET:", f)
    print("all limits met" if not failures else f"{len(failures)} limits not met")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
