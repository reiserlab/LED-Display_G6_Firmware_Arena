#!/usr/bin/env python3
"""Build panel-dim-report-2026-12-21.html: one self-contained page (charts embedded) from report-2026-12-21/.

Run after report_figs.py:  python3 bench-10-10-v2/report_html.py
"""
import base64, html, os

B = os.path.dirname(os.path.abspath(__file__))
FIG = os.path.join(B, "report-2026-12-21")
OUT = os.path.join(B, "panel-dim-report-2026-12-21.html")

TAG = {"sensor": ("Light sensor · AS7343", "t-sensor"), "pd20": ("Photodetector · PDA100A2 at 20 dB", "t-pd"),
       "pd0": ("Photodetector · PDA100A2 at 0 dB", "t-pd"), "pd": ("Photodetector · PDA100A2", "t-pd"),
       "both": ("Light sensor + photodetector", "t-both"), "eye": ("By eye", "t-eye"), "ctr": ("Panel read-backs", "t-ctr")}


def tag(k):
    t, c = TAG[k]; return f'<span class="tag {c}">{html.escape(t)}</span>'


def fig(name, cap, *tags, wide=True):
    p = os.path.join(FIG, name)
    b = base64.b64encode(open(p, "rb").read()).decode()
    return (f'<figure class="{"wide" if wide else ""}"><div class="tags">{"".join(tag(t) for t in tags)}</div>'
            f'<img alt="{html.escape(cap[:80])}" src="data:image/png;base64,{b}"><figcaption>{cap}</figcaption></figure>')


def table(head, rows, cls=""):
    h = "".join(f"<th>{c}</th>" for c in head)
    r = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f'<div class="tw"><table class="{cls}"><thead><tr>{h}</tr></thead><tbody>{r}</tbody></table></div>'


CSS = """
:root{--bg:#fbfaf7;--fg:#1d1d1f;--mut:#5f6368;--line:#e2ded6;--card:#fff;--acc:#8a5a00;
--sensor:#0b6e4f;--pd:#1f4fa8;--both:#6b3fa0;--eye:#a23b72;--ctr:#555}
@media (prefers-color-scheme:dark){:root{--bg:#17181a;--fg:#ecebe7;--mut:#a3a6ab;--line:#33363b;--card:#1f2124;--acc:#e0b25a;
--sensor:#5fd0a8;--pd:#8fb4ff;--both:#c7a6f0;--eye:#f0a3c8;--ctr:#bbb}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
main{max-width:1120px;margin:0 auto;padding:32px 22px 80px}
h1{font-size:30px;line-height:1.2;margin:0 0 6px}h2{font-size:23px;margin:54px 0 10px;padding-top:18px;border-top:2px solid var(--line)}
h3{font-size:18px;margin:30px 0 8px}p{margin:10px 0}.sub{color:var(--mut);margin:0 0 22px}
.lead{font-size:18px}.note{color:var(--mut);font-size:14px}
nav{display:flex;flex-wrap:wrap;gap:8px;margin:18px 0 6px}nav a{font-size:14px;text-decoration:none;color:var(--fg);border:1px solid var(--line);border-radius:999px;padding:4px 12px;background:var(--card)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin:16px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card b{display:block;font-size:22px;line-height:1.2}.card span{color:var(--mut);font-size:14px}
figure{margin:18px 0;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
figure img{width:100%;height:auto;display:block;background:#fff;border-radius:6px}
figcaption{font-size:14px;color:var(--mut);margin-top:8px}
.tags{margin-bottom:8px;display:flex;gap:6px;flex-wrap:wrap}
.tag{font-size:12px;font-weight:600;border-radius:999px;padding:2px 10px;border:1.5px solid currentColor;white-space:nowrap}
.t-sensor{color:var(--sensor)}.t-pd{color:var(--pd)}.t-both{color:var(--both)}.t-eye{color:var(--eye)}.t-ctr{color:var(--ctr)}
.tw{overflow-x:auto;margin:12px 0}table{border-collapse:collapse;width:100%;font-size:14.5px;background:var(--card)}
th,td{border:1px solid var(--line);padding:6px 10px;text-align:left;vertical-align:top}th{background:rgba(127,127,127,.12)}
td.n,table.num td:not(:first-child){font-variant-numeric:tabular-nums}
.formula{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--acc);border-radius:8px;padding:12px 16px;margin:14px 0;font-family:ui-monospace,Menlo,monospace;font-size:14.5px;overflow-x:auto;white-space:pre}
.warn{border-left:4px solid #c0392b;background:var(--card);border-radius:8px;padding:10px 16px;margin:14px 0;border-top:1px solid var(--line);border-right:1px solid var(--line);border-bottom:1px solid var(--line)}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px}
code{font-family:ui-monospace,Menlo,monospace;font-size:.92em}
"""

