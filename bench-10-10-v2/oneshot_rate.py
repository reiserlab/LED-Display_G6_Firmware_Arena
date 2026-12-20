"""Dim mode: light of one-shot frames against refresh rate, gray level and duty (AS7343 on the Qwiic jack).

  pixi run python bench-10-10-v2/oneshot_rate.py <port> [panel]

In one-shot display mode (0x1B mode 0) a panel shows each frame it gets once. The controller re-sends a
streamed frame at its refresh rate (SET_REFRESH_RATE 0x16, 400 Hz by default for Gray_16 on this board), so
the light follows the controller's refresh rate and not the rate at which the host streams (bench 2026-12-20:
0, 100, 200 and 400 host frames a second gave the same light). Each point sets the refresh rate, streams one
frame and reads the sensor; two points also stream from the host at 200 frames a second to show that it makes
no difference. Every point is lit minus dark at the same sensor setting; the reference is the same frame in
Persistent mode. The refresh rate and display mode are put back at the end.
"""
import csv
import sys
import time

sys.path.insert(0, "."); sys.path.insert(0, "bench-10-10-v2")
from tests.transport import SerialTransport, parse_response  # noqa: E402
from tests.test_stream_trigger import pack_gray_16, build_block  # noqa: E402
import light_tests as L  # noqa: E402

MODE_ONESHOT = 0
SET_REFRESH, GET_REFRESH = 0x16, 0x17
CMD_ONESHOT = 0x30   # per-panel command id of a one-shot Gray_16 block (0x31 persist, 0x32 triggered)


def frame_bytes(rig, panel_cmd, level, duty):
    dark = build_block(panel_cmd, pack_gray_16([[0] * L.N for _ in range(L.N)], duty))
    lit = build_block(panel_cmd, pack_gray_16([[level] * L.N for _ in range(L.N)], duty))
    frame = b"FR\x00\x00" + b"".join(lit if (i + 1) in rig.panels else dark for i in range(rig.panel_count))
    return bytes([L.STREAM_FRAME, len(frame) & 0xFF, len(frame) >> 8]) + frame


def send(t, msg):
    t._send(msg)
    st, _, payload, _ = parse_response(t._recv_raw(timeout=4.0))
    if st != 0:
        raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")


def streamed_read(rig, msg, fps):
    """Stream `msg` at `fps` (0 = one frame only) around one sensor measurement. Returns (reading, achieved fps)."""
    t = rig.t
    period = 1.0 / fps if fps else None
    sent = []
    t0 = time.perf_counter()

    def pump(until):
        while True:
            now = time.perf_counter()
            if now >= until:
                return
            if period is None:
                if not sent:
                    send(t, msg); sent.append(time.perf_counter())
                time.sleep(min(0.01, until - now))
                continue
            due = t0 + len(sent) * period
            if now >= due:
                send(t, msg); sent.append(time.perf_counter())   # behind schedule: catch up, the count stays right
            else:
                time.sleep(min(due - now, until - now, 0.002))

    pump(time.perf_counter() + 0.3)           # running before the sensor starts
    a = time.perf_counter()
    rig.s.start()
    pump(a + rig.s.frame_ms / 1000.0 + 0.15)  # through the whole integration
    b = time.perf_counter()
    r = rig.s.collect(timeout=3.0)
    n = sum(1 for x in sent if a <= x <= b)
    return r, (n / (b - a) if fps else 0.0)


