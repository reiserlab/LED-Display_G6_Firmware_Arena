"""Light tests of the panel bank-window features with the AS7343 on the Qwiic jack (LAB-286).

  pixi run python bench-10-10-v2/light_tests.py <port> sensor                 one auto-ranged reading, display as it is
  ... bank-off  --panels 3,4      test 1: every bank alone, every bank off, all on, all-zero table, dark
  ... dimming   --panels 3,4      test 3: light against window length, duty and gray level, with display current
  ... triggered --panels 3,4      test 2: Triggered tables under an external trigger on Digital IO 2

  --panels LIST   panel numbers (1-based) to light and to set tables on: the panels the sensor faces
  --table a,b,c,d the standard table in ns to scale from (default: read from the first panel)
  --duty N        panel duty byte for the lit frames (default 255; bank-off and triggered only)
  --rate HZ       trigger rate applied by the AD3 (triggered; used for the expected light and to skip tables
                  whose windows do not fit one trigger period)
  --out FILE      CSV (default bench-10-10-v2/logs/<test>_<time>.csv)

Every point is lit minus dark, the dark taken just before with the display stopped, at the same sensor setting.
Tables are set for the session only (not stored); the panels' own tables come back at their next reset, and the
script puts each panel's starting standard table back when it ends. Only the listed panels are written to. The
Triggered test goes back to the derived table with an erase (0xDF action 2): it does that only when no listed
panel holds a stored Triggered table, and otherwise leaves the derived row out and ends on the stored table. Sensor counts are reported per ms of integration at gain 1,
using the nominal gain; settings are cross-checked where two of them see the same light ("overlap" rows).
Needs the arena build with 0xDF (feature bit 11) and the power-input module (IMON).
"""
import argparse
import csv
import os
import signal
import struct
import sys
import time

sys.path.insert(0, ".")
from tests.transport import SerialTransport, parse_response  # noqa: E402
from tests.test_stream_trigger import pack_gray_16, build_block  # noqa: E402
from tests.qwiic_sensors import AS7343  # noqa: E402

ALL_OFF, STREAM_FRAME, GET_ACTIVE_ROWS, GET_POWER = 0x00, 0x32, 0xD2, 0x9B
GET_PAGE, SET_STD, SET_TRIG, SET_DIO_ROLE, SET_DISPLAY_MODE = 0xDC, 0xDD, 0xDF, 0xAC, 0x1B
GET_DIO_ROLE, GET_DISPLAY_MODE = 0xAD, 0x1C
TRIGGER_LATENCY_NS = 1000   # panel: about 1 us from the trigger edge to the first window
MODE_PERSIST, MODE_TRIGGERED = 1, 2   # the arena stamps this mode on every streamed block (sticky, boot default persist)
CMD_PERSIST, CMD_TRIGGERED = 0x31, 0x32
MA_PER_COUNT = 3300.0 / 4095.0 / 0.492
N = 20
BANKS = ("violet", "blue", "green", "yellow")
# Sensor settings (gain, atime, astep): integration (atime + 1) x (astep + 1) x 2.78 us per cycle, three cycles per
# reading. Gain stays at 32 or below: the display's light comes as microsecond pulses, and at gain 128 and above
# the sensor's analog stage saturates on them (readings of two colors together stop adding up, bench 2026-12-20).
# Dimming shortens the pulses but not their height, so dim points need longer integration, not more gain.
LADDER = [(2, 7, 999), (2, 31, 999), (8, 31, 999), (32, 31, 999), (32, 127, 999), (32, 255, 999), (32, 255, 3999)]
SPECTRAL = AS7343.SPECTRAL


def cmd(t, op, payload=b"", timeout=5.0):
    st, _, data, _ = t.command(op, bytes(payload), timeout=timeout)
    if st != 0:
        raise SystemExit(f"0x{op:02X} failed: status {st} {bytes(data)!r}")
    return bytes(data)


