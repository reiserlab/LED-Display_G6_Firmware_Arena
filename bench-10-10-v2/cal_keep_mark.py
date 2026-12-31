"""Bench test of "Analog In 2 calibration from the other converter: kept and marked" (0xA7 flags
bit 6). Analog Out must be on a tee to Analog In 1 and Analog In 2. The display must be stopped.

    pixi run python -u bench-10-10-v2/cal_keep_mark.py <port> [--replace-real] <step> [<step> ...]

THIS SCRIPT OPENS THE SERIAL PORT AND WRITES THE CALIBRATION RECORD (EEPROM and SD mirror).
The calibration it stores is the approximate kind (method 3: Analog Out's commanded values), good
for this test only. Run `clear` at the end: the board is then not calibrated, as before.
A board that holds a real calibration (driven points or a meter reading, methods 1 and 2) is not
touched: every step that writes points or clears them is refused unless --replace-real is given,
because there is no undo. Note the record (`status`) before you add it.

Steps (each prints the record and what it checked; any number, in order):
  status          print the record
  calibrate       both inputs: points at Analog Out 500 and 4500 mV, commit with method 3
  calibrate1      Analog In 1 only        calibrate2      Analog In 2 only
  expect-marked   both inputs calibrated AND flags bit 6 set
  expect-clean    flags bit 6 clear
  expect-ch2-gone Analog In 2 not calibrated, bit 6 clear, Analog In 1 calibrated
  deadband        Analog In 2 deadband to another value and back; Analog In 1 the same: the
                  points and bit 6 must stay as they were
  levels          Analog Out 500..4500 mV: the calibrated readings of both inputs (0xA4, mean of
                  200) and their difference; prints, checks only that both read as calibrated
  clear2          clear Analog In 2       clear           clear both inputs
  reset           SYSTEM_RESET (0x01), wait for the controller, print the record

The typical run (flashes in between are done by hand):
  on firmware that reads Analog In 2 on ADC1 (68d20be):   calibrate status
  on the firmware under test:   expect-marked levels deadband expect-marked reset expect-marked
                                calibrate1 expect-marked calibrate2 expect-clean levels
  then again from the old firmware:   calibrate   and on the new one:   expect-marked clear2
                                expect-ch2-gone reset expect-ch2-gone clear status
Exit status: 0 every check passed, 1 a check failed, 2 a command was refused.
"""
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "scripts")
import analog_cal as ac  # noqa: E402
from tests.test_health import HEALTH_FMT, HEALTH_LEN, Health  # noqa: E402
from tests.transport import SerialTransport, build_frame  # noqa: E402

SET_AO, STOP, GET_HEALTH, RESET = 0xA0, 0x30, 0xCA, 0x01
LOW_MV, HIGH_MV = 500, 4500
METHOD = 3
CHANNELS = {"calibrate": (1, 2), "calibrate1": (1,), "calibrate2": (2,)}
WRITES_POINTS = {"calibrate", "calibrate1", "calibrate2", "clear2", "clear"}
STEPS = WRITES_POINTS | {"status", "expect-marked", "expect-clean", "expect-ch2-gone", "deadband", "levels", "reset"}
REAL_METHODS = (1, 2)      # driven points, Analog Out loopback with a meter reading
PENDING = 0x1E             # 0xA7 flags: a point A or B of an input is held, not committed
fails = []


def real_calibration(rec):
    """The inputs (1, 2) whose calibration in force was made with a real reference."""
    return [i + 1 for i, c in enumerate(rec["ch"]) if c["valid"] in REAL_METHODS]


def refusal(steps, rec, replace_real):
    """Why this run may not start, or None. `rec` is the record on the board now."""
    unknown = [s for s in steps if s not in STEPS]
    if unknown:
        return "unknown step: " + ", ".join(unknown)
    real = real_calibration(rec)
    writes = [s for s in steps if s in WRITES_POINTS]
    if real and writes and not replace_real:
        return (f"Analog In {' and '.join(map(str, real))} holds a real calibration (method 1 or 2); "
                f"{', '.join(writes)} would replace or clear it and there is no undo. Nothing sent.")
    if rec.get("flags", 0) & PENDING and writes and not replace_real:
        return ("calibration points are held and not committed (somebody is in the middle of a calibration); "
                f"{', '.join(writes)} would discard them. Nothing sent.")
    return None


