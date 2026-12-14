"""Set the display (dark | all_on), sampler on, and print the grounded-input reading. Usage: hold_display.py <port> dark|all_on"""
import os, statistics as st, struct, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport
t = SerialTransport(sys.argv[1]); t.open()
t.command(0x00); t.command(0x90, bytes([3, 0, 0]))
if sys.argv[2] == "all_on": t.command(0xFF)
time.sleep(1.0)
v = [struct.unpack_from("<hh", bytes(t.command(0xA4)[2]))[0] for _ in range(600)]
print(sys.argv[2], f"Analog In 1 {st.mean(v):.1f} mV sd {st.pstdev(v):.1f}")
t.close()