class Rig:
    def __init__(self, t, panels):
        self.t, self.panels = t, panels
        rows, _, cols = cmd(t, GET_ACTIVE_ROWS)[:3]
        self.panel_count = rows * cols
        bad = [p for p in panels if not 1 <= p <= self.panel_count]
        if bad:
            raise SystemExit(f"panel number out of range: {bad}")
        ps = sorted(set(panels))
        self.runs = []   # contiguous (first, last) runs: only the listed panels are ever written to
        for p_ in ps:
            if self.runs and p_ == self.runs[-1][1] + 1:
                self.runs[-1][1] = p_
            else:
                self.runs.append([p_, p_])
        self.s = AS7343(t)
        if not self.s.identify()["id_ok"]:
            raise SystemExit("no AS7343 at 0x39 on the Qwiic jack")
        self.step = 3
        self.set_step(self.step)

    # ---- sensor ----
    def set_step(self, i):
        self.step = i
        gain, atime, astep = LADDER[i]
        self.s.configure(gain=gain, atime=atime, astep=astep)
        self.exposure = gain * self.s.tint_ms

    def read(self):
        r = self.s.read(timeout=3.0 + self.s.frame_ms / 1000.0)
        r["peak"] = max(max(r["spectral"].values()), *[v for k, v in r["channels"].items() if k.startswith("VIS")])
        r["frac"] = r["peak"] / r["full_scale"]
        return r

    def autorange(self):
        """Pick the ladder step that puts the brightest channel at 10-70 % of full scale for the light as it is."""
        r = None
        for _ in range(len(LADDER) + 2):
            r = self.read()
            if r["frac"] > 0.7 and self.step > 0:   # the ASAT flags are set by the flicker channel: not used
                self.set_step(self.step - 1)
            elif r["frac"] < 0.10 and self.step < len(LADDER) - 1:
                self.set_step(self.step + (2 if r["frac"] < 0.02 and self.step < len(LADDER) - 2 else 1))
            else:
                return r
        return r

    # ---- display ----
    def all_off(self):
        cmd(self.t, ALL_OFF)

    def stream(self, panel_cmd, level, duty):
        dark = build_block(panel_cmd, pack_gray_16([[0] * N for _ in range(N)], duty))
        lit = build_block(panel_cmd, pack_gray_16([[level] * N for _ in range(N)], duty))
        blocks = [lit if (i + 1) in self.panels else dark for i in range(self.panel_count)]
        frame = b"FR\x00\x00" + b"".join(blocks)
        self.t._send(bytes([STREAM_FRAME, len(frame) & 0xFF, len(frame) >> 8]) + frame)
        st, _, payload, _ = parse_response(self.t._recv_raw(timeout=4.0))
        if st != 0:
            raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")

    def set_table(self, op, windows, mode=1, action=0, runs=None):
        extra = bytes([mode]) if op == SET_STD else b""
        for first, last in runs or self.runs:
            r = cmd(self.t, op, bytes([first, last, action]) + extra + struct.pack("<4H", *windows), timeout=10.0)
            if r[2] != last - first + 1:
                raise SystemExit(f"table {windows} (action {action}) not accepted by all panels {first}..{last}: "
                                 f"results {list(r[3:])}")

    def std_table(self, panel):
        """(scan mode, active standard windows) of one panel."""
        r = cmd(self.t, GET_PAGE, [panel])
        if r[0] != 0 or r[1] != 1:
            raise SystemExit(f"panel {panel}: no standard table reply (status {r[0]}, format {r[1]})")
        return r[3], struct.unpack_from("<4H", r, 4)

    def trig_table(self, panel):
        """(flags, active Triggered windows, stored windows or None) of one panel; needs panel firmware with pages."""
        r = cmd(self.t, GET_PAGE, [panel, 1])
        if r[0] != 0 or r[1] != 2:
            raise SystemExit(f"panel {panel}: no Triggered table page (status {r[0]}, format {r[1]}): old panel firmware?")
        return r[2], struct.unpack_from("<4H", r, 4), (struct.unpack_from("<4H", r, 13) if r[2] & 2 else None)

    def imon(self, window=0.15):
        cmd(self.t, GET_POWER, [2])
        time.sleep(window)
        n, total, _, _ = struct.unpack("<IIHH", cmd(self.t, GET_POWER, [2]))
        return total / n * MA_PER_COUNT if n else float("nan")

    # ---- one point ----
    def point(self, show, settle=0.05, fixed_step=None):
        """show() puts the lit state on the display (from ALL_OFF). Returns lit minus dark at one sensor setting."""
        self.all_off()
        if fixed_step is None:
            show()
            time.sleep(settle)
            self.autorange()
            self.all_off()
        else:
            self.set_step(fixed_step)
        time.sleep(settle)
        dark, dark_ma = self.read(), self.imon()
        show()
        time.sleep(settle)
        lit, lit_ma = self.read(), self.imon()
        self.all_off()
        gain = LADDER[self.step][0]
        norm = lambda v: v / self.exposure   # counts per ms at gain 1 (nominal gain)
        out = dict(step=self.step, gain=gain, tint_ms=self.s.tint_ms, frac=lit["frac"],
                   sat=int(lit["frac"] >= 0.98),
                   ma=lit_ma - dark_ma, dark_ma=dark_ma,
                   vis=norm(lit["vis"] - dark["vis"]), vis_dark=norm(dark["vis"]), vis_raw=lit["vis"], vis_dark_raw=dark["vis"])
        for k in SPECTRAL:
            out[k] = norm(lit["spectral"][k] - dark["spectral"][k])
            out[k + "_raw"] = lit["spectral"][k]
            out[k + "_dark_raw"] = dark["spectral"][k]
        return out


