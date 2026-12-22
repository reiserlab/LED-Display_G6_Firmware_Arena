#!/opt/homebrew/bin/python3.14
"""Figures and numbers for panel-dim-report-2026-12-21.md (LAB-286).

Reads the bench logs of 2026-12-20/21 (soak, AS7343 light sensor, photodetector records) and writes PNG charts
to bench-10-10-v2/report-2026-12-21/ plus numbers.json. Needs numpy and matplotlib (homebrew Python).
Run from the worktree root:  /opt/homebrew/bin/python3.14 bench-10-10-v2/report_figs.py
"""
import csv, glob, json, os, re, sys
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

B = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(B, "logs")
PD20, PD0 = os.path.join(LOGS, "pd_20261221"), os.path.join(LOGS, "pd_20261221_0dB")
OUT = os.path.join(B, "report-2026-12-21")
os.makedirs(OUT, exist_ok=True)
NUM = {}
COLORS = ["violet", "blue", "yellow", "orange-red"]
CC = {"violet": "#7b3fc4", "blue": "#1f6fd0", "yellow": "#c9a000", "orange-red": "#d1401f", "vis": "#444444"}
CH = {"violet": "F1_405", "blue": "FZ_450", "yellow": "FXL_600", "orange-red": "F6_640"}
plt.rcParams.update({"font.size": 9, "axes.grid": True, "grid.alpha": 0.3, "figure.dpi": 130, "savefig.bbox": "tight", "figure.constrained_layout.use": True})


def save(fig, name):
    fig.savefig(os.path.join(OUT, name)); plt.close(fig); print("wrote", name)


def hms(t):
    h, m, s = (int(x) for x in t.split(":")); return h + m / 60 + s / 3600


# ----------------------------------------------------------------------------- soak
def soak():
    rows = list(csv.DictReader(open(os.path.join(LOGS, "range2-soak_20261221_run3.csv"))))
    summ = json.load(open(os.path.join(LOGS, "range2-soak_20261221_run3_summary.json")))
    kinds = [("oneshot", "One-shot"), ("persist", "Persistent"), ("persist2", "Persistent, two patterns"),
             ("triggered", "Triggered"), ("gated", "Gated")]
    fig, ax = plt.subplots(2, 1, figsize=(9, 6.2), sharex=True)
    dev = {}
    for k, name in kinds:
        r = [x for x in rows if x["step"] == "C3" and x["kind"] == k and x["ratio"]]
        t = [hms(x["time"]) for x in r]; y = np.array([float(x["ratio"]) for x in r])
        dev[name] = dict(n=len(y), min=float(y.min()), max=float(y.max()))
        ax[0].plot(t, y, ".", ms=4, label=f"{name} ({len(y)})")
    ax[0].axhline(1.05, color="r", lw=0.8, ls="--"); ax[0].axhline(0.95, color="r", lw=0.8, ls="--")
    ax[0].set_ylabel("measured / expected light"); ax[0].set_ylim(0.9, 1.1)
    ax[0].set_title("Overnight soak, run 3 (range2 image on 20 panels): every lit trial against its expected light; dashed = 5 % limit")
    ax[0].legend(ncol=3, fontsize=8)
    for k in summ["checkpoints"]:
        r = [x for x in rows if x["step"] == "C2" and x["kind"] == k and x["ratio"]]
        ax[1].plot([hms(x["time"]) for x in r], [float(x["ratio"]) for x in r], "-o", ms=3, lw=0.8, label=k)
    ax[1].set_ylabel("checkpoint / first cycle"); ax[1].set_xlabel("time of day (h, ET)"); ax[1].set_ylim(0.97, 1.03)
    ax[1].set_title("Seven fixed checkpoints, repeated every cycle (P = Persistent, O200 = One-shot 200 /s, r = range, L = level)")
    ax[1].legend(ncol=4, fontsize=8)
    save(fig, "01_soak_trials.png")
    NUM["soak_trial_ratio"] = dev
    NUM["soak_trials"] = summ["trials"]; NUM["soak_fail"] = summ["fail"]

    rb = [json.loads(l) for l in open(os.path.join(LOGS, "range2-soak_20261221_run3_readbacks.jsonl"))]
    fig, ax = plt.subplots(1, 2, figsize=(9, 3.2))
    t = [hms(x["time"]) for x in rb]
    for p in sorted(rb[0]["panels"], key=int):
        ax[0].plot(t, [x["panels"][p].get("temp", np.nan) for x in rb], lw=0.8, color="#d1401f" if int(p) > 10 else "#1f6fd0")
    ax[0].set_xlabel("time of day (h, ET)"); ax[0].set_ylabel("panel temperature (C)")
    ax[0].set_title("Panel temperatures (blue: panels 1-10, v0.5; red: 11-20, v0.4)")
    tot = {c: sum(max(x["panels"][p].get(c, 0) for x in rb) - rb[0]["panels"][p].get(c, 0) for p in rb[0]["panels"])
           for c in ("queue_drops", "scan_faults", "frames_skipped", "errors_shown")}
    ax[1].bar(range(len(tot)), list(tot.values()), color="#444"); ax[1].set_xticks(range(len(tot)), list(tot), rotation=15)
    ax[1].set_ylim(0, 5); ax[1].set_title(f"Panel error counters: increase over the run, all 20 panels ({len(rb)} read-backs)")
    for i, v in enumerate(tot.values()): ax[1].text(i, v + 0.1, str(v), ha="center")
    save(fig, "02_soak_temps_counters.png")
    NUM["soak_counter_increase"] = tot