def main():
    t = SerialTransport(sys.argv[1]); t.open()
    panel = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    rig = L.Rig(t, [panel])
    rig.all_off()
    mode_before = L.cmd(t, L.GET_DISPLAY_MODE)[0]
    rate_before = L.cmd(t, GET_REFRESH)[:2]
    scan_mode, table = rig.std_table(panel)
    f = open(time.strftime("bench-10-10-v2/logs/oneshot-rate_%Y%m%d_%H%M%S.csv"), "w", newline="")
    out = csv.writer(f)
    out.writerow(["state", "refresh_hz", "host_fps", "level", "duty", "gain", "tint_ms", "lit_raw", "dark_raw", "frac",
                  "vis", "rel_nominal", "expected_rel", "ratio", "ma"])
    try:
        # Reference: the same frame in Persistent mode (the panel rescans it by itself).
        L.cmd(t, L.SET_DISPLAY_MODE, [L.MODE_PERSIST])
        ref = rig.point(lambda: rig.stream(L.CMD_PERSIST, 15, 255))
        nominal = ref["vis"]
        print(f"table {table}, panel {panel}")
        print(f"Persistent, level 15, duty 255: VIS {nominal:.4g} = nominal ({ref['frac'] * 100:.0f} % FS, {ref['ma']:.0f} mA)")
        out.writerow(["persistent", "", "", 15, 255, ref["gain"], f"{ref['tint_ms']:.1f}", f"{ref['vis_raw']:.0f}",
                      f"{ref['vis_dark_raw']:.0f}", f"{ref['frac']:.4f}", f"{nominal:.6g}", 1, 1, 1, f"{ref['ma']:.1f}"])
        L.cmd(t, L.SET_DISPLAY_MODE, [MODE_ONESHOT])
        # (controller refresh Hz, host frames a second (0 = one frame), gray level, duty)
        points = [(400, 0, 15, 255), (400, 200, 15, 255), (200, 0, 15, 255), (200, 400, 15, 255), (100, 0, 15, 255),
                  (50, 0, 15, 255),
                  (200, 0, 8, 255), (200, 0, 4, 255), (200, 0, 2, 255), (200, 0, 1, 255), (200, 0, 1, 128),
                  (200, 0, 1, 64), (100, 0, 1, 255), (50, 0, 1, 255), (50, 0, 1, 128)]
        scans = None   # the panel's own Persistent scan rate, from the first point
        print(f"{'refresh':>8s} {'host fps':>8s} {'lvl':>3s} {'duty':>4s} {'VIS':>10s} {'1/nominal':>10s} {'expected':>9s} {'ratio':>6s}  sensor")
        for hz, fps, level, duty in points:
            step = 5 if hz >= 400 else 6
            rig.set_step(step)
            rig.all_off(); time.sleep(0.05)
            L.cmd(t, SET_REFRESH, [hz & 0xFF, hz >> 8])
            got_hz = int.from_bytes(L.cmd(t, GET_REFRESH)[:2], "little")
            dark = rig.read()
            msg = frame_bytes(rig, CMD_ONESHOT, level, duty)
            lit, got = streamed_read(rig, msg, fps)
            ma = rig.imon()
            rig.all_off()
            vis = (lit["vis"] - dark["vis"]) / rig.exposure
            rel = vis / nominal
            frac = max(max(lit["spectral"].values()), lit["vis"]) / lit["full_scale"]
            if scans is None:
                scans = got_hz / rel   # refreshes a second that would equal Persistent
            exp = got_hz / scans * level / 15 * duty / 255
            ratio = rel / exp
            print(f"{got_hz:8d} {got:8.1f} {level:3d} {duty:4d} {vis:10.4g} {('1/%.0f' % (1 / rel)) if rel > 1e-5 else 'dark':>10s} "
                  f"{exp:9.5f} {ratio:6.3f}  gain {L.LADDER[step][0]} x {rig.s.tint_ms:.0f} ms, {frac * 100:.1f} % FS"
                  f"{'  SATURATED' if frac >= 0.98 else ''}")
            out.writerow(["one-shot", got_hz, f"{got:.2f}", level, duty, L.LADDER[step][0], f"{rig.s.tint_ms:.1f}",
                          f"{lit['vis']:.0f}", f"{dark['vis']:.0f}", f"{frac:.4f}", f"{vis:.6g}", f"{rel:.6g}",
                          f"{exp:.6g}", f"{ratio:.4f}", f"{ma:.1f}"])
            f.flush()
        print(f"one-shot refreshes a second that would equal Persistent light: {scans:.0f}")
    finally:
        rig.all_off()
        L.cmd(t, L.SET_DISPLAY_MODE, [mode_before])
        L.cmd(t, SET_REFRESH, rate_before)
        rig.s.power_off()
        f.close(); t.close()
        print("display stopped, display mode back to", mode_before, "refresh rate back to", int.from_bytes(rate_before, "little"), "Hz")


if __name__ == "__main__":
    main()
