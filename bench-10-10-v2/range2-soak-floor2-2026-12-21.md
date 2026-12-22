# range2 overnight soak and floor2 One-shot checks, 2026-12-20/21 (arena 10-10 v2, LAB-286)

Panel test images from the panel repo branch `mreiser/panel-dim-linear` (counted scan, last byte of a display
command = range). Controller: this branch's bench build `teensy41-10-10-async-pd-boot`. Sensor: AS7343 over panel 3.

## State of the bench at the end
- Panels 1, 2, 4-10: `bankon-v05-range2.bin` (CRC 0xB971EA36). Panels 11-20: `bankon-v04-range2.bin` (0x7E4C0779).
- Panel 3: `bankon-v05-floor2.bin` (0xACB495AB): ranges 5 (1/32) and 6 (1/64) exist only there.
- On these images the controller's ALL_ON, glyphs, SD playback and Studio frames are dark; never send the old
  dim-table request (0xDD mode 0), so never run `dim_tg.py`, `dim_eye.py`, `dim_range.py`, `dim_v04.py` against them.

## Soak (range2 on all 20 panels), `range_soak.py`, logs `logs/range2-soak_20261221*`
| Run | Time (ET) | Cycles | Trials | Outside limits | Ended by |
|---|---|---|---|---|---|
| 1 | 00:35-01:59 | 7 | 280 | 0 | script bug: read-back sent while a frame showed |
| 2 | 02:00-02:30 | 2 | 80 | 0 | script bug: frame-pacing timing race |
| 3 | 02:31-06:27 | 22 | 720 | 0 | planned end |

Run 3: One-shot 300, Persistent 107, two-pattern Persistent 70, dark 70, Triggered 102, Gated 71; 29 read-backs as
baseline (queue_drops, scan_faults, frames_skipped 0); checkpoints 0.987-1.007 of the first cycle; long runs
One-shot 400 /s 0.70 % largest change, Triggered 8 kHz 0.05 %; 30.4-39.8 C.

## floor2 on panel 3, One-shot, `floor2_oneshot.py`, logs `logs/floor2-*_20261221*`
- Ranges 0-4 against the same readings on range2 before the flash: level 15 within 1.0 % in VIS and all four channels.
- Range 5: levels 8, 4, 2, 1 at 1.006, 1.005, 0.996, 0.981 of proportional; x32 against range 0: VIS 0.991
  (violet 0.96, blue 1.06, yellow 0.96, red 0.89).
- Range 6: 1.005, 1.002, 0.990, 0.961; x64 against range 0: VIS 1.062 (violet 1.15, blue 0.98, yellow 1.06, red 1.23).
- 400 / 200 frames a second: 2.006-2.018. Last byte 7: 0 net counts. Panel 3 scan faults 0.
- Not valid: last byte 255 and the two-pattern check at ranges 5, 6 (room light came on); range 2 level 1 reference
  (stray light); range 4 level 1 violet 0.895 on ~240 counts, not repeated.
- By eye (Michael), single-color drifting gratings, One-shot 200 /s (`floor2_eye.py`): all four colors visible at
  range 6 level 1; violet very dim.

## Scripts changed after the logged runs (Codex review, 2026-12-21)
The committed scripts differ from the ones that produced the logs (the soak summary records the old hash
1891b23efa4d9816): argument and cleanup hardening only, checked by compile and one dark read-back, not by a rerun.

Known limits, not fixed: soak long-run (C4) failures do not change the exit status; frame counts are host sends,
not the controller's displayed-frame counter; reference JSON files are rewritten in place; the stop file is cleared
after calibration; SET_REFRESH leaves the controller on an explicit refresh rate until reset; `range2_rollout.sh`
does not check the panel revision and retries a program after an ambiguous commit; no offline tests.