COLS = (["test", "label", "windows", "duty", "level", "expected", "step", "gain", "tint_ms", "frac", "sat", "ma", "dark_ma",
         "vis", "vis_dark", "vis_raw", "vis_dark_raw"] + list(SPECTRAL) + [k + "_raw" for k in SPECTRAL]
        + [k + "_dark_raw" for k in SPECTRAL])


class Log:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.f = open(path, "w", newline="")
        self.w = csv.writer(self.f)
        self.w.writerow(COLS)
        print("->", path)

    def add(self, **row):
        self.w.writerow([f"{row.get(c, ''):.6g}" if isinstance(row.get(c), float) else str(row.get(c, "")) for c in COLS])
        self.f.flush()
        return row


def fmt_spec(r):
    return " ".join(f"{r[k]:8.3f}" for k in SPECTRAL)


def solve(A, y):
    """Least squares x for A x = y (A: rows x 4), by the normal equations and Gauss elimination."""
    n = len(A[0])
    M = [[sum(A[r][i] * A[r][j] for r in range(len(A))) for j in range(n)] + [sum(A[r][i] * y[r] for r in range(len(A)))]
         for i in range(n)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(M[r][i]))
        M[i], M[p] = M[p], M[i]
        if abs(M[i][i]) < 1e-30:
            return [float("nan")] * n
        for r in range(n):
            if r != i:
                f = M[r][i] / M[i][i]
                M[r] = [a - f * b for a, b in zip(M[r], M[i])]
    return [M[i][n] / M[i][i] for i in range(n)]