parts = []
A = parts.append

A(f"""<h1>Panel dimming firmware: how it works and what we measured</h1>
<p class="sub">G6 arena 10-10 v2.1.2, 20 panels · panel test images from <code>mreiser/panel-dim-linear</code> · bench work 2026-12-20 and 21 · LAB-286</p>
<p class="lead">The new panel firmware adds a <b>range</b> byte to every display command. Each range step halves the light, down to 1/64, while keeping all 15 gray levels. Combined with One-shot display at a reduced frame rate, the dimmest usable step is about <b>1/4,700</b> of normal full brightness, and it is still visible by eye in all four colors.</p>
<nav><a href="#how">1 How it works</a><a href="#who">2 What measured what</a><a href="#sensor">3 Light sensor</a><a href="#pd">4 Photodetector</a><a href="#lin">5 Range linearity</a><a href="#eye">6 By eye</a><a href="#open">7 Limits and open items</a></nav>
<div class="grid">
<div class="card"><b>7 ranges × 15 levels</b><span>Range 0 to 6 (full to 1/64). The number of gray levels does not shrink at dim ranges.</span></div>
<div class="card"><b>1,080 trials, 0 out</b><span>Overnight soak of all display modes on 20 panels; none outside the 5 % limit, no panel error counter moved.</span></div>
<div class="card"><b>Within 1.5 % of design</b><span>Measured light against the panel's design model at ranges 1 and 4; 3.5 % at range 5. Range 6: violet and blue 16 to 20 % high.</span></div>
<div class="card"><b>Dark between rows</b><span>In Triggered mode a row is lit for the configured time plus 1.3 µs, then nothing above the dark level until the next trigger edge.</span></div>
</div>""")

A('<h2 id="how">1. How the new mode works</h2>')
A("""<p>A panel shows its 20 rows one after the other. For each row, the LEDs are driven in <b>15 time slots</b>. Three settings decide how much light a row gives:</p>
<ul>
<li><b>Gray level</b> (0 to 15, per pixel): level <i>n</i> lights the first <i>n</i> of the 15 slots. The pulses themselves do not change.</li>
<li><b>Range</b> (0 to 6, the last byte of the display command, one value for the whole frame): each step halves the width of every pulse. This is the new brightness control. Any other value gives a dark frame.</li>
<li><b>Table</b> (Triggered mode): the base pulse width for each of the four LED colors. A shorter table makes the whole row shorter, so a faster trigger fits.</li>
</ul>
<p>In <b>Triggered</b> mode the panel waits for an edge on the trigger line and then shows exactly one row. No edge, no light. In Persistent and One-shot modes the panel scans the rows by itself; One-shot shows each frame once and then goes dark, so a lower frame rate gives proportionally less light.</p>""")
A(fig("00_triggered_level_range_explainer.png",
      "One trigger edge, one row. Every trace is a real measurement on panel 3: A, a full row with all colors; B, each color's pulse inside a slot; C, gray level; D, range; E, table.", "pd"))
A("""<div class="formula">light of one row  =  gray level  ×  (table pulse width for that color − dead time)  ÷  2^range
display brightness =  light of one row  ×  rows shown per second  ÷  20 rows</div>
<p class="note">The dead time is a small fixed part of each pulse (13 to 39 ns by color), and pulse widths are whole clock steps of 6.67 ns. That is why a range step is by design close to, but not exactly, a halving.</p>""")
A(table(["Range byte", "0", "1", "2", "3", "4", "5", "6", "other"],
        [["Light", "full", "1/2", "1/4", "1/8", "1/16", "1/32", "1/64", "dark"],
         ["Yellow pulse width (measured)", "1045 ns", "519 ns", "–", "–", "69 ns", "49 ns*", "44 ns*", "–"],
         ["On which image", "all", "all", "all", "all", "all", "floor2 only", "floor2 only", ""]]))
