"""Range image (counted scan only, last byte = range): bench steps of range-scan-bench-request-2026-12-20.md.

  pixi run python -u bench-10-10-v2/range_scan.py <port> --panel 3 --steps REF --image tg2   (BEFORE the flash, on tg2)
  pixi run python -u bench-10-10-v2/range_scan.py <port> --panel 3 --steps RG1,RG2,...    (after the flash)

On the range image the last byte of a display command is a range: 0 full, 1 = 1/2, 2 = 1/4, 3 = 1/8, 4 = 1/16, any
other value dark. 0x34..0x37 do not exist. This script NEVER sends the dim-table request (0xDD mode 0) after the
flash: on this image it sets scan mode 0. Only REF sends it, and REF refuses to run unless told --image tg2.
Only the sensor panel is lit; other panels get a dark block. References in --refs (JSON): B15 (0x31 BCM, tg2),
C15 / C1 (0x35 with 513 660 1073 753, tg2), R<range>_<level> (Persistent on the range image).
"""
import argparse
import json
import os
import signal
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import Rig, Log, cmd, SET_STD, SET_TRIG, SET_DISPLAY_MODE, GET_DISPLAY_MODE, SET_DIO_ROLE, GET_DIO_ROLE  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from tests.panel_diag_codec import parse_diag  # noqa: E402
from dim_arena import LONG, DIM, NORMAL, SET_REFRESH, GET_REFRESH, GET_PANEL_DIAG, uniform  # noqa: E402
from dim_tg import AD3, full_scale  # noqa: E402
from single_led import raw as panel_raw  # noqa: E402  (PANEL_RAW 0xD7: the controller's 0xDF cannot send the 0x07 flags byte)

