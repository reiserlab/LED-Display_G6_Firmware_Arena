#!/opt/homebrew/bin/python3.14
"""dir_pin_boot_capture -- record the DIO direction pins through a controller reset (PR 67 check).

AD3 DIO 0/1/2 on Teensy D36 / D34 / D40, AD3 GND on Teensy GND. The AD3's internal pull-ups are
turned on for those three inputs, so a floating pin reads 1 and a pin the firmware drives LOW
reads 0. Records the three inputs at 5 kHz for about 6.5 s, sends SYSTEM_RESET (0x01) over USB
serial 0.5 s into the record, and reports when each pin changes relative to the reset command.

    dir_pin_boot_capture.py --label main --port /dev/cu.usbmodem216055601
    dir_pin_boot_capture.py --static          # only read the three pins once (wiring check)
    dir_pin_boot_capture.py --label main-powerup --no-reset   # you replug USB during the record
"""
import argparse, ctypes, sys, time
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
PINS = {0: "D36 (DIO1 DIR)", 1: "D34 (DIO2 DIR)", 2: "D40 (DIO3/4 DIR)"}
MASK = 0b111
RATE = 5000.0


def open_ad3():
    dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf")
    n = ctypes.c_int()
    dwf.FDwfEnum(ctypes.c_int(0), ctypes.byref(n))
    if n.value == 0:
        sys.exit("no AD3 found")
    h = ctypes.c_int()
    dwf.FDwfDeviceConfigOpen(ctypes.c_int(0), ctypes.c_int(0), ctypes.byref(h))
    if h.value == 0:
        e = ctypes.create_string_buffer(512)
        dwf.FDwfGetLastErrorMsg(e)
        sys.exit("AD3 open failed: " + e.value.decode())
    # all DIO as inputs; pull-ups on DIO 0..2, no pull-downs there
    dwf.FDwfDigitalIOOutputEnableSet(h, ctypes.c_uint(0))
    rc = dwf.FDwfDigitalIOPullSet(h, ctypes.c_uint(MASK), ctypes.c_uint(0))
    dwf.FDwfDigitalIOConfigure(h)
    up, dn = ctypes.c_uint(), ctypes.c_uint()
    dwf.FDwfDigitalIOPullGet(h, ctypes.byref(up), ctypes.byref(dn))
    print(f"pull set rc={rc}  pull-up mask=0b{up.value & 0xFFFF:016b}  pull-down mask=0b{dn.value & 0xFFFF:016b}")
    return dwf, h


def read_static(dwf, h):
    v = ctypes.c_uint()
    dwf.FDwfDigitalIOStatus(h)
    dwf.FDwfDigitalIOInputStatus(h, ctypes.byref(v))
    return v.value


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="capture")
    ap.add_argument("--port")
    ap.add_argument("--static", action="store_true")
    ap.add_argument("--no-reset", action="store_true", help="do not send SYSTEM_RESET (replug USB by hand)")
    ap.add_argument("--out-dir", default=".")
    a = ap.parse_args()

    dwf, h = open_ad3()
    time.sleep(0.2)
    v = read_static(dwf, h)
    print("static read:", {PINS[b]: (v >> b) & 1 for b in PINS})
    if a.static:
        dwf.FDwfDeviceClose(h)
        return

    hz = ctypes.c_double()
    dwf.FDwfDigitalInInternalClockInfo(h, ctypes.byref(hz))
    nmax = ctypes.c_int()
    dwf.FDwfDigitalInBufferSizeInfo(h, ctypes.byref(nmax))
    n = nmax.value
    dwf.FDwfDigitalInAcquisitionModeSet(h, ctypes.c_int(0))            # single
    dwf.FDwfDigitalInDividerSet(h, ctypes.c_uint(int(hz.value / RATE)))
    dwf.FDwfDigitalInSampleFormatSet(h, ctypes.c_int(16))
    dwf.FDwfDigitalInBufferSizeSet(h, ctypes.c_int(n))
    dwf.FDwfDigitalInTriggerSourceSet(h, ctypes.c_byte(0))             # none: start at once
    print(f"record: {n} samples at {RATE:.0f} Hz = {n / RATE:.2f} s")

    ser = None
    if not a.no_reset:
        import serial
        from transport import build_frame
        ser = serial.Serial(a.port, 115200, timeout=0.2)
        time.sleep(0.3)
        frame = build_frame(0x01, b"")

    dwf.FDwfDigitalInConfigure(h, ctypes.c_int(1), ctypes.c_int(1))
    t0 = time.monotonic()
    t_reset = None
    if ser:
        time.sleep(0.5)
        ser.write(frame)
        ser.flush()
        t_reset = time.monotonic() - t0
        print(f"SYSTEM_RESET sent at t = {t_reset:.3f} s into the record")
    else:
        print("recording now: replug the Teensy USB cable (unplug, 1 s, plug)")
    sts = ctypes.c_byte()
    while True:
        dwf.FDwfDigitalInStatus(h, ctypes.c_int(1), ctypes.byref(sts))
        if sts.value == 2:
            break
        time.sleep(0.02)
    buf = (ctypes.c_uint16 * n)()
    dwf.FDwfDigitalInStatusData(h, buf, ctypes.c_int(2 * n))
    d = np.frombuffer(buf, dtype=np.uint16).copy()
    dwf.FDwfDeviceClose(h)
    if ser:
        try:
            ser.close()
        except Exception:
            pass

    t = np.arange(n) / RATE
    out = Path(a.out_dir) / f"dir_pins_{a.label}_{time.strftime('%Y%m%d-%H%M%S')}.npz"
    np.savez_compressed(out, t=t, d=d, rate=RATE, t_reset=-1.0 if t_reset is None else t_reset)
    print("saved", out)
    ref = t_reset if t_reset is not None else 0.0
    for b, name in PINS.items():
        x = (d >> b) & 1
        edges = np.flatnonzero(np.diff(x)) + 1
        ev = ", ".join(f"{'->1' if x[i] else '->0'} at {1e3 * (t[i] - ref):+.1f} ms" for i in edges[:12])
        more = f" (+{len(edges) - 12} more)" if len(edges) > 12 else ""
        high_after = x[t >= ref].sum() / RATE
        print(f"{name}: starts {x[0]}, ends {x[-1]}; time high after reset {1e3 * high_after:.1f} ms; edges: {ev or 'none'}{more}")


if __name__ == "__main__":
    main()
