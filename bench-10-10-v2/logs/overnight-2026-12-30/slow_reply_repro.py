"""Reproduce the reply that did not come within 1 s (keep-and-mark run, 02:07): time every 0xA4 /
0xA5 read at five Analog Out levels, with and without a test calibration in force. On a slow or
missing reply: read the health record at once. Opens the serial port; stores a method-3 test
calibration when `cal` is given and clears it at the end. With `cal` it refuses a board that
holds a real calibration or points that are not committed (the guard of cal_keep_mark.py), and
it clears only when it got as far as writing.

    pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/slow_reply_repro.py <port> <rounds> [cal]
"""
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "scripts")
sys.path.insert(0, "bench-10-10-v2")
import analog_cal as ac  # noqa: E402
import cal_keep_mark as km  # noqa: E402
from tests.test_health import HEALTH_FMT, Health  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402

port, rounds, with_cal = sys.argv[1], int(sys.argv[2]), "cal" in sys.argv[3:]
wrote = False
t = SerialTransport(port)
t.open()


def health():
    st, _, p, _ = t.command(0xCA, timeout=8.0)
    h = Health._make(struct.unpack(HEALTH_FMT, bytes(p)))
    return (f"uptime {h.uptime_ms / 1000:.1f} s, state {h.state}, loop max {h.loop_max_us} us (last second {h.loop_max_1s_us}), "
            f"slow op {h.slow_op} {h.slow_us} us, sd reads {h.sd_reads} max {h.sd_read_max_us} us, sd err {h.sd_err}, "
            f"reset cause 0x{h.reset_cause:X}, busy {h.busy_permille}")


try:
    rec = km.record(t, show=False)        # stops here on a record that is not version 2
    why = km.refusal(["calibrate", "clear"] if with_cal else [], rec, False)
    # The clear at the end cannot tell this run's test calibration from one that was there
    # before: with `cal`, any calibration on the board is a reason not to start.
    if with_cal and not why and any(c["valid"] for c in rec["ch"]):
        why = "an input is calibrated (any method): this run would end by clearing it. Nothing sent."
    if why:
        sys.exit(why)
    km.IN_CONTROL[0] = True
    km.cmd(t, 0x30)
    print("start:", health())
    if with_cal:
        wrote = True                      # from here on the board may hold this run's test calibration
        km.calibrate(t, (1, 2))
    worst, slow, lost, n = 0.0, 0, 0, 0
    for rnd in range(rounds):
        for mv in (500, 1500, 2500, 3500, 4500):
            km.ao(t, mv)
            for _ in range(200):
                for op in (ac.GET_AIN, ac.GET_RAW):
                    t0 = time.monotonic()
                    try:
                        st, echo, p, _ = t.command(op, timeout=3.0)
                    except RuntimeError as e:
                        lost += 1
                        # The late reply may still come and would be read as the answer to the
                        # next command: open the port again before going on.
                        time.sleep(1.0)
                        t.close()
                        t = SerialTransport(port)
                        t.open()
                        print(f"round {rnd} {mv} mV: NO REPLY to 0x{op:02X} in 3 s ({e}); port opened again; {health()}", flush=True)
                        continue
                    dt = time.monotonic() - t0
                    n += 1
                    worst = max(worst, dt)
                    if dt > 0.1 or st != 0 or echo != op:
                        slow += 1
                        print(f"round {rnd} {mv} mV: 0x{op:02X} took {dt * 1000:.0f} ms, status {st}, echo 0x{echo:02X}; {health()}", flush=True)
        print(f"round {rnd + 1} of {rounds}: {n} reads, slowest {worst * 1000:.1f} ms, over 100 ms: {slow}, no reply: {lost}", flush=True)
    print("end:", health())
finally:
    # Every step by itself: one that gets no answer must not keep the others from running.
    def attempt(what, fn):
        try:
            r = fn()
        except Exception as e:      # noqa: BLE001
            print(f"CLEANUP: {what} failed ({e}); check the board by hand", flush=True)
            return None
        if isinstance(r, tuple) and r and r[0] != 0:      # a command that was refused
            print(f"CLEANUP: {what} was refused (status {r[0]}); check the board by hand", flush=True)
        return r

    if km.IN_CONTROL[0]:
        attempt("Analog Out to 0 V", lambda: t.command(km.SET_AO, struct.pack("<H", 0)))
        if wrote:
            for ch in (2, 1):
                attempt(f"clear of the test calibration of Analog In {ch}", lambda ch=ch: t.command(ac.SET_CAL, bytes([ch, ac.A_CLEAR])))
            r = attempt("calibration read-back", lambda: ac.parse_record(bytes(t.command(ac.GET_CAL)[2])))
            print("calibration cleared:", bool(r) and not r["ch"][0]["valid"] and not r["ch"][1]["valid"])
        attempt("Stop", lambda: t.command(0x30))
    attempt("closing the port", t.close)
