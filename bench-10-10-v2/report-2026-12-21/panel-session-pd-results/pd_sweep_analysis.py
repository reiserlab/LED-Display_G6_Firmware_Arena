#!/usr/bin/env python3
"""Trigger-period sweep (Triggered mode, a steady train timed by the generator): which edges light no row?

Records: one continuous detector record per trigger period D (pd_scan.py --sweep of the 10-10 session),
every row of the panel lit, so every taken edge gives one burst of light and a lost edge gives none.
  pd_sweep_analysis.py <sweep folder> [<out folder>]
For each record: the bursts, the time between bursts in units of D (1 = no edge lost between them),
and, from the burst heights, the scan line each burst belongs to (the 20 lines differ in height at the
detector), so a lost edge can be tied to the line shown before it.
"""
import glob
import json
import os
import sys

import numpy as np

THR_V = 0.006          # above the record's median
QUIET_S = 200e-6       # a burst starts after this long below the threshold
SKIP_S = 0.020         # after the generator was set to the new period


def bursts(path):
    z = np.load(path, allow_pickle=True)
    m = json.loads(str(z["meta"]))
    fs = float(z["fs_hz"])
    v = z["det"].astype(np.float64) * float(z["det_scale"]) + float(z["det_offset"])
    base = np.median(v)
    hot = v > base + THR_V
    idx = np.flatnonzero(hot)
    if idx.size == 0:
        return m, fs, np.array([]), np.array([]), base
    first = np.r_[True, np.diff(idx) > QUIET_S * fs]
    starts = idx[first]
    ends = np.r_[idx[np.flatnonzero(first)[1:] - 1], idx[-1]]
    ev = m["events"][0]
    keep = starts > ev["sample"] + SKIP_S * fs
    starts, ends = starts[keep], ends[keep]
    # leave out a burst cut by the end of the record
    ok = ends < v.size - 5
    starts, ends = starts[ok], ends[ok]
    peak = np.array([v[a:b + 1].max() - base for a, b in zip(starts, ends)])
    return m, fs, starts / fs, peak, base


def analyze(path):
    m, fs, t, peak, base = bursts(path)
    D = 1.0 / m["events"][0]["hz"]
    if t.size < 3:
        return dict(step=m["step"], D_us=D * 1e6, bursts=int(t.size), bad="fewer than 3 bursts")
    k = np.diff(t) / D
    n = np.rint(k).astype(int)
    off = np.abs(k - n).max()
    lost = int((n - 1).sum())
    edges = int(n.sum())
    return dict(step=m["step"], D_us=D * 1e6, bursts=int(t.size), edges=edges, lost=lost,
                loss=lost / edges, after_taken=float((n > 1).mean()), longest=int(n.max()),
                worst_fit=float(off), n=n, peak=peak, min_peak_v=float(peak.min()))


def line_of(peak, n):
    """Scan line (0..19) of each burst, if a lost edge does not move the panel on: burst j is line j mod 20.
    Returns the share of the height variance the 20-line pattern explains with the burst count as the
    index (lost edges do not move the row on) and with the edge count as the index (they do)."""
    out = []
    for idx in (np.arange(peak.size), np.r_[0, np.cumsum(n)]):
        ph = idx % 20
        mean = np.array([peak[ph == p].mean() if (ph == p).any() else np.nan for p in range(20)])
        res = peak - mean[ph]
        out.append(1.0 - res.var() / peak.var())
    return out