# ----------------------------------------------------------------------------- AS7343 light sensor
def sensor():
    recs = [json.loads(l) for l in open(os.path.join(LOGS, "floor2-oneshot_20261221.jsonl"))]
    recs = [r for r in recs if r.get("step")]
    def get(step, rg, lv, fps=200):
        for r in recs:
            if r["step"] == step and r.get("range") == rg and r.get("level") == lv and r["fps"] == fps and "last byte" not in r["label"]:
                return r["net"]
    keys = ["vis"] + [CH[c] for c in COLORS]; names = ["vis"] + COLORS
    fig, ax = plt.subplots(1, 3, figsize=(12, 3.6))
    ref = get("O2", 0, 15); tab = {}
    for k, n in zip(keys, names):
        y = []
        for rg in range(7):
            v = get("O2" if rg < 5 else "O3", rg, 15); y.append(v[k] * 2 ** rg / ref[k])
        tab[n] = [round(v, 4) for v in y]
        ax[0].plot(range(7), y, "-o", ms=4, color=CC[n], label=n if n != "vis" else "all visible")
    ax[0].axhline(1, color="k", lw=0.6); ax[0].set_ylim(0.8, 1.3); ax[0].set_xlabel("range (light = 1 / 2^range)")
    ax[0].set_ylabel("light x 2^range / range 0"); ax[0].set_title("Light sensor: range steps, level 15\n(1.00 = exact halving per step)"); ax[0].legend(fontsize=7)
    NUM["sensor_range_x2r_over_r0"] = tab
    lev = {}
    for rg, mk in ((5, "o"), (6, "s")):
        r15 = get("O3", rg, 15)["vis"]; ls = [8, 4, 2, 1]
        y = [get("O3", rg, l)["vis"] * 15 / l / r15 for l in ls]; lev[rg] = [round(v, 4) for v in y]
        ax[1].plot(ls, y, "-" + mk, ms=5, label=f"range {rg}")
    for rg in range(5):
        y = get("O2", rg, 1)["vis"] * 15 / get("O2", rg, 15)["vis"]; lev[f"{rg}_L1"] = round(y, 4)
        ax[1].plot([1], [y], "x", color="gray")
    ax[1].plot([], [], "x", color="gray", label="ranges 0-4, level 1 only")
    ax[1].axhline(1, color="k", lw=0.6); ax[1].set_xscale("log", base=2); ax[1].set_ylim(0.85, 1.2); ax[1].set_xlabel("gray level")
    ax[1].set_ylabel("light x 15 / level / level 15"); ax[1].set_title("Light sensor: gray levels inside a range\n(1.00 = proportional)"); ax[1].legend(fontsize=7)
    NUM["sensor_level_linearity"] = lev
    # the whole ladder, relative to One-shot 200/s range 0 level 15
    pts = []
    for r in recs:
        if r["step"] in ("O2", "O3") and r["fps"] == 200 and "level" in r and "range" in r:
            pts.append((r["range"], r["level"], r["net"]["vis"] / ref["vis"]))
    for rg in range(7):
        p = sorted([(l, v) for g, l, v in pts if g == rg])
        ax[2].plot([l for l, v in p], [v for l, v in p], "-o", ms=4, label=f"range {rg}")
        ax[2].plot([1, 15], [1 / 15 / 2 ** rg, 1 / 2 ** rg], ":", color="gray", lw=0.7)
    ax[2].set_xscale("log", base=2); ax[2].set_yscale("log"); ax[2].set_xlabel("gray level"); ax[2].set_ylabel("light / (range 0, level 15)")
    ax[2].set_title("Light sensor: the ladder, One-shot 200 /s\n(dotted = ideal)"); ax[2].legend(fontsize=7, ncol=2)
    save(fig, "03_sensor_ranges_levels.png")
    NUM["sensor_dimmest_over_brightest_oneshot200"] = min(v for g, l, v in pts)
    fr = {}
    for rg, st in ((0, "O2"), (4, "O2"), (5, "O3"), (6, "O3")):
        a, b = get(st, rg, 15, 400), get(st, rg, 15, 200)
        if a and b: fr[rg] = round(a["vis"] / b["vis"], 4)
    NUM["sensor_400_over_200_fps"] = fr


