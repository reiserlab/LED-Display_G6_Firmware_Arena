"""Full-arena run of the panel "per-frame dim scan" test image (dim-scan-full-arena-bench-request-2026-12-20.md).

  pixi run python bench-10-10-v2/dim_arena.py <port> --dim-panels 1-10 [--sensor-panel 3] [--trigger-hz 8000] [--out FILE]

--dim-panels: the panels that run the per-frame image (v0.5 panels only). Every other panel always gets a dark block
of the 0x30 family: PR 41 images show their error pattern on a 0x34-family block. "Set" below = the dim panels.

Steps A1..A10 and R1..R3. Supply is 5 V / 5 A: no normal frame above level 1 on more than the sensor panel.
The script reads the counters (queue drops, errors shown, frames skipped, scan faults) of every fitted panel before
the first step and after every step and prints any change. It never sends 0xDD action 1 or 2.
Before the first frame every dim panel must match the image on the controller's SD card (0xC9), so a panel without
the dim scan never gets a 0x34-family block (--skip-image-check turns this off).

Limits (Codex review 2026-12-20): the "default" dim table of A2 / A4 is what the panels hold, which is the build
default only if no table was set since the panels booted; the script cannot read it. A9 and A10 show the mean
light and the counters, not the order of the frames on the panels: the host clock and the controller's refresh
are not locked. SET_REFRESH (0x16) leaves the controller with an explicit refresh rate until it is reset.
Cleanup on every dim panel, each read back: dim table 53 40 53 33, then scan mode 1 with the table it had.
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
DEFAULT_DIM, T_BAL = (53, 40, 53, 33), (73, 67, 93, 60)
ONE_SHOT_200 = 200 / 966.6     # One-shot at 200 Hz against Persistent duty 255 (966.6 scans/s, run 1 of dim_scan)
n = lt.N


def parse_panels(s):
    out = []
    for part in s.split(","):
        a, _, b = part.partition("-")
        out += range(int(a), int(b or a) + 1)
    return sorted(set(out))


def uniform(level):
    return [[level] * n for _ in range(n)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--dim-panels", required=True)
    ap.add_argument("--sensor-panel", type=int, default=3)
    ap.add_argument("--fitted", type=int, default=20, help="panels fitted (1..fitted are read for counters)")
    ap.add_argument("--trigger-hz", type=float, default=0)
    ap.add_argument("--skip-image-check", action="store_true")
    ap.add_argument("--seconds", type=float, default=10.0, help="length of A10's moving pattern")
    ap.add_argument("--out")
    a = ap.parse_args()
    dimset = parse_panels(a.dim_panels)
    sp = a.sensor_panel
    if sp not in dimset:
        raise SystemExit("the sensor panel must be one of the dim panels")
    if not dimset or dimset[0] < 1 or dimset[-1] > a.fitted:
        raise SystemExit(f"--dim-panels must be within the fitted panels 1..{a.fitted}")
    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [sp])
    fitted = list(range(1, a.fitted + 1))          # panels with diagnostics; the frame has rig.panel_count blocks
    slots = list(range(1, rig.panel_count + 1))
    rig.all_off()
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]      # reads only before the try: nothing to undo if one fails
    rate_before = cmd(t, GET_REFRESH)[:2]
    roles = cmd(t, lt.GET_DIO_ROLE)

    def page0(p):
        r = cmd(t, lt.GET_PAGE, [p])
        if r[0] != 0 or r[1] != 1:
            raise SystemExit(f"panel {p}: no standard table reply (status {r[0]}, format {r[1]})")
        return r[2], r[3], struct.unpack_from("<4H", r, 4)

    own = {}      # panel -> standard table at the start; cleanup restores the panels listed here

    def diag_all():
        out = {}
        for p in fitted:
            st, _, data, _ = t.command(GET_PANEL_DIAG, bytes([p]), timeout=5.0)
            if st != 0:
                raise SystemExit(f"0xD6 panel {p} refused: {bytes(data).decode(errors='replace')}")
            out[p] = parse_diag(bytes(data))
        return out

    def ctr(d):
        return (d.queue_drops, d.errors_shown, d.frames_skipped, d.scan_faults)

    last, first, findings = [None], [None], []

    def preflight():
        cmd(t, SET_DISPLAY_MODE, [lt.MODE_PERSIST])
        for p in dimset:
            if not a.skip_image_check:
                st, _, msg, _ = t.command(VERIFY, bytes([p]), timeout=120.0)
                if st != 0:
                    raise SystemExit(f"panel {p} does not run the image on the SD card: {bytes(msg).decode(errors='replace')}"
                                     " (put the dim image on the SD card, or --skip-image-check)")
            f, m, w = page0(p)
            if m != 1 or f & 0xC1 != 0x01:
                raise SystemExit(f"panel {p}: page 0 mode {m} flags 0x{f:02X}: want mode 1 and (flags & 0xC1) == 0x01")
            own[p] = w
        print(f"dim panels {dimset}: {'image not checked' if a.skip_image_check else 'image matches the SD card'}, "
              f"page 0 mode 1, (flags & 0xC1) == 0x01, tables {sorted(set(own.values()))}")
        last[0] = first[0] = diag_all()
        print("counters at the start (drops, errors shown, frames skipped, scan faults): "
              + " ".join(f"{p}:{ctr(d)}" for p, d in first[0].items()))

    def check(step):
        rig.all_off()
        now = diag_all()
        ch = [f"panel {p} {ctr(last[0][p])} -> {ctr(now[p])}" for p in fitted if ctr(now[p]) != ctr(last[0][p])]
        print(f"     {step} counters, all {len(fitted)} panels: " + ("unchanged" if not ch else "CHANGED: " + "; ".join(ch)))
        findings.extend(f"{step}: {c}" for c in ch)
        d = {p: now[p].msg_count - last[0][p].msg_count for p in fitted}
        last[0] = now
        return d

    log = Log(a.out or time.strftime("bench-10-10-v2/logs/dim-arena_%Y%m%d_%H%M%S.csv"))
    loaded = [DEFAULT_DIM]

    def set_dim(w):
        for p in dimset:
            rig.set_table(SET_STD, w, 0, runs=[(p, p)])
            f, m, got = page0(p)
            if (m, got) != (0, tuple(w)) or f & 0xC1 != 0x41:
                raise SystemExit(f"panel {p} after 0xDD mode 0 {w}: mode {m} {got} flags 0x{f:02X}")
        loaded[0] = tuple(w)
        print(f"     dim table {w} set and read back on panels {dimset}")

    def restore():
        """Every panel that was touched, each step on its own: one failure does not stop the others."""
        failed = []
        for p in sorted(own):
            for mode, w, want in ((0, DEFAULT_DIM, 0x41), (1, own[p], 0x01)):
                try:
                    rig.set_table(SET_STD, w, mode, runs=[(p, p)])
                    f, m, got = page0(p)
                    if (m, got) != (mode, tuple(w)) or f & 0xC1 != want:
                        raise SystemExit(f"reads mode {m} {got} flags 0x{f:02X}")
                except (SystemExit, Exception) as e:   # noqa: BLE001  keep going: the other panels still need it
                    failed.append(f"panel {p} mode {mode} {w}: {e}")
        return failed

    dark_block = lt.build_block(NORMAL, lt.pack_gray_16(uniform(0), 255))

    def frame(family, grids, duty=255):
        """grids: panel -> 20x20 grid for the lit panels (all of them dim panels when family is DIM)."""
        blocks = [lt.build_block(family, lt.pack_gray_16(grids[p], duty)) if p in grids else dark_block for p in slots]
        return b"FR\x00\x00" + b"".join(blocks)

    def send(fr):
        t._send(bytes([lt.STREAM_FRAME, len(fr) & 0xFF, len(fr) >> 8]) + fr)
        st, _, payload, _ = lt.parse_response(t._recv_raw(timeout=4.0))
        if st != 0:
            raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")

    N = [None]

    def point(step, who, family, level, dmode=1, duty=255, hz=None, expect=None, note=""):
        """who: 'one' = the sensor panel only, 'set' = all dim panels."""
        panels = [sp] if who == "one" else dimset
        fr = frame(family, {p: uniform(level) for p in panels}, duty)

        def show():
            if hz:
                cmd(t, SET_REFRESH, [hz & 0xFF, hz >> 8])
            cmd(t, SET_DISPLAY_MODE, [dmode])
            send(fr)
        ladder = LONG if (duty < 255 or dmode != 1) else SHORT
        if lt.LADDER is not ladder:
            lt.LADDER = ladder
            rig.set_step(3)
        r = rig.point(show, settle=0.3)
        if N[0] is None:
            N[0] = r["vis"]
        op = (family & 0xFC) | dmode
        tab = loaded[0] if family == DIM else own[sp]
        log.add(test="dim-arena", label=f"{step} {who} opcode 0x{op:02X} panels {panels[0]}..{panels[-1]} ({len(panels)})"
                + (f" refresh {hz} Hz" if hz else "") + (f"; {note}" if note else ""),
                windows=" ".join(map(str, tab)), duty=duty, level=level, **r)
        rel = r["vis"] / N[0]
        e = f"  x{r['vis'] / expect:.3f} of expected" if expect else ""
        print(f"{step:4s} {who:3s} 0x{op:02X} lvl {level:2d} duty {duty:3d} {' '.join(map(str, tab)):>22s} "
              f"VIS {r['vis']:11.4g}  {('N/%.1f' % (1 / rel)) if rel > 2e-5 else 'dark (%.1e N)' % rel:>14s}{e}  "
              f"gain {r['gain']} x {r['tint_ms']:.0f} ms, {r['frac'] * 100:.1f} % FS{' SAT' if r['sat'] else ''}  "
              f"{r['ma']:+.0f} mA" + (f"  [{note}]" if note else ""))
        return r["vis"]

    try:
        preflight()
        a1 = {lv: point("A1", "one", NORMAL, lv) for lv in (15, 1)}
        check("A1")
        a2 = {lv: point("A2", "one", DIM, lv) for lv in (15, 1)}
        check("A2")
        a3 = point("A3", "set", NORMAL, 1)
        s3 = a3 / a1[1] - 1
        print(f"     s from A3 = {s3:.4f}")
        check("A3")
        a4 = {lv: point("A4", "set", DIM, lv, expect=a2[lv] * (1 + s3)) for lv in (15, 1)}
        print(f"     s from A4: level 15 {a4[15] / a2[15] - 1:.4f}, level 1 {a4[1] / a2[1] - 1:.4f}  (A3: {s3:.4f})")
        check("A4")
        set_dim(T_BAL)
        a5o = {lv: point("A5", "one", DIM, lv) for lv in (15, 1)}
        a5 = {lv: point("A5", "set", DIM, lv, expect=a5o[lv] * (1 + s3)) for lv in (15, 1)}
        print(f"     s from A5: level 15 {a5[15] / a5o[15] - 1:.4f}, level 1 {a5[1] / a5o[1] - 1:.4f}")
        check("A5")
        a6 = {lv: point("A6", "set", DIM, lv, dmode=0, hz=200, expect=a5[lv] * ONE_SHOT_200) for lv in (15, 1)}
        check("A6")
        cmd(t, SET_REFRESH, rate_before)
        for d in (128, 53):
            point("A7", "set", DIM, 15, duty=d, expect=a5[15] * d / 255)
        check("A7")
        cmd(t, lt.SET_DIO_ROLE, [2, 1])
        src = f"trigger {a.trigger_hz:g} Hz on Digital IO 2" if a.trigger_hz else "NO trigger source"
        for dm in (2, 3):
            point("A8", "set", DIM, 15, dmode=dm, note=src)
        check("A8")
        cmd(t, SET_DISPLAY_MODE, [lt.MODE_PERSIST])

        # A9: One-shot 200 Hz, a normal level 1 frame and a dim level 15 frame in turn, light over one sensor frame.
        f_norm = frame(NORMAL, {p: uniform(1) for p in dimset})
        f_dim = frame(DIM, {p: uniform(15) for p in dimset})
        a3o = point("A9n", "set", NORMAL, 1, dmode=0, hz=200, expect=a3 * ONE_SHOT_200, note="One-shot reference for A9")
        lt.LADDER = LONG
        rig.set_step(len(LONG) - 1)
        rig.all_off()
        time.sleep(0.3)
        dark = rig.read()["vis"]
        cmd(t, SET_REFRESH, [200, 0])
        cmd(t, SET_DISPLAY_MODE, [0])
        send(f_norm)
        rig.s.start()
        t0, k = time.monotonic(), 0
        length = max(10.0, rig.s.frame_ms / 1000.0 + 0.5)
        while time.monotonic() - t0 < length:
            send(f_dim if k % 2 else f_norm)
            k += 1
            nxt = t0 + k * 0.005
            if nxt > time.monotonic():
                time.sleep(nxt - time.monotonic())
        el = time.monotonic() - t0
        lit = rig.s.collect(timeout=3.0)["vis"]
        v9 = (lit - dark) / rig.exposure
        exp9 = 0.5 * a3o + 0.5 * a6[15]
        print(f"A9   alternating 0x30 level 1 / 0x34 level 15, One-shot 200 Hz: {k} frames in {el:.1f} s = {k / el:.0f} /s; "
              f"VIS {v9:.4g} = N/{N[0] / v9:.1f}, x{v9 / exp9:.3f} of expected (half of A9n plus half of A6 level 15)")
        log.add(test="dim-arena", label=f"A9 alternating, {k} frames in {el:.2f} s", windows=" ".join(map(str, T_BAL)),
                duty=255, level=15, vis=v9, expected=exp9)
        check("A9")

        # A10: a square grating around the dim panels' row, 8 columns period, moving one column per frame.
        for nm, family, hi in (("A10n", NORMAL, 1), ("A10d", DIM, 15)):
            frames = [frame(family, {p: [[hi if (((p - 1) % 10) * n + c + ph) // 4 % 2 == 0 else 0 for c in range(n)]
                                         for _ in range(n)] for p in dimset}) for ph in range(8)]
            cmd(t, SET_REFRESH, [200, 0])
            cmd(t, SET_DISPLAY_MODE, [0])
            t0, k, late = time.monotonic(), 0, 0
            while time.monotonic() - t0 < a.seconds:
                send(frames[k % 8])
                k += 1
                nxt = t0 + k * 0.005
                if nxt > time.monotonic():
                    time.sleep(nxt - time.monotonic())
                else:
                    late += 1
            el = time.monotonic() - t0
            dm = check(nm)
            print(f"{nm} grating 0x{family | 0:02X} family levels {hi}/0, One-shot at 200 Hz: {k} frames sent in {el:.2f} s "
                  f"= {k / el:.0f} /s ({late} late); panel messages over the step (not a count of frames shown): "
                  f"dim panels {min(dm[p] for p in dimset)}..{max(dm[p] for p in dimset)}")
            log.add(test="dim-arena", label=f"{nm} grating, {k} frames in {el:.2f} s, {late} late", windows="", duty=255, level=hi)
        cmd(t, SET_REFRESH, rate_before)
        cmd(t, SET_DISPLAY_MODE, [lt.MODE_PERSIST])

        # Range fill-ins, sensor panel only.
        for d in (128, 53):
            for lv in (15, 1):
                point("R1", "one", DIM, lv, duty=d, expect=a5o[lv] * d / 255)
        check("R1")
        set_dim(DEFAULT_DIM)
        for lv in (15, 1):
            point("R2", "one", DIM, lv, dmode=0, hz=200, expect=a2[lv] * ONE_SHOT_200)
        check("R2")
        cmd(t, SET_REFRESH, rate_before)
        for lv in (4, 2, 1):
            point("R3", "one", NORMAL, lv, expect=a1[15] * lv / 15)
        check("R3")
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        problems = []
        for what, f in (("all-off", rig.all_off), ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])),
                        ("refresh rate", lambda: cmd(t, SET_REFRESH, rate_before)),
                        ("DIO 2 role", lambda: cmd(t, lt.SET_DIO_ROLE, [2, roles[2]]))):
            try:
                if what == "all-off":
                    t._ser.reset_input_buffer()
                f()
            except (SystemExit, Exception) as e:   # noqa: BLE001
                problems.append(f"{what}: {e}")
        problems += restore()
        try:
            if first[0]:
                end = diag_all()
                print("counters at the end:   " + " ".join(f"{p}:{ctr(d)}" for p, d in end.items()))
                same = all(ctr(end[p]) == ctr(first[0][p]) for p in fitted)
                print("over the run: " + ("no counter changed on any panel" if same else "CHANGED: " + "; ".join(
                    f"panel {p} {ctr(first[0][p])} -> {ctr(end[p])}" for p in fitted if ctr(end[p]) != ctr(first[0][p]))))
            if findings:
                print("findings by step:\n  " + "\n  ".join(findings))
        except (SystemExit, Exception) as e:   # noqa: BLE001
            problems.append(f"final counters: {e}")
        try:
            rig.s.power_off()
        except (SystemExit, Exception) as e:   # noqa: BLE001
            problems.append(f"sensor power-off: {e}")
        log.f.close()
        t.close()
        if problems:
            print("CLEANUP FAILED:\n  " + "\n  ".join(problems))
            raise SystemExit(2)
        print(f"panels {sorted(own)}: dim table {DEFAULT_DIM}, scan mode 1 with the starting table; display stopped")


if __name__ == "__main__":
    main()
