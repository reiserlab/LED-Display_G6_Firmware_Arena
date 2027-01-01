# Panel dimming firmware: everything measured on the 10-10 v2 arena, 2026-12-20/21 (LAB-286)

Panel test images from the panel repo branch `mreiser/panel-dim-linear`: counted scan, the last byte of every display
command is a **range** (0 = full, each step halves the light, 6 = 1/64). Arena: Teensy Arena 10-10 v2.1.2, 20 panels,
USB-C 5 V / 5 A. Controller: this branch's bench build `teensy41-10-10-async-pd-boot`.

| Panels | Image | CRC |
|---|---|---|
| 1, 2, 4-10 (v0.5) | `bankon-v05-range2.bin` (ranges 0-4) | 0xB971EA36 |
| 11-20 (v0.4) | `bankon-v04-range2.bin` (ranges 0-4) | 0x7E4C0779 |
| 3 (v0.5), under both sensors | `bankon-v05-floor2.bin` (ranges 0-6) | 0xACB495AB |

Three instruments: an AS7343 light sensor over panel 3 (average light, 12 color channels), a Thorlabs PDA100A2
photoreceiver on an AD3 scope (pulse shapes and timing; 20 dB then 0 dB), and Michael's eye.

Charts: `report-2026-12-21/` (made by `report_figs.py`, numbers in `report-2026-12-21/numbers.json`). The panel session
runs its own analysis of the photodetector records (`pd_analysis.py`); where its numbers exist they take precedence
over the quick ones here.

## 1. How Triggered mode, gray level, range and the table interact

![explainer](report-2026-12-21/00_triggered_level_range_explainer.png)

- **One trigger edge shows one row**, as a burst of 15 slots. No edge, no light.
- **Gray level** n (0-15) lights the first n slots. The pulse width does not change.
- **Range** r halves, per step, the part of every pulse above a fixed dead time (39, 25, 26, 13 ns for violet, blue,
  yellow, orange-red): yellow 1045, 519, ... 69 ns at range 4. Still 15 slots,
  so the number of gray levels is the same at every range.
- **Triggered table** gives each color its base pulse width (ns per color for the 15 slots). A shorter table shortens
  the burst, so a faster trigger fits.
- Light per row = level x (table window / 15 - dead time) / 2^range, in whole clock steps of 6.67 ns: that is why the
  design is not an exact halving. Display brightness = that x trigger rate / 20 rows.

## 2. Results in one table

| Question | Result | Chart |
|---|---|---|
| Does it survive a night of mixed use? | 1,080 trials in three runs, none outside the 5 % limit; panel error counters did not move | 01, 02 |
| Is each range step a halving? | Ranges 1-4: within 8 % of exact halving; within 1.5 % of the design model where the photodetector took them (range 1 yellow, range 4 all colors; ranges 2 and 3 are light-sensor only). Range 5: within 9 %, orange-red 12 % low (as designed). Range 6: -12 % to +24 % by color; violet and blue 16-20 % above the model | 08 |
| Are gray levels proportional inside a range? | Yes: within 1 % at range 0 (photodetector), within 2 % at range 5 and 4 % at range 6 (light sensor) | 03, 05 |
| Do light sensor and photodetector agree? | Yes at ranges 4 and 5 (same colors high and low, within about 4 %). At range 6 same direction, different size | 08 |
| Pulse shape per color (range 0, standard table) | 15 pulses, 3.080 us apart; violet 474, blue 634, yellow 1045, orange-red 738 ns wide (model 474, 635, 1047, 740) | 04 |
| Triggered: does the light stop after the configured interval? | Yes in a running train, falling and rising edge: a row is lit for the table total + 1.3 us and ends, at the median, 2.1 us after the table total counted from the edge (latest row of a set: 3.7 to 6.3 us), then, once the detector has settled (1 us), nothing above the dark-set noise (3.3 mV against 0.6-1.0 V) until the next edge | 09 |
| Trigger line stopped | Dark while the line is held LOW or HIGH (2 s each), light returns when the train restarts | 12 |
| Dimmest usable step | One-shot 200 /s, range 6, level 1: 1/939 of One-shot 200 /s range 0 level 15, about 1/4,700 of Persistent range 0 level 15; visible by eye in all four colors (violet very dim) | 03 |
| Frame-rate scaling | One-shot 400 /s against 200 /s: 2.00-2.01 at ranges 0, 4, 5, 6 | - |
| Invalid range byte (7, 255) | Dark (0 and -1 net counts) | - |

## 3. Overnight soak (range2 image, all 20 panels)

![soak trials](report-2026-12-21/01_soak_trials.png)
![soak temperatures and counters](report-2026-12-21/02_soak_temps_counters.png)

