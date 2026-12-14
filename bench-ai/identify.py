"""Print firmware version text and the 0xC2 feature bits."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport
from tests.commands import controller_features
t = SerialTransport(sys.argv[1]); t.open()
b = bytes(t.command(0xCB)[2]); print("0xCB:", b[:4].hex(), b[4:].decode(errors="replace").strip())
f = controller_features(t.command(0xC2)[2]); print("0xC2 feature bits:", [i for i in range(32) if f >> i & 1])
print("rows:", bytes(t.command(0xD2)[2]).hex(), " cal:", bytes(t.command(0xA7)[2]).hex())
t.close()
