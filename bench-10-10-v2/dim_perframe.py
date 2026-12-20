"""Light points for the panel "per-frame dim scan" test image (panel branch mreiser/panel-dim-linear).

  pixi run python bench-10-10-v2/dim_perframe.py <port> --panel 3 [--trigger-hz 8000] [--out FILE]

On this image the frame command chooses the scan: a frame of the 0x34 family runs the dim scan, a frame of the 0x30
family the normal scan. The controller writes its display mode (0x1B) into the low 2 bits of the command, so the
panel gets 0x34 / 0x35 / 0x36 / 0x37 (dim One-shot / Persistent / Triggered / Gated) or 0x30..0x33. 0xDD action 0,
mode 0 only loads the dim unit table (build default 53 40 53 33). After every 0xDD the script reads page 0 and
stops unless mode and values are as sent and (flags & 0xC1) is 0x41 (mode 0) or 0x01 (mode 1). It never sends
action 1 or 2.

Steps P0..P10, M, K1, K2, K3 (and L, a row-loading pattern) of dim-scan-perframe-bench-request-2026-12-20.md. Every point is lit minus dark at one
sensor setting, only the one panel lit. P9 (Triggered, Gated) needs trigger edges on Digital IO 2: start
ad3_trigger.py first and give --trigger-hz, or the Triggered rows are reported as "no trigger source".
Cleanup: dim table back to 53 40 53 33, then scan mode 1 with the panel's starting table, display mode, refresh
rate and DIO role as found.

Before the first frame the panel must match the image on the controller's SD card (0xC9; --skip-image-check).
Limits (Codex review 2026-12-20): P3, P4 and P6 show that no table command is needed between a dim and a normal
frame; every point still starts from all-off (three dark frames) and a display mode command, so they are not a
direct frame-to-frame switch (dim_transition.py is). The dim table at the start is taken to be the build default.
"""
import argparse
import signal
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import Rig, Log, cmd, SET_STD, SET_DISPLAY_MODE, GET_DISPLAY_MODE  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from tests.panel_diag_codec import parse_diag  # noqa: E402

SHORT = list(lt.LADDER)
LONG = [(0.5, 255, 1499), (2, 255, 1499), (8, 255, 1499), (32, 255, 1499), (32, 255, 3999), (128, 255, 3999)]
DIM, NORMAL = 0x34, 0x30
SET_REFRESH, GET_REFRESH, GET_PANEL_DIAG, VERIFY = 0x16, 0x17, 0xD6, 0xC9
DEFAULT_DIM, T_MIN, T_BAL = (53, 40, 53, 33), (33, 33, 33, 33), (73, 67, 93, 60)
MODE_NAME = ("one-shot", "persistent", "triggered", "gated")


def diag(rig, panel):
    st, _, data, _ = rig.t.command(GET_PANEL_DIAG, bytes([panel]), timeout=5.0)
    if st != 0:
        raise SystemExit(f"0xD6 refused: {bytes(data).decode(errors='replace')}")
    return parse_diag(bytes(data))