# ----------------------------------------------------------------------------- photodetector helpers
def load(folder, name):
    # the exact name, or the name plus a _HHMMSS time (a repeated set): never another condition with the same prefix
    g = [p for p in glob.glob(os.path.join(folder, name + "*.npz")) if re.fullmatch(re.escape(name) + r"(_\d{6})?\.npz", os.path.basename(p))]
    g = sorted(g, key=os.path.getmtime)
    if not g: return None
    d = np.load(g[-1]); m = json.loads(str(d["meta"]))
    x = d["det"].astype(np.float32) * float(d["det_scale"]) + float(d["det_offset"])
    return x, float(d["fs_hz"]), m


def shape(folder, name, win_us=67.5):
    """records minus their own pre-trigger baseline, area per record (V s) over win_us after the edge, sample rate, pre"""
    r = load(folder, name)
    if r is None: return None
    x, fs, m = r; pre = int(m["pre"])
    y = x - x[:, :pre - 50].mean(axis=1, keepdims=True)
    return y, y[:, pre:pre + int(win_us * 1e-6 * fs)].sum(axis=1) / fs, fs, pre


WIN = {0: 55.0, 1: 30.0, 4: 10.0, 5: 10.0, 6: 10.0}      # integration window per range (us): the burst plus a margin


def best(y, area, n=1):
    i = np.argsort(area)[::-1][:n]; return y[i]


def pulses(tr, fs, frac=0.4):
    th = frac * tr.max(); b = (tr > th).astype(int)
    up, dn = np.where(np.diff(b) == 1)[0], np.where(np.diff(b) == -1)[0]
    if len(up) and len(dn) and dn[0] < up[0]: dn = dn[1:]
    n = min(len(up), len(dn)); return up[:n], dn[:n]