| Run | Time (ET) | Cycles | Trials | Outside limits | Ended by |
|---|---|---|---|---|---|
| 1 | 00:35-01:59 | 7 | 280 | 0 | script bug (read-back while a frame showed) |
| 2 | 02:00-02:30 | 2 | 80 | 0 | script bug (frame-pacing race) |
| 3 | 02:31-06:27 | 22 | 720 | 0 | planned end |

Run 3 mixed One-shot (300), Persistent (107), two-pattern Persistent (70), dark (70), Triggered (102) and Gated (71)
trials at random ranges, levels and rates. Lit trials stayed within 0.974-1.035 of their expected light; the seven
fixed checkpoints within 0.987-1.007 of the first cycle. 29 read-backs of all panels: `queue_drops`, `scan_faults`,
`frames_skipped`, `errors_shown` did not increase. Temperatures 30.4-39.8 C.

## 4. Light sensor (AS7343): ranges, levels, the whole ladder (floor2 on panel 3, One-shot)

![sensor](report-2026-12-21/03_sensor_ranges_levels.png)

- Ranges 0-4 on floor2 match the same readings on range2 before the flash within 1.0 % at level 15.
- Range 5: levels 8, 4, 2, 1 at 1.006, 1.005, 0.996, 0.981 of proportional. Range 6: 1.005, 1.002, 0.990, 0.961.
- Range 1 reads about 4 % above half at sensor gain 128 and 0.4965 of range 0 at equal gain: part of the 3-5 %
  step between range 0 and ranges 1-3 in the left chart is the sensor's gain step, not the panel.
- Two-pattern checks (half and quarter lit, in turn): 1.0008 at range 0, 1.0032 at range 5; not graded at range 6
  (moving dark level). These repeats ran with the arena uncovered and every reading carries the unstable-dark flag;
  the script now prints such ratios as not graded.
- Range 4, level 1, violet: 0.895, 0.895, 0.893 of the reading on the range2 image before the flash, in three repeats
  (level 15 agrees within 1 %; inside floor2, level 1 x 15 against level 15 is 1.01). A real, repeatable 10 % difference
  between the two images for this one color and level; cause not known.

## 5. Photodetector: pulse shapes

![four colors](report-2026-12-21/04_pd_pulses_four_colors.png)
![levels](report-2026-12-21/05_pd_levels.png)
![ranges](report-2026-12-21/06_pd_ranges_yellow.png)
![tables](report-2026-12-21/07_pd_window_tables.png)

- Measured pulse widths match the model (table window / 15 minus the dead time): violet 474, blue 634, yellow 1045,
  orange-red 738 ns (model 474, 635, 1047, 740). Half table: 512 ns (model 514), light 0.4896 (model 0.4908). Derived
  table: 345 ns (model 334), light 0.3192 (model 0.3189; not 1/3, because the dead time stays).
- Range, yellow at 0 dB: 1045, 519, 69, 49, 44 ns at ranges 0, 1, 4, 5, 6 (model 1047, 521, 67, 34, 14). The detector
  at 0 dB resolves down to about 45 ns, so at ranges 5 and 6 the trace shows the detector's limit (lower peaks), not
  the true width; the area is still valid. (The widths printed in chart 06 are at 40 % height on one record and read
  a little wider.)
- The burst gets shorter with range but not in proportion: first to last light of a yellow-only row is 44.2, 23.2,
  5.2, 3.9, 3.2 us; a row with all four colors takes 46.3, 24.4, 5.6, 4.2, 3.5 us by the model. Each slot has a fixed
  part of about 0.2 us (12 clock steps plus the four dead times = 0.18 us).
- Level 1 x 15 against level 15 (20 dB): violet 1.002, blue 1.000, yellow 1.003 and 0.999 (two sets), orange-red 1.001.

## 6. Range linearity by color, three ways

![range linearity](report-2026-12-21/08_range_linearity_three_ways.png)

Light x 2^range against range 0 (1.00 = exact halving), level 15. "PD" is the photodetector at 20 dB from the panel
session's analysis (`report-2026-12-21/panel-session-pd-results/run1.json`: the 20 rows weighted equally, edges that lit
no row left out); "model" is what the panel image is designed to give (its pulse widths are whole timer steps, so the
design itself is not an exact halving); "sensor" is the AS7343 in One-shot.

| Color | Range 4: PD / model / sensor | Range 5: PD / model / sensor | Range 6: PD / model / sensor |
|---|---|---|---|
| Violet | 0.92 / 0.93 / 0.90 | 1.00 / 0.97 / 0.96 | 1.24 / 1.03 / 1.15 |
| Blue | 1.05 / 1.05 / 1.02 | 1.09 / 1.09 / 1.06 | 0.97 / 0.84 / 0.98 |
| Yellow | 1.04 / 1.03 / 1.04 | 1.01 / 1.04 / 0.96 | 0.88 / 0.86 / 1.06 |
| Orange-red | 1.02 / 1.02 / 1.02 | 0.88 / 0.88 / 0.89 | 1.22 / 1.18 / 1.23 |

