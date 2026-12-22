"""floor2 image, One-shot first: steps O1..O6 of floor2-oneshot-first-2026-12-21.md (panel session request).

  pixi run python -u bench-10-10-v2/floor2_oneshot.py <port> --steps O1          (BEFORE the flash, on range2)
  pixi run python -u bench-10-10-v2/floor2_oneshot.py <port> --steps O2,O3,O4,O5,O6   (after floor2 is on --panel)

The flash itself is done with panel_led.py (upload / program / verify), never by this script.
Only the sensor panel is lit; the others get a dark block. One-shot = display mode 0, the same frame sent at
`fps` a second for the whole sensor integration. The sensor step of every (fps, range) is chosen once (level 15)
and kept in the refs file, so O1 and O2 read at the same step; dark before and after every reading. A reading whose
two darks differ by more than 20 counts and 2 % of the net signal is marked UNSTABLE DARK (stray light) and is
not graded. O6 compares against the read of O1 (before the flash): panel counters restart at the flash.
Never sends 0xDD / 0x05 / 0x07.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import Rig, cmd, SET_DISPLAY_MODE, GET_DISPLAY_MODE, SPECTRAL  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from tests.panel_diag_codec import parse_diag  # noqa: E402
from dim_arena import LONG, NORMAL, SET_REFRESH, GET_REFRESH, GET_PANEL_DIAG, uniform  # noqa: E402

n = lt.N
CH = ("F1_405", "FZ_450", "FXL_600", "F6_640")     # violet, blue, yellow, red slots mostly
POINTS = [(200, lv, rg) for rg in range(5) for lv in (15, 1)] + [(400, 15, 0), (400, 15, 4)]


NOT_GRADED = "     NOT GRADED (a dark reading moved, stray light): the ratios below are for information only\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--panel", type=int, default=3)
    ap.add_argument("--fitted", type=int, default=20)
    ap.add_argument("--steps", required=True)
    ap.add_argument("--refs", default="bench-10-10-v2/logs/floor2-oneshot-refs_20261221.json")
    ap.add_argument("--out", default=time.strftime("bench-10-10-v2/logs/floor2-oneshot_%Y%m%d_%H%M%S.jsonl"))
    a = ap.parse_args()
    sp, steps = a.panel, a.steps.split(",")
    refs = json.load(open(a.refs)) if os.path.exists(a.refs) else {"steps": {}, "O1": {}, "panels": {}}
    out = open(a.out, "a")
    print("->", a.out, flush=True)

    def save():
        json.dump(refs, open(a.refs, "w"), indent=1)

    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [sp])
    rig.all_off()
    lt.LADDER = LONG
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]
    rate_before = cmd(t, GET_REFRESH)[:2]
    dark_block = lt.build_block(NORMAL, lt.pack_gray_16(uniform(0), 255))
    fails = []

    def frame(grid, last):
        lit = lt.build_block(NORMAL, lt.pack_gray_16(grid, last))
        return b"FR\x00\x00" + b"".join(lit if p == sp else dark_block for p in range(1, rig.panel_count + 1))

    def send(fr):
        t._send(bytes([lt.STREAM_FRAME, len(fr) & 0xFF, len(fr) >> 8]) + fr)
        st, _, payload, _ = lt.parse_response(t._recv_raw(timeout=4.0))
        if st != 0:
            raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")

    def vals(r):
        return {"vis": r["vis"], **{k: r["spectral"][k] for k in SPECTRAL}}

    def dark():
        rig.all_off()
        time.sleep(0.3)
        return vals(rig.read())

    def lit_read(frames, fps):
        """One sensor integration with the frames sent in turn at fps a second. Returns raw counts, peak fraction, pacing."""
        cmd(t, SET_REFRESH, [fps & 0xFF, fps >> 8])
        cmd(t, SET_DISPLAY_MODE, [0])
        send(frames[0])
        time.sleep(0.05)
        rig.s.start()
        t0, k, late = time.monotonic(), 0, 0
        length = rig.s.frame_ms / 1000.0 + 0.5
        while time.monotonic() - t0 < length:
            send(frames[k % len(frames)])
            k += 1
            wait = t0 + k / fps - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            else:
                late += 1
        el = time.monotonic() - t0
        r = rig.s.collect(timeout=3.0)
        rig.all_off()
        peak = max(max(r["spectral"].values()), *[v for kk, v in r["channels"].items() if kk.startswith("VIS")])
        return vals(r), peak / r["full_scale"], k / el, late

    def pick_step(key, frames, fps):
        """Longest sensor step with the peak under 60 % of full scale; kept in the refs file under `key`."""
        if key in refs["steps"]:
            return refs["steps"][key]
        for i in range(len(LONG) - 1, -1, -1):
            rig.set_step(i)
            _, frac, _, _ = lit_read(frames, fps)
            if frac < 0.6 or i == 0:
                refs["steps"][key] = i
                save()
                return i

    def reading(step, label, frames, fps, stp, reads=2, **meta):
        rig.set_step(stp)
        d0 = dark()
        lits = [lit_read(frames, fps) for _ in range(reads)]
        d1 = dark()
        cmd(t, SET_REFRESH, rate_before)
        net_raw = {k: sum(x[0][k] for x in lits) / reads - (d0[k] + d1[k]) / 2 for k in d0}
        net = {k: v / rig.exposure for k, v in net_raw.items()}
        frac = max(x[1] for x in lits)
        unstable = abs(d0["vis"] - d1["vis"]) > max(20.0, 0.02 * abs(net_raw["vis"]))
        rec = dict(unstable_dark=unstable, time=time.strftime("%H:%M:%S"), step=step, label=label, fps=fps, sensor_step=stp, gain=LONG[stp][0],
                   tint_ms=rig.s.tint_ms, frac=frac, got_fps=sum(x[2] for x in lits) / reads, late=sum(x[3] for x in lits),
                   net=net, net_raw=net_raw, dark0=d0, dark1=d1, lit_raw=[x[0] for x in lits], **meta)
        out.write(json.dumps(rec) + "\n")
        out.flush()
        print(f"{step:3s} {label:44s} step {stp} {frac * 100:5.1f} % FS{' SAT' if frac > 0.95 else ''}  {rec['got_fps']:5.0f} /s ({rec['late']} late)  "
              f"VIS {net['vis']:10.5g} net {net_raw['vis']:8.0f}  ch " + " ".join(f"{net[k]:.4g}" for k in CH)
              + "  net " + " ".join(f"{net_raw[k]:.0f}" for k in CH)
              + f"  dark VIS {d0['vis']:.0f}/{d1['vis']:.0f}" + ("  UNSTABLE DARK" if unstable else ""), flush=True)
        return rec

    def read_panels():
        rig.all_off()
        time.sleep(0.3)
        state = {}
        for p in range(1, a.fitted + 1):
            pages = [bytes(cmd(t, lt.GET_PAGE, [p, pg]))[:21] for pg in (0, 1, 2)]
            st, _, data, _ = t.command(GET_PANEL_DIAG, bytes([p]), timeout=5.0)
            if st != 0:
                raise SystemExit(f"0xD6 panel {p} refused")
            d = parse_diag(bytes(data))
            state[str(p)] = {"p0": pages[0].hex(), "p1": pages[1].hex(), "ck": pages[2][19] | pages[2][20] << 8,
                             "queue_drops": d.queue_drops, "scan_faults": d.scan_faults, "errors_shown": d.errors_shown,
                             "frames_skipped": d.frames_skipped, "msg_count": d.msg_count, "temp": d.temp_avg_c}
        out.write(json.dumps({"time": time.strftime("%H:%M:%S"), "panels": state}) + "\n")
        return state

    def pattern(k, level=15):
        return [[level if (row // 2 + col // 4) % 2 == k else 0 for col in range(n)] for row in range(n)]

    def ladder(step):
        res = {}
        for fps, lv, rg in POINTS:
            key = f"{fps}_r{rg}"
            fr = [frame(uniform(lv), rg)]
            stp = pick_step(key, [frame(uniform(15), rg)], fps)
            r = reading(step, f"One-shot {fps} /s range {rg} level {lv}", fr, fps, stp, level=lv, range=rg)
            res[f"{fps}_r{rg}_L{lv}"] = dict(r["net"], unstable_dark=r["unstable_dark"])
        return res

    try:
        for step in steps:
            if step == "O1":
                refs["O1"] = ladder("O1")
                refs["panels"] = read_panels()
                save()
                s = refs["panels"]
                print(f"O1  panels: checksums {sorted({v['ck'] for v in s.values()})}, scan_faults {sum(v['scan_faults'] for v in s.values())}, "
                      f"queue_drops {sum(v['queue_drops'] for v in s.values())}, errors_shown { {p: v['errors_shown'] for p, v in s.items() if v['errors_shown']} }", flush=True)
            elif step == "O2":
                now = ladder("O2")
                for key, v in now.items():
                    ref = refs["O1"][key]
                    ratios = {k: v[k] / ref[k] for k in ("vis",) + CH if ref[k] > 0}
                    bad = [k for k, x in ratios.items() if abs(x - 1) > 0.02]
                    if v.get("unstable_dark") or ref.get("unstable_dark"):
                        print(f"O2  {key:12s} of O1: " + " ".join(f"{k} {x:.4f}" for k, x in ratios.items()) + "  NOT GRADED: unstable dark", flush=True)
                        continue
                    print(f"O2  {key:12s} of O1: " + " ".join(f"{k} {x:.4f}" for k, x in ratios.items()) + ("" if not bad else f"  OUTSIDE 2 %: {bad}"), flush=True)
                    if bad:
                        fails.append(f"O2 {key} {bad}")
            elif step == "O3":
                for rg in (5, 6):
                    for fps, levels in ((200, (15, 8, 4, 2, 1)), (400, (15, 1))):
                        stp = pick_step(f"{fps}_r{rg}", [frame(uniform(15), rg)], fps)
                        base = None
                        for lv in levels:
                            r = reading("O3", f"One-shot {fps} /s range {rg} level {lv}", [frame(uniform(lv), rg)], fps, stp, reads=3, level=lv, range=rg)
                            base = base or r["net"]["vis"]
                            refs.setdefault("O3", {})[f"{fps}_r{rg}_L{lv}"] = r["net"]
                            print(f"     level {lv}/15 of level 15: {r['net']['vis'] / base * 15 / lv:.4f} (net VIS counts {r['net_raw']['vis']:.0f})", flush=True)
                    o3 = refs["O3"]
                    print(f"     range {rg}: 400 / 200 at level 15 {o3[f'400_r{rg}_L15']['vis'] / o3[f'200_r{rg}_L15']['vis']:.4f}, "
                          f"level 1 {o3[f'400_r{rg}_L1']['vis'] / o3[f'200_r{rg}_L1']['vis']:.4f}", flush=True)
                    r0 = refs["O1"]["200_r0_L15"]
                    print(f"     range {rg} x {2 ** rg} against range 0 (O1): " + " ".join(
                        f"{k} {o3[f'200_r{rg}_L15'][k] * 2 ** rg / r0[k]:.3f}" for k in ("vis",) + CH), flush=True)
                save()
            elif step == "O4":
                for b in (7, 255):
                    r = reading("O4", f"One-shot 200 /s level 15 last byte {b}, expect dark", [frame(uniform(15), b)], 200, len(LONG) - 1, level=15, range=b)
                    if r["unstable_dark"]:
                        print("     INCONCLUSIVE: the dark readings moved; repeat in a dark room", flush=True)
                    elif abs(r["net_raw"]["vis"]) >= 40.0:        # the soak's dark limit
                        fails.append(f"O4 last byte {b}: net {r['net_raw']['vis']:.0f} counts")
                        print("     NOT DARK", flush=True)
            elif step == "O5":
                for rg in (0, 5, 6):
                    stp = pick_step(f"200_r{rg}", [frame(uniform(15), rg)], 200)
                    st = [reading("O5", f"still pattern {k} range {rg}", [frame(pattern(k), rg)], 200, stp, range=rg)["net"]["vis"] for k in (0, 1)]
                    two = reading("O5", f"two patterns in turn range {rg}", [frame(pattern(0), rg), frame(pattern(1), rg)], 200, stp, range=rg)["net"]["vis"]
                    print(f"     range {rg}: two in turn / mean of the stills = {two / ((st[0] + st[1]) / 2):.4f}", flush=True)
            elif step == "R1":                      # repeat: range 4, levels 15 and 1, three times each, at the O1 sensor step
                stp = pick_step("200_r4", [frame(uniform(15), 4)], 200)
                for rep in (1, 2, 3):
                    rr = {lv: reading("R1", f"One-shot 200 /s range 4 level {lv} repeat {rep}", [frame(uniform(lv), 4)], 200, stp, reads=3,
                                      level=lv, range=4) for lv in (15, 1)}
                    v = {lv: rr[lv]["net"] for lv in rr}
                    print(NOT_GRADED if any(r["unstable_dark"] for r in rr.values()) else "", end="")
                    print(f"     level 1 x 15 / level 15: " + " ".join(f"{k} {v[1][k] * 15 / v[15][k]:.4f}" for k in ("vis",) + CH)
                          + "; against O1 (range2): " + " ".join(f"L{lv} {k} {v[lv][k] / refs['O1'][f'200_r4_L{lv}'][k]:.4f}"
                                                                 for lv in (15, 1) for k in ("vis", "F1_405")), flush=True)
            elif step == "R3":                      # two clearly unequal patterns in turn: half lit, quarter lit (disjoint areas)
                half = [[15 if col < n // 2 else 0 for col in range(n)] for _ in range(n)]
                quarter = [[15 if col >= n // 2 and row >= n // 2 else 0 for col in range(n)] for row in range(n)]
                for rg in (0, 5, 6):
                    stp = pick_step(f"200_r{rg}", [frame(uniform(15), rg)], 200)
                    rr = [reading("R3", f"still {name} range {rg}", [frame(g, rg)], 200, stp, range=rg)
                          for name, g in (("half lit", half), ("quarter lit", quarter))]
                    rr.append(reading("R3", f"half and quarter in turn range {rg}", [frame(half, rg), frame(quarter, rg)], 200, stp, range=rg))
                    st, two = [r["net"]["vis"] for r in rr[:2]], rr[2]["net"]["vis"]
                    print(NOT_GRADED if any(r["unstable_dark"] for r in rr) else "", end="")
                    print(f"     range {rg}: quarter / half = {st[1] / st[0]:.4f}; two in turn / mean of the stills = {two / ((st[0] + st[1]) / 2):.4f}", flush=True)
            elif step == "R4":                      # the sensor gain step between steps 4 and 5, on fixed lights
                res, r4_unstable = {}, False
                for name, lv, rg, stps in (("range 0 level 15", 15, 0, (4,)), ("range 0 level 7", 7, 0, (4, 5)), ("range 1 level 15", 15, 1, (4, 5))):
                    for stp in stps:
                        r = reading("R4", f"One-shot 200 /s {name} sensor step {stp}", [frame(uniform(lv), rg)], 200, stp, reads=3,
                                    level=lv, range=rg)
                        res[name, stp] = r["net"]
                        r4_unstable = r4_unstable or r["unstable_dark"]
                print(NOT_GRADED if r4_unstable else "", end="")
                for name in ("range 0 level 7", "range 1 level 15"):
                    print(f"     {name}: step 5 / step 4 = " + " ".join(f"{k} {res[name, 5][k] / res[name, 4][k]:.4f}" for k in ("vis",) + CH), flush=True)
                print("     range 1 / range 0 at level 15, both at step 4: " + " ".join(
                    f"{k} {res['range 1 level 15', 4][k] / res['range 0 level 15', 4][k]:.4f}" for k in ("vis",) + CH), flush=True)
                print("     level 7 x 15 / 7 against level 15, range 0, step 4: " + " ".join(
                    f"{k} {res['range 0 level 7', 4][k] * 15 / 7 / res['range 0 level 15', 4][k]:.4f}" for k in ("vis",) + CH), flush=True)
            elif step == "O6":
                now, ref = read_panels(), refs["panels"]
                ch = [f"panel {p} {k} {ref[p][k]} -> {now[p][k]}" for p in now for k in ("ck", "p0", "p1", "queue_drops", "scan_faults", "errors_shown", "frames_skipped")
                      if now[p][k] != ref[p][k]]
                print(f"O6  panel {sp} scan_faults {now[str(sp)]['scan_faults']}; changes against O1: " + ("none" if not ch else "; ".join(ch)), flush=True)
                if now[str(sp)]["scan_faults"]:
                    fails.append(f"O6 panel {sp} scan_faults {now[str(sp)]['scan_faults']}")
            else:
                raise SystemExit(f"unknown step {step}")
            if fails:
                print(f"STOP RULE: {fails}", flush=True)
                break
    finally:
        problems = []
        for what, f in (("all-off", rig.all_off), ("refresh rate", lambda: cmd(t, SET_REFRESH, rate_before)),
                        ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])), ("wait", lambda: time.sleep(1.0)),
                        ("all-off again", rig.all_off), ("refs file", save), ("port", t.close)):
            try:
                f()
            except (SystemExit, Exception) as e:   # noqa: BLE001  (each step is tried whatever the one before did)
                problems.append(f"{what}: {e}")
        print("cleanup done: all-off, refresh and display mode restored" if not problems else "CLEANUP PROBLEMS: " + "; ".join(problems), flush=True)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
