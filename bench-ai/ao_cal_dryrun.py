#!/usr/bin/env python3
"""Loopback calibration refusal check: sample two Analog Out levels on Analog In 1, then send
only commits that the firmware must REFUSE, and discard.

    ao_cal_dryrun.py PORT

Needs a BNC cable from Analog Out to Analog In 1, the display stopped (ALL_OFF) and Analog Out
in voltage mode. A correct firmware stores nothing. This is not a guarantee: if the firmware
wrongly accepts one of the commits, the stored calibration of Analog In 1 is replaced and
there is no command to write the old points back. The script prints the record before it
changes anything, stops at the first accepted commit and exits nonzero.

It refuses to start when the record is not the 34-byte version 2 record (older firmware gives
the sample actions another meaning and stores at once) or when a point is already held on
either channel (someone else's calibration in progress)."""
import os
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

SET_AO, SET_CAL, GET_CAL = 0xA0, 0xA6, 0xA7
CH = 1
HELD_MASK = 0x1E                       # flags bits 1..4: points held on channel 1 and 2
LEVELS = ((0, 500), (1, 4500))         # (action, mV): point A, point B
MIN_STEP_COUNTS = 600                  # 4 V is about 827 counts; less means no loopback


class Failed(Exception):
    pass


def command(t, op, data=b""):
    st, _, payload, _ = t.command(op, data)
    return st, bytes(payload)


def must(t, what, op, data=b""):
    st, p = command(t, op, data)
    if st != 0:
        raise Failed(f"{what}: status {st}, {p[:70]!r}")
    return p


def read_record(t):
    p = must(t, "read calibration record", GET_CAL)
    if len(p) != 34 or p[0] != 2:
        raise Failed(f"not a 34-byte version 2 record ({len(p)} bytes): nothing was changed")
    return p


def run(t):
    """Returns True when every check passed. Raises Failed before any change when the
    controller is not in a state this check may touch."""
    before = read_record(t)
    print("record before:", before.hex())
    if before[3] & HELD_MASK:
        raise Failed("a calibration point is already held: nothing was changed")
    ok = True
    try:
        means = []
        for action, mv in LEVELS:
            must(t, f"set Analog Out to {mv} mV", SET_AO, struct.pack("<H", mv))
            time.sleep(0.3)
            p = must(t, f"sample point {'AB'[action]}", SET_CAL,
                     bytes([CH, action]) + struct.pack("<h", mv))
            _, _, mean, sd, mn, mx, _ = struct.unpack("<BBHHHHH", p)
            means.append(mean / 16)
            print(f"point {'AB'[action]}: {mv} mV commanded at {mean / 16:.2f} counts "
                  f"(sd {sd / 16:.2f}, min {mn}, max {mx})")
        step = means[1] - means[0]
        good = step >= MIN_STEP_COUNTS
        ok &= good
        print(f"{'ok  ' if good else 'FAIL'} input followed the output: {step:.1f} counts for 4 V")

        now = struct.pack("<I", int(time.time()))
        for label, data, text in (
            ("commit, no method (method 1)", bytes([CH, 3]) + now, b"at least 8 V"),
            ("commit, method 1", bytes([CH, 3]) + now + b"\x01", b"at least 8 V"),
            ("commit, method 4", bytes([CH, 3]) + now + b"\x04", b"method must be"),
            ("commit, 2 extra bytes", bytes([CH, 3, 0, 0]), b"commit takes"),
        ):
            st, p = command(t, SET_CAL, data)
            if st == 0:
                print(f"FAIL {label}: ACCEPTED. The stored calibration may have changed.")
                return False
            good = text in p
            ok &= good
            print(f"{'ok  ' if good else 'FAIL'} {label}: status {st}, {p[:70]!r}")
        held = read_record(t)[3]
        good = (held >> 1) & 3 == 3
        ok &= good
        print(f"{'ok  ' if good else 'FAIL'} both points still held after the refusals")
    finally:
        # Each cleanup step is tried on its own; a failure of one must not skip the next.
        for what, op, data in (("discard held points", SET_CAL, bytes([CH, 4])),
                               ("set Analog Out to 0 mV", SET_AO, struct.pack("<H", 0))):
            try:
                must(t, what, op, data)
            except Exception as e:  # noqa: BLE001
                ok = False
                print(f"FAIL cleanup, {what}: {e}. Check the controller by hand.")
        try:
            after = read_record(t)
            same = after[4:] == before[4:] and (after[3] & HELD_MASK) == 0
            print("record after: ", after.hex())
        except Exception as e:  # noqa: BLE001
            same = False
            print(f"FAIL cleanup, read record: {e}")
        ok &= same
        print(f"{'ok  ' if same else 'FAIL'} calibration points as reported unchanged, nothing held")
    return ok


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    from tests.transport import SerialTransport
    t = SerialTransport(argv[1])
    t.open()
    try:
        return 0 if run(t) else 1
    except Failed as e:
        print("FAIL", e)
        return 1
    finally:
        t.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
