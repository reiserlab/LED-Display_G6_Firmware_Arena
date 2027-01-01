#!/opt/homebrew/bin/python3.14
"""Trigger-period sweep (pd_scan.py steps T1, T2): light bursts per trigger period, a quick count.

  /opt/homebrew/bin/python3.14 bench-10-10-v2/pd_sweep_count.py bench-10-10-v2/logs/pd_20261221_sweep

A burst = a rising crossing of the threshold at least 200 us after the one before. The trigger line is not recorded:
"edges" is the record length divided by the generator period (not a whole number), so one burst missing at the start
or the end of a record is not seen, and extra bursts are only flagged above 1.02. The detailed analysis (bursts
against the timing grid) is the panel session's pd_sweep_analysis.py. Records with lost or missing samples, or without
the generator event, stop the count. Only records without a time suffix are read (a repeat of a period gets a suffix).
Prints the periods at which bursts and periods do not match and writes sweep_counts.csv (written only if every record
was good): step, period_us, w1_hz, edges, bursts, ratio, longest gap in periods, weakest burst in volts.
"""
import glob, json, os, sys
import numpy as np

THR_V = 0.012          # weakest row in the 2026-12-21 records: 27 mV; noise below 4 mV. Check min_peak_v for another setup.
d = sys.argv[1]
lines = ["step,period_us,w1_hz,edges,bursts,ratio,max_gap_periods,min_peak_v"]
for step in ("T1", "T2"):
    rows = []
    for f in sorted(glob.glob(os.path.join(d, f"pd_{step}_*_D*us.npz"))):
        z = np.load(f)
        m = json.loads(str(z["meta"]))
        if m.get("lost") or m.get("corrupted") or m.get("samples") != m.get("samples_asked") or not m.get("events"):
            raise SystemExit(f"{f}: incomplete record or no generator event; no count written")
        ev, fs = m["events"][0], float(z["fs_hz"])
        v = z["det"].astype(float) * float(z["det_scale"]) + float(z["det_offset"])
        v = v[ev["sample"] + int(0.02 * fs):]              # the new period is set at ev["sample"]; 20 ms for the change
        x = v - np.median(v)
        on = x > THR_V
        st = np.flatnonzero(on[1:] & ~on[:-1])
        if len(st):
            st = st[np.insert(np.diff(st) > fs * 200e-6, 0, True)]
        per = 1.0 / ev["hz"]
        edges = len(v) / fs / per
        gap = float(np.diff(st).max() / fs / per) if len(st) > 1 else float("nan")
        pk = min(x[s:s + int(80e-6 * fs)].max() for s in st) if len(st) else float("nan")
        rows.append((per * 1e6, ev["hz"], edges, len(st), len(st) / edges, gap, pk))
        lines.append(f"{step},{per * 1e6:.2f},{ev['hz']:.5f},{edges:.1f},{len(st)},{len(st) / edges:.4f},{gap:.3f},{pk:.4f}")
    r = np.array(rows)
    if not len(r):
        continue
    bad = r[(r[:, 4] < 0.98) | (r[:, 4] > 1.02) | (r[:, 5] > 1.5)]
    print(f"{step}: {len(r)} periods {r[0, 0]:.0f} to {r[-1, 0]:.0f} us; bursts / periods min {r[:, 4].min():.3f} median {np.median(r[:, 4]):.3f} "
          f"max {r[:, 4].max():.3f}; weakest burst {np.nanmin(r[:, 6]) * 1e3:.0f} mV; periods where they do not match: {len(bad)}")
    for b in bad:
        print(f"   D {b[0]:8.1f} us  periods {b[2]:.1f}  bursts {int(b[3])}  ratio {b[4]:.3f}  longest gap {b[5]:.2f} periods")
tmp = os.path.join(d, "sweep_counts.csv.part")
open(tmp, "w").write("\n".join(lines) + "\n")
os.replace(tmp, os.path.join(d, "sweep_counts.csv"))