def main():
    folder = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else None
    rows = [analyze(p) for p in sorted(glob.glob(os.path.join(folder, "pd_T*_sweep*.npz")))]
    bad = [r for r in rows if "bad" in r]
    rows = [r for r in rows if "bad" not in r]
    print(f"{len(rows)} records read, {len(bad)} not usable")
    for step in sorted({r["step"] for r in rows}):
        rs = sorted([r for r in rows if r["step"] == step], key=lambda r: r["D_us"])
        clean = [r for r in rs if r["lost"] == 0]
        band = [r for r in rs if r["lost"] > 0]
        print(f"\n{step}: {len(rs)} periods from {rs[0]['D_us']:.1f} to {rs[-1]['D_us']:.1f} us; "
              f"{len(clean)} with no edge lost, {len(band)} with lost edges; "
              f"worst misfit of a burst spacing to a whole number of periods {max(r['worst_fit'] for r in rs):.3f}; "
              f"weakest burst {1e3 * min(r['min_peak_v'] for r in rs):.1f} mV above the baseline")
        print(f"  {'period us':>10s} {'edges':>6s} {'lost':>5s} {'lost %':>7s} {'lost after a taken edge %':>26s} {'longest gap':>12s} "
              f"{'20-line pattern: by burst':>26s} {'by edge':>8s}")
        for r in band:
            lb, le = line_of(r["peak"], r["n"])
            r["by_burst"], r["by_edge"] = lb, le
            print(f"  {r['D_us']:10.1f} {r['edges']:6d} {r['lost']:5d} {100 * r['loss']:7.1f} {100 * r['after_taken']:26.1f} "
                  f"{r['longest']:12d} {lb:26.2f} {le:8.2f}")
        # the sum over the band: the time per millisecond in which an edge after a taken edge is lost
        if len(rs) > 1:
            step_us = np.median(np.diff([r["D_us"] for r in rs]))
            area = sum(r["after_taken"] for r in band) * step_us
            print(f"  sum of (share lost after a taken edge) x step = {area:.1f} us: the time in which an edge is lost, "
                  f"per wait of the panel (if only one band of the wait's pattern is in the sweep)")
        # which line comes before a lost edge, records with 5 to 35 % lost
        part = [r for r in band if 0.05 < r["loss"] < 0.35 and r["longest"] == 2]
        if part:
            hist = np.zeros(20, dtype=int)
            tot = np.zeros(20, dtype=int)
            for r in part:
                # align the 20-line phase of each record by its height pattern: line 0 = the brightest mean
                ph = np.arange(r["peak"].size) % 20
                mean = np.array([r["peak"][ph == p].mean() for p in range(20)])
                sh = int(np.argmax(mean))
                ln = (ph - sh) % 20
                before = ln[:-1][r["n"] > 1]
                np.add.at(hist, before, 1)
                np.add.at(tot, ln[:-1], 1)
            print(f"  records with 5 to 35 % lost ({len(part)}): share of each scan line that is followed by a lost edge "
                  f"(line 0 = the brightest line of the record):")
            print("   " + " ".join(f"{100 * h / max(1, t):4.0f}" for h, t in zip(hist, tot)))
    if out:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        os.makedirs(out, exist_ok=True)
        fig, ax = plt.subplots(figsize=(8, 3.8), constrained_layout=True)
        for step, col, lab in (("T1", "#1f5fa8", "no frames sent"), ("T2", "#c2571a", "same frame sent 200 times a second")):
            rs = sorted([r for r in rows if r["step"] == step], key=lambda r: r["D_us"])
            if rs:
                ax.plot([r["D_us"] / 1e3 for r in rs], [100 * r["loss"] for r in rs], "-", color=col, lw=1.8, label=lab)
        ax.set_xlabel("trigger period (ms)")
        ax.set_ylabel("edges that lit no row (%)")
        ax.set_ylim(-2, 60)
        ax.set_title("Triggered, steady train: edges lost against the trigger period (panel 3, floor2)")
        ax.legend(frameon=False)
        ax.grid(True, color="#e3e6ea", lw=0.6)
        p = os.path.join(out, "trig-sweep.png")
        fig.savefig(p, dpi=130)
        print("figure:", p)
        js = [{k: v for k, v in r.items() if k not in ("n", "peak")} for r in rows]
        json.dump(js, open(os.path.join(out, "trig-sweep.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