def uptime_s(t):
    h = cmd(t, GET_HEALTH)
    if len(h) != HEALTH_LEN:
        print(f"health record is {len(h)} B, expected {HEALTH_LEN}")
        sys.exit(2)
    return Health._make(struct.unpack(HEALTH_FMT, h)).uptime_ms / 1000.0


def check(name, ok, detail=""):
    print(f"  {'pass' if ok else 'FAIL'}  {name}{': ' + detail if detail else ''}", flush=True)
    if not ok:
        fails.append(name)


IN_CONTROL = [False]       # True once the run is allowed to start: before that, reads only


def cmd(t, op, data=b"", timeout=3.0):
    st, echo, p, _ = t.command(op, data, timeout=timeout)
    if st != 0 or echo != op:
        print(f"REFUSED 0x{op:02X} {data.hex()}: " + (f"the reply is to 0x{echo:02X}" if echo != op else f"{bytes(p)[:80]!r}"))
        if IN_CONTROL[0]:
            t.command(STOP)
        sys.exit(2)
    return bytes(p)


def record(t, show=True):
    p = cmd(t, ac.GET_CAL)
    # Older firmware gives the 0xA6 actions other meanings and stores at once: nothing is sent to
    # a controller whose record is not version 2 (scripts/analog_cal.py has the same guard).
    if len(p) != 34 or p[0] != 2:
        print(f"calibration record: {len(p)} B, version {p[0] if p else '?'}; this tool needs 34 B, version 2")
        sys.exit(2)
    rec = ac.parse_record(p)
    if show:
        ac.show(rec)
    return rec


def ao(t, mv):
    cmd(t, SET_AO, struct.pack("<H", mv))
    time.sleep(0.3)


def calibrate(t, channels):
    # Firmware without the feature bit ignores the method byte and would store the pair as driven points.
    if not ac.controller_features(cmd(t, ac.GET_INFO)) & (1 << ac.FEATURE_SHORT_SPAN):
        print("this firmware has no short-span calibration (feature bit 7): nothing stored")
        sys.exit(2)
    for ch in channels:
        cmd(t, ac.SET_CAL, bytes([ch, ac.A_DISCARD]))
    for pt, mv in ((ac.A_SAMPLE_A, LOW_MV), (ac.A_SAMPLE_B, HIGH_MV)):
        ao(t, mv)
        for ch in channels:
            p = cmd(t, ac.SET_CAL, bytes([ch, pt]) + struct.pack("<h", mv))
            _, _, mean, sd, mn, mx, n = struct.unpack("<BBHHHHH", p)
            print(f"  Analog In {ch} point {'AB'[pt]}: {mv} mV at {mean / 16:.2f} counts (sd {sd / 16:.2f}, n {n})")
    ao(t, 0)
    for ch in channels:
        cmd(t, ac.SET_CAL, bytes([ch, ac.A_COMMIT]) + struct.pack("<I", int(time.time())) + bytes([METHOD]))
    return record(t)


def points(rec):
    return [{k: v for k, v in c.items() if k != "deadband_mv"} for c in rec["ch"]]


