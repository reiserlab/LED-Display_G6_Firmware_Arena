"""AD3 output server for the soak: keeps the device open and sets W1/W2 on request.
Run with /opt/homebrew/bin/python3.14. Commands on stdin, one per line, each answered with "ok" or "err ...":
    dc <ch 1|2> <volts>
    sine <ch 1|2> <hz> <amplitude volts> <offset volts>
    quit
"""
import ctypes, sys

dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf")
h = ctypes.c_int()
dwf.FDwfDeviceConfigOpen(ctypes.c_int(-1), ctypes.c_int(1), ctypes.byref(h))
if h.value == 0:
    print("err AD3 not found or busy", flush=True)
    sys.exit(1)
print("ok", flush=True)


def out(ch, func, hz, amp, offset):
    if ch not in (1, 2):
        raise ValueError("channel must be 1 or 2")
    c, n = ctypes.c_int(ch - 1), ctypes.c_int(0)
    for name, call in (
            ("enable", lambda: dwf.FDwfAnalogOutNodeEnableSet(h, c, n, ctypes.c_int(1))),
            ("function", lambda: dwf.FDwfAnalogOutNodeFunctionSet(h, c, n, ctypes.c_ubyte(func))),   # 0 DC, 1 sine
            ("frequency", lambda: dwf.FDwfAnalogOutNodeFrequencySet(h, c, n, ctypes.c_double(hz))),
            ("amplitude", lambda: dwf.FDwfAnalogOutNodeAmplitudeSet(h, c, n, ctypes.c_double(amp))),
            ("offset", lambda: dwf.FDwfAnalogOutNodeOffsetSet(h, c, n, ctypes.c_double(offset))),
            ("configure", lambda: dwf.FDwfAnalogOutConfigure(h, c, ctypes.c_int(1)))):
        if not call():                    # the SDK returns 0 on failure
            msg = ctypes.create_string_buffer(512)
            dwf.FDwfGetLastErrorMsg(msg)
            raise RuntimeError(f"{name} failed: {msg.value.decode(errors='replace').strip()}")


for line in sys.stdin:
    p = line.split()
    try:
        if not p:
            continue
        if p[0] == "quit":
            break
        if p[0] == "dc":
            out(int(p[1]), 0, 1.0, 0.0, float(p[2]))
        elif p[0] == "sine":
            out(int(p[1]), 1, float(p[2]), float(p[3]), float(p[4]))
        else:
            raise ValueError("unknown command")
        print("ok", flush=True)
    except Exception as e:  # report, keep serving
        print(f"err {e}", flush=True)
for ch_ in (1, 2):                        # leave both outputs at 0 V
    try:
        out(ch_, 0, 1.0, 0.0, 0.0)
    except Exception:
        pass
dwf.FDwfDeviceClose(h)
