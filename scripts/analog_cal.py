#!/usr/bin/env python3
"""Analog-input calibration tool (docs/analog-calibration.md).

  analog_cal.py PORT status
  analog_cal.py PORT read [N]                 mean / sd of N reads of 0xA4 (mV) and 0xA5 (counts)
  analog_cal.py PORT sample CH A|B MV         sample a point; MV = the meter reading in millivolts
  analog_cal.py PORT commit CH [--method N]   check the pair and store it. N: 1 driven points (default),
                                              2 Analog Out loopback with a meter reading,
                                              3 Analog Out loopback, commanded values (approximate)
                                              Add --replace to overwrite a stored driven-points
                                              calibration with method 2 or 3 (there is no undo).
  analog_cal.py PORT discard CH
  analog_cal.py PORT verify CH MV [--log F]   compare the calibrated reading with the meter reading
  analog_cal.py PORT deadband CH MV
  analog_cal.py PORT clear CH

The display must be stopped. Points are held in RAM until commit.
"""
import json
import os
import statistics as st
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport  # noqa: E402
from tests.commands import controller_features  # noqa: E402

GET_AIN, GET_RAW, SET_CAL, GET_CAL, GET_FW = 0xA4, 0xA5, 0xA6, 0xA7, 0xCB
A_SAMPLE_A, A_SAMPLE_B, A_DEADBAND, A_COMMIT, A_DISCARD, A_CLEAR = 0, 1, 2, 3, 4, 0xFF
GET_INFO, FEATURE_SHORT_SPAN = 0xC2, 7
METHODS = {1: "driven points", 2: "Analog Out loopback, meter reading",
           3: "Analog Out loopback, commanded values (approximate)"}


def parse_record(p):
    rec = {"version": p[0], "adc_bits": p[1], "source": p[2], "flags": p[3], "ch": []}
    for i in range(2):
        v, ra, ma, rb, mb, db, t = struct.unpack("<BHhHhHI", bytes(p[4 + 15 * i:19 + 15 * i]))
        rec["ch"].append({"valid": v, "raw_a": ra / 16, "mv_a": ma, "raw_b": rb / 16, "mv_b": mb,
                          "deadband_mv": db, "unix_time": t})
    return rec


CH2_REPEAT = 0x40   # 0xA7 flags bit 6: the Analog In 2 points in force are of the other converter


def repeat_calibration(rec, ch):
    """True when the record marks channel `ch` (1 or 2) for a repeat of its calibration."""
    return ch == 2 and bool(rec["flags"] & CH2_REPEAT)


REPEAT_TEXT = ("Analog In 2: the points in force were taken on the other converter "
               "than this firmware samples it with: REPEAT ITS CALIBRATION")


def show(rec):
    print(f"record v{rec['version']}, {rec['adc_bits']}-bit, source {'EEPROM' if rec['source'] else 'none'}, "
          f"SD copy {'written' if rec['flags'] & 1 else 'not written'}"
          f"{'   WARNING: only one good EEPROM copy' if rec['flags'] & 0x20 else ''}")
    if repeat_calibration(rec, 2):
        print("  " + REPEAT_TEXT)
    for i, c in enumerate(rec["ch"]):
        held = (rec["flags"] >> (1 + 2 * i)) & 3
        how = f"CALIBRATED ({METHODS.get(c['valid'], 'method %d' % c['valid'])})" if c["valid"] else "not calibrated"
        line = f"  Analog In {i + 1}: {how}, deadband {c['deadband_mv']} mV"
        if c["valid"]:
            gain = (c["mv_b"] - c["mv_a"]) / (c["raw_b"] - c["raw_a"])
            line += (f", A = {c['mv_a']} mV at {c['raw_a']:.2f} counts, B = {c['mv_b']} mV at {c['raw_b']:.2f} counts, "
                     f"{gain:.4f} mV/count, {time.strftime('%Y-%m-%d %H:%M', time.localtime(c['unix_time'])) if c['unix_time'] else 'no date'}")
        if held:
            line += f"; held in RAM: {'A' if held & 1 else ''}{'B' if held & 2 else ''}"
        print(line)


def cmd(t, op, data=b""):
    status, _, payload, _ = t.command(op, data)
    if status != 0:
        sys.exit(f"refused (status {status}): {bytes(payload).decode(errors='replace')}")
    return bytes(payload)