def pd_shapes():
    # four colors, level 15, range 0, 0 dB: brightest single record
    fig, ax = plt.subplots(2, 2, figsize=(10, 5.2), sharex=True)
    tab = {}
    for a, c in zip(ax.flat, COLORS):
        y, ar, fs, pre = shape(PD0, f"pd_B2_{c}_L15_r0"); tr = best(y, ar)[0]
        t = (np.arange(len(tr)) - pre) / fs * 1e6
        a.plot(t, tr * 1e3, color=CC[c], lw=0.7)
        up, dn = pulses(tr, fs); w = (dn - up) / fs * 1e6; sp = np.diff(up) / fs * 1e6
        tab[c] = dict(pulses=int(len(up)), width_us=round(float(np.median(w)), 3), spacing_us=round(float(np.median(sp)), 3),
                      first_onset_us=round(float((up[0] - pre) / fs * 1e6), 2), last_end_us=round(float((dn[-1] - pre) / fs * 1e6), 2))
        a.set_title(f"{c}: {len(up)} pulses, {np.median(w):.2f} us wide, {np.median(sp):.2f} us apart; last light at {tab[c]['last_end_us']:.1f} us", fontsize=8)
        a.set_xlim(-2, 60); a.set_ylabel("detector (mV)")
    for a in ax[1]: a.set_xlabel("time after the trigger edge (us)")
    fig.suptitle("Photodetector, 0 dB: one trigger edge = one row, single record. Level 15, range 0, standard table", fontsize=10)
    save(fig, "04_pd_pulses_four_colors.png"); NUM["pd_pulse_r0_L15_0dB"] = tab

    # levels: 1, 4, 8, 15 (yellow, 20 dB set has all four)
    fig, ax = plt.subplots(1, 2, figsize=(11, 3.4), gridspec_kw={"width_ratios": [2, 1]})
    lv = {}
    for i, (l, nm) in enumerate(((1, "pd_D1_yellow_L1_r0"), (4, "pd_D1_yellow_L4_r0"), (8, "pd_D1_yellow_L8_r0"), (15, "pd_B2_yellow_L15_r0"))):
        y, ar, fs, pre = shape(PD20, nm); tr = best(y, ar)[0]; t = (np.arange(len(tr)) - pre) / fs * 1e6
        ax[0].plot(t, tr + i * 0.7, lw=0.7, label=f"level {l}: {len(pulses(tr, fs)[0])} pulses"); lv[l] = float(ar.mean())
    ax[0].set_xlim(-2, 55); ax[0].set_xlabel("time after the trigger edge (us)"); ax[0].set_ylabel("detector (V), traces offset")
    ax[0].set_title("Yellow, range 0, 20 dB: the gray level is the number of pulses"); ax[0].legend(fontsize=7, loc="upper right")
    ls = sorted(lv); rel = [lv[l] * 15 / l / lv[15] for l in ls]
    ax[1].plot(ls, rel, "-o"); ax[1].axhline(1, color="k", lw=0.6); ax[1].set_ylim(0.9, 1.1); ax[1].set_xlabel("gray level")
    ax[1].set_ylabel("light x 15 / level / level 15"); ax[1].set_title("Light per trigger against level")
    save(fig, "05_pd_levels.png"); NUM["pd_level_linearity_yellow_r0_20dB"] = dict(zip(map(str, ls), [round(v, 4) for v in rel]))

    # ranges: yellow, 0 dB, brightest record, zoom
    fig, ax = plt.subplots(2, 3, figsize=(12, 5.4))
    sets = [(0, "pd_B2_yellow_L15_r0"), (1, "pd_D3_yellow_L15_r1"), (4, "pd_B3_yellow_L15_r4"), (5, "pd_B3_yellow_L15_r5"), (6, "pd_B3_yellow_L15_r6")]
    rt = {}
    for a, (rg, nm) in zip(ax.flat, sets):
        y, ar, fs, pre = shape(PD0, nm); tr = best(y, ar)[0]; t = (np.arange(len(tr)) - pre) / fs * 1e6
        up, dn = pulses(tr, fs); w = np.median(dn - up) / fs * 1e9; sp = np.median(np.diff(up)) / fs * 1e6 if len(up) > 1 else np.nan
        end = (dn[-1] - pre) / fs * 1e6
        rt[rg] = dict(pulses=int(len(up)), width_ns=round(float(w)), spacing_us=round(float(sp), 3), last_end_us=round(float(end), 2), peak_mV=round(float(tr.max() * 1e3), 1))
        a.plot(t, tr * 1e3, color=CC["yellow"], lw=0.7); a.set_xlim(-1, max(8, end * 1.25))
        a.set_title(f"range {rg} (1/{2 ** rg}): {len(up)} pulses, {w:.0f} ns wide, {sp:.2f} us apart, ends {end:.1f} us", fontsize=8)
        a.set_xlabel("time after the edge (us)"); a.set_ylabel("mV")
    a = ax.flat[5]
    for rg, nm in sets:
        y, ar, fs, pre = shape(PD0, nm); tr = best(y, ar)[0]; up, dn = pulses(tr, fs)
        s = slice(up[0] - 15, up[0] + 160); a.plot((np.arange(s.start, s.stop) - up[0]) / fs * 1e9, tr[s] * 1e3, lw=0.9, label=f"range {rg}")
    a.set_xlabel("time from the first pulse's start (ns)"); a.set_ylabel("mV"); a.set_title("First pulse of each range, overlaid", fontsize=8); a.legend(fontsize=7)
    fig.suptitle("Photodetector, 0 dB, yellow, level 15: each range step halves the pulse width (detector limit about 40 ns)", fontsize=10)
    save(fig, "06_pd_ranges_yellow.png"); NUM["pd_ranges_yellow_0dB_best_record"] = rt

    # window tables (20 dB): std, half, derived
    fig, ax = plt.subplots(1, 1, figsize=(9, 3.2)); wt = {}
    for i, (nm, lab, win) in enumerate((("pd_B2_yellow_L15_r0", "standard", 16100), ("pd_D2_yellow_L15_r0_half", "half", 8050), ("pd_D2_yellow_L15_r0_derived", "derived", 5367))):
        y, ar, fs, pre = shape(PD20, nm); tr = best(y, ar)[0]; up, dn = pulses(tr, fs)
        w = np.median(dn - up) / fs * 1e6; end = (dn[-1] - pre) / fs * 1e6
        wt[lab] = dict(window_ns=win, window_over_15_us=round(win / 15 / 1000, 3), width_us=round(float(w), 3), last_end_us=round(float(end), 2), area_rel=float(ar.mean()))
        ax.plot((np.arange(len(tr)) - pre) / fs * 1e6, tr + i * 0.7, lw=0.7, label=f"{lab} table: yellow window {win} ns, pulse {w:.2f} us, ends {end:.1f} us")
    a0 = wt["standard"]["area_rel"]
    for k in wt: wt[k]["area_rel"] = round(wt[k]["area_rel"] / a0, 4)
    ax.set_xlim(-2, 60); ax.set_xlabel("time after the trigger edge (us)"); ax.set_ylabel("detector (V), traces offset")
    ax.set_title("Triggered-mode window tables, yellow, level 15, range 0 (20 dB): the table sets pulse width and total duration"); ax.legend(fontsize=7)
    save(fig, "07_pd_window_tables.png"); NUM["pd_window_tables_yellow_20dB"] = wt