def bank_off(rig, log, table, duty):
    print(f"table {table} ns, duty {duty}, level 15, panels {rig.panels}")
    print(f"{'case':22s} {'mA':>7s} {'VIS':>9s}  " + " ".join(f"{k[-3:]:>8s}" for k in SPECTRAL)
          + "   (counts per ms at gain 1, lit minus dark)")
    cases = [("all on", table)]
    cases += [(f"{BANKS[k]} alone", tuple(w if i == k else 0 for i, w in enumerate(table))) for k in range(4)]
    cases += [(f"{BANKS[k]} off", tuple(0 if i == k else w for i, w in enumerate(table))) for k in range(4)]
    cases += [("all zero table", (0, 0, 0, 0))]
    res = {}
    for label, w in cases:
        def show(w=w):
            rig.set_table(SET_STD, w)
            rig.stream(CMD_PERSIST, 15, duty)
        r = rig.point(show)
        res[label] = log.add(test="bank-off", label=label, windows=" ".join(map(str, w)), duty=duty, level=15, **r)
        print(f"{label:22s} {r['ma']:7.1f} {r['vis']:9.3f}  {fmt_spec(r)}   gain {r['gain']} x {r['tint_ms']:.0f} ms, "
              f"{r['frac'] * 100:.0f} % FS")
    # Noise floor: dark minus dark at the most sensitive setting used.
    top = max(r["step"] for r in res.values())
    r = rig.point(lambda: None, fixed_step=top)
    log.add(test="bank-off", label="dark repeat", windows="", duty=duty, level=0, **r)
    print(f"{'dark repeat':22s} {r['ma']:7.1f} {r['vis']:9.3f}  {fmt_spec(r)}   gain {r['gain']} x {r['tint_ms']:.0f} ms")
    # Each bank's share of each case, by least squares over the 12 spectral channels.
    A = [[res[f"{b} alone"][k] for b in BANKS] for k in SPECTRAL]
    print("\nshare of each bank's own spectrum found in each case (1 = as when alone, 0 = absent):")
    for label in ["all on"] + [f"{b} off" for b in BANKS] + ["all zero table"]:
        x = solve(A, [res[label][k] for k in SPECTRAL])
        print(f"  {label:16s} " + "  ".join(f"{b} {v:+.4f}" for b, v in zip(BANKS, x)))


def scaled(table, s):
    return tuple(int(round(w * s)) for w in table)


def dimming(rig, log, table):
    print(f"table {table} ns, panels {rig.panels}; expected = window scale x duty/255 x level/15")
    pts = [("window", 1 / d, 255, 15) for d in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024)]
    pts += [("duty", 1.0, d, 15) for d in (128, 64, 32, 16, 8, 4, 2, 1)]
    pts += [("level", 1.0, 255, lv) for lv in (14, 12, 10, 8, 6, 4, 3, 2, 1)]
    pts += [("level at 1/16", 1 / 16, 255, lv) for lv in (15, 8, 4, 2, 1)]
    pts += [("duty at 1/16", 1 / 16, d, 15) for d in (64, 16, 4, 1)]
    pts += [("combined", 1 / 32, 8, 15), ("combined", 1 / 8, 255, 1), ("combined", 1 / 16, 16, 1)]
    print(f"{'series':14s} {'windows ns':>22s} {'duty':>4s} {'lvl':>3s} {'expected':>10s} {'VIS':>10s} {'VIS/exp':>9s} "
          f"{'mA':>7s} {'mA/exp':>8s}  sensor")
    ref = None
    prev = None
    for series, s, duty, level in pts:
        w = scaled(table, s)
        expected = sum(w) / sum(table) * duty / 255 * level / 15   # from the rounded windows the panel was given
        def show(w=w, duty=duty, level=level):
            rig.set_table(SET_STD, w)
            rig.stream(CMD_PERSIST, level, duty)
        r = rig.point(show)
        if prev is not None and r["step"] != prev:
            # The sensor setting changed: read this same light at the previous setting too, to tie the two together.
            o = rig.point(show, fixed_step=prev)
            log.add(test="dimming", label=f"overlap {series}", windows=" ".join(map(str, w)), duty=duty, level=level,
                    expected=expected, **o)
            print(f"{'  overlap':14s} same light at the previous setting: VIS {o['vis']:.4g} against {r['vis']:.4g}"
                  f" (ratio {o['vis'] / r['vis'] if r['vis'] else float('nan'):.3f}; {o['frac'] * 100:.1f} % FS there)")
            rig.set_step(r["step"])
        prev = r["step"]
        log.add(test="dimming", label=series, windows=" ".join(map(str, w)), duty=duty, level=level, expected=expected, **r)
        if ref is None:
            ref = r
        print(f"{series:14s} {' '.join(map(str, w)):>22s} {duty:4d} {level:3d} {expected:10.5f} {r['vis']:10.4g} "
              f"{r['vis'] / ref['vis'] / expected:9.3f} {r['ma']:7.2f} {r['ma'] / ref['ma'] / expected:8.3f}  "
              f"gain {r['gain']} x {r['tint_ms']:.0f} ms, {r['frac'] * 100:.0f} % FS{' SAT' if r['sat'] else ''}")