def read_stats(t, n):
    mv, raw, flags, cal_all = [], [], 0, 0xFF
    for _ in range(n):
        a = cmd(t, GET_AIN)
        mv.append(struct.unpack_from("<hh", a))
        flags |= a[4] if len(a) > 4 else 0
        cal_all &= a[4] if len(a) > 4 else 0   # calibrated only if every read says so
        raw.append(struct.unpack("<HH", cmd(t, GET_RAW)))
    out = []
    for ch in (0, 1):
        m = [x[ch] for x in mv]
        r = [x[ch] for x in raw]
        out.append({"mv": st.mean(m), "mv_sd": st.pstdev(m), "raw": st.mean(r), "raw_sd": st.pstdev(r),
                    "calibrated": bool(cal_all & (1 << ch)), "over_range": bool(flags & (8 << ch))})
    return out


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    port, verb, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    log = None
    if "--log" in args:
        i = args.index("--log")
        log = args[i + 1]
        del args[i:i + 2]
    replace = "--replace" in args
    if replace:
        args.remove("--replace")
    method = 1
    if "--method" in args:
        i = args.index("--method")
        if i + 1 >= len(args) or args[i + 1] not in ("1", "2", "3"):
            sys.exit("--method must be 1, 2 or 3")
        method = int(args[i + 1])
        del args[i:i + 2]
    needs_ch = verb in ("sample", "commit", "discard", "clear", "deadband", "verify")
    if needs_ch and (not args or args[0] not in ("1", "2")):
        sys.exit("CH must be 1 or 2")
    if verb == "sample" and (len(args) < 3 or args[1].upper() not in ("A", "B")):
        sys.exit("usage: sample CH A|B MV")
    if verb in ("verify", "deadband") and len(args) < 2:
        sys.exit(f"usage: {verb} CH MV")
    t = SerialTransport(port)
    t.open()
    try:
        fw = cmd(t, GET_FW)[4:12].decode(errors="replace")
        if verb in ("sample", "commit", "discard", "clear", "deadband"):
            # Older firmware gives these actions other meanings and stores at
            # once: never send one before the record says protocol version 2.
            rec0 = cmd(t, GET_CAL)
            if len(rec0) != 34 or rec0[0] != 2:
                sys.exit(f"firmware {fw} does not speak calibration record version 2; nothing sent")
        if verb == "status":
            print("firmware", fw)
            show(parse_record(cmd(t, GET_CAL)))
        elif verb == "read":
            for i, s in enumerate(read_stats(t, int(args[0]) if args else 200)):
                print(f"Analog In {i + 1}: {s['mv']:9.1f} mV (sd {s['mv_sd']:.1f})  {s['raw']:8.2f} counts (sd {s['raw_sd']:.2f})"
                      f"  {'calibrated' if s['calibrated'] else 'uncalibrated'}{'  OVER RANGE' if s['over_range'] else ''}")
        elif verb == "sample":
            ch, pt, mv = int(args[0]), args[1].upper(), int(round(float(args[2])))
            p = cmd(t, SET_CAL, bytes([ch, A_SAMPLE_B if pt == "B" else A_SAMPLE_A]) + struct.pack("<h", mv))
            _, _, mean, sd, mn, mx, n = struct.unpack("<BBHHHHH", p)
            print(f"Analog In {ch} point {pt}: {mv} mV at {mean / 16:.2f} counts (sd {sd / 16:.2f}, min {mn}, max {mx}, n {n}); held in RAM")
        elif verb == "commit":
            ch = int(args[0])
            frame = bytes([ch, A_COMMIT]) + struct.pack("<I", int(time.time()))
            if method != 1:
                # Firmware without the feature bit ignores the method byte and
                # would judge (and label) the pair as driven points.
                if not controller_features(cmd(t, GET_INFO)) & (1 << FEATURE_SHORT_SPAN):
                    sys.exit(f"firmware {fw} has no short-span calibration (feature bit 7); nothing sent")
                if parse_record(rec0)["ch"][ch - 1]["valid"] == 1 and not replace:
                    sys.exit(f"Analog In {ch} holds a driven-points calibration; method {method} would replace it "
                             "with a less exact one and there is no undo. Note the record (status) and add "
                             "--replace to go ahead; nothing sent")
                frame += bytes([method])
            show(parse_record(cmd(t, SET_CAL, frame)))
        elif verb in ("discard", "clear"):
            show(parse_record(cmd(t, SET_CAL, bytes([int(args[0]), A_DISCARD if verb == "discard" else A_CLEAR]))))
        elif verb == "deadband":
            show(parse_record(cmd(t, SET_CAL, bytes([int(args[0]), A_DEADBAND]) + struct.pack("<H", int(args[1])))))
        elif verb == "verify":
            ch, applied = int(args[0]), float(args[1])
            rec = parse_record(cmd(t, GET_CAL))
            how = rec["ch"][ch - 1]["valid"]
            n_reads = 300
            s = read_stats(t, n_reads)[ch - 1]
            residual = s["mv"] - applied
            # Limits of docs/analog-calibration.md section 5: 10 mV at 0 V (ground cap), 20 mV at a driven point.
            limit = 10.0 if applied == 0 else 20.0
            row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "firmware": fw, "ch": ch, "applied_mv": applied,
                   "read_mv": round(s["mv"], 1), "residual_mv": round(residual, 1), "sd_mv": round(s["mv_sd"], 1),
                   "raw": round(s["raw"], 2), "calibrated": s["calibrated"], "over_range": s["over_range"], "n": n_reads}
            row["limit_mv"] = limit
            row["method"] = how
            # A residual within the limits does not take the mark away: the log says both.
            row["repeat_calibration"] = repeat_calibration(rec, ch)
            if row["repeat_calibration"]:
                print("note: " + REPEAT_TEXT)
            if how == 3:
                print("note: this channel holds an approximate calibration (Analog Out, commanded values); "
                      "expect about 2 % of reading, so the limits below are for a board record, not for it")
            row["pass"] = bool(s["calibrated"] and not s["over_range"] and abs(residual) <= limit)
            print(f"Analog In {ch}: applied {applied:.0f} mV, read {row['read_mv']} mV, residual {row['residual_mv']:+.1f} mV, "
                  f"sd {row['sd_mv']} mV{'' if s['calibrated'] else '  (UNCALIBRATED)'}{'  OVER RANGE' if s['over_range'] else ''}")
            if log:
                with open(log, "a") as f:
                    f.write(json.dumps(row) + "\n")
            if not row["pass"]:
                sys.exit(f"FAIL: uncalibrated, over range, or residual beyond {limit:.0f} mV")
        else:
            sys.exit(__doc__)
    finally:
        t.close()


if __name__ == "__main__":
    main()
