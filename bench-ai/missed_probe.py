"""Which panel-side command makes the analog sampler miss samples? Display stopped, sampler on both channels."""
import os, struct, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport
t = SerialTransport(sys.argv[1]); t.open()
def samp():
    p = bytes(t.command(0x91)[2]); return struct.unpack("<BBHHBIIIH", p)
def step(name, f):
    a = samp(); f(); time.sleep(0.2); b = samp()
    print(f"{name:42s} missed +{b[6]-a[6]:3d}  samples +{b[5]-a[5]:6d}  isr_max {b[8]} us")
t.command(0x00); t.command(0x90, bytes([3, 0, 0])); time.sleep(0.5)
step("idle 2 s", lambda: time.sleep(2))
step("0xD6 panel 1, once", lambda: t.command(0xD6, bytes([1]), timeout=3))
step("0xD6 panels 1..20", lambda: [t.command(0xD6, bytes([k]), timeout=3) for k in range(1, 21)])
step("0xD0 scan, presence only", lambda: t.command(0xD0, bytes([0]), timeout=15))
def fp():
    t.command(0xD0, bytes([1]), timeout=15)
    while bytes(t.command(0xD1)[2])[2] & 0x04: time.sleep(0.2)
step("0xD0 scan, presence + fingerprints", fp)
step("all on 2 s", lambda: (t.command(0xFF), time.sleep(2), t.command(0x30)))
step("0x00 all off", lambda: t.command(0x00))
step("0x3A PSRAM index x20", lambda: ([ (t.command(0x3A, struct.pack("<HB", k % 8, 64)), time.sleep(0.1)) for k in range(20)], t.command(0x30)))
step("idle 2 s", lambda: time.sleep(2))
t.command(0x00); t.close()
