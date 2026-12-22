"""HISTORICAL: for the first dim test image only (bankon-v05-dim-test.bin, CRC 0x55361BD6, "mode image"), which no
panel runs any more. On the per-frame image (dim_perframe.py, dim_arena.py) 0xDD mode 0 only loads the dim table:
this script would load its first table, fail its flag check and leave that dim table loaded. Kept as the record of
how logs/dim-scan_20261220_run1.csv was taken.

Known flaw in that log (Codex review 2026-12-20, fixed here): the "vs lvl15 d255" column of the level 15 rows of
C1 / C2 was each row against itself (1.000); the gap effect was worked out from the VIS values against B2 / B3.
Series H is a color split (a one-pixel checkerboard lights two LED types), not a loading test.

Light points for the panel "dim scan" test image (panel branch mreiser/panel-dim-linear), AS7343 on the Qwiic jack.

  pixi run python bench-10-10-v2/dim_scan.py <port> --panel 3 [--series R,A,B1,...] [--out FILE]

The dim scan is selected with 0xDD action 0 (session only), scan mode 0; the four values are then unit pulse widths
in ns (first value + 4096 x n adds a dark gap of n x 200 ns). Gray level g = g unit pulses per row slot, duty byte d
= the row is scanned in d of every 255 scan periods (264 ms). This script never sends action 1.

Every point is lit minus dark at one sensor setting, Persistent frames, only the one panel lit. Points with a duty
byte below 255 are read with an integration of 1.07 s or 2.85 s per sensor cycle (four or more row-pattern periods).
After every table set the script reads page 0 and stops unless flags bit 7 ("dim scan on") matches the mode asked
for. Series G is One-shot at the controller's refresh rate (0x16). "R" (scan mode 1, the panel's own table, level 15) is the nominal light N; it is also read on the long-integration
settings to tie the two sets of sensor settings together. The panel gets its starting scan mode and table back at
the end, the controller its display mode and refresh rate. The panel's 0x02 diagnostics are printed before and after.
"""
import argparse
import signal
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import Rig, Log, cmd, SET_STD, CMD_PERSIST, SET_DISPLAY_MODE, GET_DISPLAY_MODE, MODE_PERSIST  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402

SHORT = list(lt.LADDER)
# Long integration for duty-dithered light. Gain 128 only as the last step, for the dimmest points.
LONG = [(0.5, 255, 1499), (2, 255, 1499), (8, 255, 1499), (32, 255, 1499), (32, 255, 3999), (128, 255, 3999)]

T_A, T_4, T_8, T_MIN = (453, 580, 940, 660), (127, 167, 267, 187), (67, 80, 133, 93), (33, 33, 33, 33)
GAP = 4096   # first value + GAP x n: dark gap of n x 200 ns after each round

# series -> list of (label, scan mode, table or None (= the panel's own), duty, level, one-shot refresh Hz or None)
# Revision 2 of the request (dim-scan-bench-request-2026-12-20.md in the shared notes folder).
SERIES = {
    "R": [("reference", 1, None, 255, lv, None) for lv in (15, 1)],
    "A": [("long unit pulses", 0, T_A, 255, lv, None) for lv in (15, 8, 4, 2, 1)],
    "B1": [("gray 1/4", 0, T_4, 255, lv, None) for lv in (15, 12, 8, 4, 2, 1)],
    "B2": [("gray 1/8", 0, T_8, 255, lv, None) for lv in (15, 12, 8, 4, 2, 1)],
    "B3": [("gray min pulse", 0, T_MIN, 255, lv, None) for lv in (15, 12, 8, 5, 4, 2, 1)],
    "C1": [(f"gap {n * 200} ns 1/8", 0, (T_8[0] + GAP * n,) + T_8[1:], 255, lv, None) for n in (2, 5) for lv in (15, 1)],
    "C2": [(f"gap {n * 200} ns min", 0, (T_MIN[0] + GAP * n,) + T_MIN[1:], 255, lv, None)
           for n in (2, 5) for lv in (15, 1)],
    "D1": [("density >= 200 Hz", 0, T_MIN, d, 15, None) for d in (204, 153, 128, 102, 77, 64, 53)],
    "D2": [("density lower", 0, T_MIN, d, 15, None) for d in (32, 16, 4)],
    "D3": [("density level 1", 0, T_MIN, d, 1, None) for d in (128, 53)],
    "F": [(f"{lt.BANKS[k]} only", 0, tuple(T_8[k] if i == k else 0 for i in range(4)), 255, lv, None)
          for k in range(4) for lv in (15, 4, 1)],
    "G1": [("one-shot 200 Hz", 0, T_MIN, 255, lv, 200) for lv in (15, 8, 5, 4, 2, 1)],
    "G2": [("one-shot 400 Hz", 0, T_MIN, 255, 15, 400)],
}
SERIES["H"] = [("checkerboard", 0, T_MIN, 255, 15, None, 0), ("checkerboard", 0, T_MIN, 255, 15, None, 1)]
ORDER = ["R", "A", "B1", "B2", "B3", "C1", "C2", "D1", "D2", "D3", "F", "G1", "G2", "H"]
MODE_ONESHOT, CMD_ONESHOT, SET_REFRESH, GET_REFRESH, GET_PANEL_DIAG = 0, 0x30, 0x16, 0x17, 0xD6
PERSIST_SCANS = 967.0  # the panel's own Persistent scans a second (bench 2026-12-20), for the one-shot expectation


