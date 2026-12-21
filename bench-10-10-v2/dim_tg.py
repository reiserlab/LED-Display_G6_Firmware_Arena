"""HISTORICAL as a program: for the dim60-tg images only. Do NOT run it against the range / range2 / floor2 images
(it sends the dim-table request 0xDD mode 0, which sets scan mode 0 there). Later scripts import only AD3 and
full_scale from it.

Counted (dim) scan in Triggered (0x36) and Gated (0x37): bench steps of dim-scan-trig-gated-bench-request-2026-12-20.md.

  pixi run python -u bench-10-10-v2/dim_tg.py <port> --panel 3 --steps R1,R2,TR1,... [--refs FILE] [--out FILE]

Images: bankon-v05-dim60-tg.bin on panels 1..10, bankon-v04-dim60-tg.bin on 11..20 (checked at the flash, not here).
The AD3 (W1 -> Digital IO 2) is driven from here through ad3_trigger.py: a square wave as trigger or gate, or a
steady high / low level. Only the sensor panel is lit (V steps: panels 11..20 together); every other panel gets a
dark block. Sensor: LONG ladder, lit minus dark from all-off at one setting.

References are kept in --refs (JSON) so that steps can run in more than one call: N (R1), P[table] (R2, 0x35 level 15
duty 255 in Persistent). Expected light of a 0x36 frame at trigger rate f: P[table / 15] x f / 20000 (each LED is lit
once per 20 edges; Persistent scans 1000 times a second on this image).

Tables: dim unit table = 0xDD mode 0, action 0; Triggered table = 0xDF, action 0; back to the derived Triggered table
with action 2 (only on panels whose page 1 showed nothing stored at the start, checked). Order: all-off -> table ->
read-back -> frame. Cleanup: Triggered tables as at the start, default dim table, mode 1 with the starting table,
display mode and Digital IO role as before, AD3 output off.
"""
import argparse
import json
import os
import select
import signal
import struct
import subprocess
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import Rig, Log, cmd, SET_STD, SET_TRIG, SET_DISPLAY_MODE, GET_DISPLAY_MODE, SET_DIO_ROLE, GET_DIO_ROLE  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from tests.panel_diag_codec import parse_diag  # noqa: E402
from dim_arena import LONG, DIM, NORMAL, GET_PANEL_DIAG, parse_panels, uniform  # noqa: E402

AD3_PY, AD3_SCRIPT = "/opt/homebrew/bin/python3.14", "bench-10-10-v2/ad3_trigger.py"
n = lt.N
TABLES = {"TF": (513, 660, 1073, 753), "TA": (173, 207, 327, 227), "TB": (133, 153, 233, 160), "TD": (73, 67, 93, 60),
          "T33": (33, 33, 33, 33), "DER": (173, 220, 360, 253)}
TRIG = {"TF": (7700, 9900, 16100, 11300), "TA": (2600, 3100, 4900, 3400), "TB": (2000, 2300, 3500, 2400),
        "TD": (1100, 1000, 1400, 900), "T33": (500, 500, 500, 500), "DER": None}
DER_TRIG = (2567, 3300, 5367, 3767)
V04_DIM, V04_TRIG = (53, 47, 73, 153), (795, 705, 1095, 2295)
ALL = ("R1,R2,TR1,TR2,TR4,TR6,TR8,GA1,GA2,GA5,GA7,R4,R3,TR3,TR5,TR7,TR9,TR10,TR1T,GA3,GA4,GA6,GA8,GA9,V")


def full_scale(setting):
    _, atime, astep = setting
    return min(65535, (atime + 1) * (astep + 1))


