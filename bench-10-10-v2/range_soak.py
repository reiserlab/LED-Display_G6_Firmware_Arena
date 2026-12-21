"""Overnight soak of the range image (stage C of overnight-panel-test-plan-2026-12-20.md, revised copy).

  pixi run python -u bench-10-10-v2/range_soak.py <port> --hours 9 [--lit 1-20] [--triggered] [--rising] [--gated]

Cycle 0: whole-arena references (B4). Then every cycle: C1 read-back of all fitted panels (pages 0 to 2, diagnostics,
temperature), C2 eight light checkpoints on the sensor panel alone, C3 interleaved short trials on all --lit panels,
one straight after the other (or, once an hour, C4: one 10-minute single-mode run and the transition list).
The last byte of every display command is a RANGE (0 full .. 4 = 1/16, any other value dark). This script never sends
the old dim-table request (0xDD) and never stores to flash. The Triggered table and edge go to the panels with the
bench-only raw panel command (0xD7): the controller's 0xDF has no flags byte.

Stop rule -> shutdown procedure (trigger LOW, all-off, 6 s, all-off, sensor dark and a diagnostics reply from every
panel, once more if not, then --power-outlet off if given), exit 3. Stops on: a panel silent twice in a row;
queue_drops, scan_faults or errors_shown growing; msg_count going backwards; a page or checksum that is not what the
last command should give; light in a dark step; a checkpoint outside its limit in two cycles in a row; a trial outside
its limit twice; the sensor, AD3 or controller failing.
A clean stop: touch bench-10-10-v2/.soak_stop (ends after the running cycle) or SIGINT / SIGTERM.

Not done here: the controller's own frame count (not read), supply current, flashing. Gray_2 trials only with
--gray2 (the packer here is untested).
"""
import argparse
import csv
import hashlib
import json
import os
import random
import signal
import struct
import subprocess
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import Rig, cmd, SET_TRIG, SET_DISPLAY_MODE, GET_DISPLAY_MODE, SET_DIO_ROLE, GET_DIO_ROLE  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from tests.panel_diag_codec import parse_diag  # noqa: E402
from dim_arena import LONG, NORMAL, SET_REFRESH, GET_REFRESH, GET_PANEL_DIAG  # noqa: E402
from dim_tg import AD3, full_scale  # noqa: E402
from single_led import raw as panel_raw  # noqa: E402

n = lt.N
CH = ("F1_405", "FZ_450", "FXL_600", "F6_640")     # LED slots 1 to 4 on v0.5: violet, blue, yellow, red
TB = (2000, 2300, 3500, 2400)
TB_FALL, TB_RISE = "00 00 D0 07 FC 08 AC 0D 60 09 FB", "00 01 D0 07 FC 08 AC 0D 60 09 D2"
CK = {"v05": {"derived": 0x5790, "fall": 0x7305, "rise": 0xB562}, "v04": {"derived": 0x3D29, "fall": 0x11E8, "rise": 0xD78F}}
STOP_FILE = "bench-10-10-v2/.soak_stop"
POWER_CLI = os.path.expanduser("~/.claude/skills/power/bin/power")
DARK_NET = 40          # net raw counts at the top sensor step below which a step counts as dark


class Stop(Exception):
    """The plan's stop rule."""


def panel_list(text):
    out = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += range(int(a), int(b or a) + 1)
    return sorted(set(out))


def runs_of(panels):
    runs = []
    for p in panels:
        if runs and p == runs[-1][1] + 1:
            runs[-1][1] = p
        else:
            runs.append([p, p])
    return runs


def exposure(step):
    gain, atime, astep = LONG[step]
    return gain * (atime + 1) * (astep + 1) * 2.78e-3