A('<p class="note">* At ranges 5 and 6 the pulses (34 and 14 ns by design) are shorter than the photodetector can resolve; the amount of light is still measured correctly.</p>')

A('<h2 id="who">2. What was measured with what</h2>')
A("<p>Two instruments looked at panel 3, and they answer different questions. Every figure below carries a colored label that says which one produced it.</p>")
A(table(["", f'{tag("sensor")}', f'{tag("pd")}'],
        [["What it is", "AS7343 spectral light sensor (12 color channels) on the arena's Qwiic bus, fixed over panel 3",
          "Thorlabs PDA100A2 amplified photodiode in a closed box, read by a Digilent AD3 scope at 100 MS/s"],
         ["What it measures", "Average light over 1.5 to 4 seconds, per color channel. Very good for amounts and ratios, blind to timing",
          "Light against time with about 45 ns resolution (0 dB) or 260 ns (20 dB). Shows single pulses and when light stops"],
         ["Display modes used", "Persistent, One-shot, Triggered, Gated", "Triggered (one row per trigger edge from the AD3), plus one Persistent and one One-shot record"],
         ["Channels per LED color", "violet 405 nm, blue 450 nm, yellow 600 nm, orange-red 640 nm", "one detector; one LED color lit at a time"]]))
A(table(["When (ET)", "Instrument", "Panel image", "What"],
        [["Dec 21, 00:35 to 06:27", tag("sensor") + " " + tag("ctr"), "range2 (ranges 0 to 4) on all 20 panels", "Overnight soak: 1,080 short trials in all display modes, checkpoints every cycle, panel counters and temperatures"],
         ["Dec 21, 07:07 to 07:43", tag("sensor"), "floor2 (ranges 0 to 6) on panel 3", "One-shot ladder: every range at level 15 and 1, levels 8/4/2/1 at ranges 5 and 6, 200 and 400 frames a second"],
         ["Dec 21, 07:45 to 08:00", tag("eye"), "floor2 on panel 3", "Single-color drifting gratings at the dimmest steps"],
         ["Dec 21, 08:01 to 08:16", tag("sensor"), "floor2 on panel 3", "Repeats in the dark: range 4 violet, invalid range bytes, two-pattern checks, sensor gain check"],
         ["Dec 21, 11:18 to 11:33", tag("pd20"), "floor2 on panel 3", "Pulses of all four colors, levels, tables, ranges 1 and 4 to 6, Triggered timing, trigger held"],
         ["Dec 21, 12:07 to 12:18", tag("pd0"), "floor2 on panel 3", "Same shapes and timing with a ten times faster detector setting (detector moved: compare only inside this run)"]]))

A('<h2 id="sensor">3. Collected with the light sensor</h2>')
A("<h3>3.1 Overnight soak: does it survive a night of mixed use?</h3>")
A("""<p>All 20 panels ran the range image for six hours while a script showed hundreds of short trials in random order: One-shot, Persistent, two patterns in turn, Triggered, Gated and dark, at random ranges, levels and rates. After each trial the light sensor reading was compared with the light expected from the first cycle.</p>""")
A(table(["Run", "Time (ET)", "Cycles", "Trials", "Outside the 5 % limit", "Ended by"],
        [["1", "00:35 to 01:59", "7", "280", "0", "a bug in my script (read-back while a frame showed)"],
         ["2", "02:00 to 02:30", "2", "80", "0", "a bug in my script (frame-pacing race)"],
         ["3", "02:31 to 06:27", "22", "720", "0", "planned end"]], "num"))
