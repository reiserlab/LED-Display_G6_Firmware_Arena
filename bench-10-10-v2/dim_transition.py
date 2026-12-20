"""Direct switches between normal (0x30 family) and dim (0x34 family) frames on the per-frame dim image.

  pixi run python bench-10-10-v2/dim_transition.py <port> --dim-panels 1-10 [--sensor-panel 3]

Added after the Codex review of 2026-12-20: in dim_perframe.py and dim_arena.py every point starts from all-off, and
A9 alternates two frames of nearly the same brightness, so neither shows a direct switch well.

T1 / T2 (sensor panel only, Persistent, then One-shot 200 Hz): one frame of a family, 0.5 s, then a frame of the
other family with nothing in between; the light is read on the second frame and compared with that frame from all-off.
T3 (all dim panels, One-shot 200 Hz): a normal level 1 frame and a dim level 1 frame (about 40 times dimmer) sent in
turn at 200 /s in the ratios 1:0, 0:1, 1:1, 2:1 and 1:2; the mean light must follow the ratio. This shows that both
families are shown in the stated share; it does not show the order of single frames (host clock and controller
refresh are not locked).

The dim table is not set: the panels use the table they hold (the build default 53 40 53 33 after cleanup of the
other scripts). Every other panel gets dark 0x30 blocks. Counters of all fitted panels before and after.
"""
import argparse
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import Rig, Log, cmd, SET_DISPLAY_MODE, GET_DISPLAY_MODE  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from tests.panel_diag_codec import parse_diag  # noqa: E402
from dim_arena import LONG, SHORT, DIM, NORMAL, SET_REFRESH, GET_REFRESH, GET_PANEL_DIAG, VERIFY, parse_panels, uniform  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--dim-panels", required=True)
    ap.add_argument("--sensor-panel", type=int, default=3)
    ap.add_argument("--fitted", type=int, default=20)
    ap.add_argument("--out")
    a = ap.parse_args()
    dimset, sp = parse_panels(a.dim_panels), a.sensor_panel
    if sp not in dimset or dimset[0] < 1 or dimset[-1] > a.fitted:
        raise SystemExit("--dim-panels must hold the sensor panel and lie within the fitted panels")
    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [sp])
    rig.all_off()
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]
    rate_before = cmd(t, GET_REFRESH)[:2]
    log = Log(a.out or time.strftime("bench-10-10-v2/logs/dim-transition_%Y%m%d_%H%M%S.csv"))
    dark_block = lt.build_block(NORMAL, lt.pack_gray_16(uniform(0), 255))

    def frame(family, panels, level):
        lit = lt.build_block(family, lt.pack_gray_16(uniform(level), 255))
        return b"FR\x00\x00" + b"".join(lit if p in panels else dark_block for p in range(1, rig.panel_count + 1))

    def send(fr):
        t._send(bytes([lt.STREAM_FRAME, len(fr) & 0xFF, len(fr) >> 8]) + fr)
        st, _, payload, _ = lt.parse_response(t._recv_raw(timeout=4.0))
        if st != 0:
            raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")

    def ctrs():
        out = {}
        for p in range(1, a.fitted + 1):
            st, _, data, _ = t.command(GET_PANEL_DIAG, bytes([p]), timeout=5.0)
            if st != 0:
                raise SystemExit(f"0xD6 panel {p} refused")
            d = parse_diag(bytes(data))
            out[p] = (d.queue_drops, d.errors_shown, d.frames_skipped, d.scan_faults)
        return out

    try:
        for p in dimset:
            st, _, msg, _ = t.command(VERIFY, bytes([p]), timeout=120.0)
            if st != 0:
                raise SystemExit(f"panel {p} does not run the image on the SD card: {bytes(msg).decode(errors='replace')}")
        c0 = ctrs()
        one = {sp}
        for dmode, hz, nm in ((1, None, "Persistent"), (0, 200, "One-shot 200 Hz")):
            lt.LADDER = SHORT if dmode == 1 else LONG
            rig.set_step(3)

            def show(first, second):
                def f():
                    if hz:
                        cmd(t, SET_REFRESH, [hz & 0xFF, hz >> 8])
                    cmd(t, SET_DISPLAY_MODE, [dmode])
                    if first is not None:
                        send(first)
                        time.sleep(0.5)
                    send(second)       # nothing between the two frames
                return f
            fn, fd = frame(NORMAL, one, 15), frame(DIM, one, 15)
            ref_n = rig.point(show(None, fn), settle=0.3)
            ref_d = rig.point(show(None, fd), settle=0.3)
            t1 = rig.point(show(fd, fn), settle=0.3)
            t2 = rig.point(show(fn, fd), settle=0.3)
            for label, r, ref in (("normal from all-off", ref_n, None), ("dim from all-off", ref_d, None),
                                  ("T1 dim then normal, read on normal", t1, ref_n), ("T2 normal then dim, read on dim", t2, ref_d)):
                log.add(test="dim-transition", label=f"{nm}: {label}", windows="", duty=255, level=15, **r)
                print(f"{nm:16s} {label:36s} VIS {r['vis']:10.4g}" + (f"  x{r['vis'] / ref['vis']:.3f} of that frame from all-off" if ref else "")
                      + f"  gain {r['gain']} x {r['tint_ms']:.0f} ms, {r['frac'] * 100:.1f} % FS")
            if hz:
                cmd(t, SET_REFRESH, rate_before)
        rig.all_off()
        c1 = ctrs()
        print("T1/T2 counters, all panels: " + ("unchanged" if c1 == c0 else f"CHANGED {[(p, c0[p], c1[p]) for p in c0 if c0[p] != c1[p]]}"))

        # T3: mean light against the share of normal and dim frames.
        dims = set(dimset)
        fn, fd = frame(NORMAL, dims, 1), frame(DIM, dims, 1)
        lt.LADDER = LONG
        rig.set_step(len(LONG) - 1)
        length = rig.s.frame_ms / 1000.0 + 0.5
        res = {}
        for nn, nd in ((1, 0), (0, 1), (1, 1), (2, 1), (1, 2), (1, 0)):
            rig.all_off()
            time.sleep(0.3)
            dark = rig.read()
            cmd(t, SET_REFRESH, [200, 0])
            cmd(t, SET_DISPLAY_MODE, [0])
            seq = [fn] * nn + [fd] * nd
            send(seq[0])
            rig.s.start()
            t0, k = time.monotonic(), 0
            while time.monotonic() - t0 < length:
                send(seq[k % len(seq)])
                k += 1
                nxt = t0 + k * 0.005
                if nxt > time.monotonic():
                    time.sleep(nxt - time.monotonic())
            el = time.monotonic() - t0
            lit = rig.s.collect(timeout=3.0)
            v = (lit["vis"] - dark["vis"]) / rig.exposure
            first = (nn, nd) not in res
            res.setdefault((nn, nd), v)
            exp = (nn * res[(1, 0)] + nd * res[(0, 1)]) / (nn + nd) if (0, 1) in res and (1, 0) in res else None
            print(f"T3 normal:dim {nn}:{nd}{'' if first else ' (repeat)'}  {k} frames in {el:.1f} s  VIS {v:.5g}"
                  + (f"  x{v / exp:.3f} of the share-weighted mean" if exp and nn and nd else "")
                  + (f"  x{v / res[(nn, nd)]:.3f} of the first" if not first else "")
                  + f"  raw {lit['vis']:.0f} dark {dark['vis']:.0f}")
            log.add(test="dim-transition", label=f"T3 normal:dim {nn}:{nd}, {k} frames in {el:.2f} s, One-shot 200 Hz, level 1, "
                    f"panels {dimset[0]}..{dimset[-1]}", windows="", duty=255, level=1, vis=v, expected=exp or "",
                    vis_raw=lit["vis"], vis_dark_raw=dark["vis"], gain=LONG[-1][0], tint_ms=rig.s.tint_ms)
        rig.all_off()
        c2 = ctrs()
        print("T3 counters, all panels: " + ("unchanged" if c2 == c1 else f"CHANGED {[(p, c1[p], c2[p]) for p in c1 if c1[p] != c2[p]]}"))
    finally:
        problems = []
        for what, f in (("all-off", rig.all_off), ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])),
                        ("refresh rate", lambda: cmd(t, SET_REFRESH, rate_before)), ("sensor off", lambda: rig.s.power_off())):
            try:
                if what == "all-off":
                    t._ser.reset_input_buffer()
                f()
            except (SystemExit, Exception) as e:   # noqa: BLE001
                problems.append(f"{what}: {e}")
        log.f.close()
        t.close()
        if problems:
            print("CLEANUP FAILED:\n  " + "\n  ".join(problems))
            raise SystemExit(2)
        print("display stopped; no table was set")


if __name__ == "__main__":
    main()