- **The deviations from exact halving are mostly by design.** Measured light is within 1.5 % of the model at range 1 (yellow
  only) and range 4 (all colors); ranges 2 and 3 were taken with the light sensor only. At range 5
  it is within 3.5 %. Violet low at range 4 and orange-red low at range 5 are in the model.
- **Range 6 is where the panel leaves its model:** violet 20 % and blue 16 % above it (yellow and orange-red 3 %).
- Photodetector (Triggered) and light sensor (One-shot) are independent and agree within about 4 % at ranges 4 and 5.
- Other ratios against the model (20 dB): level 1 1.000-1.003, levels 4 and 8 0.993 and 0.991, half table 0.998, derived
  table 1.001, range 1 0.996.
- The 0 dB set reads small signals up to 5 % high: use it for shapes and timing, the 20 dB set for amounts.
- Michael's decision (2026-12-21): keep range 6 even though it is less linear.

The panel session's own summary figures (its final ones: 0 dB for shapes and timing, 20 dB for ratios):

![panel session ratios](report-2026-12-21/panel-session-pd-results/summary-ratios.png)
![panel session pulses, 0 dB](report-2026-12-21/panel-session-pd-results/0dB/summary-pulses.png)
![panel session short pulses, 0 dB](report-2026-12-21/panel-session-pd-results/0dB/summary-short-pulses.png)
![panel session timing, 0 dB](report-2026-12-21/panel-session-pd-results/0dB/summary-timing.png)

## 7. Photodetector: Triggered timing

![folded](report-2026-12-21/09_pd_triggered_folded.png)
![record](report-2026-12-21/10_pd_triggered_record.png)
![two frames](report-2026-12-21/11_pd_two_frames.png)
![trigger held](report-2026-12-21/12_pd_trigger_held.png)
![persistent and one-shot](report-2026-12-21/13_pd_persistent_oneshot.png)

All LEDs lit, 8 kHz trigger, every period folded on its edge (edges 2-10 of each record):

| Table | Table total | Light from / to after the edge (above 10 % of the peak) | Largest sample in the next 1 us (detector tail) | Largest sample from 1 us later to the next edge |
|---|---|---|---|---|
| Derived, falling edge | 15.0 us | 0.7 / 20.5 us | 19 mV | 3.3 mV (dark-set noise 3.2 mV) |
| Standard, falling edge | 45.0 us | 0.7 / 50.0 us | 82 mV | 3.3 mV |
| TB, falling edge | 10.2 us | 0.7 / 16.3 us | 15 mV | 3.2 mV |
| TB, rising edge | 10.2 us | 0.7 / 13.2 us | 50 mV | 3.1 mV |

- A row is lit for the table total + 1.3 us (0 dB: 16.28, 11.40, 46.20 us for the derived, TB and standard table; model
  16.24, 11.34, 46.14) and starts 0.9 us after the edge, so the median last light is the table total + 2.1 us. The
  latest row of a set ends 3.7 to 6.3 us after the table total (the figures in the table above and in chart 09),
  because up to 0.4 % of rows start 2 to 4 us late. "Dark" is stated from 1 us after the last sample above 10 % of the
  peak: in that 1 us the 20 dB detector is still settling (0.45 us tail; 15 to 82 mV against peaks of 0.6 to 1.0 V).
  From then to the next edge the largest sample equals the dark set's (3.1 to 3.3 mV against 3.2 mV).
- Rising and falling edge settings both start the row 0.7 us after their edge. (The rising-edge files carry edge
  positions half a period early, an acquisition error found by the panel session; `report_figs.py` corrects it.)
- Two frames in turn (level 15 and level 8): bursts of two lengths, as expected for 8 and 15 slots. Panel session's
  values: 8.63 and 16.24 us with all four colors, 7.9 and 15.5 us in the orange-red-only set (model 7.85, 15.45).
  Chart 11 is the all-color set (first to last sample above 25 % of the peak: about 8.1 and 15.6 to 16.3 us).
- Trigger line held LOW for 2 s, then HIGH for 2 s: largest sample 22 mV on a 21 mV baseline (dark) against 0.61 V
  while running; the light returns when the train restarts.
- 32 kHz with the standard table: the period (31 us) is shorter than the burst (46 us). The panel then takes every
  second edge (4.5-4.7 % of rows the third or fourth), per the panel session's analysis.

## 8. Eye checks (Michael, single-color drifting gratings, One-shot 200 /s, panel 3)