A(fig("01_soak_trials.png", "Run 3. Top: every lit trial as measured / expected light (0.974 to 1.035). Bottom: seven fixed checkpoints repeated each cycle, relative to the first cycle (0.987 to 1.007).", "sensor"))
A(fig("02_soak_temps_counters.png", "Run 3. Left: panel temperatures from 29 read-backs of all 20 panels (30.4 to 39.8 °C). Right: the panels' own error counters did not increase.", "ctr"))
A("<h3>3.2 This morning: the brightness ladder on panel 3 (One-shot)</h3>")
A("""<p>With the floor2 image on panel 3, the sensor measured the average light of One-shot frames at 200 a second for every range, and for gray levels inside the two new ranges.</p>""")
A(fig("03_sensor_ranges_levels.png", "Left: range steps at level 15, by color channel (1.00 = exact halving per step). Middle: gray levels inside a range (1.00 = proportional). Right: the whole ladder on a log scale, dotted lines are the ideal.", "sensor"))
A(table(["Check", "Result"],
        [["Gray levels inside range 5 (levels 8, 4, 2, 1)", "1.006, 1.005, 0.996, 0.981 of proportional"],
         ["Gray levels inside range 6", "1.005, 1.002, 0.990, 0.961"],
         ["400 against 200 frames a second", "2.00 to 2.01 at ranges 0, 4, 5 and 6"],
         ["Dimmest step: One-shot 200 /s, range 6, level 1", "1/939 of One-shot 200 /s at range 0, level 15; about 1/4,700 of Persistent at range 0, level 15"],
         ["Invalid range bytes 7 and 255", "dark (0 and −1 net counts)"],
         ["Two patterns in turn (half and quarter lit)", "1.0008 at range 0, 1.0032 at range 5; not graded at range 6 (dark level was moving)"],
         ["Ranges 0 to 4 on floor2 against the range2 image", "within 1.0 % at level 15"],
         ["Range 4, level 1, violet, floor2 against range2 (three repeats)", "0.895, 0.895, 0.893: a repeatable 10 % difference for this one color and level; cause not known"]]))
A('<p class="note">Sensor caveat: at its highest gain the AS7343 reads short-pulse light 0.5 to 4 % high, so the small step between range 0 and ranges 1 to 3 in the left chart is partly the sensor, not the panel. At equal gain, range 1 reads 0.4965 of range 0.</p>')

A('<h2 id="pd">4. Collected with the photodetector</h2>')
A("""<p>The photodetector shows what the light sensor cannot: the individual pulses and exactly when light starts and stops. The AD3 produced the trigger edges and recorded the detector. 2,000 single-edge records per condition for shapes, 200 to 500 records of a running 8 kHz trigger for timing.</p>""")
A("<h3>4.1 Single pulses of each LED color</h3>")
A(fig("04_pd_pulses_four_colors.png", "One row, level 15, range 0, standard table, one color lit at a time. 15 pulses, 3.080 µs apart.", "pd0"))
A(table(["Color", "Pulse width measured", "Design model"],
        [["Violet", "474 ns", "474 ns"], ["Blue", "634 ns", "635 ns"], ["Yellow", "1045 ns", "1047 ns"], ["Orange-red", "738 ns", "740 ns"]], "num"))