class AD3:
    def __init__(self):
        self.proc, self.state = None, "off"

    def set(self, arg):
        """arg: a rate in Hz, 'high', 'low', or None (output off)."""
        if str(arg) == self.state:
            return
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc = None
        self.state = "off"
        if arg is None:
            return
        self.proc = subprocess.Popen([AD3_PY, AD3_SCRIPT, str(arg)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        ready, _, _ = select.select([self.proc.stdout], [], [], 20.0)      # a stalled AD3 start must not hang a shutdown
        line = self.proc.stdout.readline().strip() if ready else "no output in 20 s"
        if not line.startswith("W1:"):
            self.proc.kill()
            self.proc = None
            raise SystemExit(f"AD3 output not started ({arg}): {line}")
        self.state = str(arg)
        time.sleep(0.4)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--panel", type=int, default=3)
    ap.add_argument("--v04-panels", default="11-20")
    ap.add_argument("--fitted", type=int, default=20)
    ap.add_argument("--steps", default=ALL)
    ap.add_argument("--refs", default="bench-10-10-v2/logs/tg-refs_20261220.json")
    ap.add_argument("--out")
    a = ap.parse_args()
    sp, v04 = a.panel, parse_panels(a.v04_panels)
    steps = a.steps.split(",")
    refs = json.load(open(a.refs)) if os.path.exists(a.refs) else {}

    def keep(key, value):
        refs[key] = value
        json.dump(refs, open(a.refs, "w"), indent=1)

    def need(key):
        if key not in refs:
            raise SystemExit(f"reference {key} is missing: run R1 / R2 first (--refs {a.refs})")
        return refs[key]

    ad3 = AD3()
    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [sp])
    rig.all_off()
    lt.LADDER = LONG
    rig.set_step(3)
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]
    roles = cmd(t, GET_DIO_ROLE)
    log = Log(a.out or time.strftime("bench-10-10-v2/logs/dim-tg_%Y%m%d_%H%M%S.csv"))
    dark_block = lt.build_block(NORMAL, lt.pack_gray_16(uniform(0), 255))
    own_std, trig_before = {}, {}          # panels this run set a table on -> what they had
    cur = {}                               # (panel, kind) -> table now loaded by this run

    def page0(p):
        r = cmd(t, lt.GET_PAGE, [p])
        if r[0] != 0 or r[1] != 1:
            raise SystemExit(f"panel {p}: no standard table reply (status {r[0]}, format {r[1]})")
        return r[2], r[3], struct.unpack_from("<4H", r, 4)

    def set_std(panels, mode, w):
        """mode 0: dim unit table; mode 1: standard table."""
        for p in panels:
            if cur.get((p, mode)) == tuple(w):
                continue
            if p not in own_std:
                f, m, got = page0(p)
                if m != 1 or f & 0xC1 != 0x01:
                    raise SystemExit(f"panel {p}: page 0 mode {m} flags 0x{f:02X}: want mode 1 and (flags & 0xC1) == 0x01")
                own_std[p] = got
            rig.set_table(SET_STD, w, mode, runs=[(p, p)])
            f, m, got = page0(p)
            if (m, got) != (mode, tuple(w)) or f & 0xC1 != (0x41 if mode == 0 else 0x01):
                raise SystemExit(f"panel {p} after 0xDD mode {mode} {w}: reads mode {m} {got} flags 0x{f:02X}")
            cur[(p, mode)] = tuple(w)

    def set_trig(panels, w):
        """w None: back to the derived table (session table dropped)."""
        for p in panels:
            if p not in trig_before:
                trig_before[p] = rig.trig_table(p)
                f, _, stored = trig_before[p]
                if stored is not None or not f & 8:
                    raise SystemExit(f"panel {p}: page 1 flags 0x{f:02X} stored {stored}: this script only handles panels "
                                     "that run the derived table with nothing stored")
            if cur.get((p, "trig"), "start") == (tuple(w) if w else None) or (w is None and (p, "trig") not in cur):
                continue
            if w is None:
                rig.set_table(SET_TRIG, (0, 0, 0, 0), action=2, runs=[(p, p)])
                f, act, _ = rig.trig_table(p)
                if not f & 8 or act != trig_before[p][1]:
                    raise SystemExit(f"panel {p}: after the erase page 1 reads flags 0x{f:02X} {act}")
            else:
                rig.set_table(SET_TRIG, w, runs=[(p, p)])
                f, act, _ = rig.trig_table(p)
                if act != tuple(w):
                    raise SystemExit(f"panel {p}: Triggered table {w} reads back {act} flags 0x{f:02X}")
            cur[(p, "trig")] = tuple(w) if w else None

    def frame(family, panels, grid, duty=255):
        lit = lt.build_block(family, lt.pack_gray_16(grid, duty))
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

    last = [None]

    def check(step):
        rig.all_off()
        now = ctrs()
        ch = [f"panel {p} {last[0][p]} -> {now[p]}" for p in now if now[p] != last[0][p]]
        print(f"     {step} counters, all {len(now)} panels: " + ("unchanged" if not ch else "CHANGED: " + "; ".join(ch)), flush=True)
        last[0] = now

    def pattern(k, level=15):
        return [[level if (row // 2 + col // 4) % 2 == k else 0 for col in range(n)] for row in range(n)]

    def point(step, family, dmode, level=15, duty=255, panels=None, grid=None, expect=None, note="", tab=""):
        op = (family & 0xFC) | dmode
        fr = frame(family, panels or {sp}, grid or uniform(level), duty)

        def show():
            cmd(t, SET_DISPLAY_MODE, [dmode])
            send(fr)
        r = rig.point(show, settle=0.3)
        net = r["vis_raw"] - r["vis_dark_raw"]
        N = refs.get("N")
        log.add(test="dim-tg", label=f"{step} opcode 0x{op:02X} AD3 {ad3.state}" + (f"; {note}" if note else ""), windows=tab,
                duty=duty, level=level, expected=expect or "", **r)
        print(f"{step:5s} 0x{op:02X} lvl {level:2d} duty {duty:3d} {tab:>24s} AD3 {ad3.state:>6s}  VIS {r['vis']:11.5g}"
              + (f"  {r['vis'] / N:8.5f} N" if N else "") + (f"  x{r['vis'] / expect:.4f} of expected" if expect else "")
              + f"  net {net:6.0f}  gain {r['gain']} x {r['tint_ms']:.0f} ms, {r['frac'] * 100:.1f} % FS{' SAT' if r['sat'] else ''}"
              + (f"  [{note}]" if note else ""), flush=True)
        return r

    def streamed(step, family, dmode, rate, tab):
        """Two half-lit patterns in turn at `rate` frames a second against the mean of the two still patterns."""
        st = [point(step + "s", family, dmode, grid=pattern(k), note=f"still pattern {k}", tab=tab) for k in (0, 1)]
        mean, ref = (st[0]["vis"] + st[1]["vis"]) / 2, st[0]
        k_peak = ref["frac"] * full_scale(LONG[ref["step"]]) / ref["vis_raw"]
        stp = 0
        for i, s in enumerate(LONG):
            if k_peak * mean * (s[0] * (s[1] + 1) * (s[2] + 1) * 2.78e-3) / full_scale(s) < 0.5:
                stp = i
        frames = [frame(family, {sp}, pattern(0)), frame(family, {sp}, pattern(1))]
        for r_ in rate:
            rig.set_step(stp)
            rig.all_off()
            time.sleep(0.3)
            dark = rig.read()
            cmd(t, SET_DISPLAY_MODE, [dmode])
            send(frames[0])
            vs, k, late, el, frac = [], 0, 0, 0.0, 0.0
            for _ in range(2):
                rig.s.start()
                t0, k0 = time.monotonic(), k
                length = rig.s.frame_ms / 1000.0 + 0.5
                while time.monotonic() - t0 < length:
                    send(frames[k % 2])
                    k += 1
                    nxt = t0 + (k - k0) / r_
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
            v = sum(vs) / 2
            op = (family & 0xFC) | dmode
            print(f"{step:5s} 0x{op:02X} two patterns in turn, asked {r_} /s: {k} frames in {el:.2f} s = {k / el:.0f} /s ({late} late)  "
                  f"VIS {v:.5g} ({vs[0]:.5g}, {vs[1]:.5g})  x{v / mean:.4f} of the still mean  {frac * 100:.0f} % FS"
                  f"{' SAT' if frac > 0.95 else ''}", flush=True)
            log.add(test="dim-tg", label=f"{step} opcode 0x{op:02X} AD3 {ad3.state} patterns in turn asked {r_} /s got {k / el:.1f} /s, "
                    f"{late} late", windows=tab, duty=255, level=15, expected=mean, vis=v, vis_raw=lit["vis"],
                    vis_dark_raw=dark["vis"], gain=LONG[stp][0], tint_ms=rig.s.tint_ms, frac=frac)

    def one(w, k):
        return tuple(w[i] if i == k else 0 for i in range(4))

    def ts(w):
        return " ".join(map(str, w)) if w else "derived"

    def dim_tab(name):
        rig.all_off()
        set_std([sp], 0, TABLES[name])

    def trig_tab(name_or_w):
        rig.all_off()
        w = TRIG[name_or_w] if isinstance(name_or_w, str) else name_or_w
        set_trig([sp], w)
        return w

    def trig_expect(name, rate):
        return need("P_" + name) * rate / 20000.0

    try:
        cmd(t, SET_DIO_ROLE, [2, 1])
        std = page0(sp)
        if std[1] != 1:
            raise SystemExit(f"panel {sp}: page 0 mode {std[1]} at the start")
        STD = std[2]
        first = last[0] = ctrs()
        print(f"panel {sp}: standard table {STD}; counters at the start: {sorted(set(first.values()))}; steps {steps}", flush=True)
        for step in steps:
            # ---------------- reference, Persistent ----------------
            if step == "R1":
                ad3.set(None)
                rig.all_off()
                keep("N", point("R1", NORMAL, 1, tab=ts(STD))["vis"])
            elif step == "R2":
                ad3.set(None)
                for name in ("TF", "TA", "TB", "TD", "T33", "DER"):
                    dim_tab(name)
                    keep("P_" + name, point("R2", DIM, 1, tab=ts(TABLES[name]), note=name)["vis"])
                print("     R2 P(table) / N: " + ", ".join(f"{k_}: {refs['P_' + k_] / need('N'):.5f} (N/{need('N') / refs['P_' + k_]:.1f})"
                                                        for k_ in TABLES), flush=True)
            elif step == "F5":        # OTA-fix request: one 0x31 and one 0x35 frame (use --refs with a file of its own)
                ad3.set(None)
                rig.all_off()
                point("F5", NORMAL, 1, tab=ts(STD))
                dim_tab("TD")
                point("F5", DIM, 1, tab=ts(TABLES["TD"]), note="TD")
            elif step == "R4":
                ad3.set(None)
                dim_tab("TA")
                for level in (8, 4, 2, 1):
                    point("R4", DIM, 1, level=level, tab=ts(TABLES["TA"]), expect=need("P_TA") * level / 15)
            elif step == "R3":
                ad3.set(None)
                norm = []
                for k in range(4):
                    rig.all_off()
                    set_std([sp], 1, one(STD, k))
                    norm.append(point("R3n", NORMAL, 1, tab=ts(one(STD, k)))["vis"])
                rig.all_off()
                set_std([sp], 1, STD)
                for name in ("TA", "TB"):
                    row = []
                    for k in range(4):
                        rig.all_off()
                        set_std([sp], 0, one(TABLES[name], k))
                        row.append(point("R3d", DIM, 1, tab=ts(one(TABLES[name], k)), note=name)["vis"] / norm[k])
                    print(f"     R3 {name} dim / normal per slot 1..4: " + "  ".join(f"{x:.5f}" for x in row)
                          + f"  (max / min = {max(row) / min(row):.3f})", flush=True)
            # ---------------- Triggered ----------------
            elif step == "TR1":
                ad3.set(8000)
                trig_tab("DER")
                r32 = point("TR1", NORMAL, 2, tab="derived", note="0x32 control")
                r36 = point("TR1", DIM, 2, tab="derived", expect=trig_expect("DER", 8000))
                print(f"     TR1 0x36 / 0x32 at the derived table = {r36['vis'] / r32['vis']:.4f}", flush=True)
            elif step == "TR1T":
                ad3.set(8000)
                for k in range(4):
                    w = trig_tab(one(DER_TRIG, k))
                    r32 = point("TR1T", NORMAL, 2, tab=ts(w), note="0x32, one type")
                    r36 = point("TR1T", DIM, 2, tab=ts(w), note="0x36, one type")
                    print(f"     TR1T slot {k + 1}: 0x36 / 0x32 = {r36['vis'] / r32['vis']:.4f}", flush=True)
            elif step == "TR2":
                ad3.set(8000)
                w = trig_tab("TA")
                for level in (15, 8, 4, 2, 1):
                    point("TR2", DIM, 2, level=level, tab=ts(w), expect=trig_expect("TA", 8000) * level / 15)
            elif step == "TR3":
                ad3.set(8000)
                for name in ("TB", "TD", "T33", "TF"):
                    w = trig_tab(name)
                    for level in (15, 1):
                        point("TR3", DIM, 2, level=level, tab=ts(w), note=name, expect=trig_expect(name, 8000) * level / 15)
            elif step == "TR4":
                w = trig_tab("TA")
                for rate in (1000, 2000, 4000, 8000, 16000, 32000):
                    ad3.set(rate)
                    point("TR4", DIM, 2, tab=ts(w), expect=trig_expect("TA", rate))
            elif step == "TR4N":      # 0x32 next to 0x36 at 8 / 16 / 32 kHz: is the roll-off in the Triggered path or the counted scan?
                w = trig_tab("TA")
                base = {}
                for rate in (8000, 16000, 32000):
                    ad3.set(rate)
                    for fam, nm in ((NORMAL, "0x32"), (DIM, "0x36")):
                        v = point("TR4N", fam, 2, tab=ts(w), note=nm)["vis"]
                        base.setdefault(nm, v)
                        print(f"     TR4N {nm} at {rate} Hz = {v / base[nm] / (rate / 8000):.4f} of its 8 kHz value x {rate // 8000}", flush=True)
            elif step == "TR5":
                for name, rates in (("TF", (8000, 16000, 32000)),):   # trigger rates stop at 32 kHz (Michael, 2026-12-20); TA at 1..32 kHz is TR4
                    w = trig_tab(name)
                    for rate in rates:
                        ad3.set(rate)
                        point("TR5", DIM, 2, tab=ts(w), note=name, expect=trig_expect(name, rate))
            elif step == "TR6":
                ad3.set(8000)
                w = trig_tab("TA")
                for duty in (255, 128, 1, 0):
                    point("TR6", DIM, 2, duty=duty, tab=ts(w), expect=trig_expect("TA", 8000) if duty else None,
                          note="" if duty else "expect dark")
            elif step == "TR7":
                ad3.set(8000)
                w = trig_tab("TD")
                for fam in (DIM, NORMAL):
                    streamed("TR7", fam, 2, (200, 400), ts(w))
            elif step == "TR8":
                ad3.set(8000)
                w = trig_tab("TA")
                r0 = point("TR8", DIM, 2, tab=ts(w), note="trigger running, reference")
                rig.set_step(r0["step"])
                rig.all_off()
                time.sleep(0.3)
                dark = rig.read()["vis"]
                cmd(t, SET_DISPLAY_MODE, [2])
                send(frame(DIM, {sp}, uniform(15)))
                vals = []
                for state in (8000, "low", 8000, "high", 8000):
                    ad3.set(state)
                    time.sleep(0.5)
                    vals.append((state, (rig.read()["vis"] - dark) / rig.exposure))
                rig.all_off()
                print("     TR8 0x36 frame held, AD3 " + ", ".join(f"{s}: {v:.5g} ({v / r0['vis']:.3f})" for s, v in vals), flush=True)
                log.add(test="dim-tg", label="TR8 0x36 held; AD3 " + "; ".join(f"{s}={v:.6g}" for s, v in vals), windows=ts(w),
                        duty=255, level=15, vis=vals[1][1], expected=0)
            elif step == "TR9":
                ad3.set(8000)
                w = trig_tab("TA")
                fn, fd = frame(NORMAL, {sp}, uniform(15)), frame(DIM, {sp}, uniform(15))

                def show(first_, second):
                    def f():
                        cmd(t, SET_DISPLAY_MODE, [2])
                        if first_ is not None:
                            send(first_)
                            time.sleep(0.5)
                        send(second)
                    return f
                res = {k_: rig.point(show(*v_), settle=0.3) for k_, v_ in
                       (("0x32 from all-off", (None, fn)), ("0x36 from all-off", (None, fd)),
                        ("0x36 then 0x32, read on 0x32", (fd, fn)), ("0x32 then 0x36, read on 0x36", (fn, fd)))}
                for k_, r in res.items():
                    ref = res["0x32 from all-off"] if k_.endswith("on 0x32") else res["0x36 from all-off"] if k_.endswith("on 0x36") else None
                    log.add(test="dim-tg", label=f"TR9 {k_}", windows=ts(w), duty=255, level=15, **r)
                    print(f"TR9   {k_:32s} VIS {r['vis']:10.5g}" + (f"  x{r['vis'] / ref['vis']:.4f} of that frame from all-off" if ref else ""), flush=True)
            elif step == "TR10":
                ad3.set(8000)
                w = trig_tab((12000, 12000, 12000, 11800))
                point("TR10", DIM, 2, tab=ts(w), note="expect dark: counted row over 48 us")
                point("TR10", NORMAL, 2, tab=ts(w), note="0x32, expect lit")
            # ---------------- Gated ----------------
            elif step == "GA1":
                ad3.set("high")
                rig.all_off()
                point("GA1", NORMAL, 3, tab=ts(STD), expect=need("N"), note="0x33")
                for name in ("TF", "TA", "TD"):
                    dim_tab(name)
                    point("GA1", DIM, 3, tab=ts(TABLES[name]), expect=need("P_" + name), note=name)
            elif step == "GA2":
                ad3.set("high")
                dim_tab("TD")
                for duty in (255, 128, 85, 51):
                    point("GA2", DIM, 3, duty=duty, tab=ts(TABLES["TD"]), expect=need("P_TD") * duty / 255)
            elif step == "GA3":
                ad3.set("high")
                dim_tab("TD")
                for level in (15, 8, 4, 2, 1):
                    point("GA3", DIM, 3, level=level, tab=ts(TABLES["TD"]), expect=need("P_TD") * level / 15)
            elif step == "GA4":
                ad3.set("low")
                dim_tab("TD")
                point("GA4", DIM, 3, tab=ts(TABLES["TD"]), note="gate LOW, expect dark")
                point("GA4", NORMAL, 3, tab=ts(STD), note="0x33, gate LOW, expect dark")
            elif step == "GA5":
                ad3.set(50)
                dim_tab("TD")
                point("GA5", DIM, 3, tab=ts(TABLES["TD"]), expect=need("P_TD") * 0.5)
                point("GA5", NORMAL, 3, tab=ts(STD), expect=need("N") * 0.5, note="0x33")
            elif step == "GA6":
                ad3.set(500)
                dim_tab("TD")
                point("GA6", DIM, 3, tab=ts(TABLES["TD"]), expect=need("P_TD") * 0.5)
            elif step == "GA7":
                ad3.set(250)
                dim_tab("TD")
                point("GA7", DIM, 3, duty=85, tab=ts(TABLES["TD"]), expect=need("P_TD") * 0.5 * 85 / 255)
            elif step in ("GA8", "GA9"):
                ad3.set("high")
                name = "TD" if step == "GA8" else "TF"
                dim_tab(name)
                streamed(step, DIM, 3, (200, 400), ts(TABLES[name]))
            # ---------------- v0.4 panels ----------------
            elif step == "V":
                vp = set(v04)
                ad3.set(None)
                rig.all_off()
                v1 = point("V1", DIM, 1, panels=vp, tab="boot default", note=f"panels {v04[0]}..{v04[-1]}, no dim table loaded")["vis"]
                vn = point("V1n", NORMAL, 1, level=1, panels=vp, tab="standard", note="normal level 1")["vis"]
                print(f"     V1 dim level 15 / (normal level 1 x 15) = {v1 / (vn * 15):.5f}", flush=True)
                ad3.set(8000)
                rig.all_off()
                set_trig(v04, V04_TRIG)
                for level in (15, 1):
                    point("V2", DIM, 2, level=level, panels=vp, tab=ts(V04_TRIG), expect=v1 * 0.4 * level / 15)
                ad3.set("high")
                for duty in (255, 51):
                    point("V3", DIM, 3, duty=duty, panels=vp, tab="boot default", expect=v1 * duty / 255)
            else:
                raise SystemExit(f"unknown step {step}")
            check(step)
        now = ctrs()
        print("R5 counters over the run, all panels: " + ("unchanged" if now == first else
              "CHANGED " + "; ".join(f"panel {p} {first[p]} -> {now[p]}" for p in now if now[p] != first[p])), flush=True)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        problems = []

        def tables_back():
            try:
                lt.restore_triggered(rig, {p: b for p, b in trig_before.items() if cur.get((p, "trig"), "start") != "start"})
            except (SystemExit, Exception) as e:   # noqa: BLE001
                problems.append(f"Triggered tables: {e}")
            for p in sorted(own_std):
                dflt = V04_DIM if p in v04 else (53, 40, 53, 33)
                for mode, w, want in ((0, dflt, 0x41), (1, own_std[p], 0x01)):
                    try:
                        rig.set_table(SET_STD, w, mode, runs=[(p, p)])
                        f, m, got = page0(p)
                        if (m, got) != (mode, tuple(w)) or f & 0xC1 != want:
                            raise SystemExit(f"reads mode {m} {got} flags 0x{f:02X}")
                    except (SystemExit, Exception) as e:   # noqa: BLE001
                        problems.append(f"panel {p} mode {mode} {w}: {e}")

        for what, f in (("all-off", rig.all_off), ("tables", tables_back),
                        ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])),
                        ("Digital IO role", lambda: cmd(t, SET_DIO_ROLE, [2, roles[2]])),
                        ("AD3 off", lambda: ad3.set(None)), ("sensor off", lambda: rig.s.power_off())):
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
        print(f"display stopped; Triggered tables as at the start on {sorted(trig_before)}; default dim table and mode 1 on {sorted(own_std)}; AD3 off")


if __name__ == "__main__":
    main()
