#!/opt/homebrew/bin/python3.14
"""Square wave on the AD3's W1 as an external trigger for the arena's "Digital IO 2 (5V)" input.

  /opt/homebrew/bin/python3.14 bench-10-10-v2/ad3_trigger.py 8000          0 to 5 V, 50 %, until Ctrl-C or kill
  /opt/homebrew/bin/python3.14 bench-10-10-v2/ad3_trigger.py 8000 3.3      high level 3.3 V
  /opt/homebrew/bin/python3.14 bench-10-10-v2/ad3_trigger.py high [5]     steady high level (a gate held HIGH)
  /opt/homebrew/bin/python3.14 bench-10-10-v2/ad3_trigger.py low          steady 0 V (a gate held LOW)
  /opt/homebrew/bin/python3.14 bench-10-10-v2/ad3_trigger.py off

The output runs only while this program holds the device open (the "keep running on close" setting did not keep
W1 going on the AD3, bench 2026-12-20), so start it in the background and stop it when the test is over.
WaveForms must be closed (one program at a time owns the AD3). Needs the homebrew Python on macOS.
"""
import ctypes
import signal
import sys
import time

dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf")


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "off"
    high = float(sys.argv[2]) if len(sys.argv) > 2 else 5.0
    if not 0 < high <= 5.0:
        raise SystemExit("high level must be above 0 and at most 5 V (the input is a 5 V logic input)")
    if arg in ("high", "low"):
        pass
    elif arg != "off" and not 0 < float(arg) <= 1e6:
        raise SystemExit("frequency must be above 0 and at most 1 MHz")
    hdwf = ctypes.c_int()
    dwf.FDwfDeviceOpen(ctypes.c_int(-1), ctypes.byref(hdwf))
    if hdwf.value == 0:
        err = ctypes.create_string_buffer(512)
        dwf.FDwfGetLastErrorMsg(err)
        raise SystemExit("AD3 not opened: " + err.value.decode().strip())
    ch, node = ctypes.c_int(0), ctypes.c_int(0)

    def must(ok, what):   # every SDK call returns 0 on failure
        if not ok:
            err = ctypes.create_string_buffer(512)
            dwf.FDwfGetLastErrorMsg(err)
            dwf.FDwfDeviceClose(hdwf)
            raise SystemExit(f"AD3: {what} failed: {err.value.decode().strip()}")

    if arg == "off":
        must(dwf.FDwfAnalogOutConfigure(hdwf, ch, ctypes.c_int(0)), "AnalogOutConfigure")
        must(dwf.FDwfAnalogOutNodeEnableSet(hdwf, ch, node, ctypes.c_int(0)), "AnalogOutNodeEnableSet")
        print("W1 off")
    elif arg in ("high", "low"):
        level = high if arg == "high" else 0.0
        must(dwf.FDwfAnalogOutNodeEnableSet(hdwf, ch, node, ctypes.c_int(1)), "AnalogOutNodeEnableSet")
        must(dwf.FDwfAnalogOutNodeFunctionSet(hdwf, ch, node, ctypes.c_ubyte(0)), "AnalogOutNodeFunctionSet")          # DC
        must(dwf.FDwfAnalogOutNodeOffsetSet(hdwf, ch, node, ctypes.c_double(level)), "AnalogOutNodeOffsetSet")
        must(dwf.FDwfAnalogOutConfigure(hdwf, ch, ctypes.c_int(1)), "AnalogOutConfigure")
        print(f"W1: DC {level:g} V, until this program is stopped", flush=True)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            while True:
                time.sleep(1)
        except (KeyboardInterrupt, SystemExit):
            dwf.FDwfAnalogOutConfigure(hdwf, ch, ctypes.c_int(0))
            print("W1 off")
    else:
        hz = float(arg)
        must(dwf.FDwfAnalogOutNodeEnableSet(hdwf, ch, node, ctypes.c_int(1)), "AnalogOutNodeEnableSet")
        must(dwf.FDwfAnalogOutNodeFunctionSet(hdwf, ch, node, ctypes.c_ubyte(2)), "AnalogOutNodeFunctionSet")          # square
        must(dwf.FDwfAnalogOutNodeFrequencySet(hdwf, ch, node, ctypes.c_double(hz)), "AnalogOutNodeFrequencySet")
        must(dwf.FDwfAnalogOutNodeAmplitudeSet(hdwf, ch, node, ctypes.c_double(high / 2)), "AnalogOutNodeAmplitudeSet")  # peak
        must(dwf.FDwfAnalogOutNodeOffsetSet(hdwf, ch, node, ctypes.c_double(high / 2)), "AnalogOutNodeOffsetSet")
        must(dwf.FDwfAnalogOutNodeSymmetrySet(hdwf, ch, node, ctypes.c_double(50.0)), "AnalogOutNodeSymmetrySet")
        must(dwf.FDwfAnalogOutConfigure(hdwf, ch, ctypes.c_int(1)), "AnalogOutConfigure")
        got = ctypes.c_double()
        must(dwf.FDwfAnalogOutNodeFrequencyGet(hdwf, ch, node, ctypes.byref(got)), "AnalogOutNodeFrequencyGet")
        print(f"W1: {got.value:.2f} Hz square, 0 to {high:g} V, until this program is stopped", flush=True)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            while True:
                time.sleep(1)
        except (KeyboardInterrupt, SystemExit):
            dwf.FDwfAnalogOutConfigure(hdwf, ch, ctypes.c_int(0))
            print("W1 off")
    dwf.FDwfDeviceClose(hdwf)


if __name__ == "__main__":
    main()