n = lt.N
TF = (513, 660, 1073, 753)
CH = ("F1_405", "FZ_450", "FXL_600", "F6_640")     # violet, blue, yellow, red slots mostly


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--panel", type=int, default=3)
    ap.add_argument("--fitted", type=int, default=20)
    ap.add_argument("--steps", required=True)
    ap.add_argument("--image", default="range", choices=("range", "tg2"))
    ap.add_argument("--refs", default="bench-10-10-v2/logs/range-refs_20261220.json")
    ap.add_argument("--out")
    a = ap.parse_args()
    sp, steps = a.panel, a.steps.split(",")
    if ("REF" in steps) != (a.image == "tg2") or ("REF" in steps and len(steps) > 1):
        raise SystemExit("REF runs alone and only with --image tg2 (before the flash); every other step only on the range image")
    refs = json.load(open(a.refs)) if os.path.exists(a.refs) else {}

    def keep(key, r):
        refs[key] = {"vis": r["vis"], "frac": r["frac"], "step": r["step"], "vis_raw": r["vis_raw"]}
        json.dump(refs, open(a.refs, "w"), indent=1)

    def need(key):
        if key not in refs:
            raise SystemExit(f"reference {key} missing in {a.refs}")
        return refs[key]["vis"]

    ad3 = AD3()
    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [sp])
    rig.all_off()
    lt.LADDER = LONG
    rig.set_step(3)
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]
    rate_before = cmd(t, GET_REFRESH)[:2]
    roles = cmd(t, GET_DIO_ROLE)
    log = Log(a.out or time.strftime("bench-10-10-v2/logs/range-scan_%Y%m%d_%H%M%S.csv"))
    dark_block = lt.build_block(NORMAL, lt.pack_gray_16(uniform(0), 0))   # no lit pixel is dark at any range; a byte above 6 is refused by the controller
    trig_before = [None]

    def frame(family, grid, last):
        lit = lt.build_block(family, lt.pack_gray_16(grid, last))
        return b"FR\x00\x00" + b"".join(lit if p == sp else dark_block for p in range(1, rig.panel_count + 1))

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

    last_c = [None]

    def check(step):
        rig.all_off()
        now = ctrs()
        ch = [f"panel {p} {last_c[0][p]} -> {now[p]}" for p in now if now[p] != last_c[0][p]]
        print(f"     {step} counters, all {len(now)} panels: " + ("unchanged" if not ch else "CHANGED: " + "; ".join(ch)), flush=True)
        last_c[0] = now

    def point(step, dmode, level, last, family=NORMAL, expect=None, note="", grid=None):
        op = (family & 0xFC) | dmode
        fr = frame(family, grid or uniform(level), last)

        def show():
            cmd(t, SET_DISPLAY_MODE, [dmode])
            send(fr)
        r = rig.point(show, settle=0.3)
        net = r["vis_raw"] - r["vis_dark_raw"]
        log.add(test="range-scan", label=f"{step} opcode 0x{op:02X} last byte {last} AD3 {ad3.state}" + (f"; {note}" if note else ""),
                windows="", duty=last, level=level, expected=expect or "", **r)
        b15 = refs.get("B15", {}).get("vis")
        print(f"{step:5s} 0x{op:02X} lvl {level:2d} last byte {last:3d} AD3 {ad3.state:>6s}  VIS {r['vis']:11.5g}"
              + (f"  {r['vis'] / b15:9.6f} B15" if b15 else "") + (f"  x{r['vis'] / expect:.4f} of expected" if expect else "")
              + f"  net {net:6.0f}  gain {r['gain']} x {r['tint_ms']:.0f} ms, {r['frac'] * 100:.1f} % FS{' SAT' if r['sat'] else ''}  ch "
              + " ".join(f"{r[k]:.4g}" for k in CH) + (f"  [{note}]" if note else ""), flush=True)
        return r

    def streamed(step, frames, rate, dmode, hz, ref, expect, note):
        """frames in turn at `rate` a second; ref = a reference entry that sets the sensor step; two sensor frames."""
        k_peak = ref["frac"] * full_scale(LONG[ref["step"]]) / ref["vis_raw"]
        stp = 0
        for i, s in enumerate(LONG):
            if k_peak * expect * (s[0] * (s[1] + 1) * (s[2] + 1) * 2.78e-3) / full_scale(s) < 0.5:
                stp = i
        rig.set_step(stp)
        rig.all_off()
        time.sleep(0.3)
        dark = rig.read()
        if hz:
            cmd(t, SET_REFRESH, [hz & 0xFF, hz >> 8])
        cmd(t, SET_DISPLAY_MODE, [dmode])
        send(frames[0])
        vs, k, late, el, frac = [], 0, 0, 0.0, 0.0
        for _ in range(2):
            rig.s.start()
            t0, k0 = time.monotonic(), k
            length = rig.s.frame_ms / 1000.0 + 0.5
            while time.monotonic() - t0 < length:
                send(frames[k % len(frames)])
                k += 1
                nxt = t0 + (k - k0) / rate
                wait = nxt - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                else:
                    late += 1
            el += time.monotonic() - t0
            lit = rig.s.collect(timeout=3.0)
            peak = max(max(lit["spectral"].values()), *[v for kk, v in lit["channels"].items() if kk.startswith("VIS")])
            frac = max(frac, peak / lit["full_scale"])
            vs.append((lit["vis"] - dark["vis"]) / rig.exposure)
        rig.all_off()
        if hz:
            cmd(t, SET_REFRESH, rate_before)
        v = sum(vs) / 2
        print(f"{step:5s} {note}: {k} frames in {el:.2f} s = {k / el:.0f} /s ({late} late)  VIS {v:.5g} ({vs[0]:.5g}, {vs[1]:.5g})  "
              f"x{v / expect:.4f} of expected  net {lit['vis'] - dark['vis']:.0f}  {frac * 100:.1f} % FS{' SAT' if frac > 0.95 else ''}", flush=True)
        log.add(test="range-scan", label=f"{step} {note}; asked {rate} /s got {k / el:.1f} /s, {late} late", windows="", duty="", level="",
                expected=expect, vis=v, vis_raw=lit["vis"], vis_dark_raw=dark["vis"], gain=LONG[stp][0], tint_ms=rig.s.tint_ms, frac=frac)

    def pattern(k, level=15):
        return [[level if (row // 2 + col // 4) % 2 == k else 0 for col in range(n)] for row in range(n)]

    def page0(p):
        r = cmd(t, lt.GET_PAGE, [p])
        return r[2], r[3], struct.unpack_from("<4H", r, 4)

    def set_trig(w):
        if trig_before[0] is None:
            found = rig.trig_table(sp)
            if found[2] is not None or not found[0] & 8:      # refused: nothing is kept, so cleanup writes nothing
                raise SystemExit(f"panel {sp}: page 1 {found}: only the derived table with nothing stored is handled")
            trig_before[0] = found
        rig.all_off()
        rig.set_table(SET_TRIG, w, runs=[(sp, sp)])
        if rig.trig_table(sp)[1] != tuple(w):
            raise SystemExit(f"Triggered table {w} not read back")

    def pages(step, want_ck=None, want_act=None, want_table=None, want_flags=None):
        """Pages 1 and 2 of the sensor panel: Triggered flags, active edge flags, table, stored flags, checksum."""
        r1, r2 = cmd(t, lt.GET_PAGE, [sp, 1]), cmd(t, lt.GET_PAGE, [sp, 2])
        tab, ck = struct.unpack_from("<4H", r1, 4), r2[19] | r2[20] << 8
        bad = [w for w, ok in (("checksum", want_ck in (None, ck)), ("active flags", want_act in (None, r1[3])),
                               ("table", want_table in (None, tab)), ("flags", want_flags in (None, r1[2]))) if not ok]
        print(f"{step:5s} page 1 flags 0x{r1[2]:02X} active edge flags {r1[3]} table {tab} stored flags 0x{r1[12]:02X}; "
              f"page 2 checksum 0x{ck:04X}  " + ("as expected" if not bad else "NOT AS EXPECTED: " + ", ".join(bad)), flush=True)
        if bad:                                  # a wrong page must not become the reference of a later step
            raise SystemExit(f"{step}: pages not as expected: {', '.join(bad)}")
        return True

    def trig_raw(step, payload_hex):
        """Panel command 0x07 with the exact payload bytes of the request, display dark first."""
        if trig_before[0] is None:
            found = rig.trig_table(sp)
            if found[2] is not None or not found[0] & 8:      # refused: nothing is kept, so cleanup writes nothing
                raise SystemExit(f"panel {sp}: page 1 {found}: only the derived table with nothing stored is handled")
            trig_before[0] = found
        rig.all_off()
        time.sleep(0.2)
        panel_raw(t, sp, bytes([0x03, 0x07]) + bytes.fromhex(payload_hex))
        time.sleep(0.1)
        print(f"{step:5s} sent 0x07 payload {payload_hex}", flush=True)

    TB = (2000, 2300, 3500, 2400)
    touched_dim = False
    try:
        cmd(t, SET_DIO_ROLE, [2, 1])
        first = last_c[0] = ctrs()
        f0, m0, w0 = page0(sp)
        print(f"panel {sp}: page 0 flags 0x{f0:02X} mode {m0} table {w0}; page 1 {rig.trig_table(sp)}; counters {sorted(set(first.values()))}; "
              f"steps {steps}; image {a.image}", flush=True)
        if m0 != 1:
            raise SystemExit("page 0 is not mode 1")
        for step in steps:
            if step == "REF":                       # tg2 only: BCM and counted references at the range-0 pulse widths
                keep("B15", point("REF", 1, 15, 255, note="B15: 0x31 BCM"))
                rig.all_off()
                touched_dim = True
                rig.set_table(SET_STD, TF, 0, runs=[(sp, sp)])
                keep("C15", point("REF", 1, 15, 255, family=DIM, note="C15: 0x35 513 660 1073 753"))
                keep("C1", point("REF", 1, 1, 255, family=DIM, note="C1"))
                print(f"     REF C15 / B15 = {need('C15') / need('B15'):.5f}; C1 x 15 / C15 = {need('C1') * 15 / need('C15'):.4f}", flush=True)
            elif step == "RG1":
                for pg in (0, 1, 2):
                    r = cmd(t, lt.GET_PAGE, [sp, pg])
                    print(f"RG1   page {pg}: status {r[0]} format {r[1]} flags 0x{r[2]:02X} bytes {r[3:21].hex(' ')}", flush=True)
            elif step == "RG2":
                for rg in range(5):
                    r = point("RG2", 1, 15, rg, expect=need("C15") / 2 ** rg)
                    keep(f"R{rg}_15", r)
                    if rg == 0:
                        base = r
                    print("     RG2 range %d / range 0 x %d: VIS %.4f; channels %s" % (rg, 2 ** rg, r["vis"] / base["vis"] * 2 ** rg,
                          " ".join(f"{r[k] / base[k] * 2 ** rg:.4f}" for k in CH)), flush=True)
            elif step == "RG3":
                for rg in (4, 0, 2):
                    for level in (8, 4, 2, 1):
                        r = point("RG3", 1, level, rg, expect=need(f"R{rg}_15") * level / 15)
                        if level == 1:
                            keep(f"R{rg}_1", r)
            elif step == "RG4":
                for b in (5, 16, 128, 255):
                    point("RG4", 1, 15, b, note="expect dark")
            elif step == "RG5":
                for fps in (200, 400):
                    for rg in (0, 2, 4):
                        for level in (15, 1):
                            key = f"R{rg}_{level}"
                            if key not in refs:
                                continue
                            streamed("RG5", [frame(NORMAL, uniform(level), rg)], fps, 0, fps, refs[key], need(key) * fps / 1000.0,
                                     f"0x30 One-shot {fps} Hz, same frame {fps} /s, range {rg} level {level}")
            elif step == "RG6":                     # One-shot, two patterns in turn: the changing-frame case
                ad3.set(None)
                for rg in (0, 4):
                    st = [point("RG6s", 1, 15, rg, grid=pattern(k), note=f"Persistent still pattern {k}, range {rg}") for k in (0, 1)]
                    mean = (st[0]["vis"] + st[1]["vis"]) / 2
                    for fps in (200, 400):
                        streamed("RG6", [frame(NORMAL, pattern(0), rg), frame(NORMAL, pattern(1), rg)], fps, 0, fps, st[0],
                                 mean * fps / 1000.0, f"0x30 One-shot {fps} Hz, two patterns in turn {fps} /s, range {rg}")
            elif step == "RG7":
                for rg in (0, 3):
                    blk = lt.build_block(0x10, lt.pack_gray_2(uniform(1), rg)) if hasattr(lt, "pack_gray_2") else None
                    if blk is None:
                        print("RG7   not run: no gray_2 packer in light_tests", flush=True)
                        break
            elif step == "RG8":
                ad3.set(8000)
                rig.all_off()
                base = None
                for rg in range(5):
                    r = point("RG8", 2, 15, rg, note="Triggered, derived table")
                    base = base or r
                    print("     RG8 range %d / range 0 x %d: VIS %.4f; channels %s" % (rg, 2 ** rg, r["vis"] / base["vis"] * 2 ** rg,
                          " ".join(f"{r[k] / base[k] * 2 ** rg:.4f}" for k in CH)), flush=True)
                    if rg in (0, 4):
                        point("RG8", 2, 1, rg, expect=r["vis"] / 15, note="level 1")
            elif step == "RG9":
                rig.all_off()
                base = None
                for rate in (8000, 16000, 32000):
                    ad3.set(rate)
                    r = point("RG9", 2, 15, 0, note="Triggered, derived table")
                    base = base or r["vis"]
                    print(f"     RG9 {rate} Hz: {r['vis'] / base / (rate / 8000):.4f} of the 8 kHz value x {rate // 8000}", flush=True)
            elif step == "RG10":
                ad3.set(8000)
                set_trig((2000, 2300, 3500, 2400))
                for rg in (0, 2):
                    point("RG10", 2, 15, rg, note="Triggered table 2000 2300 3500 2400")
            elif step == "RG11":
                ad3.set("high")
                rig.all_off()
                for rg in range(5):
                    point("RG11", 3, 15, rg, expect=need(f"R{rg}_15"), note="gate HIGH")
                ad3.set("low")
                point("RG11", 3, 15, 0, note="gate LOW, expect dark")
                ad3.set(500)
                point("RG11", 3, 15, 2, expect=need("R2_15") / 2, note="gate 500 Hz")
            elif step == "RG12":
                ad3.set(None)
                st = [point("RG12s", 1, 15, 0, grid=pattern(k), note=f"still pattern {k}") for k in (0, 1)]
                mean = (st[0]["vis"] + st[1]["vis"]) / 2
                for fps in (200, 400):
                    streamed("RG12", [frame(NORMAL, pattern(0), 0), frame(NORMAL, pattern(1), 0)], fps, 1, None, st[0], mean,
                             f"0x31 Persistent, two patterns in turn {fps} /s, range 0")
            elif step == "RG13":
                ad3.set(8000)
                set_trig((12000, 12000, 12000, 11800))
                point("RG13", 2, 15, 0, note="Triggered table 12000 12000 12000 11800, expect lit")
            elif step == "RG17":
                ad3.set(8000)
                pages("RG17", want_ck=0x5790)
                trig_raw("RG17", "00 00 D0 07 FC 08 AC 0D 60 09 FB")
                pages("RG17", 0x7305, 0, TB, 0x01)
                keep("TBF", point("RG17", 2, 15, 0, note="Triggered TB falling edge 8 kHz"))
            elif step == "RG18":
                trig_raw("RG18", "00 01 D0 07 FC 08 AC 0D 60 09 D2")
                pages("RG18", 0xB562, 1, TB, 0x01)
                ad3.set(8000)
                point("RG18", 2, 15, 0, expect=refs.get("TBF", {}).get("vis"), note="Triggered TB rising edge 8 kHz")
                for lvl in ("low", "high"):
                    ad3.set(lvl)
                    point("RG18", 2, 15, 0, note=f"rising edge, trigger held {lvl}, expect dark")
                ad3.set(8000)
            elif step == "RG19":
                trig_raw("RG19", "00 02 D0 07 FC 08 AC 0D 60 09 A9")
                print("RG19  reserved flag bit sent: PE05 glyph expected (errors_shown may count 1); waiting 6 s", flush=True)
                time.sleep(6.0)
                pages("RG19", 0xB562, 1, TB, 0x01)
            elif step == "RG21":
                trig_raw("RG21", "02 00 D0 07 FC 08 AC 0D 60 09 ED")
                pages("RG21", 0x5790, 0, (2567, 3300, 5367, 3767), 0x09)
            else:
                raise SystemExit(f"unknown step {step}")
            check(step)
        now = ctrs()
        print("RG16 counters over the run, all panels: " + ("unchanged" if now == first else
              "CHANGED " + "; ".join(f"panel {p} {first[p]} -> {now[p]}" for p in now if now[p] != first[p])), flush=True)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        problems = []

        def tables_back():
            if trig_before[0] is not None:
                lt.restore_triggered(rig, {sp: trig_before[0]})
            if touched_dim:                      # tg2 only (REF): default dim table, then mode 1 with the standard table
                for mode, w, want in ((0, (53, 40, 53, 33), 0x41), (1, w0, 0x01)):
                    rig.set_table(SET_STD, w, mode, runs=[(sp, sp)])
                    f, m, got = page0(sp)
                    if (m, got) != (mode, tuple(w)) or f & 0xC1 != want:
                        raise SystemExit(f"panel {sp} mode {mode}: reads mode {m} {got} flags 0x{f:02X}")

        for what, f in (("all-off", rig.all_off), ("tables", tables_back), ("refresh rate", lambda: cmd(t, SET_REFRESH, rate_before)),
                        ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])),
                        ("AD3 off", lambda: ad3.set(None)),      # before the role: W1 must not drive an output pin
                        ("Digital IO role", lambda: cmd(t, SET_DIO_ROLE, [2, roles[2]])),
                        ("sensor off", lambda: rig.s.power_off())):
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
        print("display stopped; Triggered table as at the start; AD3 off" + ("; default dim table and mode 1 (tg2)" if touched_dim else "; no 0xDD sent"))


if __name__ == "__main__":
    main()
