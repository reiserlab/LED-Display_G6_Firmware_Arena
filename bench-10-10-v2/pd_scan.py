"""Photodetector session on one panel (floor2): steps of photodetector-plan-2026-12-21.md (panel session).

  pixi run python -u bench-10-10-v2/pd_scan.py <port> --steps A0                    read-back, the baseline
  pixi run python -u bench-10-10-v2/pd_scan.py <port> --steps A1 --hold 120        lit block, peak printed each second (alignment)
  pixi run python -u bench-10-10-v2/pd_scan.py <port> --steps A3,B2,C1,... --detector "<model, gain, bandwidth>"
  pixi run python -u bench-10-10-v2/pd_scan.py <port> --steps END                  shutdown, erase the session table, read-back

Scope and trigger: pd_ad3.py. AD3 W1 = trigger to Digital IO 2. Detector on the scope channel given by --det-ch (default 1).
With --no-line (the 2026-12-21 runs) no trigger line is on the scope: the scope starts with the W1 generator and edge
positions are computed. Without --no-line the trigger line must be on the other scope channel.
Only a block of --panel is lit (--rows, --cols); every other panel gets a dark block. Triggered tables are set with the
panel command 0x07 action 0 (session only, never stored) through PANEL_RAW 0xD7, and only with an all-off frame showing.
Before every acquisition the gate reads page 1 of the panel and stops unless it shows the applied bit, the windows and
the edge that were sent. Shape records (parts B, D): the AD3 makes one trigger edge per scope record, so every line is
recorded and the 20 rows come in turn. Timing records (part C): 1.31 ms per record; with --no-line the W1 train is
restarted from a steady HIGH for every record.
Records: <out>/pd_<step>_<name>.npz (trig, det int16, scales, fs_hz, pre_s, t_host, meta); the meta of every condition in
<out>/pd_index.jsonl. Needs the controller bench build (0xD7, 0xDC pages).
"""
import argparse
import json
import os
import select
import struct
import subprocess
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import cmd, SET_DISPLAY_MODE, GET_DISPLAY_MODE, SET_DIO_ROLE, GET_DIO_ROLE, GET_ACTIVE_ROWS  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from tests.panel_diag_codec import parse_diag  # noqa: E402
from dim_arena import NORMAL, SET_REFRESH, GET_REFRESH, GET_PANEL_DIAG  # noqa: E402
from single_led import raw as panel_raw, crc8  # noqa: E402

n = lt.N
AD3_PY, AD3_SCRIPT = "/opt/homebrew/bin/python3.14", "bench-10-10-v2/pd_ad3.py"
TABLES = {"std": (7700, 9900, 16100, 11300), "half": (3850, 4950, 8050, 5650), "derived": (2567, 3300, 5367, 3767),
          "TB": (2000, 2300, 3500, 2400)}
TYPES = ("violet", "blue", "yellow", "orange-red")   # type = 2 x (row % 2) + (col % 2)
ALL = "all"


def C(name, table="std", flags=0, hz=2000, types=ALL, level=15, rg=0, acq="shape", lines=2000, mode=2, alt=False, lit=True, fps=0):
    return dict(name=name, table=table, flags=flags, hz=hz, types=types, level=level, rg=rg, acq=acq, lines=lines, mode=mode,
                alt=alt, lit=lit, fps=fps)


