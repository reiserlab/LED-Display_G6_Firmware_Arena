"""How long does the controller take to answer in the first seconds after a start? SYSTEM_RESET,
then a health read every 20 ms for 40 s; prints every reply slower than 20 ms with the uptime.
Opens the serial port and resets the controller (display must be stopped).

    pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/after_reset_latency.py <port> [seconds]
"""
import struct
import sys
import time

sys.path.insert(0, ".")
from tests.test_health import HEALTH_FMT, HEALTH_LEN, Health  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402

port = sys.argv[1]
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 40.0


def h(t, timeout=5.0):
    st, _, p, _ = t.command(0xCA, timeout=timeout)
    assert st == 0 and len(p) == HEALTH_LEN
    return Health._make(struct.unpack(HEALTH_FMT, bytes(p)))


t = SerialTransport(port)
t.open()
before = h(t)
t_before = time.monotonic()
if before.state != 0:
    t.close()
    sys.exit("a display runs: nothing sent")
t._send(bytes([1, 0x01]))
t.close()
time.sleep(3.0)
for _ in range(40):
    try:
        t = SerialTransport(port)
        t.open()
        first = h(t)
        break
    except Exception:      # noqa: BLE001 (the port is not back yet)
        time.sleep(0.25)
else:
    sys.exit("the controller did not come back")
# Without a restart the uptime has grown by the time that passed here.
if first.uptime_ms >= before.uptime_ms + (time.monotonic() - t_before) * 1000 - 500:
    t.close()
    sys.exit(f"the controller did not restart (uptime {before.uptime_ms / 1000:.1f} s before, {first.uptime_ms / 1000:.1f} s now)")
print(f"first answer at uptime {first.uptime_ms / 1000:.2f} s")
t0 = time.monotonic()
slow, n, worst = [], 0, 0.0
while time.monotonic() - t0 < seconds:
    a = time.monotonic()
    try:
        x = h(t)
    except RuntimeError:
        print(f"  NO REPLY in 5 s, {time.monotonic() - t0:.1f} s after the first answer", flush=True)
        continue
    dt = time.monotonic() - a
    n += 1
    worst = max(worst, dt)
    if dt > 0.020:
        slow.append((x.uptime_ms, dt))
        print(f"  uptime {x.uptime_ms / 1000:6.2f} s: the reply took {dt * 1000:5.0f} ms (slow op {x.slow_op}, {x.slow_us} us; loop max {x.loop_max_us} us)", flush=True)
    time.sleep(0.02)
x = h(t)
print(f"{n} reads in {seconds:.0f} s; slowest {worst * 1000:.0f} ms; over 20 ms: {len(slow)}"
      + (f", the last at uptime {slow[-1][0] / 1000:.1f} s" if slow else ""))
print(f"end: uptime {x.uptime_ms / 1000:.1f} s, loop max {x.loop_max_us} us, slow op {x.slow_op} {x.slow_us} us, state {x.state}")
t.command(0x30)
t.close()
