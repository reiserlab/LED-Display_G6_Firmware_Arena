"""Does the panel fingerprint sweep make the analog sampler miss samples? Display stopped, sampler on both channels.
Usage: sweep_probe.py <port> [sweeps=15]. Prints missed sample pairs per sweep and the total; exit 1 if any."""
import os, struct, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport
t = SerialTransport(sys.argv[1]); t.open()
n = int(sys.argv[2]) if len(sys.argv) > 2 else 15
def cmd(op, payload=b"", timeout=2.0):
    s, _, d, _ = t.command(op, payload, timeout=timeout)
    if s != 0: sys.exit(f"0x{op:02X} refused: {bytes(d)!r}")
    return bytes(d)
def samp():
    return struct.unpack("<BBHHBIIIH", cmd(0x91))
total = 0
try:
    cmd(0x00); cmd(0x90, bytes([3, 0, 0])); time.sleep(0.5)
    a = samp(); time.sleep(3); b = samp()
    print(f"idle 3 s: missed +{b[6]-a[6]}, samples +{b[5]-a[5]}")
    for k in range(n):
        a = samp(); t0 = time.monotonic()
        cmd(0xD0, bytes([1]), timeout=15)
        while cmd(0xD1, timeout=6.0)[2] & 0x04:     # one step on a silent panel blocks the loop for up to 3.4 s
            if time.monotonic() - t0 > 120: sys.exit("sweep did not end")
            time.sleep(0.1)
        b = samp(); total += b[6] - a[6]
        print(f"sweep {k+1:2d}: {time.monotonic()-t0:5.1f} s, missed +{b[6]-a[6]}, samples +{b[5]-a[5]}, isr_max {b[8]} us", flush=True)
finally:
    for op, payload in ((0x90, bytes([0, 0, 0])), (0x00, b"")):
        try:
            t.command(op, payload)
        except Exception as e:
            print(f"cleanup 0x{op:02X} failed: {e}")
    t.close()
print(f"total missed in {n} sweeps: {total}")
sys.exit(1 if total else 0)
