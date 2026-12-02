# First 10-14 arena board: bring-up and v0.5 four-color panel measurements (2026-12-02)

Bench session on the first assembled arena_10-14 v1.0 controller with the ten v0.5 four-color
panels (violet / blue / yellow / red, panel-fw-v1.3.1). Arena firmware: `main` at `89e9559`
(includes PR 67). Results are posted on
[HW Panel issue 6](https://github.com/reiserlab/LED-Display_G6_Hardware_Panel/issues/6#issuecomment-7358617580);
tracking is LAB-343 (board) and LAB-224 (panels).

## Board

- Rail 5.19 V unloaded; 5.15 V at 1.04 A with ten panels, all banks, duty 40/255.
- DIO1 output 0 / 5.16 V, DIO2 input reads correctly, DIO1 BNC stays at 0 V through a warm reset
  (`scripts/dio_bnc_check.py`, record in `dio1_bnc_reset_pr67_*.npz`).
- DIO3 and DIO4 pass as inputs and outputs with the bench-only image `bench/dio34/main.cpp`
  (env `bench-dio34`, host script `scripts/dio34_bnc_check.py`). The arena firmware has no
  DIO3/DIO4 commands yet.
- Panel addressing: all ten columns of row 0 light in order (`scripts/panel_frames.py --sweep 0-9`).
  Rows 1 to 3 are not tested.
- Power order: with the Teensy on USB before the panels had 5 V, the panels stayed dark and did
  not answer. Panels first, then USB, worked (`cipo_echo_two_green_panels.log`: row 0 echoes
  `01 31 5C` on both buses). The Teensy VUSB-VIN trace is now cut and J3 is fitted, so the Teensy
  and the panels power up together from the board supply.
- Not tested: analog in and out, Ethernet, rows 1 to 3. The direction-pin floating interval on the
  pre-PR-67 build was not measured.

## Panels

Sensor: PDA100A2 at 20 dB (Hi-Z) on AD3 CH1, pointed mostly at P8. Legacy scan, duty 127/255 or
lower (50 % cap). `scripts/light_1014.py` steps off / T0 / T1 / T2 / T3 / all / off.

| File | What |
|---|---|
| `light_1014_row0_*.csv` | all ten v0.5 panels, duty 64 and 127 |
| `light_1014_v05-P1..P10_*.csv` | each v0.5 panel alone, duty 127. Only P6 to P10 are in the sensor's view. |
| `light_1014_pilot4c-P8/P9_*.csv` | two pilot four-color panels in slots P8 and P9. On these, T2 is green and T3 is yellow-orange; the CSV step names still say yellow and red. |
| `supply_current_8_panels.csv` | bench supply readings per bank, eight v0.5 panels, typed in by hand |

Column currents from the supply readings (dark 0.425 A; divide by 8 panels x 5 columns x 0.9 x 127/255):
violet 24.3, blue 22.6, yellow 29.3, red 22.6 mA (about +/-1 mA).

Photon ratios in the issue comment use nominal wavelengths (407 / 467 / 591 / 623 nm) and the
responsivity table in `G6_handoffs/2026-10-03-panel-die-temp/pda100a2_resp.csv`. Recalculate after
the spectrometer readings. The preliminary equal-photon bank windows are 7.7 / 9.9 / 16.1 / 11.3 us.

## Scripts added

`scripts/panel_frames.py` (light chosen positions or banks over USB, no SD card),
`scripts/light_1014.py`, `scripts/demo_4color.py`, `scripts/dio_bnc_check.py`,
`scripts/dio34_bnc_check.py`, `scripts/dir_pin_boot_capture.py` (written for AD3 digital pins on
D36/D34/D40; only its static read was run, the pins were not reachable). All were written during the session and are
bench tools, not tested beyond this use. The bank pixel masks come from the 2026-10-06
`bank_power_f09..f12` patterns.