def explainer():
    """How a trigger edge, the gray level, the range and the Triggered table shape the light of one row (measured traces)."""
    fig = plt.figure(figsize=(12, 10.5)); gs = fig.add_gridspec(4, 2, height_ratios=[1.1, 1.2, 1.2, 0.75])
    # A: one trigger edge, all colors
    a = fig.add_subplot(gs[0, :]); y, ar, fs, pre = shape(PD0, "pd_B2_all_L15_r0"); tr = best(y, ar)[0]; t = (np.arange(len(tr)) - pre) / fs * 1e6
    a.plot(t, tr * 1e3, color="#444", lw=0.7); a.axvline(0, color="r", lw=1.2); top = tr.max() * 1e3
    a.text(0.3, top * 1.12, "trigger edge", color="r", fontsize=8); up, dn = pulses(tr, fs, 0.25)
    a.annotate("", xy=(4.0, top * 1.05), xytext=(7.08, top * 1.05), arrowprops=dict(arrowstyle="<->", lw=0.8)); a.text(4.2, top * 1.1, "one slot, 3.08 us", fontsize=8)
    end = (dn[-1] - pre) / fs * 1e6; a.axvline(end, color="k", ls="--", lw=0.8); a.text(end + 0.4, top * 0.8, f"last light {end:.0f} us\nthen dark until\nthe next edge", fontsize=8)
    a.set_xlim(-3, 60); a.set_ylim(-12, top * 1.3); a.set_ylabel("detector (mV)"); a.set_xlabel("time after the trigger edge (us)")
    a.set_title("A. One trigger edge shows ONE row, as a burst of 15 slots (all four colors lit, level 15, range 0, standard table)", fontsize=9, loc="left")
    # B: colors within a slot
    a = fig.add_subplot(gs[1, 0])
    for c in COLORS:
        y, ar, fs, pre = shape(PD0, f"pd_B2_{c}_L15_r0"); tr = best(y, ar)[0]; up, dn = pulses(tr, fs)
        a.plot((np.arange(len(tr)) - pre) / fs * 1e6, tr / tr.max(), color=CC[c], lw=0.9, label=f"{c}: {np.median(dn - up) / fs * 1e6:.2f} us")
    a.set_xlim(0, 8); a.set_xlabel("time after the trigger edge (us)"); a.set_ylabel("detector, each color scaled to 1"); a.legend(fontsize=7, title="pulse width", title_fontsize=7)
    a.set_title("B. TABLE: each color has its own pulse width in the slot\n(Triggered table, ns per color for 15 slots: 7700, 9900, 16100, 11300)", fontsize=9, loc="left")
    # C: gray level
    a = fig.add_subplot(gs[1, 1])
    for i, (l, nm) in enumerate(((1, "pd_D1_yellow_L1_r0"), (4, "pd_D1_yellow_L4_r0"), (8, "pd_D1_yellow_L8_r0"), (15, "pd_B2_yellow_L15_r0"))):
        y, ar, fs, pre = shape(PD20, nm); tr = best(y, ar)[0]; a.plot((np.arange(len(tr)) - pre) / fs * 1e6, tr / tr.max() + i * 1.25, color=CC["yellow"], lw=0.7)
        a.text(50, i * 1.25 + 0.3, f"level {l}", fontsize=8)
    a.set_xlim(-2, 58); a.set_yticks([]); a.set_xlabel("time after the trigger edge (us)")
    a.set_title("C. GRAY LEVEL: level n lights the first n of the 15 slots\n(yellow, range 0). Pulse width does not change", fontsize=9, loc="left")
    # D: range
    a = fig.add_subplot(gs[2, 0]); sets = [(0, "pd_B2_yellow_L15_r0"), (1, "pd_D3_yellow_L15_r1"), (4, "pd_B3_yellow_L15_r4"), (6, "pd_B3_yellow_L15_r6")]
    for i, (rg, nm) in enumerate(sets):
        y, ar, fs, pre = shape(PD0, nm); tr = best(y, ar)[0]; up, dn = pulses(tr, fs); w = np.median(dn - up) / fs * 1e9; end = (dn[-1] - pre) / fs * 1e6
        a.plot((np.arange(len(tr)) - pre) / fs * 1e6, tr / tr.max() + i * 1.25, color=CC["yellow"], lw=0.7)
        a.text(50, i * 1.25 + 0.3, f"range {rg} (1/{2 ** rg})\n{w:.0f} ns pulses, ends {end:.0f} us", fontsize=7)
    a.set_xlim(-2, 72); a.set_yticks([]); a.set_xlabel("time after the trigger edge (us)")
    a.set_title("D. RANGE (brightness): every pulse is about 1/2 as wide per range step,\nstill 15 slots; the burst gets shorter (yellow, level 15)", fontsize=9, loc="left")
    # E: table
    a = fig.add_subplot(gs[2, 1])
    for i, (nm, lab) in enumerate((("pd_B2_yellow_L15_r0", "standard"), ("pd_D2_yellow_L15_r0_half", "half"), ("pd_D2_yellow_L15_r0_derived", "derived (1/3)"))):
        y, ar, fs, pre = shape(PD20, nm); tr = best(y, ar)[0]; up, dn = pulses(tr, fs); end = (dn[-1] - pre) / fs * 1e6
        a.plot((np.arange(len(tr)) - pre) / fs * 1e6, tr / tr.max() + i * 1.25, color=CC["yellow"], lw=0.7)
        a.text(50, i * 1.25 + 0.3, f"{lab} table\n{np.median(dn - up) / fs * 1e6:.2f} us pulses, ends {end:.0f} us", fontsize=7)
    a.set_xlim(-2, 72); a.set_yticks([]); a.set_xlabel("time after the trigger edge (us)")
    a.set_title("E. TABLE again: a shorter table shortens every pulse and the burst,\nso a faster trigger fits (yellow, level 15, range 0)", fontsize=9, loc="left")
    # F: summary
    a = fig.add_subplot(gs[3, :]); a.axis("off")
    a.text(0.0, 1.0, "How they combine (one color, one row, one trigger edge):\n\n"
           "    light per trigger  =  gray level (0-15 slots lit)  x  (table pulse width for that color - a fixed dead time of 13-39 ns)  /  2^range\n"
           "    display brightness  =  light per trigger  x  trigger rate  /  20 rows      (each edge shows the next row; no edge, no light)\n\n"
           "Gray level and range multiply: 15 levels x 7 ranges (0-6) span about 1 : 960 at one trigger rate. The range does not change the number of gray levels.\n"
           "The burst must end before the next edge: at range 0 the standard table needs about 47 us (up to about 20 kHz), the derived table about 17 us.\n"
           "Pulse widths are whole clock steps (6.67 ns), so the design is not an exact halving: within about 9 % down to range 5 (orange-red 12 % low there);\nrange 6 is off by up to 24 % for some colors. Gray levels inside a range are proportional within 1-4 %.",
           fontsize=9.5, va="top", family="DejaVu Sans")
    fig.suptitle("Triggered mode: how the trigger edge, gray level, range and table set the light (measured with the photodetector, panel 3, 2026-12-21)", fontsize=11)
    save(fig, "00_triggered_level_range_explainer.png")