def main():
    args = [a for a in sys.argv[1:] if a != "--replace-real"]
    replace_real = "--replace-real" in sys.argv[1:]
    if len(args) < 2:
        sys.exit(__doc__)
    port, steps = args[0], args[1:]
    why = refusal(steps, {"ch": []}, True)          # the step names, before the port is opened
    if why:
        sys.exit(why)
    t = SerialTransport(port)
    t.open()
    in_control = False                     # nothing but reads until the run is allowed to start
    try:
        fw = cmd(t, ac.GET_FW)[4:12].decode(errors="replace")
        print(f"firmware {fw}, {time.strftime('%Y-%m-%d %H:%M:%S')}")
        why = refusal(steps, record(t, show=False), replace_real)
        if why:
            print(why)
            return 2
        in_control = IN_CONTROL[0] = True
        cmd(t, STOP)
        for step in steps:
            print(f"== {step}", flush=True)
            if step == "status":
                record(t)
            elif step in ("calibrate", "calibrate1", "calibrate2"):
                rec = calibrate(t, CHANNELS[step])
                for ch in CHANNELS[step]:
                    check(f"Analog In {ch} is calibrated (method {METHOD})", rec["ch"][ch - 1]["valid"] == METHOD)
            elif step == "expect-marked":
                rec = record(t)
                check("both inputs calibrated", all(c["valid"] for c in rec["ch"]))
                check("flags bit 6 set: repeat the calibration of Analog In 2", bool(rec["flags"] & 0x40), f"flags 0x{rec['flags']:02X}")
                a = cmd(t, ac.GET_AIN)
                check("0xA4 says both inputs calibrated", a[4] & 3 == 3, f"flags 0x{a[4]:02X}")
            elif step == "expect-clean":
                rec = record(t)
                check("flags bit 6 clear", not rec["flags"] & 0x40, f"flags 0x{rec['flags']:02X}")
            elif step == "expect-ch2-gone":
                rec = record(t)
                check("Analog In 1 calibrated, Analog In 2 not", rec["ch"][0]["valid"] and not rec["ch"][1]["valid"])
                check("flags bit 6 clear", not rec["flags"] & 0x40, f"flags 0x{rec['flags']:02X}")
            elif step == "deadband":
                rec0 = record(t, show=False)
                for ch in (2, 1):
                    old = rec0["ch"][ch - 1]["deadband_mv"]
                    new = old + 7 if old + 7 <= 2000 else old - 7      # the firmware takes 0 to 2000 mV
                    try:
                        r1 = ac.parse_record(cmd(t, ac.SET_CAL, bytes([ch, ac.A_DEADBAND]) + struct.pack("<H", new)))
                        check(f"Analog In {ch} deadband stored", r1["ch"][ch - 1]["deadband_mv"] == new and r1["source"] == 1)
                        check("  points and bit 6 as before", points(r1) == points(rec0) and r1["flags"] & 0x40 == rec0["flags"] & 0x40)
                    finally:               # the old deadband goes back whatever happened in between
                        r2 = ac.parse_record(cmd(t, ac.SET_CAL, bytes([ch, ac.A_DEADBAND]) + struct.pack("<H", old)))
                    check("  put back; points and bit 6 as before",
                          r2["ch"] == rec0["ch"] and r2["flags"] & 0x40 == rec0["flags"] & 0x40)
            elif step == "levels":
                print("  Analog Out mV   Analog In 1   Analog In 2   2 minus 1 (mV, mean of 200 reads; sd)")
                for mv in (500, 1500, 2500, 3500, 4500):
                    ao(t, mv)
                    s = ac.read_stats(t, 200)
                    print(f"  {mv:13d}   {s[0]['mv']:11.1f}   {s[1]['mv']:11.1f}   {s[1]['mv'] - s[0]['mv']:+7.1f}   "
                          f"(sd {s[0]['mv_sd']:.1f} / {s[1]['mv_sd']:.1f}; counts {s[0]['raw']:.1f} / {s[1]['raw']:.1f})")
                    check(f"  both read as calibrated at {mv} mV", s[0]["calibrated"] and s[1]["calibrated"])
                ao(t, 0)
            elif step in ("clear2", "clear"):
                for ch in ((2,) if step == "clear2" else (2, 1)):
                    cmd(t, ac.SET_CAL, bytes([ch, ac.A_CLEAR]))
                rec = record(t)
                check("cleared", not rec["ch"][1]["valid"] and (step == "clear2" or not rec["ch"][0]["valid"]))
            elif step == "reset":
                up0 = uptime_s(t)
                t._send(build_frame(RESET))
                t.close()
                time.sleep(6.0)
                for _ in range(20):
                    try:
                        t = SerialTransport(port)
                        t.open()
                        cmd(t, GET_HEALTH)
                        break
                    except Exception:      # noqa: BLE001 (the port is not back yet)
                        time.sleep(1.0)
                else:
                    print("the controller did not come back after the reset")
                    sys.exit(2)
                up1 = uptime_s(t)
                fw1 = cmd(t, ac.GET_FW)[4:12].decode(errors="replace")
                check("the same firmware answers after the reset", fw1 == fw, f"{fw} before, {fw1} after")
                check("the controller restarted", up1 < min(up0, 40.0), f"uptime {up0:.1f} s before, {up1:.1f} s after")
                record(t)
        cmd(t, STOP)
    finally:
        if in_control:
            try:                           # Analog Out to 0 and Stop, whatever ended the run
                t.command(SET_AO, struct.pack("<H", 0))
                t.command(STOP)
            except Exception:              # noqa: BLE001 (the port is gone: nothing more to send)
                pass
        t.close()
    print("ALL PASS" if not fails else f"FAILED: {', '.join(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