def diag(rig, panel):
    """The panel's 0x02 diagnostics record as hex (display stopped), or the refusal text."""
    st, _, data, _ = rig.t.command(GET_PANEL_DIAG, bytes([panel]), timeout=5.0)
    return bytes(data).hex() if st == 0 else f"refused: {bytes(data).decode(errors='replace')}"


def stream(rig, panel_cmd, level, duty, other=None):
    """rig.stream, or with `other` a one-pixel checkerboard of `level` and `other` on the lit panel."""
    if other is None:
        return rig.stream(panel_cmd, level, duty)
    n = lt.N
    dark = lt.build_block(panel_cmd, lt.pack_gray_16([[0] * n for _ in range(n)], duty))
    lit = lt.build_block(panel_cmd, lt.pack_gray_16([[level if (x + y) % 2 == 0 else other for x in range(n)]
                                                    for y in range(n)], duty))
    frame = b"FR\x00\x00" + b"".join(lit if (i + 1) in rig.panels else dark for i in range(rig.panel_count))
    rig.t._send(bytes([lt.STREAM_FRAME, len(frame) & 0xFF, len(frame) >> 8]) + frame)
    st, _, payload, _ = lt.parse_response(rig.t._recv_raw(timeout=4.0))
    if st != 0:
        raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")