def pd_areas():
    """light per trigger against range: mean area over all 2000 records of a set (same row mix in every set)"""
    res = {}
    fig, ax = plt.subplots(1, 3, figsize=(12, 3.6), sharey=True)
    for a, (folder, lab) in zip(ax, ((PD20, "photodetector, 20 dB"), (PD0, "photodetector, 0 dB (detector moved)"))):
        res[lab] = {}
        for c in COLORS:
            r0 = shape(folder, f"pd_B2_{c}_L15_r0", WIN[0])[1].mean(); y = {0: 1.0}
            for rg in (1, 4, 5, 6):
                s = shape(folder, f"pd_D3_{c}_L15_r{rg}", WIN[rg]) or shape(folder, f"pd_B3_{c}_L15_r{rg}", WIN[rg])
                if s is not None: y[rg] = float(s[1].mean() * 2 ** rg / r0)
            res[lab][c] = {str(k): round(v, 4) for k, v in y.items()}
            a.plot(list(y), list(y.values()), "-o", ms=4, color=CC[c], label=c)
        a.axhline(1, color="k", lw=0.6); a.set_title(lab); a.set_xlabel("range (light = 1 / 2^range)"); a.set_xticks(range(7))
    sn = NUM.get("sensor_range_x2r_over_r0", {})
    for c in COLORS:
        if c in sn: ax[2].plot(range(7), sn[c], "-o", ms=4, color=CC[c], label=c)
    ax[2].axhline(1, color="k", lw=0.6); ax[2].set_title("light sensor (AS7343), One-shot 200 /s"); ax[2].set_xlabel("range"); ax[2].set_xticks(range(7))
    ax[0].set_ylabel("light x 2^range / range 0"); ax[0].set_ylim(0.8, 1.4); ax[0].legend(fontsize=7)
    fig.suptitle("Range linearity, level 15, by color: three independent measurements (1.00 = exact halving per range step)", fontsize=10)
    save(fig, "08_range_linearity_three_ways.png"); NUM["pd_range_x2r_over_r0"] = res
    # level 1 against level 15 per color
    l1 = {}
    for folder, lab in ((PD20, "20dB"), (PD0, "0dB")):
        l1[lab] = {c: round(float(shape(folder, f"pd_B1_{c}_L1_r0", 8.0)[1].mean() * 15 / shape(folder, f"pd_B2_{c}_L15_r0", WIN[0])[1].mean()), 4) for c in COLORS}
    NUM["pd_level1_x15_over_level15"] = l1
    # edges with no light: records whose row was due. Count records with near-zero area per set (range 0 sets, 20 dB)
    dark = {}
    for c in COLORS:
        ar = shape(PD20, f"pd_B2_{c}_L15_r0")[1]; dark[c] = dict(records=int(len(ar)), lit=int((ar > 0.2 * np.percentile(ar, 99)).sum()))
    NUM["pd_lit_records_r0_20dB"] = dark


