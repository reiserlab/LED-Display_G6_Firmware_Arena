"""Does a faulted Qwiic bus disturb the display, and does the bus come back?

Run with the display in ALL_ON while a bus line is held low by hand (a jumper
from the SDA or SCL pad of any Qwiic breakout to GND), then again after the
jumper is removed. Each run sends scans and transfers for `--seconds` and
reports, per command, the reply status and how long the reply took, plus the
display frame rate and the controller's worst 1 s loop gap.

    pixi run python scripts/qwiic_fault.py                   # healthy bus (baseline / after the fault)
    pixi run python scripts/qwiic_fault.py --expect fault    # with a line held low

Pass criteria
  healthy: every scan and transfer returns status 0.
  fault:   every scan and transfer returns status 4 within --max-reply-ms,
           and the frame rate stays within 0.5 % of the refresh rate.

Leaves the display stopped. Read-only on the sensors (ACK probes and scans).
"""

import argparse
import statistics
import sys
import time

from qwiic_probe import open_transport  # noqa: F401  (adds repo root to sys.path)
from qwiic_display_soak import frames_sent  # noqa: E402
from tests.commands import ALL_ON_CMD, GET_I2C_SCAN_CMD, I2C_TRANSFER_CMD, STOP_DISPLAY_CMD  # noqa: E402
from tests.test_health import read_health  # noqa: E402


def timed(t, cmd, params=b""):
    t0 = time.perf_counter()
    st, _, payload, _ = t.command(cmd, params, timeout=3.0)
    return st, (time.perf_counter() - t0) * 1e3, bytes(payload)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port")
    ap.add_argument("--ip")
    ap.add_argument("--expect", choices=("healthy", "fault"), default="healthy")
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--probe-addr", type=lambda s: int(s, 0), default=None,
                    help="address to ACK-probe (default: first address in the scan, or 0x10 under a fault)")
    ap.add_argument("--max-reply-ms", type=float, default=150.0)
    args = ap.parse_args()

    t, link = open_transport(args)
    try:
        st, _, _, _ = t.command(ALL_ON_CMD)
        assert st == 0, "ALL_ON refused"
        time.sleep(1.2)

        addr = args.probe_addr
        scans, xfers, loop_max = [], [], []
        last_scan = b""
        f0, t0 = frames_sent(t), time.monotonic()
        next_health = t0 + 1.0
        while time.monotonic() - t0 < args.seconds:
            st, ms, payload = timed(t, GET_I2C_SCAN_CMD)
            scans.append((st, ms))
            if st == 0:
                last_scan = payload[1:]
                if addr is None and last_scan:
                    addr = last_scan[0]
            for _ in range(5):
                st, ms, _ = timed(t, I2C_TRANSFER_CMD, bytes([addr if addr is not None else 0x10, 0, 0]))
                xfers.append((st, ms))
            if time.monotonic() >= next_health:
                loop_max.append(read_health(t).loop_max_1s_us)
                next_health += 1.0
        f1, t1 = frames_sent(t), time.monotonic()
        t.command(STOP_DISPLAY_CMD)
    finally:
        t.close()

    fps = (f1 - f0) / (t1 - t0)

    def summary(name, rows):
        by_status = {}
        for st, _ in rows:
            by_status[st] = by_status.get(st, 0) + 1
        ms = [m for _, m in rows]
        print(f"  {name:9s} n={len(rows):4d}  status counts {by_status}  "
              f"reply ms median {statistics.median(ms):.1f} max {max(ms):.1f}")
        return by_status, max(ms)

    print(f"# {link}: expect {args.expect}; display ALL_ON for {t1 - t0:.1f} s")
    scan_status, scan_max = summary("scan", scans)
    xfer_status, xfer_max = summary("transfer", xfers)
    print(f"  display   {f1 - f0} frames, {fps:.2f} /s")
    if loop_max:
        print(f"  loop gap  worst 1 s window: median {int(statistics.median(loop_max))} us, max {max(loop_max)} us")
    if last_scan:
        print("  last scan " + " ".join(f"0x{a:02X}" for a in last_scan))

    want = 0 if args.expect == "healthy" else 4
    problems = []
    if set(scan_status) != {want}:
        problems.append(f"scan status {scan_status}, expected only {want}")
    if set(xfer_status) != {want}:
        problems.append(f"transfer status {xfer_status}, expected only {want}")
    if args.expect == "fault" and max(scan_max, xfer_max) > args.max_reply_ms:
        problems.append(f"slowest reply {max(scan_max, xfer_max):.0f} ms > {args.max_reply_ms:g} ms")
    if abs(fps / round(fps) - 1.0) > 0.005:
        problems.append(f"frame rate {fps:.2f} /s is off the refresh rate")
    if problems:
        sys.exit("FAIL: " + "; ".join(problems))
    print("PASS")


if __name__ == "__main__":
    main()