STEPS = {
    "A3": [C("yellow_L15_r0", types=2)],
    "A4": [C("dark_set1", "derived", hz=8000, acq="timing", lines=500, lit=False),
           C("dark_set2", "derived", hz=8000, acq="timing", lines=500, lit=False)],
    "B1": [C(f"{TYPES[k]}_L1_r0", types=k, level=1) for k in range(4)],
    "B2": [C(f"{TYPES[k]}_L15_r0", types=k) for k in range(4)] + [C("all_L15_r0")],
    "B3": [C(f"{TYPES[k]}_L15_r{rg}", types=k, rg=rg) for rg in (4, 5, 6) for k in range(4)],
    "B3alt": [C(f"{TYPES[k]}_L15_r{rg}", types=k, rg=rg) for rg in (2, 4) for k in range(4)],
    "B4": [C(f"{TYPES[k]}_L1_r6", types=k, level=1, rg=6) for k in range(4)],
    "B5": [C("persistent_yellow_L15_r0", types=2, mode=1, acq="pd"), C("oneshot200_yellow_L15_r0", types=2, mode=0, acq="pd", fps=200)],
    "C1": [C("derived_fall_8k", "derived", hz=8000, acq="timing", lines=500)],          # timing: `lines` = records of 1.31 ms
    "C2": [C("derived_fall_8k_two_frames", "derived", hz=8000, acq="timing", lines=500, alt=True, fps=190),
           C("derived_fall_8k_two_frames_red", "derived", hz=8000, acq="timing", lines=500, alt=True, fps=190, types=3)],
    "C3": [C("TB_fall_8k", "TB", hz=8000, acq="timing", lines=200), C("std_fall_8k", "std", hz=8000, acq="timing", lines=200)],
    "C4": [C("TB_rise_8k", "TB", flags=1, hz=8000, acq="timing", lines=200)],
    "C5": [C("std_fall_32k", "std", hz=32000, acq="timing", lines=200)],
    "C6": [C("derived_fall_8k_held", "derived", hz=8000, acq="stream")],
    "C7": [C(f"derived_fall_8k_r{rg}", "derived", hz=8000, acq="timing125", lines=200, rg=rg) for rg in (2, 4)],
    # T1, T2 (panel session, 2026-12-21): a steady train, its period swept (--sweep), one continuous record per period;
    # T2 with the same frame sent 200 times a second. Looks for periods at which the panel takes only every second edge.
    "T1": [C("std_fall_sweep", "std", types=2, acq="sweep")],
    "T2": [C("std_fall_sweep_fps200", "std", types=2, acq="sweep", fps=200)],
    "D1": [C(f"yellow_L{lv}_r0", types=2, level=lv) for lv in (1, 4, 8)],
    "D1all": [C(f"all_L{lv}_r0", level=lv) for lv in (1, 4, 8)],
    "D2": [C("yellow_L15_r0_half", "half", types=2), C("yellow_L15_r0_derived", "derived", types=2)],
    "D3": [C(f"yellow_L15_r{rg}", types=2, rg=rg) for rg in (1, 4)],
    "D3opt": [C("yellow_L15_r2", types=2, rg=2)],
    "D4": [C("violet_L15_r1", types=0, rg=1), C("violet_L15_r0_half", "half", types=0)],
}