def restore_triggered(rig, before):
    """Every listed panel back to the Triggered table it had; goes on to the next panel if one fails."""
    failed = []
    for p, (flags, active, stored) in before.items():
        try:
            if flags & 8:      # it ran the derived table (nothing stored): the erase only drops the session table
                rig.set_table(SET_TRIG, (0, 0, 0, 0), action=2, runs=[(p, p)])
            else:              # a stored or a session table was active: set it again for the session
                rig.set_table(SET_TRIG, active, runs=[(p, p)])
            f2, a2, s2 = rig.trig_table(p)
            if (f2 & 8, a2, s2) != (flags & 8, active, stored):
                failed.append(f"panel {p} reads {(f2, a2, s2)}, had {(flags, active, stored)}")
        except SystemExit as e:
            failed.append(f"panel {p}: {e}")
    if failed:
        raise SystemExit("Triggered tables NOT restored: " + "; ".join(failed))


def triggered(rig, log, table, duty, rate):
    if not rate > 0:
        raise SystemExit("--rate must be a positive number")
    third = scaled(table, 1 / 3)
    # The measured light is compared with the derived table = this standard table / 3: every listed panel must run
    # it, in bank-window mode (a panel in legacy scan mode ignores both tables).
    before = {p: rig.trig_table(p) for p in rig.panels}
    for p in rig.panels:
        mode, std = rig.std_table(p)
        if mode != 1 or std != tuple(table):
            raise SystemExit(f"panel {p} runs scan mode {mode}, standard table {std}: needs mode 1 and {table}")
    roles = cmd(rig.t, GET_DIO_ROLE)
    cmd(rig.t, SET_DIO_ROLE, [2, 1])   # Digital IO 2 = trigger input (the boot default)
    cmd(rig.t, SET_DISPLAY_MODE, [MODE_TRIGGERED])
    try:
        triggered_points(rig, log, table, duty, rate, third, before)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)   # a second Ctrl-C must not cut the restore short
        try:
            rig.t._ser.reset_input_buffer()            # an interrupted exchange may have left a reply behind
            rig.all_off()
        finally:
            try:
                restore_triggered(rig, before)
            finally:
                cmd(rig.t, SET_DIO_ROLE, [2, roles[2]])


