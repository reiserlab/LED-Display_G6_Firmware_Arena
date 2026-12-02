#!/opt/homebrew/bin/python3.14
"""dio34_bnc_check -- DIO3/DIO4 hardware check with the bench-dio34 image and an AD3 (BNC adapter).

    --step in3   W1 on the DIO3 BNC: drive 0/5 V, read D41 (D39 must not follow)
    --step in4   W1 on the DIO4 BNC: drive 0/5 V, read D39 (D41 must not follow)
    --step out   W1 UNPLUGGED. CH1 on DIO3, CH2 on DIO4: toggle each, read both scope channels
"""
import argparse, ctypes, sys, time
import numpy as np
import serial

ap = argparse.ArgumentParser()
ap.add_argument("--port", required=True)
ap.add_argument("--step", required=True, choices=["in3", "in4", "out"])
a = ap.parse_args()

ser = serial.Serial(a.port, 115200, timeout=1.0)
time.sleep(0.3); ser.reset_input_buffer()
def cmd(s):
    ser.write(s.encode()); ser.flush()
    return ser.readline().decode().strip()
ident = cmd("?")
if not ident.startswith("DIO34-BENCH"):
    sys.exit(f"not the bench image (got {ident!r}); flash env bench-dio34 first")

dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf")
n = ctypes.c_int(); dwf.FDwfEnum(ctypes.c_int(0), ctypes.byref(n))
h = ctypes.c_int(); dwf.FDwfDeviceConfigOpen(ctypes.c_int(0), ctypes.c_int(1), ctypes.byref(h))
if h.value == 0:
    sys.exit("AD3 open failed")
c0 = ctypes.c_int(0)

def w1(volts):
    dwf.FDwfAnalogOutNodeEnableSet(h, c0, c0, ctypes.c_int(1))
    dwf.FDwfAnalogOutNodeFunctionSet(h, c0, c0, ctypes.c_byte(0))
    dwf.FDwfAnalogOutNodeOffsetSet(h, c0, c0, ctypes.c_double(volts))
    dwf.FDwfAnalogOutConfigure(h, c0, ctypes.c_int(1))

def scope():
    N = 2000
    for ch in (0, 1):
        dwf.FDwfAnalogInChannelEnableSet(h, ctypes.c_int(ch), ctypes.c_int(1))
        dwf.FDwfAnalogInChannelRangeSet(h, ctypes.c_int(ch), ctypes.c_double(25.0))
    dwf.FDwfAnalogInAcquisitionModeSet(h, ctypes.c_int(0))
    dwf.FDwfAnalogInFrequencySet(h, ctypes.c_double(100e3))
    dwf.FDwfAnalogInBufferSizeSet(h, ctypes.c_int(N))
    dwf.FDwfAnalogInTriggerSourceSet(h, ctypes.c_byte(0))
    time.sleep(0.05)
    dwf.FDwfAnalogInConfigure(h, ctypes.c_int(1), ctypes.c_int(1))
    sts = ctypes.c_byte()
    while True:
        dwf.FDwfAnalogInStatus(h, ctypes.c_int(1), ctypes.byref(sts))
        if sts.value == 2: break
        time.sleep(0.01)
    out = []
    for ch in (0, 1):
        buf = (ctypes.c_double * N)()
        dwf.FDwfAnalogInStatusData(h, ctypes.c_int(ch), buf, ctypes.c_int(N))
        out.append(float(np.frombuffer(buf, dtype=np.float64).mean()))
    return out

ok = True
if a.step in ("in3", "in4"):
    want = "D41" if a.step == "in3" else "D39"
    other = "D39" if a.step == "in3" else "D41"
    print(cmd("I"))
    for volts in (0.0, 5.0, 0.0, 5.0, 1.0, 4.0, 0.0):
        w1(volts); time.sleep(0.2)
        r = cmd("R"); f = dict(x.split("=") for x in r.split()[1:])
        exp = "1" if volts >= 3.5 else "0"
        good = f[want] == exp
        ok &= good
        print(f"  W1 = {volts:.1f} V -> {want}={f[want]} (expect {exp}) {'ok' if good else 'FAIL'};  {other}={f[other]} (not driven, informational)")
    w1(0.0)
else:
    w1(0.0); dwf.FDwfAnalogOutConfigure(h, c0, c0)
    print(cmd("O"))
    for a3, b4 in ((0, 0), (1, 0), (0, 1), (1, 1), (0, 0)):
        cmd(f"A{a3}"); cmd(f"B{b4}"); time.sleep(0.1)
        v1, v2 = scope()
        good = (v1 > 3.5) == bool(a3) and (v2 > 3.5) == bool(b4) and (a3 or v1 < 0.5) and (b4 or v2 < 0.5)
        ok &= good
        print(f"  DIO3={a3} DIO4={b4} -> CH1 = {v1:.3f} V, CH2 = {v2:.3f} V  {'ok' if good else 'FAIL'}")
    print(cmd("I"), "(back to input mode)")
dwf.FDwfDeviceClose(h); ser.close()
print("RESULT:", "PASS" if ok else "FAIL")
