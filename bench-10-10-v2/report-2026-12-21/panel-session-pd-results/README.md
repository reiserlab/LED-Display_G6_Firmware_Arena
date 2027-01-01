# Photodetector results, panel 3 (floor2), 2026-12-21: for the write-up

From the panel-dim session. Panel repo branch `mreiser/panel-dim-linear`, commit 449b914 (local).
Full text: `dim-scan-2026-12-20.md` section 5w (copy one folder up). Analysis `pd_analysis.py`
2026-12-21.8 (copy one folder up; `pd_summary_figs.py <records folder> <run json> <out folder>`
makes the figures).

## Files here

| File | What |
|---|---|
| `run1.txt`, `run1.json` | 20 dB run, 11:18 to 11:33, folder `pd_20261221` (0 integrity problems) |
| `run2-0dB.txt`, `run2-0dB.json` | 0 dB run, 12:07 to 12:18, folder `pd_20261221_0dB` (2 sets void: level 1 violet and blue) |
| `summary-pulses.png` / `0dB/summary-pulses.png` | one level 15 row per LED type, and one pulse |
| `summary-short-pulses.png` / `0dB/…` | the row at ranges 4, 5, 6 per LED type |
| `summary-timing.png` / `0dB/…` | Triggered at 8 kHz: largest sample at each time after the computed edge |
| `summary-ratios.png` / `0dB/…` | light against the model: gray level, table, range |

## Which figure to use (my view)

- Pulse shape and short pulses: the **0 dB** figures (detector rise 42 to 50 ns; at 20 dB 255 to 260 ns).
- Timing: the **0 dB** figure (rows end sharply; at 20 dB a 0.45 us detector tail).
- Light against the model (ratios): the **20 dB** figure. At 0 dB small signals read up to 5 % high
  (level 1 reads 1.05 there, 1.000 to 1.003 at 20 dB).

## Headline numbers

- Pulse width at half height, level 15, range 0, standard table: violet 474, blue 633/634, yellow
  1042/1045, orange-red 738 ns (20 dB / 0 dB); model 474, 635, 1047, 740. 15 pulses, 3.080 us
  apart, last pulse whole (0.996 to 0.999 of the median).
- Triggered, 8 kHz: a row starts 0.7 to 1.1 us after its computed edge; its length is the model's
  within 0.06 us (0 dB: 16.28 / 11.40 / 46.20 us for the derived, TB, standard table; model 16.24 /
  11.34 / 46.14). No light between rows; none in a 4 s held trigger (20 dB run only). Up to 0.4 %
  of rows start 2 to 4 us late.
- New frame at 8 kHz (C2, 20 dB run): every change of level seen has exactly one extra dark line
  (38 + 19 cases; orange-red only 31 + 18 + 12).
- 32 kHz with the standard table: every second edge, 4.5 to 4.7 % of rows at the third or fourth.
- Light against the model (20 dB): level 1 1.000 to 1.003; levels 4, 8 0.993, 0.991; half table
  0.998; derived 1.001; range 1 0.996; range 4 0.990 to 1.015; range 5 0.974 to 1.035; range 6
  1.20 violet, 1.16 blue, 1.03 yellow, 1.03 orange-red.

## Limits that must go with these numbers

- **The trigger line was not recorded** in either run. Every "after the edge" is against an edge
  place computed from the generator start.
- **About half of every timing set was left out** (records that go dark after their first lines:
  the scope is armed before the generator of the record before is stopped).
- **A single edge after a pause lit no row in 1.6 % (20 dB run) and 11.6 % (0 dB run) of cases**
  (5585 of 48 000; the plain count of lit records says the same: 870 to 905 of 2000 instead of 985
  to 990). The record cycle on the host was 10.4 ms instead of 11.6 ms. Whether the panel or the
  generator loses these edges is not shown. Likely on the panel side: the 1 ms trigger wait in
  `Display::update()`; not tested.
- One panel, one position. Not taken: ranges 2 and 3, level 1 at ranges 5 and 6, C7, Gated.
