#!/opt/homebrew/bin/python3.14
"""dio_bnc_check -- functional check of two DIO BNCs with an AD3 (BNC adapter).

AD3 CH1 on the output-port BNC, AD3 W1 on the input-port BNC.
  1. Record CH1 through SYSTEM_RESET (boot behavior of the output BNC).
  2. Output port: out_programmable, command LOW/HIGH, read CH1.
  3. Input port: in_trigger, drive W1 0 V / 5 V, read the level from 0xAD.
"""
import argparse, ctypes, sys, time
from pathlib import Path
import numpy as np
import serial
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
from transport import SerialTransport, build_frame

ap = argparse.ArgumentParser()
ap.add_argument("--port", required=True)
ap.add_argument("--out-port", type=int, default=1)
ap.add_argument("--in-port", type=int, default=2)
ap.add_argument("--label", default="pr67")
ap.add_argument("--skip-reset", action="store_true")
a = ap.parse_args()

dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf")
h = ctypes.c_int()
_n = ctypes.c_int(); dwf.FDwfEnum(ctypes.c_int(0), ctypes.byref(_n))
dwf.FDwfDeviceConfigOpen(ctypes.c_int(0), ctypes.c_int(1), ctypes.byref(h))
if h.value == 0:
    sys.exit("AD3 open failed")
c0 = ctypes.c_int(0)

def w1(volts):
    dwf.FDwfAnalogOutNodeEnableSet(h, c0, c0, ctypes.c_int(1))
    dwf.FDwfAnalogOutNodeFunctionSet(h, c0, c0, ctypes.c_byte(0))       # DC
    dwf.FDwfAnalogOutNodeOffsetSet(h, c0, c0, ctypes.c_double(volts))
    dwf.FDwfAnalogOutConfigure(h, c0, ctypes.c_int(1))

def scope_setup(rate, n):
    dwf.FDwfAnalogInChannelEnableSet(h, c0, ctypes.c_int(1))
    dwf.FDwfAnalogInChannelEnableSet(h, ctypes.c_int(1), ctypes.c_int(0))
    dwf.FDwfAnalogInChannelRangeSet(h, c0, ctypes.c_double(25.0))
    dwf.FDwfAnalogInChannelOffsetSet(h, c0, ctypes.c_double(0.0))
    dwf.FDwfAnalogInAcquisitionModeSet(h, ctypes.c_int(0))
    dwf.FDwfAnalogInFrequencySet(h, ctypes.c_double(rate))
    dwf.FDwfAnalogInBufferSizeSet(h, ctypes.c_int(n))
    dwf.FDwfAnalogInTriggerSourceSet(h, ctypes.c_byte(0))

def scope_wait(n):
    sts = ctypes.c_byte()
    while True:
        dwf.FDwfAnalogInStatus(h, ctypes.c_int(1), ctypes.byref(sts))
        if sts.value == 2:
            break
        time.sleep(0.01)
    buf = (ctypes.c_double * n)()
    dwf.FDwfAnalogInStatusData(h, c0, buf, ctypes.c_int(n))
    return np.frombuffer(buf, dtype=np.float64).copy()

def ch1_mean():
    scope_setup(100e3, 2000)
    time.sleep(0.05)
    dwf.FDwfAnalogInConfigure(h, ctypes.c_int(1), ctypes.c_int(1))
    return float(scope_wait(2000).mean())

w1(0.0)
N, RATE = 32768, 5000.0

if not a.skip_reset:
    ser = serial.Serial(a.port, 115200, timeout=0.2); time.sleep(0.3)
    scope_setup(RATE, N)
    time.sleep(0.1)
    dwf.FDwfAnalogInConfigure(h, ctypes.c_int(1), ctypes.c_int(1))
    t0 = time.monotonic(); time.sleep(0.5)
    ser.write(build_frame(0x01, b"")); ser.flush()
    t_reset = time.monotonic() - t0
    v = scope_wait(N)
    try: ser.close()
    except Exception: pass
    t = np.arange(N) / RATE - t_reset
    out = f"dio{a.out_port}_bnc_reset_{a.label}_{time.strftime('%Y%m%d-%H%M%S')}.npz"
    np.savez_compressed(out, t=t, v=v)
    print(f"[reset] DIO{a.out_port} BNC through SYSTEM_RESET, saved {out}")
    print(f"  before reset: mean {v[t < 0].mean():.3f} V")
    post = v[t >= 0]
    print(f"  after reset : min {post.min():.3f} V, max {post.max():.3f} V, final {v[-500:].mean():.3f} V")
    hi = post > 1.0
    if hi.any():
        idx = np.flatnonzero(np.diff(hi.astype(int)))
        print(f"  above 1 V for {hi.sum() / RATE * 1e3:.1f} ms; transitions at (ms after reset):",
              [round(float(t[t >= 0][i + 1] * 1e3), 1) for i in idx[:10]])
    else:
        print("  never above 1 V after reset")
    time.sleep(1.0)

tr = SerialTransport(a.port); tr.open()
def roles():
    return tuple(tr.command(0xAD)[2])
print("[roles at boot] role1, level1, role2, level2 =", roles())

print(f"[output] DIO{a.out_port} as out_programmable")
print("  set role status:", tr.command(0xAC, bytes([a.out_port, 2]))[0])
for state in (0, 1, 0, 1, 0):
    st = tr.command(0xAA, bytes([a.out_port, state]))[0]
    time.sleep(0.1)
    print(f"  commanded {state} (status {st}): CH1 = {ch1_mean():.3f} V")

print(f"[input] DIO{a.in_port} as in_trigger, driven by W1")
print("  set role status:", tr.command(0xAC, bytes([a.in_port, 1]))[0])
for volts in (0.0, 5.0, 0.0, 5.0, 1.0, 4.0, 0.0):
    w1(volts); time.sleep(0.2)
    r = roles()
    print(f"  W1 = {volts:.1f} V -> firmware level for DIO{a.in_port}: {r[2 * a.in_port - 1]}   (all: {r})")
w1(0.0)
dwf.FDwfAnalogOutConfigure(h, c0, c0)
dwf.FDwfDeviceClose(h)
tr.close()
