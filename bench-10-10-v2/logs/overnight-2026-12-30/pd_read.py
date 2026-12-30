"""Read the power input status ([01 9B]) and the raw FUSB302 registers ([02 9B 01]) a few times.
Reads only. pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/pd_read.py <port> [n]"""
import struct
import sys
import time

sys.path.insert(0, ".")
from tests.transport import SerialTransport  # noqa: E402

t = SerialTransport(sys.argv[1])
t.open()
try:
    print(time.strftime("%Y-%m-%d %H:%M:%S"))
    st, e, p, _ = t.command(0xCB)
    print("build record", st, bytes(p).hex())
    st, e, p, _ = t.command(0x9B)
    p = bytes(p)
    print("status", st, p.hex())
    flags, pd_state, cc, cur = p[1], p[2], p[3], p[4]
    imon_ma, mv, ma = struct.unpack_from("<HHH", p, 8)
    n_obj, msgs, tx_fail, hard = p[15], struct.unpack_from("<H", p, 16)[0], p[18], p[19]
    print(f"  flags 0x{flags:02X} (chip {flags & 1}, PG {flags >> 1 & 1}, VBUS {flags >> 3 & 1}, contract {flags >> 4 & 1}, "
          f"PD on {flags >> 5 & 1}, caps {flags >> 6 & 1}), pd_state {pd_state}, CC line {cc}, Type-C current code {cur}, "
          f"contract {mv} mV {ma} mA, {n_obj} source objects, {msgs} PD messages, {tx_fail} failed sends, "
          f"{hard} hard resets, supply {imon_ma} mA, PG drops {p[22]}")
    for k in range(n_obj):
        print(f"  source object {k + 1}: 0x{struct.unpack_from('<I', p, 24 + 4 * k)[0]:08X}")
    for k in range(int(sys.argv[2]) if len(sys.argv) > 2 else 4):
        st, e, q, _ = t.command(0x9B, bytes([1]))
        q = bytes(q)
        r = dict(zip(list(range(1, 0x11)) + list(range(0x3C, 0x43)), q))
        print(f"raw {k}: sw0 {r.get(2, 0):02x} sw1 {r.get(3, 0):02x} power {r.get(0x0B, 0):02x} "
              f"status0 {r.get(0x40, 0):02x} status1 {r.get(0x41, 0):02x}  ({q.hex()})")
        time.sleep(0.27)
finally:
    t.close()