A("<h3>4.2 Gray level</h3>")
A(fig("05_pd_levels.png", "Yellow, range 0. Left: level n lights the first n slots. Right: light per trigger against level (levels 1, 4, 8 at 1.000, 0.993, 0.991 of proportional).", "pd20"))
A("<h3>4.3 Range</h3>")
A(fig("06_pd_ranges_yellow.png", "Yellow, level 15, single records. Each range step shortens every pulse; the row gets shorter too (first to last light 44.2, 23.2, 5.2, 3.9, 3.2 µs). Widths in the panel titles are read at 40 % height on one record and are a little wider than the half-height values in the table of section 1.", "pd0"))
A("<h3>4.4 Triggered tables</h3>")
A(fig("07_pd_window_tables.png", "Yellow, level 15, range 0. Half table: 512 ns pulses, 0.4896 of the light (model 0.4908). Derived table: 345 ns, 0.3192 of the light (model 0.3189).", "pd20"))
A("<h3>4.5 Triggered timing: does the light stop when it should?</h3>")
A("""<p>All LEDs lit, trigger running at 8 kHz. Every trigger period is laid on top of the others, aligned on its edge. Red is the largest reading ever seen at each delay; if any row ever gave light late, it would show. "Dark" is counted from 1 µs after the row's last light, because the detector at 20 dB needs that long to settle.</p>""")
A(fig("09_pd_triggered_folded.png", "Log scale. Blue: mean. Red: largest sample at each delay over all periods. Dashed: the table's total time. Gray curve: the first period of each record only, which is spoiled by a fault in my capture script (section 7), not by the panel.", "pd20"))
A(table(["Table and edge", "Table total", "Row lit for", "Largest sample in the 1 µs after the row (detector settling)", "Largest sample from then to the next edge"],
        [["Derived, falling edge", "15.0 µs", "16.28 µs (model 16.24)", "19 mV", "3.3 mV (dark set: 3.2 mV; row peak 0.7 V)"],
         ["Standard, falling edge", "45.0 µs", "46.20 µs (model 46.14)", "82 mV", "3.3 mV"],
         ["TB, falling edge", "10.2 µs", "11.40 µs (model 11.34)", "15 mV", "3.2 mV"],
         ["TB, rising edge", "10.2 µs", "same start as falling, 0.7 µs after the edge", "50 mV", "3.1 mV"]]))
A('<div class="two">' + fig("10_pd_triggered_record.png", "Single raw records: detector (gray) and computed trigger edges (red). At 32 kHz with the standard table the row is longer than the period, and the panel takes every second edge.", "pd20", wide=False)
  + fig("12_pd_trigger_held.png", "Trigger line stopped: held LOW for 2 s, then HIGH for 2 s. The display is dark the whole time and returns when the train restarts.", "pd20", wide=False) + "</div>")
A('<div class="two">' + fig("11_pd_two_frames.png", "Two frames shown in turn (level 15 and level 8), all colors: rows of two lengths, about 8.6 and 16.2 µs, as expected for 8 and 15 slots.", "pd20", wide=False)
  + fig("13_pd_persistent_oneshot.png", "For comparison: the same row in Persistent and One-shot mode (scope triggered on the light itself).", "pd20", wide=False) + "</div>")
A("<h3>4.6 The panel session's own analysis</h3>")
A("<p>The session that writes the panel firmware analyzed the same records independently, row by row, against its design model. Its numbers are the reference where they exist; the two analyses agree within 2 %.</p>")
A(fig("panel-session-pd-results/summary-ratios.png", "Measured light against the design model for every condition: gray level, table and range. Everything is within 1.5 % except range 5 (up to 3.5 %) and range 6 for blue (+16 %) and violet (+20 %).", "pd20"))
A('<div class="two">' + fig("panel-session-pd-results/0dB/summary-pulses.png", "One level 15 row per LED color, and one pulse.", "pd0", wide=False)
  + fig("panel-session-pd-results/0dB/summary-short-pulses.png", "The row at ranges 4, 5 and 6 per LED color.", "pd0", wide=False) + "</div>")
A(fig("panel-session-pd-results/0dB/summary-timing.png", "Triggered at 8 kHz: largest sample at each time after the computed edge.", "pd0"))

A('<h2 id="lin">5. Range linearity: both instruments together</h2>')
A("""<p>This is the one question both instruments answer, in different display modes (photodetector in Triggered, light sensor in One-shot). The table gives light × 2^range relative to range 0 at level 15, so 1.00 is an exact halving per step. "Model" is what the panel image is designed to give.</p>""")
A(fig("08_range_linearity_three_ways.png", "Left and middle: photodetector at 20 dB and 0 dB. Right: light sensor. Same colors high and low in all three.", "both"))
A(table(["Color", "Range 4: photodetector / model / sensor", "Range 5: photodetector / model / sensor", "Range 6: photodetector / model / sensor"],
        [["Violet", "0.92 / 0.93 / 0.90", "1.00 / 0.97 / 0.96", "<b>1.24</b> / 1.03 / 1.15"],
         ["Blue", "1.05 / 1.05 / 1.02", "1.09 / 1.09 / 1.06", "<b>0.97</b> / 0.84 / 0.98"],
         ["Yellow", "1.04 / 1.03 / 1.04", "1.01 / 1.04 / 0.96", "0.88 / 0.86 / 1.06"],
         ["Orange-red", "1.02 / 1.02 / 1.02", "0.88 / 0.88 / 0.89", "1.22 / 1.18 / 1.23"]], "num"))