def pack_gray_2(grid):
    """20 x 20 grid of 0 / 1 -> 50 bytes, pixel 0 in the top bit of byte 0 (the panel session's stated order; not yet run on a panel)."""
    out = bytearray(50)
    for i in range(n):
        for j in range(n):
            if grid[i][j]:
                k = i * n + j
                out[k // 8] |= 0x80 >> (k % 8)
    return bytes(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--sensor-panel", type=int, default=3)
    ap.add_argument("--lit", default="1-20", help="panels that show the whole-arena frames (the rest get a dark block)")
    ap.add_argument("--fitted", type=int, default=20)
    ap.add_argument("--v04", default="11-20", help="panels with the v0.4 table (for the expected checksums)")
    ap.add_argument("--hours", type=float, default=9.0)
    ap.add_argument("--cycles", type=int, default=0, help="stop after this many cycles (0 = by --hours)")
    ap.add_argument("--trials", type=int, default=40)
    ap.add_argument("--triggered", action="store_true", help="Triggered trials, falling edge (stage A6 passed)")
    ap.add_argument("--rising", action="store_true", help="rising-edge Triggered trials (A6 and A8 passed)")
    ap.add_argument("--gated", action="store_true", help="Gated trials (A7 passed)")
    ap.add_argument("--gray2", action="store_true", help="Gray_2 trials (untested packer)")
    ap.add_argument("--no-long", action="store_true", help="no hourly 10-minute run")
    ap.add_argument("--long-s", type=float, default=600.0)
    ap.add_argument("--first-long-min", type=float, default=60.0, help="minutes until the first long run")
    ap.add_argument("--power-outlet", default="", help="outlet alias to switch off if the shutdown procedure fails")
    ap.add_argument("--seed", type=int, default=20261220)
    ap.add_argument("--tag", default=time.strftime("soak_%Y%m%d_%H%M%S"))
    ap.add_argument("--out-dir", default="bench-10-10-v2/logs")
    a = ap.parse_args()
    sp, lit_panels, v04 = a.sensor_panel, panel_list(a.lit), set(panel_list(a.v04))
    if sp not in lit_panels:
        raise SystemExit("the sensor panel must be one of --lit")
    if any(not 1 <= p <= a.fitted for p in lit_panels):
        raise SystemExit("every --lit panel must be within 1..--fitted: only those are read back before a table is written or erased")
    if a.rising and not a.triggered:
        raise SystemExit("--rising needs --triggered")
    rng = random.Random(a.seed)
    os.makedirs(a.out_dir, exist_ok=True)
    base = os.path.join(a.out_dir, a.tag)
    csv_f = open(base + ".csv", "w", newline="")
    raw_f = open(base + "_readbacks.jsonl", "w")
    out = csv.writer(csv_f)
    out.writerow(["time", "cycle", "step", "kind", "detail", "expect", "vis", "ratio", "limit", "result", "net_raw", "sensor_step",
                  "frac_fs", *CH, "frames", "late", "ad3"])
    try:
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    except OSError:
        rev = "?"
    summary = {"tag": a.tag, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "git": rev,
               "script_sha256": hashlib.sha256(open(__file__, "rb").read()).hexdigest()[:16], "args": vars(a),
               "sensor_ladder": LONG, "cycles": 0, "trials": {}, "fail": {}, "repeats": 0, "stop": None, "checkpoints": {},
               "panels": {}}
    print(f"-> {base}.csv, {base}_readbacks.jsonl, {base}_summary.json; lit panels {a.lit}; sensor on panel {sp}; seed {a.seed}; "
          f"git {rev} script {summary['script_sha256']}", flush=True)

    def row(cycle, step, kind, detail, expect="", r=None, ratio="", limit="", result=""):
        r = r or {}
        f = lambda v: f"{v:.6g}" if isinstance(v, float) else v   # noqa: E731
        out.writerow([time.strftime("%H:%M:%S"), cycle, step, kind, detail, f(expect), f(r.get("vis", "")), f(ratio), limit, result,
                      f(r.get("net", "")), r.get("step", ""), f(r.get("frac", "")), *[f(r.get(k, "")) for k in CH],
                      r.get("frames", ""), r.get("late", ""), r.get("ad3", "")])
        csv_f.flush()

    def fail(kind):
        summary["fail"][kind] = summary["fail"].get(kind, 0) + 1

    def save():
        summary["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(base + "_summary.json.tmp", "w") as f:
            json.dump(summary, f, indent=1)
        os.replace(base + "_summary.json.tmp", base + "_summary.json")

    def on_signal(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_signal)

    ad3 = AD3()
    t = SerialTransport(a.port)
    t.open()
    rig = Rig(t, [sp])
    rig.all_off()
    lt.LADDER = LONG
    top = len(LONG) - 1
    rig.set_step(top)
    mode_before = cmd(t, GET_DISPLAY_MODE)[0]
    rate_before = cmd(t, GET_REFRESH)[:2]
    roles = cmd(t, GET_DIO_ROLE)
    zero = [[0] * n for _ in range(n)]
    # No lit pixel is dark at any range; the controller refuses a frame with a byte above 6.
    dark16 = lt.build_block(NORMAL, lt.pack_gray_16(zero, 0))
    dark2 = lt.build_block(0x10, pack_gray_2(zero) + b"\x00")
    trig_touched = [False]
    refresh_now = [None]
    pk = [1.0]          # brightest sensor channel / VIS, raw counts (updated from the references)
    darks = {}
    cur_cycle = [0]

    def pattern(k, level=15):
        return [[level if (r_ // 2 + c // 4) % 2 == k else 0 for c in range(n)] for r_ in range(n)]

    def frame(k, level, last, panels=None, gray2=False):
        panels = lit_panels if panels is None else panels
        if gray2:
            blk, dk = lt.build_block(0x10, pack_gray_2(pattern(k, 1 if level else 0)) + bytes([last])), dark2
        else:
            blk, dk = lt.build_block(NORMAL, lt.pack_gray_16(pattern(k, level), last)), dark16
        return b"FR\x00\x00" + b"".join(blk if p in panels else dk for p in range(1, rig.panel_count + 1))

    sent = [0]

    def send(fr):
        sent[0] += 1
        t._send(bytes([lt.STREAM_FRAME, len(fr) & 0xFF, len(fr) >> 8]) + fr)
        st, _, payload, _ = lt.parse_response(t._recv_raw(timeout=4.0))
        if st != 0:
            raise Stop(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")

    def set_refresh(hz):
        if hz and hz != refresh_now[0]:
            try:
                cmd(t, SET_REFRESH, [hz & 0xFF, hz >> 8])
            except SystemExit:                      # refused while a frame shows: stop the display for this change
                rig.all_off()
                cmd(t, SET_REFRESH, [hz & 0xFF, hz >> 8])
            refresh_now[0] = hz

    def step_for(expect):
        """The most sensitive sensor step that keeps the brightest channel under half of full scale."""
        best = 0
        for i, s in enumerate(LONG):
            if pk[0] * expect * exposure(i) / full_scale(s) < 0.5:
                best = i
        return best

    def take_darks():
        """Dark reading at every sensor step (all panels off): trials follow each other with no all-off in between."""
        ad3.set(None)
        rig.all_off()
        time.sleep(0.4)
        for i in range(len(LONG)):
            rig.set_step(i)
            darks[i] = rig.read()

    def measure(frames, dmode, expect, fps=None, rate=None, hold=0.0, reads=1, gap=0.0, auto=False, trig=None):
        """Switch to this display state straight from the last one and read the sensor `reads` times while the frames
        are re-sent at `rate` a second (held when rate is None). On for at least `hold` seconds. Uses take_darks()."""
        ad3.set(trig)
        stp = top if not expect else step_for(expect)
        set_refresh(fps)
        cmd(t, SET_DISPLAY_MODE, [dmode])
        send(frames[0])
        time.sleep(0.2)
        t_on, k, late = time.monotonic(), 1, 0

        def run_for(seconds):
            nonlocal k, late
            t0, k0 = time.monotonic(), k
            while time.monotonic() - t0 < seconds:
                if rate is None:
                    time.sleep(min(0.05, max(0.0, seconds - (time.monotonic() - t0))))
                    continue
                send(frames[k % len(frames)])
                k += 1
                nxt = t0 + (k - k0) / rate
                wait = nxt - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                else:
                    late += 1

        while True:
            rig.set_step(stp)
            dark, res = darks[stp], []
            for i in range(reads):
                rig.s.start()
                run_for(rig.s.frame_ms / 1000.0 + 0.5)
                lit = rig.s.collect(timeout=3.0)
                peak = max(max(lit["spectral"].values()), *[v for kk, v in lit["channels"].items() if kk.startswith("VIS")])
                r = {"vis": (lit["vis"] - dark["vis"]) / rig.exposure, "net": float(lit["vis"] - dark["vis"]), "step": stp,
                     "frac": peak / lit["full_scale"], "peak": peak, "ad3": ad3.state}
                for kk in CH:
                    r[kk] = (lit["spectral"][kk] - dark["spectral"][kk]) / rig.exposure
                res.append(r)
                if i + 1 < reads:
                    run_for(gap)
            f = max(r["frac"] for r in res)
            if f > 0.9 and stp > 0:                 # too bright for this step: once more, less sensitive
                stp -= 1
                continue
            if auto and f < 0.08 and stp < top:
                stp = min(top, stp + (2 if f < 0.02 else 1))
                continue
            break
        if time.monotonic() - t_on < hold:
            run_for(hold - (time.monotonic() - t_on))
        for r in res:
            r["frames"], r["late"] = k, late
        return res

    def is_dark(r):
        return abs(r["net"]) * exposure(top) / exposure(r["step"]) < DARK_NET

    # ---- C1: read-back ----
    last_msg, last_samples, last_sent = {}, {}, {}

    def read_panel(p):
        pages = [bytes(cmd(t, lt.GET_PAGE, [p, pg]))[:21] for pg in (0, 1, 2)]
        st, _, data, _ = t.command(GET_PANEL_DIAG, bytes([p]), timeout=5.0)
        if st != 0 or any(pg[0] != 0 for pg in pages):
            raise RuntimeError(f"status {st}, page statuses {[pg[0] for pg in pages]}")
        d = parse_diag(bytes(data))
        return {"p0": pages[0].hex(), "p1": pages[1].hex(), "p2": pages[2].hex(), "ck": pages[2][19] | pages[2][20] << 8,
                "queue_drops": d.queue_drops, "scan_faults": d.scan_faults, "errors_shown": d.errors_shown,
                "frames_skipped": d.frames_skipped, "msg_count": d.msg_count, "samples": d.samples, "temp": d.temp_avg_c}

    def readback(where):
        rig.all_off()          # the controller refuses panel queries while a frame shows
        time.sleep(0.2)
        state = {}
        for p in range(1, a.fitted + 1):
            for attempt in (1, 2):
                try:
                    state[p] = read_panel(p)
                    break
                except (SystemExit, Exception) as e:   # noqa: BLE001
                    if attempt == 2:
                        raise Stop(f"panel {p} did not answer the read-back twice in a row ({where}): {e}")
                    time.sleep(0.5)
        raw_f.write(json.dumps({"time": time.strftime("%H:%M:%S"), "cycle": cur_cycle[0], "where": where, "panels": state}) + "\n")
        raw_f.flush()
        return state

    def compare(now, ref, where):
        bad = []
        for p in now:
            for key in ("p0", "p1", "ck", "queue_drops", "scan_faults", "errors_shown"):
                if now[p][key] != ref[p][key]:
                    bad.append(f"panel {p} {key} {ref[p][key]} -> {now[p][key]}")
            if p in last_msg and now[p]["msg_count"] < last_msg[p]:
                bad.append(f"panel {p} msg_count went back {last_msg[p]} -> {now[p]['msg_count']} (reboot?)")
            if p in last_samples and now[p]["samples"] < last_samples[p]:     # saturates at 65535, never wraps: lower = a reboot
                bad.append(f"panel {p} temperature sample count went back {last_samples[p]} -> {now[p]['samples']} (reboot?)")
            if p in last_msg and p in last_sent and now[p]["msg_count"] - last_msg[p] < 0.5 * (sent[0] - last_sent[p]):
                bad.append(f"panel {p} msg_count grew by {now[p]['msg_count'] - last_msg[p]} for {sent[0] - last_sent[p]} frames sent (reboot?)")
            last_samples[p], last_sent[p] = now[p]["samples"], sent[0]
            last_msg[p] = now[p]["msg_count"]
            ps = summary["panels"].setdefault(str(p), {"temp_min": None, "temp_max": None, "frames_skipped": 0})
            if now[p]["temp"] is not None:
                ps["temp_min"] = now[p]["temp"] if ps["temp_min"] is None else min(ps["temp_min"], now[p]["temp"])
                ps["temp_max"] = now[p]["temp"] if ps["temp_max"] is None else max(ps["temp_max"], now[p]["temp"])
            ps["frames_skipped"] = now[p]["frames_skipped"]
        temps = [now[p]["temp"] for p in now if now[p]["temp"] is not None]
        tline = f"temperature {min(temps):.1f} to {max(temps):.1f} C" if temps else "no temperature"
        row(cur_cycle[0], "C1", "readback", where + "; temp " + " ".join(f"{p}:{now[p]['temp']}" for p in now) + "; skipped "
            + " ".join(f"{p}:{now[p]['frames_skipped']}" for p in now if now[p]["frames_skipped"]), result="FAIL" if bad else "ok")
        print(f"  C1 {where}: {len(now)} panels answer; pages, checksums, fault counters " + ("as the baseline" if not bad else "CHANGED")
              + f"; {tline}", flush=True)
        if bad:
            raise Stop("read-back changed: " + "; ".join(bad))

    # ---- Triggered table through the raw panel command ----
    def trig_set(payload_hex, edge):
        rig.all_off()
        time.sleep(0.2)
        trig_touched[0] = True
        for p in lit_panels:
            panel_raw(t, p, bytes([0x03, 0x07]) + bytes.fromhex(payload_hex))
        time.sleep(0.1)
        for p in lit_panels:
            r1, r2 = cmd(t, lt.GET_PAGE, [p, 1]), cmd(t, lt.GET_PAGE, [p, 2])
            ck, want = r2[19] | r2[20] << 8, CK["v04" if p in v04 else "v05"]["rise" if edge else "fall"]
            if not r1[2] & 1 or r1[3] != edge or struct.unpack_from("<4H", r1, 4) != TB or ck != want:
                raise Stop(f"panel {p}: TB edge {edge} not read back: flags 0x{r1[2]:02X} edge {r1[3]} table "
                           f"{struct.unpack_from('<4H', r1, 4)} checksum 0x{ck:04X} (want 0x{want:04X})")

    def trig_erase(check=True):
        rig.all_off()
        time.sleep(0.2)
        rig.set_table(SET_TRIG, (0, 0, 0, 0), action=2, runs=runs_of(lit_panels))
        trig_touched[0] = False
        if check:
            time.sleep(1.0)
            for p in lit_panels:
                got = read_panel(p)
                if got["p1"] != base_state[p]["p1"] or got["ck"] != base_state[p]["ck"]:
                    raise Stop(f"panel {p}: after the erase page 1 {got['p1']} checksum 0x{got['ck']:04X}, baseline "
                               f"{base_state[p]['p1']} 0x{base_state[p]['ck']:04X}")

    def shutdown():
        """The plan's shutdown procedure. Returns a list of problems (empty = dark and every panel answers)."""
        problems = []
        try:
            rig.all_off()              # first, and independent of the AD3: a stalled AD3 start must not delay it
        except (SystemExit, Exception):   # noqa: BLE001  (the attempts below report it)
            pass
        try:
            ad3.set("low")
        except (SystemExit, Exception) as e:   # noqa: BLE001
            problems.append(f"AD3: {e}")
        for attempt in (1, 2):
            problems = [p_ for p_ in problems if p_.startswith("AD3")]
            try:
                t._ser.reset_input_buffer()
                rig.all_off()
                time.sleep(6.0)
                rig.all_off()
                time.sleep(0.4)
                rig.set_step(top)
                d = rig.read()
                if top in darks and abs(d["vis"] - darks[top]["vis"]) >= DARK_NET:
                    problems.append(f"sensor not dark: {d['vis']} against {darks[top]['vis']}")
                silent = []
                for p in range(1, a.fitted + 1):
                    st, _, _, _ = t.command(GET_PANEL_DIAG, bytes([p]), timeout=5.0)
                    if st != 0:
                        silent.append(p)
                if silent:
                    problems.append(f"panels without a diagnostics reply: {silent}")
            except (SystemExit, Exception) as e:   # noqa: BLE001
                problems.append(f"shutdown attempt {attempt}: {e}")
            if not [p_ for p_ in problems if not p_.startswith("AD3")]:
                break
        if [p_ for p_ in problems if not p_.startswith("AD3")]:
            if a.power_outlet:
                try:
                    r = subprocess.run([POWER_CLI, "off", a.power_outlet], capture_output=True, text=True, timeout=30)
                    problems.append((f"POWER CUT on {a.power_outlet}" if r.returncode == 0 else
                                     f"POWER CUT FAILED on {a.power_outlet} (exit {r.returncode}): the arena is NOT confirmed dark")
                                    + f": {r.stdout.strip()[-120:]}")
                except (OSError, subprocess.SubprocessError) as e:
                    problems.append(f"POWER CUT FAILED on {a.power_outlet}: {e}: the arena is NOT confirmed dark")
            else:
                try:
                    rig.all_off()          # the last display command; nothing more is sent to the panels
                except (SystemExit, Exception):   # noqa: BLE001
                    pass
                problems.append("SHUTDOWN UNVERIFIED (no power outlet): the arena is NOT confirmed dark")
        try:
            ad3.set(None)
        except (SystemExit, Exception) as e:   # noqa: BLE001
            problems.append(f"AD3 off: {e}")
        print("shutdown procedure: " + ("arena dark, every panel answers" if not problems else "; ".join(problems)), flush=True)
        return problems

    code, base_state = 0, {}
    try:
        if a.triggered or a.gated:
            cmd(t, SET_DIO_ROLE, [2, 1])
        take_darks()
        base_state = readback("baseline")
        for p, s in base_state.items():
            last_msg[p] = s["msg_count"]
            flags, want = bytes.fromhex(s["p1"])[2], CK["v04" if p in v04 else "v05"]["derived"]
            if p in lit_panels and a.triggered and (flags & 2 or not flags & 8):
                raise SystemExit(f"panel {p}: page 1 flags 0x{flags:02X}: a stored or session Triggered table; not handled")
            if s["ck"] != want:
                print(f"  NOTE panel {p}: checksum 0x{s['ck']:04X}, the plan's table says 0x{want:04X} (baseline kept as read)", flush=True)
        summary["baseline"] = {str(p): s for p, s in base_state.items()}
        save()
        print(f"baseline: checksums {sorted({hex(v['ck']) for v in base_state.values()})}; errors_shown "
              f"{sorted({v['errors_shown'] for v in base_state.values()})}; queue_drops {sorted({v['queue_drops'] for v in base_state.values()})}; "
              f"scan_faults {sorted({v['scan_faults'] for v in base_state.values()})}", flush=True)

        # ---- B4 references (cycle 0), whole arena, half pattern ----
        ref, guess = {}, None
        for rg in range(5):
            r = measure([frame(0, 15, rg)], 1, guess, auto=True)[0]
            ref[f"R{rg}"] = r["vis"]
            if rg == 0:
                pk[0] = max(0.3, r["peak"] / max(r["net"], 1.0))
            guess = r["vis"] / 2
            row(0, "REF", "persistent", f"whole arena range {rg} level 15 pattern 0", r=r)
            print(f"  REF Persistent range {rg}: VIS {r['vis']:.5g} ({r['vis'] / ref['R0'] * 2 ** rg:.4f} of the halving), "
                  f"{r['frac'] * 100:.0f} % FS", flush=True)
        r = measure([frame(1, 15, 0)], 1, ref["R0"])[0]
        ref["P1"] = r["vis"] / ref["R0"]
        row(0, "REF", "persistent", "whole arena range 0 level 15 pattern 1", r=r)
        r = measure([frame(0, 1, 0)], 1, ref["R0"] / 15)[0]
        row(0, "REF", "persistent", "whole arena range 0 level 1", r=r, ratio=r["vis"] * 15 / ref["R0"])
        print(f"  REF pattern 1 / pattern 0 = {ref['P1']:.4f}; level 1 x 15 / level 15 = {r['vis'] * 15 / ref['R0']:.4f}", flush=True)
        mean = (1 + ref["P1"]) / 2
        if a.triggered:
            for rate in (8000, 16000):
                for rg in range(3):
                    r = measure([frame(0, 15, rg)], 2, ref[f"R{rg}"] * rate / 60000.0, auto=True, trig=rate)[0]
                    ref[f"T{rate}_{rg}"] = r["vis"]
                    row(0, "REF", "triggered", f"derived table {rate} Hz range {rg}", r=r)
            trig_set(TB_FALL, 0)
            r = measure([frame(0, 15, 0)], 2, ref["T8000_0"], auto=True, trig=8000)[0]
            ref["TB"] = r["vis"]
            row(0, "REF", "triggered", "TB falling 8000 Hz range 0", r=r)
            trig_erase()
            print("  REF Triggered: " + ", ".join(f"{k} {v:.4g}" for k, v in ref.items() if k.startswith("T")), flush=True)
        take_darks()
        compare(readback("after the references"), base_state, "after the references")
        summary["ref"] = ref
        save()

        def level_of(rg, level, two=False):
            return ref[f"R{rg}"] * level / 15 * (mean if two else 1)

        def within(r, expect, limit):
            ratio = r["vis"] / expect
            return abs(ratio - 1) <= limit, ratio

        # ---- C2: the sensor panel alone ----
        cp_first, cp_bad = {}, {}

        def checkpoints(cycle):
            one = [sp]
            g = cp_first.get
            cps = [("P r0 L15", [frame(0, 15, 0, one)], 1, {}), ("P r2 L15", [frame(0, 15, 2, one)], 1, {}),
                   ("P r4 L15", [frame(0, 15, 4, one)], 1, {}), ("P r0 L1", [frame(0, 1, 0, one)], 1, {}),
                   ("P r4 L1", [frame(0, 1, 4, one)], 1, {}),
                   ("O200 r0 L15", [frame(0, 15, 0, one)], 0, {"fps": 200, "rate": 200}),
                   ("O200 r4 L15", [frame(0, 15, 4, one)], 0, {"fps": 200, "rate": 200}),
                   ("all-off", [frame(0, 0, 0, one)], 1, {})]
            line = []
            for name, frames, dmode, kw in cps:
                if name == "all-off":
                    r = measure(frames, dmode, None, hold=3.0)[0]
                    if not is_dark(r):
                        row(cycle, "C2", name, "expect dark", r=r, result="FAIL")
                        raise Stop(f"C2 all-off: light in a dark step, net {r['net']:.0f} counts")
                    row(cycle, "C2", name, "expect dark", r=r, result="ok")
                    line.append("all-off dark")
                    continue
                r = measure(frames, dmode, g(name), hold=3.0, auto=name not in cp_first, **kw)[0]
                cp_first.setdefault(name, r["vis"])
                ok, ratio = within(r, cp_first[name], 0.03)
                cp_bad[name] = 0 if ok else cp_bad.get(name, 0) + 1
                c = summary["checkpoints"].setdefault(name, {"first": cp_first[name], "min": 1.0, "max": 1.0})
                c["min"], c["max"] = min(c["min"], ratio), max(c["max"], ratio)
                row(cycle, "C2", name, "sensor panel alone, against the first cycle", expect=cp_first[name], r=r, ratio=ratio, limit="3 %",
                    result="ok" if ok else "FAIL")
                line.append(f"{name} {ratio:.3f}")
                if not ok:
                    fail("C2 " + name)
                    if cp_bad[name] >= 2:
                        raise Stop(f"C2 {name}: outside 3 % in two cycles in a row ({ratio:.4f})")
            if cycle == 1:
                f = cp_first
                print(f"  C2 first cycle ladder: range 2 x 4 / range 0 = {f['P r2 L15'] * 4 / f['P r0 L15']:.4f}; range 4 x 16 = "
                      f"{f['P r4 L15'] * 16 / f['P r0 L15']:.4f}; level 1 x 15 = {f['P r0 L1'] * 15 / f['P r0 L15']:.4f}; "
                      f"One-shot 200 x 5 = {f['O200 r0 L15'] * 5 / f['P r0 L15']:.4f}", flush=True)
                ladder = (("range 2 x 4", f["P r2 L15"] * 4 / f["P r0 L15"], 0.05), ("range 4 x 16", f["P r4 L15"] * 16 / f["P r0 L15"], 0.10),
                          ("level 1 x 15", f["P r0 L1"] * 15 / f["P r0 L15"], 0.03), ("One-shot 200 x 5", f["O200 r0 L15"] * 5 / f["P r0 L15"], 0.03))
                off = [f"{name} = {v:.4f} (limit {lim * 100:.0f} %)" for name, v, lim in ladder if abs(v - 1) > lim]
                if off:
                    raise Stop("first-cycle ladder on the sensor panel outside its limits: " + "; ".join(off))
            print("  C2 " + "; ".join(line), flush=True)

        # ---- C3 ----
        weights = {"oneshot": 40, "persist": 15, "persist2": 10, "dark": 10, "triggered": 15, "gated": 10}
        for k, allowed in (("triggered", a.triggered), ("gated", a.gated)):
            if not allowed:
                weights["oneshot"] += weights.pop(k)
        trig_count = [0]

        def make_trial():
            kind = rng.choices(list(weights), list(weights.values()))[0]
            s = {"kind": kind, "hold": rng.uniform(5, 15), "rg": rng.randrange(5), "level": rng.choice((15, 8, 1)),
                 "gray2": a.gray2 and rng.random() < 0.25}
            if s["gray2"]:
                s["level"] = 15
            if kind == "oneshot":
                s["fps"] = rng.choice((200, 400))
            elif kind == "triggered":
                trig_count[0] += 1
                s["rg"], s["rate"], s["gray2"] = rng.randrange(3), rng.choice((8000, 16000)), False
                s["table"] = "rise" if a.rising and trig_count[0] % 4 == 0 else rng.choice(("derived", "fall"))
            elif kind == "gated":
                s["gate"], s["gray2"] = rng.choice(("high", "500", "low")), False
            elif kind == "dark":
                s["which"] = rng.choice(["byte 5", "byte 255", "all-off"] + (["trigger stopped"] if a.triggered else []))
            return s

        def run_trial(cycle, i, s):
            """Returns True (pass) or False (outside the limit). Light in a dark step stops the run here."""
            kind, hold, rg, level, g2 = s["kind"], s["hold"], s["rg"], s["level"], s["gray2"]
            limit = 0.10 if rg == 4 else 0.05
            tag = " Gray_2" if g2 else ""
            parts = []          # (detail, expect or None for dark, reading, limit)
            if kind == "oneshot":
                e = level_of(rg, level, True) * s["fps"] / 1000.0
                r = measure([frame(0, level, rg, gray2=g2), frame(1, level, rg, gray2=g2)], 0, e, fps=s["fps"], rate=s["fps"], hold=hold)[0]
                parts.append((f"One-shot {s['fps']} /s two patterns range {rg} level {level}{tag}", e, r, limit))
            elif kind == "persist":
                e = level_of(rg, level)
                parts.append((f"Persistent hold range {rg} level {level}{tag}", e, measure([frame(0, level, rg, gray2=g2)], 1, e, hold=hold)[0], limit))
            elif kind == "persist2":
                e = level_of(rg, 15, True) * 0.98
                r = measure([frame(0, 15, rg, gray2=g2), frame(1, 15, rg, gray2=g2)], 1, e, rate=200, hold=hold)[0]
                parts.append((f"Persistent two patterns 200 /s range {rg} level 15{tag}", e, r, limit))
            elif kind == "triggered":
                scale = ref[f"T{s['rate']}_{rg}"] / ref["T8000_0"]
                if s["table"] == "derived":
                    e = ref[f"T{s['rate']}_{rg}"] * level / 15
                else:
                    trig_set(TB_RISE if s["table"] == "rise" else TB_FALL, 1 if s["table"] == "rise" else 0)
                    e = ref["TB"] * scale * level / 15
                r = measure([frame(0, level, rg)], 2, e, hold=hold, trig=s["rate"])[0]
                parts.append((f"Triggered {s['table']} {s['rate']} Hz range {rg} level {level}", e, r, limit))
                if s["table"] != "derived":
                    trig_erase()
            elif kind == "gated":
                gate = int(s["gate"]) if s["gate"].isdigit() else s["gate"]
                e = None if s["gate"] == "low" else level_of(rg, level) * (0.5 if s["gate"] == "500" else 1)
                parts.append((f"Gated gate {s['gate']} range {rg} level {level}", e, measure([frame(0, level, rg)], 3, e, hold=hold, trig=gate)[0], limit))
            elif s["which"] == "all-off":
                parts.append(("dark check: all-off frame", None, measure([frame(0, 0, 0)], rng.choice((0, 1)), None, hold=hold)[0], 0))
            elif s["which"] == "trigger stopped":
                e = ref["T8000_0"]
                parts.append(("dark check: Triggered 8000 Hz range 0, lit", e, measure([frame(0, 15, 0)], 2, e, hold=3.0, trig=8000)[0], 0.05))
                parts.append(("dark check: the trigger stopped (line low)", None, measure([frame(0, 15, 0)], 2, None, hold=hold, trig="low")[0], 0))
            else:
                b, e = int(s["which"].split()[1]), level_of(0, 15)
                parts.append(("dark check: Persistent range 0, lit", e, measure([frame(0, 15, 0)], 1, e, hold=3.0)[0], 0.05))
                parts.append((f"dark check: the same frame with range byte {b}", None, measure([frame(0, 15, b)], 1, None, hold=hold)[0], 0))
                parts.append(("dark check: range 0 again, lit", e, measure([frame(0, 15, 0)], 1, e, hold=3.0)[0], 0.05))
            good = True
            for detail, e, r, lim in parts:
                if e is None:
                    ok, ratio = is_dark(r), ""
                else:
                    ok, ratio = within(r, e, lim)
                row(cycle, "C3", kind, f"trial {i}: {detail}; {hold:.0f} s", expect=e or "", r=r, ratio=ratio,
                    limit="dark" if e is None else f"{lim * 100:.0f} %", result="ok" if ok else "FAIL")
                if not ok:
                    good = False
                    print(f"  C3 trial {i} outside: {detail}: " + (f"net {r['net']:.0f} counts" if e is None else f"{ratio:.4f} of expected"),
                          flush=True)
                    if e is None:
                        fail("C3 " + kind)
                        raise Stop(f"C3 light in a dark step: {detail}, net {r['net']:.0f} counts")
            summary["trials"][kind] = summary["trials"].get(kind, 0) + 1
            return good

        # ---- C4 ----
        long_i = [0]

        def transitions(cycle):
            states = {"One-shot": ([frame(0, 15, 0), frame(1, 15, 0)], 0, level_of(0, 15, True) * 0.4, {"fps": 400, "rate": 400}),
                      "Persistent": ([frame(0, 15, 0)], 1, level_of(0, 15), {})}
            if a.triggered:
                states["Triggered"] = ([frame(0, 15, 0)], 2, ref["T8000_0"], {"trig": 8000})
            if a.gated:
                states["Gated"] = ([frame(0, 15, 0)], 3, level_of(0, 15), {"trig": "high"})
            bad = 0
            for x in states:
                for y in states:
                    if x == y:
                        continue
                    for name in (x, y):
                        frames, dmode, e, kw = states[name]
                        r = measure(frames, dmode, e, hold=2.0, **kw)[0]
                        ok, ratio = within(r, e, 0.05)
                        row(cycle, "C4", "transition", f"{x} -> {y}: {name}", expect=e, r=r, ratio=ratio, limit="5 %", result="ok" if ok else "FAIL")
                        bad += not ok
            print(f"  C4 transition list: {len(states) * (len(states) - 1)} ordered pairs, {bad} readings outside 5 %", flush=True)
            if bad:
                fail("C4 transition")

        def long_run(cycle):
            modes = [("One-shot 400 /s range 0 two patterns", [frame(0, 15, 0), frame(1, 15, 0)], 0, level_of(0, 15, True) * 0.4,
                      {"fps": 400, "rate": 400}),
                     ("Persistent range 4 level 1 held", [frame(0, 1, 4)], 1, level_of(4, 1), {}),
                     ("Triggered 8000 Hz derived table range 0", [frame(0, 15, 0)], 2, ref["T8000_0"], {"trig": 8000}) if a.triggered else
                     ("One-shot 200 /s range 4 two patterns", [frame(0, 15, 4), frame(1, 15, 4)], 0, level_of(4, 15, True) * 0.2,
                      {"fps": 200, "rate": 200})]
            name, frames, dmode, expect, kw = modes[long_i[0] % len(modes)]
            long_i[0] += 1
            rig.set_step(step_for(expect))
            per = rig.s.frame_ms / 1000.0 + 0.5
            reads = max(2, int(a.long_s / max(10.0, per)))
            res = measure(frames, dmode, expect, reads=reads, gap=max(0.0, 10.0 - per), **kw)
            vs = [r["vis"] for r in res]
            first = sum(vs[:6]) / len(vs[:6])
            worst = max(abs(v / first - 1) for v in vs) if first > 0 else float("inf")
            ok = worst <= 0.03
            for j, r in enumerate(res):
                row(cycle, "C4", name, f"read {j}", expect=expect, r=r, ratio=r["vis"] / expect)
            row(cycle, "C4", name, f"{len(vs)} reads, largest step from the first minute {worst:.4f}", limit="3 %", result="ok" if ok else "FAIL")
            print(f"  C4 {name}: {len(vs)} reads, first minute {first / expect:.4f} of expected, largest change {worst * 100:.2f} %"
                  + ("" if ok else "  FAIL"), flush=True)
            if not ok:
                fail("C4 " + name)
            transitions(cycle)
            compare(readback("after the long run"), base_state, "after the long run")

        # ---- the night ----
        t_end, next_long, cycle = time.time() + a.hours * 3600, time.time() + a.first_long_min * 60, 0
        if os.path.exists(STOP_FILE):
            os.remove(STOP_FILE)
        while time.time() < t_end and not (a.cycles and cycle >= a.cycles):
            cycle += 1
            cur_cycle[0] = cycle
            t0 = time.time()
            print(f"cycle {cycle} {time.strftime('%H:%M:%S')}", flush=True)
            take_darks()
            compare(readback("start of the cycle"), base_state, "start of the cycle")
            checkpoints(cycle)
            if not a.no_long and time.time() >= next_long:
                next_long = time.time() + 3600
                long_run(cycle)
            else:
                again = []
                for i in range(1, a.trials + 1):
                    s = make_trial()
                    if not run_trial(cycle, i, s):
                        again.append((i, s))
                for i, s in again:               # outside its limit: once more at the end of the cycle
                    summary["repeats"] += 1
                    if not run_trial(cycle, f"{i} repeat", s):
                        fail("C3 " + s["kind"])
                        raise Stop(f"C3 trial {i} ({s}) outside its limit twice")
                print(f"  C3 {a.trials} trials, {len(again)} repeated and then inside the limit", flush=True)
            summary["cycles"] = cycle
            save()
            print(f"  cycle {cycle} took {(time.time() - t0) / 60:.1f} min; trials so far {sum(summary['trials'].values())}, "
                  f"failures {summary['fail'] or 'none'}", flush=True)
            if os.path.exists(STOP_FILE):
                print("stop file found: ending after this cycle", flush=True)
                break
        problems = shutdown()
        compare(readback("end of the run"), base_state, "end of the run")
        if problems:
            raise Stop("shutdown procedure at the end: " + "; ".join(problems))
        print(f"END: {cycle} cycles, trials {summary['trials']}, repeats {summary['repeats']}, failures {summary['fail'] or 'none'}", flush=True)
    except KeyboardInterrupt:
        summary["stop"], code = "interrupted", 130
        print("interrupted", flush=True)
    except (Stop, SystemExit, Exception) as e:   # noqa: BLE001
        summary["stop"], code = f"{type(e).__name__}: {e}", 3
        print(f"STOP RULE {time.strftime('%H:%M:%S')}: {type(e).__name__}: {e}", flush=True)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        problems = shutdown() if code else []

        def tables_back():
            if trig_touched[0]:
                trig_erase(check=False)

        for what, f in (("Triggered tables", tables_back), ("refresh rate", lambda: cmd(t, SET_REFRESH, rate_before)),
                        ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])),
                        ("Digital IO role", lambda: cmd(t, SET_DIO_ROLE, [2, roles[2]])),
                        ("all-off", rig.all_off), ("sensor off", lambda: rig.s.power_off())):
            try:
                f()
            except (SystemExit, Exception) as e:   # noqa: BLE001
                problems.append(f"{what}: {e}")
        summary["cleanup_problems"] = problems
        save()
        csv_f.close()
        raw_f.close()
        t.close()
        print("cleanup done" + ("" if not problems else "; PROBLEMS: " + "; ".join(problems)), flush=True)
    sys.exit(code or (2 if problems else 0))


if __name__ == "__main__":
    main()