def use(rig, ladder, step):
    lt.LADDER = ladder
    rig.set_step(step)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--panel", type=int, required=True)
    ap.add_argument("--series", default=",".join(ORDER))
    ap.add_argument("--darks", type=int, default=5, help="dark-minus-dark repeats at the longest settings")
    ap.add_argument("--out")
    a = ap.parse_args()
    series = a.series.split(",")
    bad = [s for s in series if s not in SERIES]
    if bad:
        raise SystemExit(f"unknown series {bad}; choose from {ORDER}")
    series = ["R"] + [x for x in series if x != "R"]   # every run starts with its own nominal
    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [a.panel])
    rig.all_off()
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]
    cmd(t, SET_DISPLAY_MODE, [MODE_PERSIST])
    rate_before = cmd(t, GET_REFRESH)[:2]
    start_mode, own = rig.std_table(a.panel)
    print(f"panel {a.panel} diagnostics before: {diag(rig, a.panel)}")
    print(f"panel {a.panel}: scan mode {start_mode}, table {own}")
    if start_mode != 1:
        raise SystemExit("the panel is not in scan mode 1 at the start: reset it first")
    log = Log(a.out or time.strftime("bench-10-10-v2/logs/dim-scan_%Y%m%d_%H%M%S.csv"))
    N = None
    refs = {}   # (mode, table) -> VIS at level 15, duty 255
    try:
        print(f"{'series':4s} {'label':18s} {'m':>1s} {'table ns':>22s} {'duty':>4s} {'lvl':>3s} {'VIS':>11s} "
              f"{'N / VIS':>9s} {'vs lvl15 d255':>13s}  sensor")
        for name in series:
            d0 = diag(rig, a.panel)
            for label, mode, table, duty, level, hz, *rest in SERIES[name]:
                w = own if table is None else table
                other = rest[0] if rest else None   # second level of a checkerboard frame
                ran = [None]

                def show(w=w, mode=mode, duty=duty, level=level, hz=hz, other=other, ran=ran):
                    # The display is stopped here (point() sends all-off first): table, check, then the frame.
                    rig.set_table(SET_STD, w, mode)
                    page = cmd(t, lt.GET_PAGE, [a.panel])
                    got = (page[3], struct.unpack_from("<4H", page, 4))
                    if got != (mode, tuple(w)):
                        raise SystemExit(f"panel reads back {got}, asked for mode {mode} {w}")
                    want = 0x81 if mode == 0 else 0x01   # bit 0: the scan runs this table; bit 7: dim scan on
                    if page[2] & 0x81 != want:
                        raise SystemExit(f"page 0 flags 0x{page[2]:02X} after a mode {mode} set, want (flags & 0x81) "
                                         f"== 0x{want:02X}: "
                                         f"{'the dim scan is NOT on (legacy scan at full brightness?)' if mode == 0 else 'not the standard scan'}")
                    if hz:
                        cmd(t, SET_REFRESH, [hz & 0xFF, hz >> 8])
                        cmd(t, SET_DISPLAY_MODE, [MODE_ONESHOT])
                        ran[0] = int.from_bytes(cmd(t, GET_REFRESH)[:2], "little")
                        stream(rig, CMD_ONESHOT, level, duty, other)   # the controller re-sends it at its refresh rate
                    else:
                        cmd(t, SET_DISPLAY_MODE, [MODE_PERSIST])
                        stream(rig, CMD_PERSIST, level, duty, other)

                if duty < 255 or hz:
                    use(rig, LONG, min(rig.step, len(LONG) - 1) if lt.LADDER is LONG else 3)
                else:
                    use(rig, SHORT, min(rig.step, len(SHORT) - 1) if lt.LADDER is SHORT else 3)
                r = rig.point(show, settle=0.3)
                if N is None:
                    N = r["vis"]
                    # The same steady light on the long-integration settings: ties the two ladders together.
                    use(rig, LONG, 0)
                    o = rig.point(show, settle=0.3)
                    log.add(test="dim-scan", label="R overlap long ladder", windows=" ".join(map(str, w)), duty=duty,
                            level=level, **o)
                    print(f"     overlap: N on the long ladder {o['vis']:.4g} against {r['vis']:.4g} "
                          f"(ratio {o['vis'] / r['vis']:.3f}; gain {o['gain']} x {o['tint_ms']:.0f} ms, "
                          f"{o['frac'] * 100:.0f} % FS)")
                key = (mode, tuple(w[1:]), w[0] % GAP)   # the gap rows compare with the same table without gap
                if level == 15 and duty == 255 and not hz and other is None and w[0] < GAP:   # a gap row is no reference
                    refs.setdefault((mode, tuple(w)), r["vis"])
                base = refs.get((mode, tuple(w))) or refs.get((mode, (key[2],) + key[1]))
                exp = ((level + other) / 2 if other is not None else level) / 15 * duty / 255 * (hz / PERSIST_SCANS if hz else 1)
                rel = r["vis"] / base / exp if base else float("nan")
                log.add(test="dim-scan", label=f"{name} {label}" + (f" refresh {ran[0]} Hz (asked {hz})" if hz else "")
                        + (f" checkerboard with level {other}" if other is not None else ""), windows=" ".join(map(str, w)), duty=duty, level=level,
                        expected=exp, **r)
                print(f"{name:4s} {label:18s} {mode:1d} {' '.join(map(str, w)):>22s} {duty:4d} {level:3d} "
                      f"{r['vis']:11.4g} {N / r['vis'] if r['vis'] > 0 else float('nan'):9.1f} {rel:13.3f}  "
                      f"gain {r['gain']} x {r['tint_ms']:.0f} ms, {r['frac'] * 100:.1f} % FS{' SAT' if r['sat'] else ''}"
                      + (f"  refresh ran {ran[0]} Hz" if hz else ""))
            rig.all_off()
            d1 = diag(rig, a.panel)
            print(f"     diagnostics around {name}: {d0} -> {d1}{'  CHANGED' if d0 != d1 else ''}")
        # Noise floor: dark minus dark at the longest settings of both ladders.
        for ladder, nm in ((SHORT, "short"), (LONG, "long")):
            for step in (len(ladder) - 1, len(ladder) - 2):
                vals = []
                for _ in range(a.darks):
                    use(rig, ladder, step)
                    d = rig.point(lambda: None, fixed_step=step)
                    log.add(test="dim-scan", label=f"dark repeat {nm} step {step}", windows="", duty=0, level=0, **d)
                    vals.append(d["vis"])
                mean = sum(vals) / len(vals)
                sd = (sum((v - mean) ** 2 for v in vals) / max(1, len(vals) - 1)) ** 0.5
                g, at, ast = ladder[step]
                print(f"dark minus dark, gain {g} x {(at + 1) * (ast + 1) * 2.78e-3:.0f} ms: mean {mean:+.4g}, "
                      f"sd {sd:.4g}  = N / {N / sd if sd else float('inf'):.0f}")
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)   # finish the restore even if Ctrl-C is pressed again
        try:
            t._ser.reset_input_buffer()
            rig.all_off()
            cmd(t, SET_DISPLAY_MODE, [mode_before])
            cmd(t, SET_REFRESH, rate_before)
            rig.set_table(SET_STD, own, start_mode)
            print(f"panel {a.panel} diagnostics after: {diag(rig, a.panel)}")
            rig.s.power_off()
            print(f"panel {a.panel} back to scan mode {start_mode}, table {rig.std_table(a.panel)[1]}; display stopped")
        except SystemExit as e:
            print("CLEANUP FAILED:", e)
            raise
        finally:
            log.f.close()
            t.close()


if __name__ == "__main__":
    main()