A("""<ul>
<li><b>Most of the deviation from an exact halving is by design</b> (whole clock steps and the dead time). The panel follows its model within 1.5 % at ranges 1 and 4 and within 3.5 % at range 5.</li>
<li><b>Range 6 is where the panel leaves its model:</b> violet 20 % and blue 16 % more light than designed.</li>
<li>The two instruments agree within about 4 % at ranges 4 and 5. Ranges 2 and 3 were measured with the light sensor only.</li>
<li>Decision (Michael, 2026-12-21): keep range 6 even though it is less linear.</li>
</ul>""")

A('<h2 id="eye">6. By eye</h2>')
A(f'<p>{tag("eye")} Single-color drifting gratings on panel 3, One-shot at 200 frames a second, room dark.</p>')
A(table(["Range / level", "Seen"],
        [["Range 5, level 15 and level 1 (blue)", "yes"], ["Range 6, level 15 (blue)", "yes"],
         ["Range 6, level 1, all four colors", "yes; violet is very dim but visible"], ["Flicker at any dim step", "none seen"]]))

A('<h2 id="open">7. Limits and open items</h2>')
A("""<div class="warn"><b>The trigger line was not recorded.</b> There was no second scope connection at the bench, so every "after the edge" time in the photodetector results is against an edge computed from the AD3 generator, with an unknown fixed offset of about 1 to 2 µs. Pulse widths, spacings, row lengths and "dark after the row" do not depend on it.</div>
<ul>
<li><b>A capture fault in my script spoiled about half of each timing set.</b> The scope was armed before the previous trigger train had stopped. Those records were left out of the analysis; the script is fixed but not re-run. The gray curve in the timing chart is this fault.</li>
<li><b>A single trigger edge after a pause sometimes lights no row</b> (1.6 % of single edges in the 20 dB run, 11.6 % in the 0 dB run), and that row comes at the next edge. A sweep of the trigger period that afternoon (steady train, 10.000 to 11.200 ms in 5 µs steps, yellow on every row of panel 3, photodetector at 0 dB; the trigger line was not recorded, edges are counted from the spacing of the light bursts) narrowed it down: no burst was missing at 222 of 241 periods, and bursts were missing only at periods of 10.395 to 10.485 ms (half of them at 10.410 ms), the same with frames sent 200 times a second. The panel session reads the cause in the panel source: the panel polls the trigger pin for at most 1 ms at a time, and an edge that comes between two polls (about 25 µs, their estimate) is lost. That predicts that only trigger edges more than 1 ms apart are exposed; this was not tested with a changed panel image. Not fixed (Linear LAB-237); a fix needs a new panel image. Figure: <code>report-2026-12-21/panel-session-pd-results/trig-sweep.png</code>.</li>
<li>Up to 0.4 % of rows start 2 to 4 µs late. At a frame change in Triggered mode, each change of level seen has one extra dark line.</li>
<li><b>Not measured with the photodetector:</b> ranges 2 and 3, level 1 at ranges 5 and 6, Gated mode. One panel, one detector position.</li>
<li>The controller's own commands (all-on, glyphs, SD playback) and Studio do not send a range byte yet, so they show dark on these test images. The controller command for the Triggered table cannot yet carry the trigger-edge setting.</li>
</ul>
<p class="note">Sources: <code>bench-10-10-v2/logs/range2-soak_20261221*</code>, <code>logs/floor2-*_20261221*</code>, <code>logs/pd_20261221/</code> (20 dB), <code>logs/pd_20261221_0dB/</code>. Charts by <code>report_figs.py</code>; this page by <code>report_html.py</code>. Text version: <code>panel-dim-report-2026-12-21.md</code>.</p>""")

page = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>Panel dimming firmware: how it works and what we measured</title><style>{CSS}</style></head><body><main>{"".join(parts)}</main></body></html>')
open(OUT, "w").write(page)
print("wrote", OUT, f"{len(page) / 1e6:.1f} MB")