| Range / level | Seen |
|---|---|
| 5 / 15, 5 / 1, 6 / 15 (blue) | yes |
| 6 / 1, all four colors | yes; "violet is V dim! but visible" |
| Flicker at any earlier dim step | none seen |

## 9. Open questions and limits

1. **The trigger line was not recorded** (no second scope connection at the bench). Edge times are computed from the
   AD3 generator; edge-to-light delay has an unknown fixed offset of about 1-2 us. Widths, spacings, burst lengths and
   "dark after the burst" do not depend on it.
2. **First edge of a timing record: an acquisition fault, not a panel finding.** In 14 % of timing records the first
   row appears up to 33 us late (gray curve in chart 09); never on edges 2-10 (0 of about 3,900 lit edges). The panel
   session found the cause in `pd_ad3.py`: the scope was armed before the generator of the record before was stopped,
   so some records start on the old train (1,071 such records in seven sets). Fixed in the script after the runs; not
   re-measured.
3. **A single edge after a pause sometimes lights no row.** 1.6 % of single edges in the 20 dB run and 11.6 % in the
   0 dB run (5,585 of 48,000; the host's record cycle was 10.4 ms against 11.6 ms) lit no row, and the same row came at
   the next edge (panel session's count). See the period sweep below.
   Also: about half of every timing set was left out of the panel session's analysis (the records of item 2), up to
   0.4 % of rows start 2-4 us late, and at a frame change in Triggered mode (C2) every change of level seen has one
   extra dark line.
   **Period sweep, 2026-12-21 12:59 to 13:10** (photodetector at 0 dB; panel 3, Triggered, standard table, range 0,
   level 15, yellow on every row and column so that every taken edge gives a burst; steady AD3 train, 25 % HIGH, period
   10.000 to 11.200 ms in 5 us steps, about 1 s each; command: `pd_scan.py <port> --steps A0,T1,T2,END --det-ch 1
   --no-line --rows 0-19 --cols 0-19 --sweep 10000:11200:5`; index, consoles and counts in `logs/pd_20261221_sweep/`,
   raw records in the notes folder). The trigger line was not recorded; edges are counted from the spacing of the
   bursts, a whole number of periods in every record (panel session's `pd_sweep_analysis.py`, figure and numbers in
   `report-2026-12-21/panel-session-pd-results/trig-sweep.*`; my quick count `pd_sweep_count.py` agrees).
   - Measured: no missing burst at 222 of 241 periods (about 21,500 edges per pass). Bursts are missing only at
     periods of 10.395 to 10.485 ms: 50 % at 10.410 ms, 17 to 19 % from 10.430 to 10.465 ms. The same band, no wider,
     with the frame sent 200 times a second (host-paced). After a missing burst the next burst is the same row.
   - Panel session's reading of the panel source (not measured here): the scan core polls the trigger pin for at most
     1 ms, leaves the wait to service its queues and comes back; an edge that comes in between is lost. From the band
     they estimate about 25 us per wait, about 2.4 % of edges at random times more than 1 ms apart. This predicts that
     a line clock faster than 1 kHz is not exposed and that the bands
     repeat about every 1.03 ms; only one band was swept, and a panel image with a changed wait was not tested.
   - The two detector runs fit this: the 0 dB run's records came mostly 10.3 to 10.5 ms apart, on the band; the 20 dB
     run's came 11.5 to 11.8 ms apart, beside the next one (host time stamps, so consistent with, not a second
     measurement of, the band).
   - Not fixed. Fix direction is in Linear LAB-237 (capture the edge in hardware); it needs a new panel image.
4. **Not taken:** ranges 2 and 3 and level 1 at ranges 5 and 6 with the photodetector, ranges 2 and 4 in Triggered
   timing (C7), Gated mode with the photodetector. One panel, one detector position.
5. **Range 6 linearity** (section 6), and orange-red at range 5.
6. Detector moved between the 20 dB and 0 dB sets: compare only inside one set. The 20 dB set's file metadata carries
   the scope trigger level in `level`; use the file label for the gray level.
7. The controller command 0xDF cannot carry the trigger-edge flag; the tests set it with the panel command 0x07 through
   the raw bench command.

## 10. Where things are

- Scripts: `range_soak.py`, `range_scan.py`, `floor2_oneshot.py`, `floor2_eye.py`, `pd_scan.py` + `pd_ad3.py`
  (photodetector), `report_figs.py` (charts).
- Logs: `logs/range2-soak_20261221*`, `logs/floor2-*_20261221*`, `logs/pd_20261221/` (20 dB), `logs/pd_20261221_0dB/`.
  The `.npz` records (about 1.5 GB) are not in git; copies are in the sessions' shared notes folder.
- Earlier note with the bench state and script limits: `range2-soak-floor2-2026-12-21.md`.