class Ad3:
    def __init__(self, det_ch=2):
        self.p = subprocess.Popen([AD3_PY, AD3_SCRIPT] + (["--det-ch1"] if det_ch == 1 else []), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        ready, _, _ = select.select([self.p.stdout], [], [], 20.0)
        line = self.p.stdout.readline().strip() if ready else "no output in 20 s"
        if '"ok": true' not in line:
            self.p.kill()
            raise SystemExit(f"AD3 not started: {line}")

    def ask(self, c, timeout=120.0, tick=None):
        self.p.stdin.write(json.dumps(c) + "\n")
        self.p.stdin.flush()
        t0 = time.monotonic()
        while True:
            ready, _, _ = select.select([self.p.stdout], [], [], 0 if tick else 0.2)
            if ready:
                r = json.loads(self.p.stdout.readline())
                if not r.get("ok"):
                    raise SystemExit(f"AD3 {c['cmd']}: {r.get('error')}")
                return r
            if tick:
                tick()
            if time.monotonic() - t0 > timeout:
                raise SystemExit(f"AD3 {c['cmd']}: no answer in {timeout:.0f} s")

    def close(self):
        try:
            self.p.stdin.write('{"cmd": "quit"}\n')
            self.p.stdin.flush()
            self.p.wait(timeout=10)
        except Exception:   # noqa: BLE001
            self.p.kill()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--panel", type=int, default=3)
    ap.add_argument("--fitted", type=int, default=20)
    ap.add_argument("--steps", required=True)
    ap.add_argument("--only", default="", help="run only the conditions whose name contains this text")
    ap.add_argument("--rows", default="5-14", help="lit block, rows first-last (0-based)")
    ap.add_argument("--cols", default="5-14")
    ap.add_argument("--hold", type=float, default=60.0, help="A1: seconds to show the alignment frame")
    ap.add_argument("--records", type=int, default=0, help="override the number of records of each condition")
    ap.add_argument("--pd-range", type=float, default=5.0, help="scope range of the detector channel, volts peak to peak")
    ap.add_argument("--pd-offset", type=float, default=0.0)
    ap.add_argument("--pd-level", type=float, default=0.2, help="B5: scope trigger level on the detector channel, volts")
    ap.add_argument("--detector", default="", help="detector model and settings, for the log")
    ap.add_argument("--det-ch", type=int, default=1, choices=(1, 2), help="scope channel of the detector; the trigger line is on the other")
    ap.add_argument("--no-line", action="store_true", help="the trigger line is not on a scope channel: the scope starts with the "
                    "W1 generator (internal), the edge times are computed, `trig` is an open input")
    ap.add_argument("--dbg-pos", type=float, default=None, help="debug: scope trigger position in seconds")
    ap.add_argument("--shape-rate", type=float, default=125e6)
    ap.add_argument("--shape-n", type=int, default=8192)
    ap.add_argument("--sweep", default="10000:11200:5", help="T1, T2: trigger period first:last:step, microseconds")
    ap.add_argument("--sweep-s", type=float, default=1.0, help="T1, T2: seconds of record per period")
    ap.add_argument("--sweep-rate", type=float, default=500e3)
    ap.add_argument("--sensor-moved", action="store_true", help="the AS7343 was moved for the detector (log only)")
    ap.add_argument("--out", default="bench-10-10-v2/logs/pd_20261221")
    a = ap.parse_args()
    sp, steps = a.panel, a.steps.split(",")
    r0, r1 = (int(x) for x in a.rows.split("-"))
    c0, c1 = (int(x) for x in a.cols.split("-"))
    if any(x in ("T1", "T2") for x in steps):      # the sweep, checked before any hardware is touched
        try:
            lo_, hi_, st_ = (float(x) for x in a.sweep.split(":"))
        except ValueError:
            raise SystemExit("--sweep: first:last:step in microseconds")
        if not (200.0 < lo_ <= hi_ <= 1e6 and st_ >= 0.1 and (hi_ - lo_) / st_ <= 2000 and 0.2 <= a.sweep_s <= 30 and 1e5 <= a.sweep_rate <= 2e6):
            raise SystemExit("--sweep: periods above 200 us (the counter needs 200 us between bursts), first <= last, step >= 0.1 us, "
                             "at most 2000 periods, --sweep-s 0.2 to 30, --sweep-rate 100 kS/s to 2 MS/s")
        if (r0, r1, c0, c1) != (0, n - 1, 0, n - 1):
            raise SystemExit("T1, T2 need every row lit, so that every taken edge gives a burst: --rows 0-19 --cols 0-19")
    os.makedirs(a.out, exist_ok=True)
    logf = open(os.path.join(a.out, "pd_index.jsonl"), "a")
    base_path = os.path.join(a.out, "A0_baseline.json")

    def log(**rec):
        rec = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "detector": a.detector, "sensor_moved": a.sensor_moved, "rows": a.rows, "cols": a.cols, **rec}
        logf.write(json.dumps(rec) + "\n")
        logf.flush()

    t = SerialTransport(a.port)
    t.open()
    rows, _, cols = cmd(t, GET_ACTIVE_ROWS)[:3]
    count = rows * cols
    mode_before, rate_before, roles = cmd(t, GET_DISPLAY_MODE)[0], cmd(t, GET_REFRESH)[:2], cmd(t, GET_DIO_ROLE)
    dark_block = lt.build_block(NORMAL, lt.pack_gray_16([[0] * n for _ in range(n)], 255))
    off = b"FR\x00\x00" + dark_block * count
    ad3 = None
    fails = []

    def all_off():
        cmd(t, lt.ALL_OFF)

    def send(fr):
        t._send(bytes([lt.STREAM_FRAME, len(fr) & 0xFF, len(fr) >> 8]) + fr)
        st, _, payload, _ = lt.parse_response(t._recv_raw(timeout=4.0))
        if st != 0:
            raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")

    def frame(types, level, rg):
        grid = [[level if r0 <= row <= r1 and c0 <= col <= c1 and (types == ALL or 2 * (row % 2) + col % 2 == types) else 0
                 for col in range(n)] for row in range(n)]
        lit = lt.build_block(NORMAL, lt.pack_gray_16(grid, rg))
        return b"FR\x00\x00" + b"".join(lit if p == sp else dark_block for p in range(1, count + 1))

    def page(pg):
        return bytes(cmd(t, lt.GET_PAGE, [sp, pg]))[:21]

    def gate(table, flags):
        """Page 1 must show the applied bit, the windows and the edge that were sent. Returns the page as hex."""
        p1 = page(1)
        tab = struct.unpack_from("<4H", p1, 4)
        if p1[0] != 0 or p1[1] != 2 or not p1[2] & 1 or tab != tuple(table) or p1[3] != flags:
            raise SystemExit(f"GATE: page 1 {p1.hex()} does not show table {table} flags {flags} applied")
        return p1.hex()

    current = [None]
    touched = {"refresh": False}

    def live_derived():
        """The panel as it is NOW: derived table applied, nothing stored, falling edge, the expected image. Returns (ok, text)."""
        p1, p2 = page(1), page(2)
        ok = p1[0] == 0 and p1[1] == 2 and p1[2] == 0x09 and p1[3] == 0 and (p2[19] | p2[20] << 8) == 0x5790
        return ok, f"page 1 {p1.hex()} page 2 {p2.hex()}"

    def set_table(table, flags):
        if current[0] != (table, flags):
            all_off()                              # an all-off frame showing and no frames being sent
            time.sleep(0.3)
            if current[0] is None:                 # first write of this run: check the LIVE panel, not the A0 file
                ok, txt = live_derived()
                if not ok:
                    raise SystemExit(f"panel {sp} is not on the derived table with nothing stored ({txt}): no table written; "
                                     "a stored table would be erased by the cleanup. Tell the panel session")
            body = bytes([0, flags]) + struct.pack("<4H", *table)
            panel_raw(t, sp, bytes([0x03, 0x07]) + body + bytes([crc8(bytes([0x07]) + body)]))
            time.sleep(0.15)
            current[0] = (table, flags)
        return gate(table, flags)

    def read_panels():
        all_off()
        time.sleep(0.3)
        state = {}
        for p in range(1, a.fitted + 1):
            pages = [bytes(cmd(t, lt.GET_PAGE, [p, pg]))[:21] for pg in (0, 1, 2)]
            st, _, data, _ = t.command(GET_PANEL_DIAG, bytes([p]), timeout=5.0)
            if st != 0:
                raise SystemExit(f"0xD6 panel {p} refused")
            d = parse_diag(bytes(data))
            state[str(p)] = {"p0": pages[0].hex(), "p1": pages[1].hex(), "p2": pages[2].hex(), "ck": pages[2][19] | pages[2][20] << 8,
                             "queue_drops": d.queue_drops, "scan_faults": d.scan_faults, "errors_shown": d.errors_shown,
                             "frames_skipped": d.frames_skipped, "msg_count": d.msg_count, "temp": d.temp_avg_c}
        return state

    def derived_ok(s):
        p1 = bytes.fromhex(s["p1"])
        return p1[0] == 0 and p1[1] == 2 and p1[2] == 0x09 and p1[3] == 0 and s["ck"] == 0x5790

    def acquire(step, c):
        tab = TABLES[c["table"]]
        fr = frame(c["types"], c["level"], c["rg"]) if c["lit"] else off
        fr2 = frame(c["types"], 8, c["rg"]) if c["alt"] else None
        fname = os.path.join(a.out, f"pd_{step}_{c['name']}.npz")
        if os.path.exists(fname):
            fname = fname[:-4] + time.strftime("_%H%M%S.npz")
        page1 = set_table(tab, c["flags"]) if c["mode"] == 2 else ""
        stepped = c["mode"] == 2 and c["acq"] == "shape"
        idle = 0 if c["flags"] & 1 else 5          # the level before the configured edge
        trig = (ad3.ask({"cmd": "level", "v": idle if stepped else 5}) if c["mode"] == 2 and (stepped or c["acq"] == "sweep" or a.no_line and c["acq"] != "stream")
                else ad3.ask({"cmd": "trig", "hz": c["hz"], "duty": 25}) if c["mode"] == 2 else ad3.ask({"cmd": "level", "v": 0}))
        if c["mode"] == 0:
            touched["refresh"] = True
            cmd(t, SET_REFRESH, [c["fps"] & 0xFF, c["fps"] >> 8])
        cmd(t, SET_DISPLAY_MODE, [c["mode"]])
        send(fr)
        time.sleep(0.3)
        st = {"k": 0, "t0": time.monotonic()}

        def tick():                                # frames in turn (C2) or the same frame again (One-shot) while the scope runs
            if time.monotonic() - st["t0"] >= st["k"] / c["fps"]:
                send(fr2 if fr2 and st["k"] % 2 else fr)
                st["k"] += 1
        edge = "rise" if c["flags"] & 1 else "fall"
        frame_txt = ("all-off" if not c["lit"] else (f"{TYPES[c['types']]} only" if c["types"] != ALL else "all four types")
                     + f", rows {a.rows} cols {a.cols} of panel {sp}" + (f", in turn with the same block at level 8, {c['fps']} a second" if c["alt"] else "")
                     + (f", sent {c['fps']} a second" if c["fps"] and not c["alt"] else ""))
        meta_in = dict(schema=1, kind={"shape": "shape", "pd": "shape", "timing": "timing", "timing125": "timing", "stream": "stream", "sweep": "sweep"}[c["acq"]],
                       light_triggered=c["acq"] == "pd", step=step, label=c["name"], command=f"0x{0x30 | c['mode']:02X}",
                       table=c["table"], windows=tab, flags=c["flags"], range=c["rg"], level=c["level"], gray_level=c["level"], frame=frame_txt,
                       trigger_hz=None if stepped or c["mode"] != 2 else c["hz"], trigger_duty_high=None if stepped or c["mode"] != 2 else 25,
                       levels=[c["level"], 8] if c["alt"] else None, idle_level=("LOW" if c["flags"] & 1 else "HIGH") if stepped else None,
                       detector=a.detector,
                       sensor_moved=a.sensor_moved, page1=page1, time=time.strftime("%Y-%m-%d %H:%M:%S"))
        common = {"file": fname, "pd_range": a.pd_range, "pd_offset": a.pd_offset, "meta": meta_in, "hz": c["hz"]}
        line = "w1" if a.no_line else "line"
        if a.dbg_pos is not None:
            common["pos"] = a.dbg_pos
        if os.environ.get("PD_DBG_RUN"):
            common["dbg_run"] = float(os.environ["PD_DBG_RUN"])
        if os.environ.get("PD_TRIG_LAG"):
            common["trig_lag"] = float(os.environ["PD_TRIG_LAG"])
        if c["acq"] == "shape":                    # one line per record, 2 us before the edge, 65 us in all
            req = dict(cmd="capture", rate=a.shape_rate, n=a.shape_n, pre=250, records=a.records or c["lines"], src=line, edge=edge, edges=True, **common)
        elif c["acq"] == "timing125":              # C7: 125 MS/s, 262 us = two lines a record
            req = dict(cmd="capture", rate=125e6, n=32768, pre=250, records=a.records or c["lines"], src=line, edge=edge, **common)
        elif c["acq"] == "timing":                 # 1.31 ms per record: several consecutive lines
            req = dict(cmd="capture", rate=25e6, n=32768, pre=250, records=a.records or c["lines"], src=line, edge=edge, **common)
        elif c["acq"] == "pd":                     # Persistent / One-shot: the scope triggers on the light
            req = dict(cmd="capture", rate=125e6, n=8192, pre=250, records=a.records or 500, src="pd", edge="rise", level=a.pd_level, **common)
        else:                                      # C6: one continuous record; the line held LOW 2 s, HIGH 2 s, running again
            req = dict(cmd="stream", rate=2e6, seconds=6.5, schedule=[[1.0, "low"], [3.0, "high"], [5.0, c["hz"], 25]], **common)
        if c["acq"] == "sweep":                    # one continuous record per trigger period; the train runs on between records
            lo, hi, stp = (float(x) for x in a.sweep.split(":"))
            k, meta = 0, {}
            while lo + k * stp <= hi + 1e-6:
                d_us = lo + k * stp
                f_d = fname[:-4] + f"_D{d_us:08.1f}us.npz"
                if os.path.exists(f_d):            # never over an earlier record
                    f_d = f_d[:-4] + time.strftime("_%H%M%S.npz")
                m_d = {**meta_in, "period_asked_us": d_us, "trigger_hz": 1e6 / d_us, "frames_sent_before": st["k"]}
                meta = ad3.ask(dict(cmd="stream", rate=a.sweep_rate, seconds=a.sweep_s + 0.1, schedule=[[0.05, 1e6 / d_us, 25]],
                                    file=f_d, pd_range=a.pd_range, pd_offset=a.pd_offset, meta=m_d), timeout=a.sweep_s + 60.0, tick=tick if c["fps"] else None)
                ev = meta["events"][0] if meta.get("events") else {}
                log(**m_d, acq="sweep", w1=ev.get("w1"), w1_hz=ev.get("hz"), frames_sent=st["k"], file=f_d,
                    scope={x: meta.get(x) for x in ("rate", "samples", "samples_asked", "lost", "corrupted")})
                if meta.get("samples") != meta.get("samples_asked") or meta.get("lost") or meta.get("corrupted"):
                    fails.append(f"{step} D {d_us} us: stream incomplete (lost {meta.get('lost')}, corrupted {meta.get('corrupted')})")
                    break
                if k % 20 == 0:
                    print(f"{step:3s} D {d_us:8.1f} us  W1 {ev.get('hz', 0):.4f} Hz  {meta.get('samples')} samples", flush=True)
                k += 1
            ad3.ask({"cmd": "level", "v": 5})
            all_off()
            gate(tab, c["flags"])                  # still as sent after the sweep
            print(f"{step:3s} {c['name']}: {k} periods {lo:g} to {lo + (k - 1) * stp:g} us, {a.sweep_s:g} s each"
                  + (f", frame sent {c['fps']} a second ({st['k']} sends)" if c["fps"] else ""), flush=True)
            return
        else:
            meta = ad3.ask(req, timeout=300.0, tick=tick if c["fps"] else None)
        all_off()
        if c["mode"] == 0:
            cmd(t, SET_REFRESH, rate_before)
        if c["mode"] == 2:
            gate(tab, c["flags"])                  # still as sent after the acquisition
        log(**meta_in, acq=c["acq"], w1=trig.get("w1"), frames_sent=st["k"], file=fname, scope=meta)
        took = f"{meta.get('records', meta.get('samples'))} of {meta.get('records_asked', meta.get('samples_asked'))}"
        print(f"{step:3s} {c['name']:32s} table {c['table']:7s} edge {edge} " + (f"edges sent {meta.get('edges_sent')}" if stepped else f"{c['hz']:5d} Hz")
              + f"  {took} in {meta.get('seconds', 6.5):.1f} s  "
              f"detector {meta.get('ch2_min', float('nan')):+.4f} .. {meta.get('ch2_max', float('nan')):+.4f} V"
              + ("  CLIPPED" if meta.get("ch2_clip") else "") + (f"  scale check {meta['scale_check']:.2g} V" if "scale_check" in meta else "")
              + (f"  timeouts {meta['timeouts']}" if meta.get("timeouts") else "") + (f"  lost {meta['lost']} corrupted {meta['corrupted']}" if "lost" in meta else ""),
              flush=True)
        if "samples" in meta and (meta.get("samples") != meta.get("samples_asked") or meta.get("lost") or meta.get("corrupted")):
            fails.append(f"{step} {c['name']}: stream incomplete ({meta.get('samples')} of {meta.get('samples_asked')} samples, "
                         f"lost {meta.get('lost')}, corrupted {meta.get('corrupted')})")
        if meta.get("ch2_clip"):
            fails.append(f"{step} {c['name']}: detector clipped")
        if meta.get("records", 1) == 0:
            fails.append(f"{step} {c['name']}: no record (no scope trigger)")
        elif "records_asked" in meta and meta.get("records") != meta.get("records_asked"):
            fails.append(f"{step} {c['name']}: {meta.get('records')} of {meta.get('records_asked')} records")
        elif stepped and meta.get("edges_sent") != meta.get("records"):
            fails.append(f"{step} {c['name']}: {meta.get('edges_sent')} edges sent, {meta.get('records')} records")

    try:
        cmd(t, SET_DIO_ROLE, [2, 1])
        ad3 = Ad3(a.det_ch)
        ad3.ask({"cmd": "level", "v": 0})
        for step in steps:
            if step == "A0":
                s = read_panels()
                json.dump(s, open(base_path, "w"), indent=1)
                log(step="A0", label="baseline", panels=s)
                print(f"A0  panel {sp}: page 1 {s[str(sp)]['p1']} page 2 {s[str(sp)]['p2']} checksum 0x{s[str(sp)]['ck']:04X}; all panels: "
                      f"scan_faults {sum(v['scan_faults'] for v in s.values())}, queue_drops {sum(v['queue_drops'] for v in s.values())}", flush=True)
                if not derived_ok(s[str(sp)]):
                    raise SystemExit(f"A0: panel {sp} does not run the derived table with nothing stored: STOP, tell the panel session")
            elif step == "A1":                     # alignment: the block lit with all four types, the peak printed each second
                if not (os.path.exists(base_path) and derived_ok(json.load(open(base_path))[str(sp)])):
                    raise SystemExit("run A0 first: no passed baseline")
                p1 = set_table(TABLES["std"], 0)
                ad3.ask({"cmd": "trig", "hz": 2000, "duty": 25})
                cmd(t, SET_DISPLAY_MODE, [2])
                send(frame(ALL, 15, 0))
                print(f"A1  lit: rows {a.rows} cols {a.cols} of panel {sp}, standard table, 2 kHz, page 1 {p1}; move the detector for the largest signal", flush=True)
                t_end = time.monotonic() + a.hold
                while time.monotonic() < t_end:
                    # free-running scope (no trigger line needed), 13 ms a record = 26 lines, so every row is in each record
                    m = ad3.ask({"cmd": "capture", "file": os.path.join(a.out, "A1_align_last.npz"), "rate": 2.5e6, "n": 32768, "pre": 250,
                                 "records": 4, "src": "line", "edge": "fall", "auto": True, "pd_range": a.pd_range, "pd_offset": a.pd_offset})
                    print(f"     {time.strftime('%H:%M:%S')}  detector {m.get('ch2_min', 0):+.4f} .. {m.get('ch2_max', 0):+.4f} V  "
                          f"(peak to peak {m.get('ch2_max', 0) - m.get('ch2_min', 0):.4f} V, mean {m.get('ch2_mean', 0):+.4f} V)"
                          + ("  CLIPPED" if m.get("ch2_clip") else "") + (f"  NO TRIGGER x{m['timeouts']}" if m.get("timeouts") else ""), flush=True)
                all_off()
            elif step == "END":
                break
            elif step in STEPS:
                if not (os.path.exists(base_path) and derived_ok(json.load(open(base_path))[str(sp)])):
                    raise SystemExit("run A0 first: no passed baseline (panel must run the derived table with nothing stored)")
                for c in STEPS[step]:
                    if a.only in c["name"]:
                        acquire(step, c)
            else:
                raise SystemExit(f"unknown step {step}; known: A0 A1 END {' '.join(STEPS)}")
            if fails:
                print(f"STOP: {fails}", flush=True)
                break
    finally:
        problems = []
        end = "END" in steps

        def erase():        # only if a 0x07 was sent in this run (set_table checked the live panel before the first one)
            if current[0] is not None:
                p1 = page(1)
                if p1[0] != 0 or p1[1] != 2 or p1[2] & 0x02:     # a stored table appeared since: action 2 would erase it
                    raise SystemExit(f"page 1 {p1.hex()} shows a stored table (or no answer): NOT erased; tell the panel session")
                body = bytes([2, 0]) + struct.pack("<4H", *TABLES["TB"])
                for attempt in (1, 2):
                    panel_raw(t, sp, bytes([0x03, 0x07]) + body + bytes([crc8(bytes([0x07]) + body)]))
                    time.sleep(0.3)
                    p1, p2 = page(1), page(2)
                    if p1[2] == 0x09 and p1[3] == 0 and (p2[19] | p2[20] << 8) == 0x5790:
                        return
                    time.sleep(1.0)
                raise SystemExit(f"after the erase page 1 {p1.hex()} page 2 {p2.hex()}")

        def compare():
            ok, txt = live_derived()               # every run ends with the live panel checked
            if not ok:
                raise SystemExit(f"panel {sp} is NOT on the derived table at the end: {txt}")
            if end and not os.path.exists(base_path):
                raise SystemExit("END without an A0 baseline in this folder: nothing to compare against")
            if end and os.path.exists(base_path):
                ref, now = json.load(open(base_path)), read_panels()
                ch = [f"panel {p} {k} {ref[p][k]} -> {now[p][k]}" for p in now for k in ("p0", "p1", "ck", "queue_drops", "scan_faults", "errors_shown", "frames_skipped")
                      if now[p][k] != ref[p][k]]
                log(step="END", label="read-back", panels=now, changes=ch)
                print(f"END panel {sp} scan_faults {now[str(sp)]['scan_faults']}; changes against A0: " + ("none" if not ch else "; ".join(ch)), flush=True)
                if ch:
                    raise SystemExit(f"{len(ch)} changes against A0")

        for what, f in (("trigger LOW", lambda: ad3 and ad3.ask({"cmd": "level", "v": 0})), ("all-off", all_off),
                        ("wait", lambda: time.sleep(6.0 if end else 1.0)), ("all-off again", all_off), ("erase the session table", erase),
                        ("read-back", compare),
                        # only if this run set a rate: SET_REFRESH makes the controller's rate explicit until reset
                        ("refresh rate", lambda: touched["refresh"] and cmd(t, SET_REFRESH, rate_before)),
                        ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])),
                        ("AD3 off", lambda: ad3 and ad3.close()),      # before the role: W1 must not drive an output pin
                        ("Digital IO role", lambda: cmd(t, SET_DIO_ROLE, [2, roles[2]])), ("port", t.close)):
            try:
                f()
            except (SystemExit, Exception) as e:   # noqa: BLE001  (each step is tried whatever the one before did)
                problems.append(f"{what}: {e}")
        print("cleanup done: dark, derived table read back, AD3 off" if not problems else "CLEANUP PROBLEMS: " + "; ".join(problems), flush=True)
    sys.exit(1 if fails or problems else 0)


if __name__ == "__main__":
    main()