def fold(folder, name, rising=False):
    x, fs, m = load(folder, name)
    per = m["period_samples"]; first = m["first_rising_sample"] if rising else m["first_falling_sample"]
    if rising and m.get("trigger_convention", 1) < 2: first += per / 2      # 2026-12-21 files: the scope triggered at the START of the generator period for the
                                     # rising-edge sets (trigger condition rise), not its middle: computed edges half a period early
    n = x.shape[1]; idx = np.arange(n)
    ph = ((idx - first) / per) % 1.0 * per / fs * 1e6          # us after the latest edge
    ok = idx > first + per + 1                                  # steady train: from the second edge on
    ok1 = (idx > first + 1) & (idx <= first + per)              # the first edge after the standstill
    base = np.median(x[:, :200])
    nb = int(per / fs * 1e6 / 0.1); bins = np.minimum((ph / 0.1).astype(int), nb - 1)
    mean = np.zeros(nb); mx = np.full(nb, -1.0); mx1 = np.full(nb, -1.0); cnt = np.zeros(nb)
    for r in x:
        y = r[ok] - base; b = bins[ok]
        mean += np.bincount(b, weights=y, minlength=nb); cnt += np.bincount(b, minlength=nb)
        np.maximum.at(mx, b, y); np.maximum.at(mx1, bins[ok1], r[ok1] - base)
    return np.arange(nb) * 0.1, mean / np.maximum(cnt, 1), mx, mx1, m, x, fs


SETTLE_US = 1.0      # "last light" = last sample above 10 % of the peak; the detector (20 dB) needs up to this long to settle