def counters(d):
    return (d.queue_drops, d.errors_shown, d.frames_skipped, d.scan_faults)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--panel", type=int, required=True)
    ap.add_argument("--trigger-hz", type=float, default=0, help="trigger rate running on Digital IO 2 (0 = none)")
    ap.add_argument("--skip-image-check", action="store_true")
    ap.add_argument("--darks", type=int, default=6)
    ap.add_argument("--out")
    a = ap.parse_args()
    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [a.panel])
    rig.all_off()
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]
    rate_before = cmd(t, GET_REFRESH)[:2]
    roles = cmd(t, lt.GET_DIO_ROLE)

    def page0():
        p = cmd(t, lt.GET_PAGE, [a.panel])
        if p[0] != 0 or p[1] != 1:
            raise SystemExit(f"panel {a.panel}: no standard table reply (status {p[0]}, format {p[1]})")
        return p[2], p[3], struct.unpack_from("<4H", p, 4)

    log = Log(a.out or time.strftime("bench-10-10-v2/logs/dim-perframe_%Y%m%d_%H%M%S.csv"))
    loaded = [DEFAULT_DIM]   # the dim unit table the panel holds
    std = [None]             # the standard table the panel runs now
    start_table = [None]     # ... and at the start (set by preflight; cleanup restores it)
    d_start = [None]

    def preflight():
        cmd(t, SET_DISPLAY_MODE, [lt.MODE_PERSIST])
        if not a.skip_image_check:
            st, _, msg, _ = t.command(VERIFY, bytes([a.panel]), timeout=120.0)
            if st != 0:
                raise SystemExit(f"panel {a.panel} does not run the image on the SD card: "
                                 f"{bytes(msg).decode(errors='replace')} (or --skip-image-check)")
        flags, start_mode, w = page0()
        print(f"P0   page 0: scan mode {start_mode}, table {w}, flags 0x{flags:02X}")
        if start_mode != 1 or flags & 0xC1 != 0x01:
            raise SystemExit("P0 failed: want scan mode 1 and (flags & 0xC1) == 0x01 (wrong image, or a dim table set?)")
        std[0] = start_table[0] = w
        d_start[0] = diag(rig, a.panel)
        print(f"     diagnostics: {d_start[0]}")
        return w

    def set_table(mode, w):
        """Display must be stopped. 0xDD action 0 with the read-back check of this image."""
        rig.set_table(SET_STD, w, mode)
        f, m, got = page0()
        want = 0x41 if mode == 0 else 0x01
        if (m, got) != (mode, tuple(w)) or f & 0xC1 != want:
            raise SystemExit(f"after 0xDD mode {mode} {w}: panel reads mode {m} {got} flags 0x{f:02X}, "
                             f"want (flags & 0xC1) == 0x{want:02X}")
        (loaded if mode == 0 else std)[0] = tuple(w)

    N = [None]

    def stream(family, level, duty, pattern):
        # The other panels always get a dark frame of the NORMAL family: their firmware does not know the dim
        # commands and shows its error pattern on them (run 1: a constant floor of N/18.6 under every dim frame).
        # Row-loading pattern: lit where (row // 2 + column // 4) % 2 == pattern (50 LEDs of every type each).
        n = lt.N
        dark = lt.build_block(NORMAL, lt.pack_gray_16([[0] * n for _ in range(n)], duty))
        lit = lt.build_block(family, lt.pack_gray_16(
            [[level if pattern is None or (row // 2 + col // 4) % 2 == pattern else 0 for col in range(n)]
             for row in range(n)], duty))
        frame = b"FR\x00\x00" + b"".join(lit if (i + 1) in rig.panels else dark for i in range(rig.panel_count))
        rig.t._send(bytes([lt.STREAM_FRAME, len(frame) & 0xFF, len(frame) >> 8]) + frame)
        st, _, payload, _ = lt.parse_response(rig.t._recv_raw(timeout=4.0))
        if st != 0:
            raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")

    def point(step, family, dmode, level, duty=255, hz=None, table=None, note="", expect=None, pattern=None):
        """table = (scan mode, values) to set before the frame, or None (no command but the frame)."""
        def show():
            if table is not None:
                set_table(*table)
            if hz:
                cmd(t, SET_REFRESH, [hz & 0xFF, hz >> 8])
            cmd(t, SET_DISPLAY_MODE, [dmode])
            stream(family, level, duty, pattern)   # the controller rewrites the low 2 bits with the display mode
        long_ = duty < 255 or dmode != 1
        ladder = LONG if long_ else SHORT
        if lt.LADDER is not ladder:
            lt.LADDER = ladder
            rig.set_step(3)
        r = rig.point(show, settle=0.3)
        ran = int.from_bytes(cmd(t, GET_REFRESH)[:2], "little")
        if N[0] is None:
            N[0] = r["vis"]
        opcode = (family & 0xFC) | dmode
        what = (f"family 0x{family:02X} display mode {dmode} ({MODE_NAME[dmode]}) = opcode 0x{opcode:02X}; "
                f"dim table {loaded[0]}, standard {std[0]}" + (f"; refresh {ran} Hz" if dmode == 0 else "")
                + (f"; {note}" if note else ""))
        log.add(test="dim-perframe", label=f"{step} {what}", windows=" ".join(map(str, loaded[0] if family == DIM else std[0])),
                duty=duty, level=level, **r)
        rel = r["vis"] / N[0]
        e = f"  x{r['vis'] / expect:.3f} of expected" if expect else ""
        print(f"{step:4s} 0x{opcode:02X} lvl {level:2d} duty {duty:3d} {' '.join(map(str, loaded[0] if family == DIM else std[0])):>22s} "
              f"VIS {r['vis']:11.4g}  {('N/%.1f' % (1 / rel)) if rel > 2e-5 else 'dark (%.1e N)' % rel:>14s}{e}  "
              f"gain {r['gain']} x {r['tint_ms']:.0f} ms, {r['frac'] * 100:.1f} % FS{' SAT' if r['sat'] else ''}"
              + (f"  [{note}]" if note else ""))
        return r["vis"]

    try:
        own = preflight()
        n = point("P1", NORMAL, 1, 15)
        point("P1", NORMAL, 1, 1, expect=n / 15)
        p2 = point("P2", DIM, 1, 15)
        for lv in (12, 8, 4, 2, 1):
            point("P2", DIM, 1, lv, expect=p2 * lv / 15)
        point("P3", NORMAL, 1, 15, expect=n, note="no table command between P2 and P3")
        point("P4", DIM, 1, 15, expect=p2)
        p5 = point("P5", DIM, 1, 15, table=(0, T_MIN))
        point("P5", DIM, 1, 1, expect=p5 / 15)
        point("P6", NORMAL, 1, 15, expect=n, note="dim table loaded")
        for d in (128, 53):
            point("P7", DIM, 1, 15, duty=d, expect=p5 * d / 255)
        rig.all_off()
        d0 = diag(rig, a.panel)
        p8 = point("P8", DIM, 0, 15, hz=200, expect=p5 * 200 / 966.6)
        point("P8", DIM, 0, 1, hz=200, expect=p8 / 15)
        rig.all_off()
        d1 = diag(rig, a.panel)
        print(f"     P8 counters (drops, errors shown, frames skipped, scan faults): {counters(d0)} -> {counters(d1)}"
              f"{'  CHANGED' if counters(d0) != counters(d1) else '  unchanged'}")
        cmd(t, SET_REFRESH, rate_before)
        # P9: Triggered and Gated. Digital IO 2 = trigger input.
        cmd(t, lt.SET_DIO_ROLE, [2, 1])
        src = f"trigger {a.trigger_hz:g} Hz on Digital IO 2" if a.trigger_hz else "NO trigger source"
        d0 = diag(rig, a.panel)
        for dm in (2, 3):
            point("P9a", NORMAL, dm, 15, note=f"control, {src}")
        for dm in (2, 3):
            point("P9b", DIM, dm, 15, note=src)
        rig.all_off()
        d1 = diag(rig, a.panel)
        print(f"     P9 counters: {counters(d0)} -> {counters(d1)}{'  CHANGED' if counters(d0) != counters(d1) else '  unchanged'}")
        point("P10", DIM, 1, 15, table=(0, DEFAULT_DIM), expect=p2)
        # M: the balanced N/15 table, gray scale, then One-shot at 200 Hz, then the row-loading pattern.
        m = point("M", DIM, 1, 15, table=(0, T_BAL))
        for lv in (8, 4, 2, 1):
            point("M", DIM, 1, lv, expect=m * lv / 15)
        mo = point("M", DIM, 0, 15, hz=200, expect=m * 200 / 966.6)
        point("M", DIM, 0, 1, hz=200, expect=mo / 15)
        cmd(t, SET_REFRESH, rate_before)
        for pat in (0, 1):
            point("L", DIM, 1, 15, expect=m / 2, pattern=pat, note=f"lit where (row // 2 + column // 4) % 2 == {pat}")
        # Color balance: one LED type at a time, normal against dim.
        k1 = []
        for k in range(4):
            k1.append(point(f"K1{'vbgy'[k]}", NORMAL, 1, 15, table=(1, tuple(own[i] if i == k else 0 for i in range(4)))))
        rig.all_off()
        set_table(1, own)
        k2 = []
        for k in range(4):
            k2.append(point(f"K2{'vbgy'[k]}", DIM, 1, 15, table=(0, tuple(DEFAULT_DIM[i] if i == k else 0 for i in range(4)))))
        k3 = []
        for k in range(4):
            k3.append(point(f"K3{'vbgy'[k]}", DIM, 1, 15, table=(0, tuple(T_BAL[i] if i == k else 0 for i in range(4)))))
        print("     K2 / K1 per LED type (default dim table): "
              + ", ".join(f"{lt.BANKS[k]} {k2[k] / k1[k]:.4f}" for k in range(4)))
        print("     K3 / K1 per LED type (73 67 93 60):       "
              + ", ".join(f"{lt.BANKS[k]} {k3[k] / k1[k]:.4f}" for k in range(4)))
        print(f"     sum of K1 / N = {sum(k1) / n:.3f}, sum of K2 / P2 = {sum(k2) / p2:.3f}, sum of K3 / M = {sum(k3) / m:.3f}")
        for ladder, nm in ((SHORT, "short"), (LONG, "long")):
            step = len(ladder) - 1
            lt.LADDER = ladder
            vals = []
            for _ in range(a.darks):
                d = rig.point(lambda: None, fixed_step=step)
                log.add(test="dim-perframe", label=f"dark repeat {nm} step {step}", windows="", duty=0, level=0, **d)
                vals.append(d["vis"])
            mean = sum(vals) / len(vals)
            sd = (sum((v - mean) ** 2 for v in vals) / max(1, len(vals) - 1)) ** 0.5
            g, at, ast = ladder[step]
            print(f"dark minus dark, gain {g} x {(at + 1) * (ast + 1) * 2.78e-3:.0f} ms: mean {mean:+.3g}, sd {sd:.3g}"
                  f"  = N / {N[0] / sd if sd else float('inf'):.0f}")
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        problems = []
        steps = [("all-off", rig.all_off), ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])),
                 ("refresh rate", lambda: cmd(t, SET_REFRESH, rate_before)),
                 ("DIO 2 role", lambda: cmd(t, lt.SET_DIO_ROLE, [2, roles[2]]))]
        if start_table[0] is not None:   # the panel passed preflight: put both tables back, each on its own
            start = start_table[0]
            steps += [("dim table", lambda: set_table(0, DEFAULT_DIM)),      # a mode-1 set does not reset the dim table
                      ("standard table", lambda: set_table(1, start))]
        for what, f in steps:
            try:
                if what == "all-off":
                    t._ser.reset_input_buffer()
                f()
            except (SystemExit, Exception) as e:   # noqa: BLE001  keep going with the other steps
                problems.append(f"{what}: {e}")
        try:
            if d_start[0] is not None:
                d_end = diag(rig, a.panel)
                print(f"diagnostics at the end: {d_end}")
                print(f"counters over the run: {counters(d_start[0])} -> {counters(d_end)}")
            rig.s.power_off()
        except (SystemExit, Exception) as e:   # noqa: BLE001
            problems.append(f"final diagnostics / sensor: {e}")
        log.f.close()
        t.close()
        if problems:
            print("CLEANUP FAILED:\n  " + "\n  ".join(problems))
            raise SystemExit(2)
        print(f"panel {a.panel}: dim table {DEFAULT_DIM}, scan mode 1, table {std[0]}; display stopped")


if __name__ == "__main__":
    main()
