"""Driven analog-in bench test: AD3 W1 -> Analog In 1, W2 -> Analog In 2.
Run with /opt/homebrew/bin/python3.14 (DWF needs it).  Usage: driven_test.py <port> <pattern id> [out.jsonl]
Parts: A readings vs display state, B Mode 4 frame rate vs voltage/gain/input, C refresh rate with sampler on/off."""
import ctypes, json, os, statistics as st, struct, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport

port, pat = sys.argv[1], int(sys.argv[2])
out = open(sys.argv[3], "a") if len(sys.argv) > 3 else None
dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf")
h = ctypes.c_int()
dwf.FDwfDeviceConfigOpen(ctypes.c_int(-1), ctypes.c_int(1), ctypes.byref(h))
if h.value == 0:
    sys.exit("AD3 not found or busy")

def dc(v1, v2):
    for ch, v in ((0, v1), (1, v2)):
        c = ctypes.c_int(ch)
        dwf.FDwfAnalogOutNodeEnableSet(h, c, ctypes.c_int(0), ctypes.c_int(1))
        dwf.FDwfAnalogOutNodeFunctionSet(h, c, ctypes.c_int(0), ctypes.c_ubyte(0))  # funcDC
        dwf.FDwfAnalogOutNodeOffsetSet(h, c, ctypes.c_int(0), ctypes.c_double(v))
        dwf.FDwfAnalogOutConfigure(h, c, ctypes.c_int(1))
    time.sleep(0.3)

t = SerialTransport(port); t.open()
def cmd(op, payload=b""):
    return t.command(op, payload)
def log(**k):
    print(json.dumps(k)); sys.stdout.flush()
    if out: out.write(json.dumps(k) + "\n"); out.flush()
def sampler(mask, hz=0):
    st_, _, p, _ = cmd(0x90, bytes([mask]) + struct.pack("<H", hz)); assert st_ == 0
    return struct.unpack("<BBHHBIIIH", bytes(p))
def sampler_get():
    return struct.unpack("<BBHHBIIIH", bytes(cmd(0x91)[2]))
def ain(n=300):
    v = [struct.unpack_from("<hh", bytes(cmd(0xA4)[2])) for _ in range(n)]
    return [(round(st.mean(x), 1), round(st.pstdev(x), 1)) for x in zip(*v)]
def trial(mode, rate, gain, loop_input=None):
    p = bytes([mode]) + struct.pack("<HhHhH", pat, rate, 0, gain, 0)
    if loop_input is not None: p += bytes([0, loop_input])
    r = cmd(0x08, p); assert r[0] == 0, bytes(r[2])
def pos():
    return struct.unpack("<HH", bytes(cmd(0x72)[2]))
def fps(seconds=3.0):
    idx, n = pos(); moved = 0; t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        nxt, _ = pos(); s = (nxt - idx) % n
        if s > n // 2: s -= n
        moved += s; idx = nxt
    return round(moved / (time.monotonic() - t0), 2)
def frames_sent():
    return struct.unpack("<I", bytes(cmd(0x33)[2])[:4])[0]

fw = bytes(cmd(0xCB)[2])[4:12].decode(errors="replace")
log(part="start", firmware=fw, time=time.strftime("%Y-%m-%d %H:%M:%S"))
try:
    # A: readings against display state, sampler on (both channels)
    cmd(0x00); sampler(3)
    for v1, v2 in ((0, 0), (2, -2), (-4, 3), (5, -5)):
        dc(v1, v2)
        for name in ("dark", "all_on", "pattern"):
            cmd(0x00)
            if name == "all_on": cmd(0xFF)
            if name == "pattern": trial(2, 30, 0)
            time.sleep(0.5)
            (m1, s1), (m2, s2) = ain()
            log(part="A", v1=v1, v2=v2, display=name, ai1_mv=m1, ai1_sd=s1, ai2_mv=m2, ai2_sd=s2,
                err1_mv=round(m1 - 1000 * v1, 1), err2_mv=round(m2 - 1000 * v2, 1))
    cmd(0x00)
    # B: Mode 4 frame rate. gain 20 = 2 fps per volt.
    for mask in (0, 3):
        cmd(0x00); sampler(mask)
        for v1, v2, gain, inp, want in ((2, 0, 20, 0, 4), (4, 0, 20, 0, 8), (-2, 0, 20, 0, -4), (-4, 0, 20, 0, -8),
                                        (0, 0, 20, 0, 0), (2, 0, -20, 0, -4), (2, 0, 50, 0, 10),
                                        (3, 1, 20, 1, 4), (1, 3, 20, 1, -4), (2, 2, 20, 1, 0), (-3, 2, 20, 1, -10)):
            dc(v1, v2); trial(4, 0, gain, inp); time.sleep(0.5)
            got = fps(); cmd(0x00)
            log(part="B", sampler_mask=mask, v1=v1, v2=v2, gain=gain, loop_input=inp, want_fps=want, got_fps=got,
                ok=abs(got - want) <= max(0.4, 0.06 * abs(want)))
    # C: refresh rate with sampler off and on, sampler counters after 10 s of display
    for mask in (0, 3):
        cmd(0x00); s0 = sampler(mask, 500 if mask else 0); trial(2, 30, 0); time.sleep(0.5)
        a, ta = frames_sent(), time.monotonic(); time.sleep(10); b, tb = frames_sent(), time.monotonic()
        s1 = sampler_get(); cmd(0x00)
        log(part="C", sampler_mask=mask, refresh_hz=round((b - a) / (tb - ta), 2),
            samples=s1[5] - s0[5], missed=s1[6] - s0[6], log_lost=s1[7] - s0[7], isr_max_us=s1[8])
finally:
    cmd(0x00); cmd(0x90, bytes([0, 0, 0])); t.close()
    dc(0, 0); dwf.FDwfDeviceClose(h)
log(part="done")
