#!/opt/homebrew/bin/python3.14
"""light_1014 -- per-bank light run on the 10-14 arena: streams bank frames over USB and averages
the photodiode (PDA100A2 on AD3 scope CH1, Hi-Z) at each step.

    light_1014.py --port PORT --gain-db 20 --panels 0-9 --duties 64,127 --label row0
    light_1014.py --port PORT --gain-db 20 --panels 4 --label P5        # one panel

Steps per duty: off, T0 violet, T1 blue, T2 yellow, T3 red, all, off. Ends with the display off.
Duty is capped at 127 (50 %): panel-fw v1.3.1 does not time-share the banks (yellow resistor limit).
"""
import argparse, csv, ctypes, importlib.util, sys, time
from datetime import datetime
from pathlib import Path
import numpy as np
here = Path(__file__).resolve().parent
sys.path.insert(0, str(here))
from stream_pattern import SerialTransport, send_command, send_frame, SET_PANEL_DISPLAY_MODE_CMD, MODE_PERSIST, STOP_DISPLAY_CMD, ALL_OFF_CMD

N_PANELS, BLOCK = 40, 53
BANK = {"T0_violet": "aaaaa00000", "T1_blue": "5555500000", "T2_yellow": "00000aaaaa", "T3_red": "0000055555", "all": "ffffffffff"}
BANK = {k: bytes.fromhex(v * 10) for k, v in BANK.items()}
GAIN_HIZ = {0: 1.51e3, 10: 4.75e3, 20: 1.5e4, 30: 4.75e4, 40: 1.51e5, 50: 4.75e5}   # V/A, PDA100A2 Hi-Z

def block(lit, duty, pixels):
    b = bytearray(BLOCK); b[0], b[1] = 0x01, 0x11
    if lit:
        b[2:52] = pixels; b[52] = duty
    ones = bin(b[0] & 0x7F).count("1") + sum(bin(x).count("1") for x in b[1:])
    b[0] = (b[0] & 0x7F) | ((ones & 1) << 7)
    return bytes(b)

def frame(lit, duty, pixels):
    return b"FR\x00\x00" + b"".join(block(i in lit, duty, pixels) for i in range(N_PANELS))

def parse(s):
    out = []
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-"); out += range(int(a), int(b) + 1)
        else:
            out.append(int(part))
    return set(out)

ap = argparse.ArgumentParser()
ap.add_argument("--port", required=True)
ap.add_argument("--gain-db", type=int, required=True, choices=sorted(GAIN_HIZ))
ap.add_argument("--panels", default="0-9")
ap.add_argument("--duties", default="64,127")
ap.add_argument("--settle", type=float, default=0.6)
ap.add_argument("--repeats", type=int, default=10)
ap.add_argument("--label", default="row0")
a = ap.parse_args()
duties = [int(x) for x in a.duties.split(",")]
if max(duties) > 127:
    sys.exit("duty above 127 refused (50 % cap on v1.3.1)")
lit = parse(a.panels)

dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf")
n = ctypes.c_int(); dwf.FDwfEnum(ctypes.c_int(0), ctypes.byref(n))
h = ctypes.c_int(); dwf.FDwfDeviceConfigOpen(ctypes.c_int(0), ctypes.c_int(1), ctypes.byref(h))
if h.value == 0:
    sys.exit("AD3 open failed")
c0 = ctypes.c_int(0)
NS, RATE = 32768, 1e6                                   # 32.8 ms windows
dwf.FDwfAnalogInChannelEnableSet(h, c0, ctypes.c_int(1))
dwf.FDwfAnalogInChannelEnableSet(h, ctypes.c_int(1), ctypes.c_int(0))
dwf.FDwfAnalogInChannelRangeSet(h, c0, ctypes.c_double(25.0))
dwf.FDwfAnalogInAcquisitionModeSet(h, ctypes.c_int(0))
dwf.FDwfAnalogInFrequencySet(h, ctypes.c_double(RATE))
dwf.FDwfAnalogInBufferSizeSet(h, ctypes.c_int(NS))
dwf.FDwfAnalogInTriggerSourceSet(h, ctypes.c_byte(0))
time.sleep(0.3)

def pd():
    means, peaks = [], []
    buf = (ctypes.c_double * NS)()
    for _ in range(a.repeats):
        dwf.FDwfAnalogInConfigure(h, ctypes.c_int(1), ctypes.c_int(1))
        sts = ctypes.c_byte()
        while True:
            dwf.FDwfAnalogInStatus(h, ctypes.c_int(1), ctypes.byref(sts))
            if sts.value == 2: break
            time.sleep(0.002)
        dwf.FDwfAnalogInStatusData(h, c0, buf, ctypes.c_int(NS))
        v = np.frombuffer(buf, dtype=np.float64)
        means.append(v.mean()); peaks.append(v.max())
    return float(np.mean(means)), float(np.std(means)), float(np.max(peaks))

t = SerialTransport(a.port)
out = here.parent / f"light_1014_{a.label}_{a.gain_db}dB_{datetime.now():%Y%m%d-%H%M%S}.csv"
rows = []
try:
    send_command(t, "panel-mode", [0x02, SET_PANEL_DISPLAY_MODE_CMD, MODE_PERSIST])
    for duty in duties:
        for step in ["off", "T0_violet", "T1_blue", "T2_yellow", "T3_red", "all", "off"]:
            st = send_frame(t, frame(lit if step != "off" else set(), duty, BANK.get(step, BANK["all"])))
            time.sleep(a.settle)
            m, s, pk = pd()
            rows.append(dict(time=datetime.now().isoformat(timespec="seconds"), label=a.label, panels=a.panels,
                             duty=duty, step=step, status=st, pd_mean_V=m, pd_sd_V=s, pd_peak_V=pk, gain_db=a.gain_db))
            print(f"duty {duty:3d} {step:10s} status {st}  PD mean {m*1e3:9.3f} mV  sd {s*1e3:6.3f} mV  peak {pk:6.3f} V", flush=True)
finally:
    try:
        send_frame(t, frame(set(), 0, BANK["all"]))
        send_command(t, "stop-display", [0x01, STOP_DISPLAY_CMD]); send_command(t, "all-off", [0x01, ALL_OFF_CMD])
    finally:
        t.close(); dwf.FDwfDeviceClose(h)
with open(out, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
print("saved", out)
for duty in duties:
    r = {x["step"]: x["pd_mean_V"] for x in rows if x["duty"] == duty and x["step"] != "off"}
    dark = np.mean([x["pd_mean_V"] for x in rows if x["duty"] == duty and x["step"] == "off"])
    net = {k: v - dark for k, v in r.items()}
    ssum = sum(net[k] for k in net if k != "all")
    print(f"duty {duty}: dark {dark*1e3:.3f} mV; net mV " + ", ".join(f"{k} {v*1e3:.3f}" for k, v in net.items())
          + f"; all / sum of banks = {net['all']/ssum:.3f}" if ssum > 0 else f"duty {duty}: no light above dark")
    print(f"   photocurrent uA: " + ", ".join(f"{k} {v / GAIN_HIZ[a.gain_db] * 1e6:.3f}" for k, v in net.items()))
if max(x["pd_peak_V"] for x in rows) > 9.0:
    print("WARNING: photodiode peak above 9 V -- saturating, lower the gain")
