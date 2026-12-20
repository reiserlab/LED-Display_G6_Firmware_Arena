"""Single-LED hold current on one panel (panel firmware with HOLD_SINGLE_LED 0x04), arena_10-10 v2.

Needs an arena build with -DBENCH_PANEL_RAW (PANEL_RAW_CMD 0xD7, provisional, bench only).

  pixi run python bench-10-10-v2/single_led.py <port> get <panel>             bank-window record (0x06)
  ... hold <panel> <row> <col> [hold_10ms]                                    one hold, no measurement
  ... measure <panel> <rows> <cols> [--hold 30] [--repeat 1] [--fast]         lit minus dark per LED, CSV in logs/
        --fast: 100 ms hold, 50 ms lit window, one 80 ms dark window shared by neighboring LEDs
        rows / cols: lists like 0-3 or 0,5,19

Holds stay short and step along pixel rows (panel firmware note: the LED and its column resistor carry the
full peak current during a hold).
"""
import os
import struct
import sys
import time

sys.path.insert(0, ".")
from tests.transport import SerialTransport  # noqa: E402

RAW, GET_POWER = 0xD7, 0x9B
MA_PER_COUNT = 3300.0 / 4095.0 / 0.492


def parity(msg):
    msg = bytearray(msg)
    msg[0] &= 0x7F
    if sum(bin(b).count("1") for b in msg) & 1:
        msg[0] |= 0x80
    return bytes(msg)


def crc8(data):
    crc = 0xFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x2F) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def raw(t, panel, msg, read_len=0):
    st, echo, p, _ = t.command(RAW, bytes([panel, read_len]) + parity(msg), timeout=3.0)
    if st != 0:
        raise RuntimeError(f"0xD7 status {st}: {bytes(p)!r}")
    return bytes(p)


def realign(buf, n):
    for bits in range(3):
        out = bytes(((buf[i] << bits) | (buf[i + 1] >> (8 - bits))) & 0xFF if bits else buf[i] for i in range(n))
        if crc8(out[:-1]) == out[-1]:
            return out, bits
    return None, None


def get_windows(t, panel):
    buf = raw(t, panel, [0x03, 0x06, 0, 0, 0], 24)
    rep, bits = realign(buf, 22)
    if rep is None:
        print("no valid reply:", buf.hex(" ")); return None
    pl = rep[1:21]
    act = struct.unpack_from("<4H", pl, 3); sto = struct.unpack_from("<4H", pl, 12)
    print(f"panel {panel}: status {rep[0]:02X} format {pl[0]} flags {pl[1]:02X} (shift {bits} bit) "
          f"active mode {pl[2]} windows {act} ns; stored mode {pl[11]:02X} windows {sto}")
    return pl


def window(t):
    st, echo, p, _ = t.command(GET_POWER, b"\x02", timeout=2.0)
    if st != 0 or len(bytes(p)) != 12:
        raise RuntimeError(f"IMON window (0x{GET_POWER:02X} 02) status {st}: {bytes(p)!r}")
    n, total, lo, hi = struct.unpack_from("<IIHH", bytes(p), 0)
    return (total / n if n else float("nan")), n, lo, hi


def mean_over(t, seconds):
    window(t); time.sleep(seconds)
    return window(t)


def plist(text):
    out = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += range(int(a), int(b or a) + 1)
    return out


def main():
    port, what, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    t = SerialTransport(port); t.open()
    try:
        panel = int(args[0])
        if what == "get":
            get_windows(t, panel)
        elif what == "hold":
            raw(t, panel, [0x03, 0x04, int(args[1]), int(args[2]), int(args[3]) if len(args) > 3 else 0])
        elif what == "measure":
            rows, cols = plist(args[1]), plist(args[2])
            hold = int(args[args.index("--hold") + 1]) if "--hold" in args else 30
            rep = int(args[args.index("--repeat") + 1]) if "--repeat" in args else 1
            fast = "--fast" in args
            if fast and "--hold" not in args:
                hold = 10
            # fast: 50 ms lit window in a 100 ms hold, one 80 ms dark window shared by neighboring LEDs.
            lit_s = hold * 0.01 - (0.05 if fast else 0.08)
            dark_s, settle_s, end_s = (0.08, 0.02, 0.04) if fast else (0.15, 0.03, 0.12)
            if lit_s <= 0:
                sys.exit(f"--hold {hold} is too short: needs more than {5 if fast else 8} (x 10 ms)")
            os.makedirs("bench-10-10-v2/logs", exist_ok=True)
            out = time.strftime("bench-10-10-v2/logs/single_led_%Y%m%d_%H%M%S.csv")
            t_start = time.time()
            with open(out, "w") as f:
                f.write("panel,row,col,rep,dark_before_mA,lit_mA,dark_after_mA,led_mA,n_lit,lit_min,lit_max\n")
                window(t); time.sleep(0.2)
                for k in range(rep):
                    d1 = None
                    for r in rows:
                        line = []
                        for c in cols:
                            d0 = d1 if (fast and d1 is not None) else mean_over(t, dark_s)[0]
                            raw(t, panel, [0x03, 0x04, r, c, hold])
                            time.sleep(settle_s)
                            lit, n, lo, hi = mean_over(t, lit_s)
                            time.sleep(end_s)                      # the hold ends
                            d1 = mean_over(t, dark_s)[0]
                            led = (lit - (d0 + d1) / 2) * MA_PER_COUNT
                            f.write(f"{panel},{r},{c},{k},{d0 * MA_PER_COUNT:.2f},{lit * MA_PER_COUNT:.2f},"
                                    f"{d1 * MA_PER_COUNT:.2f},{led:.2f},{n},{lo},{hi}\n")
                            f.flush()
                            line.append(led)
                        print(f"row {r:2d}: " + " ".join(f"{v:5.1f}" for v in line))
            print(f"{rep * len(rows) * len(cols)} holds in {time.time() - t_start:.0f} s")
            print("->", out)
            raw(t, panel, [0x03, 0x06, 0, 0, 0], 24)   # any message: ends a hold still running
    finally:
        t.close()


if __name__ == "__main__":
    main()