def pd_timing():
    sets = [("pd_C1_derived_fall_8k", False, "derived table, falling edge, 8 kHz"), ("pd_C3_std_fall_8k", False, "standard table, falling edge, 8 kHz"),
            ("pd_C3_TB_fall_8k", False, "TB table, falling edge, 8 kHz"), ("pd_C4_TB_rise_8k", True, "TB table, rising edge, 8 kHz"),
            ("pd_C5_std_fall_32k", False, "standard table, falling edge, 32 kHz")]
    dk = load(PD20, "pd_A4_dark_set1"); noise = float((dk[0] - np.median(dk[0])).max()) if dk else None
    NUM["pd_dark_set_max_V_20dB"] = noise
    fig, ax = plt.subplots(len(sets), 1, figsize=(9, 2.3 * len(sets)))
    tab = {}
    for a, (nm, rising, lab) in zip(ax, sets):
        t, mean, mx, mx1, m, x, fs = fold(PD20, nm, rising)
        win = sum(m["windows"]) / 1000.0
        a.semilogy(t, np.maximum(mx1, 1e-4), color="#bbbbbb", lw=0.7, label="largest sample, first edge after the idle line only")
        a.semilogy(t, np.maximum(mx, 1e-4), color="#d1401f", lw=0.7, label="largest sample at this delay, edges 2 to 10 of every record")
        a.semilogy(t, np.maximum(mean, 1e-4), color="#1f6fd0", lw=0.8, label="mean, edges 2 to 10")
        if win < t.max():
            a.axvline(win, color="k", ls="--", lw=0.8); a.text(win, 2.5, f" table total {win:.1f} us", fontsize=7, va="top")
        if noise: a.axhline(noise, color="gray", ls=":", lw=0.8)
        lit = t[mx > 0.1 * mx.max()]; first_l, last = (float(lit.min()), float(lit.max())) if len(lit) else (None, None)
        dark = (mx < 0.02 * mx.max())
        after = mx[(t > last + SETTLE_US)] if last is not None else np.array([])       # the detector's tail left out
        tail = mx[(t > last) & (t <= last + SETTLE_US)] if last is not None else np.array([])
        tab[lab] = dict(table_total_us=round(win, 2), first_light_us=first_l, last_light_us=last, period_us=round(float(t.max() + 0.1), 2),
                        max_after_last_light_V=round(float(after.max()), 4) if len(after) else None, peak_V=round(float(mx.max()), 3),
                        settle_us=SETTLE_US, max_in_settle_V=round(float(tail.max()), 4) if len(tail) else None,
                        records=int(x.shape[0]), first_edge_last_light_us=float(t[mx1 > 0.1 * mx.max()].max()) if (mx1 > 0.1 * mx.max()).any() else None)
        a.set_title(f"{lab}: light from {first_l:.1f} to {last:.1f} us after the edge" + (f"; from {SETTLE_US:.0f} us later at most {after.max() * 1e3:.1f} mV" if len(after) else "; period shorter than the table"), fontsize=8)
        a.set_ylim(1e-3, 3); a.set_xlim(0, t.max()); a.set_ylabel("detector (V)")
    ax[0].legend(fontsize=7, loc="upper right"); ax[-1].set_xlabel("time after the latest trigger edge (us); edges computed from the generator, about 1-2 us uncertain")
    fig.suptitle("Triggered mode, all LEDs lit, 20 dB: every trigger period folded on its edge. Dotted = largest sample of the dark set", fontsize=10)
    save(fig, "09_pd_triggered_folded.png"); NUM["pd_triggered_folded_20dB"] = tab

    # a raw record: 8 kHz and 32 kHz
    fig, ax = plt.subplots(2, 1, figsize=(9, 4.6))
    for a, nm, lab in ((ax[0], "pd_C1_derived_fall_8k", "8 kHz, derived table"), (ax[1], "pd_C5_std_fall_32k", "32 kHz, standard table")):
        x, fs, m = load(PD20, nm); i = int(np.argmax(x.max(axis=1))); n = int(min(x.shape[1], m["first_falling_sample"] + 8.2 * m["period_samples"]))
        a.plot(np.arange(n) / fs * 1e6, x[i, :n], lw=0.6, color="#444")
        k = 0
        while m["first_falling_sample"] + k * m["period_samples"] < n:
            a.axvline((m["first_falling_sample"] + k * m["period_samples"]) / fs * 1e6, color="r", lw=0.5, alpha=0.6); k += 1
        a.set_title(f"One record, {lab}: detector (gray) and computed trigger edges (red); the train starts from a standstill", fontsize=8); a.set_ylabel("V")
    ax[1].set_xlabel("time in the record (us)")
    save(fig, "10_pd_triggered_record.png")

    # two frames in turn (level 15 / level 8): duration of light after each edge
    r = load(PD20, "pd_C2_derived_fall_8k_two_frames")
    if r:
        x, fs, m = r; per = m["period_samples"]; durs = []
        base = np.median(x[:, :200]); th = 0.25 * (x.max() - base)
        for rec in x:
            k = 0
            while m["first_falling_sample"] + (k + 1) * per < x.shape[1]:
                s0 = int(m["first_falling_sample"] + k * per); seg = rec[s0:s0 + int(per)] - base; on = np.where(seg > th)[0]
                if len(on): durs.append((on[-1] - on[0]) / fs * 1e6)
                k += 1
        fig, ax = plt.subplots(1, 1, figsize=(7, 3)); ax.hist(durs, bins=np.arange(0, 20, 0.2), color="#444")
        ax.set_xlabel("first to last light after an edge (us)"); ax.set_ylabel("rows")
        ax.set_title("Two frames shown in turn (level 15 and level 8), all colors, Triggered 8 kHz, derived table:\nlength of each row's light burst")
        save(fig, "11_pd_two_frames.png"); NUM["pd_two_frames_burst_us_hist_peaks"] = [round(float(v), 2) for v in np.percentile(durs, [5, 50, 95])]

    # stream with the trigger held
    r = load(PD20, "pd_C6_derived_fall_8k_held")
    if r:
        x, fs, m = r; x = x.ravel(); nb = 2000; env = x[:len(x) // nb * nb].reshape(-1, nb)
        fig, ax = plt.subplots(1, 1, figsize=(9, 3)); t = np.arange(env.shape[0]) * nb / fs
        ax.plot(t, env.max(axis=1), lw=0.6, color="#d1401f", label="largest sample per ms"); ax.plot(t, env.mean(axis=1), lw=0.6, color="#1f6fd0", label="mean per ms")
        for e in m["events"]:
            ax.axvline(e["sample"] / fs, color="k", ls="--", lw=0.8); ax.text(e["sample"] / fs, ax.get_ylim()[1] * 0.9, " " + e["w1"].split(",")[0], fontsize=7)
        ax.set_xlabel("time (s)"); ax.set_ylabel("detector (V)"); ax.legend(fontsize=7, loc="center left")
        ax.set_title("Triggered mode with the trigger line stopped (LOW at 1 s, HIGH at 3 s, running again at 5 s), continuous 2 MS/s record")
        save(fig, "12_pd_trigger_held.png")
        seg = lambda a, b: x[int(a * fs):int(b * fs)]
        NUM["pd_trigger_held_V"] = dict(running_max=float(seg(0.1, 0.9).max()), held_low_max=float(seg(1.1, 2.9).max()), held_high_max=float(seg(3.1, 4.9).max()),
                                        running_again_max=float(seg(5.1, 6.4).max()), baseline_median=float(np.median(seg(1.1, 2.9))))

    # Persistent and One-shot shapes (light-triggered)
    fig, ax = plt.subplots(1, 2, figsize=(10, 3))
    for a, nm, lab in ((ax[0], "pd_B5_persistent_yellow_L15_r0", "Persistent"), (ax[1], "pd_B5_oneshot200_yellow_L15_r0", "One-shot 200 /s")):
        r = load(PD20, nm)
        if not r: continue
        x, fs, m = r; i = int(np.argmax(x.max(axis=1))); a.plot((np.arange(x.shape[1]) - m["pre"]) / fs * 1e6, x[i], lw=0.6, color=CC["yellow"])
        a.set_title(f"{lab}, yellow, level 15, range 0 (scope triggered on the light)", fontsize=8); a.set_xlabel("time (us)"); a.set_ylabel("V")
    save(fig, "13_pd_persistent_oneshot.png")


if __name__ == "__main__":
    only = sys.argv[1:]
    for f in (soak, sensor, pd_shapes, pd_areas, pd_timing, explainer):      # any failure stops: no stale chart next to new ones
        if only and f.__name__ not in only: continue
        f()
    p = os.path.join(OUT, "numbers.json")
    old = json.load(open(p)) if only and os.path.exists(p) else {}             # a full run writes the numbers afresh
    old.update(NUM); json.dump(old, open(p, "w"), indent=1); print("wrote numbers.json")
