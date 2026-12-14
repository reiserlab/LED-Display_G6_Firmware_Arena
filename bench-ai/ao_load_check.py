#!/usr/bin/env python3
"""Does Analog Out hold its voltage with Analog In connected to it? (bench check, no tee)

  ao_load_check.py PORT status        firmware, calibration state, Analog Out register
  ao_load_check.py PORT set MV        set Analog Out (0..5000 mV); for the meter reading
  ao_load_check.py PORT read [N]      mean of N reads of Analog In 1 and 2 (calibrated mV)
  ao_load_check.py PORT loop          with a cable Analog Out -> Analog In 1: 500 and 4500 mV,
                                      read the input at each, then set Analog Out to 0

Changes only the Analog Out level. The display must be the owner's to leave alone: nothing
here starts or stops it.
"""
import os
import statistics as st
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport  # noqa: E402

SET_AO, GET_AO, GET_AIN, GET_RAW, GET_CAL, GET_FW = 0xA0, 0xA1, 0xA4, 0xA5, 0xA7, 0xCB


def cmd(t, op, data=b""):
    status, _, payload, _ = t.command(op, data)
    if status != 0:
        sys.exit(f"0x{op:02X} refused (status {status}): {bytes(payload).decode(errors='replace')}")
    return bytes(payload)


def read(t, n):
    mv = [[], []]
    raw = [[], []]
    flags = 0
    for _ in range(n):
        a, b, f = struct.unpack("<hhB", cmd(t, GET_AIN))
        r1, r2 = struct.unpack("<HH", cmd(t, GET_RAW))
        mv[0].append(a); mv[1].append(b); raw[0].append(r1); raw[1].append(r2)
        flags |= f
    for i in range(2):
        print(f"  Analog In {i + 1}: {st.mean(mv[i]):8.1f} mV (sd {st.pstdev(mv[i]):.1f})  "
              f"{st.mean(raw[i]):8.2f} counts  "
              f"{'calibrated' if flags & (1 << i) else 'UNCALIBRATED'}"
              f"{'  OVER RANGE' if flags & (0x08 << i) else ''}")
    return st.mean(mv[0])


def set_ao(t, mv):
    cmd(t, SET_AO, struct.pack("<H", mv))
    time.sleep(0.3)
    print(f"Analog Out set to {mv} mV (register reads {struct.unpack('<H', cmd(t, GET_AO)[:2])[0]} mV)")


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    port, verb, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    t = SerialTransport(port)
    t.open()
    try:
        if verb == "status":
            fw = cmd(t, GET_FW)
            print("firmware", fw[4:12].decode(errors="replace"), fw[22:46].decode(errors="replace").strip("\x00"))
            rec = cmd(t, GET_CAL)
            print("calibration valid bytes: ch1", rec[4], "ch2", rec[19])
            print("Analog Out register:", struct.unpack("<H", cmd(t, GET_AO)[:2])[0], "mV")
            read(t, 100)
        elif verb == "set":
            set_ao(t, int(args[0]))
        elif verb == "read":
            read(t, int(args[0]) if args else 300)
        elif verb == "loop":
            try:
                for mv in (500, 4500):
                    set_ao(t, mv)
                    read(t, 300)
            finally:
                set_ao(t, 0)
        else:
            sys.exit(__doc__)
    finally:
        t.close()


if __name__ == "__main__":
    main()
