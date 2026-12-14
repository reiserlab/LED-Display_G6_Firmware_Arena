"""Drive W1/W2 to two DC levels and print what the controller reads. Usage: ad3_probe.py <port> v1 v2"""
import ctypes, os, statistics as st, struct, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport
dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf"); h = ctypes.c_int()
dwf.FDwfDeviceConfigOpen(ctypes.c_int(-1), ctypes.c_int(1), ctypes.byref(h))
if h.value == 0: sys.exit("AD3 not found or busy")
for ch, v in ((0, float(sys.argv[2])), (1, float(sys.argv[3]))):
    c = ctypes.c_int(ch)
    dwf.FDwfAnalogOutNodeEnableSet(h, c, ctypes.c_int(0), ctypes.c_int(1))
    dwf.FDwfAnalogOutNodeFunctionSet(h, c, ctypes.c_int(0), ctypes.c_ubyte(0))
    dwf.FDwfAnalogOutNodeOffsetSet(h, c, ctypes.c_int(0), ctypes.c_double(v))
    dwf.FDwfAnalogOutConfigure(h, c, ctypes.c_int(1))
time.sleep(0.5)
t = SerialTransport(sys.argv[1]); t.open()
v = [struct.unpack_from("<hh", bytes(t.command(0xA4)[2])) for _ in range(200)]
t.close(); dwf.FDwfDeviceClose(h)
for i, x in enumerate(zip(*v)): print(f"Analog In {i+1}: {st.mean(x):8.1f} mV  sd {st.pstdev(x):.1f}")