def triggered_points(rig, log, table, duty, rate, third, before):
    stored = {p: b[2] for p, b in before.items() if b[2] is not None}
    period_ns = 1e9 / rate - TRIGGER_LATENCY_NS
    tables = [("derived (standard / 3)", None), ("as derived (set)", third), ("x 2", scaled(third, 2)),
              ("x 1/2", scaled(third, 0.5)), ("x 1/4", scaled(third, 0.25)), ("x 1/16", scaled(third, 1 / 16)),
              ("2000 each", (2000,) * 4), ("8000 each", (8000,) * 4), ("12000 each (48 us)", (12000,) * 4)]
    tables += [(f"{BANKS[k]} only 4000", tuple(4000 if i == k else 0 for i in range(4))) for k in range(4)]
    tables += [("all zero", (0, 0, 0, 0))]
    if stored:
        print(f"panels {sorted(stored)} hold a stored Triggered table: no erase, the derived row is left out")
        tables = tables[1:]
    fits = lambda w: sum(third if w is None else w) <= period_ns
    for label, w in tables:
        if not fits(w):
            print(f"left out: '{label}' ({sum(third if w is None else w)} ns) does not fit the trigger period "
                  f"less {TRIGGER_LATENCY_NS} ns latency ({period_ns:.0f} ns)")
    tables = [(label, w) for label, w in tables if fits(w)]
    print(f"Triggered frames, duty {duty}, level 15, panels {rig.panels}, trigger {rate} Hz on Digital IO 2")
    print(f"{'table':24s} {'windows ns':>24s} {'sum':>6s} {'VIS':>10s} {'VIS/sum':>9s} {'mA':>7s}  sensor")
    ref = None
    for label, w in tables:
        def show(w=w):
            if w is None:
                rig.set_table(SET_TRIG, (0, 0, 0, 0), action=2)   # back to the derived table (nothing is stored)
            else:
                rig.set_table(SET_TRIG, w)
            rig.stream(CMD_TRIGGERED, 15, duty)
        r = rig.point(show, settle=0.1)
        ws = w if w is not None else third
        total = sum(ws)
        log.add(test="triggered", label=f"{label} @ {rate:g} Hz", windows=" ".join(map(str, ws)), duty=duty, level=15,
                expected=total * rate / 20 * 1e-9 * duty / 255, **r)
        per = r["vis"] / total if total else float("nan")
        if ref is None:
            ref = per
        print(f"{label:24s} {' '.join(map(str, ws)):>24s} {total:6d} {r['vis']:10.4g} "
              f"{per / ref if total and ref else float('nan'):9.3f} {r['ma']:7.2f}  "
              f"gain {r['gain']} x {r['tint_ms']:.0f} ms, {r['frac'] * 100:.0f} % FS")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("what", choices=["sensor", "bank-off", "dimming", "triggered"])
    ap.add_argument("--panels", default="1")
    ap.add_argument("--table")
    ap.add_argument("--duty", type=int, default=255)
    ap.add_argument("--rate", type=float, default=8000)
    ap.add_argument("--out")
    a = ap.parse_args()
    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [int(p) for p in a.panels.split(",")])
    if a.what == "sensor":
        r = rig.autorange()
        gain = LADDER[rig.step][0]
        print(f"gain {gain} x {rig.s.tint_ms:.0f} ms, brightest channel {r['frac'] * 100:.1f} % of full scale, VIS {r['vis']:.0f}")
        print("  " + "  ".join(f"{k} {v}" for k, v in r["spectral"].items()))
        rig.s.power_off()
        return
    rig.all_off()
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]   # sticky on the controller: put back at the end
    cmd(t, SET_DISPLAY_MODE, [MODE_PERSIST])
    start = {p: rig.std_table(p) for p in rig.panels}   # every listed panel gets its own table back
    first = start[rig.panels[0]][1]
    table = tuple(int(v) for v in a.table.split(",")) if a.table else first
    if not a.table and any(v[1] != first for v in start.values()):
        raise SystemExit(f"the listed panels run different standard tables ({start}): test them apart, or give --table")
    log = Log(a.out or time.strftime(f"bench-10-10-v2/logs/{a.what}_%Y%m%d_%H%M%S.csv"))
    try:
        if a.what == "bank-off":
            bank_off(rig, log, table, a.duty)
        elif a.what == "dimming":
            dimming(rig, log, table)
        else:
            triggered(rig, log, table, a.duty, a.rate)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)   # finish the restore even if Ctrl-C is pressed again
        try:
            t._ser.reset_input_buffer()
            rig.all_off()
            cmd(t, SET_DISPLAY_MODE, [mode_before])
            for p, (mode, w) in start.items():
                rig.set_table(SET_STD, w, mode, runs=[(p, p)])
            rig.s.power_off()
            print(f"standard tables back to {start}, display stopped")
        except SystemExit as e:
            print("CLEANUP FAILED:", e)
            raise
        finally:
            log.f.close()
            t.close()


if __name__ == "__main__":
    main()
