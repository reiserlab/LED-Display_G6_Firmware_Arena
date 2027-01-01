# Panel features on the arena_10-10 v2.1.2: bank off, Triggered windows, dimming range (2026-12-20)

LAB-286 (panel side: panel PR 41, branch `mreiser/panel-info-trig-windows`, commit 26a7e5a, not merged).
Controller side: branch `feat/panel-trig-identity`, stacked on `feat/10-10-v2-power-input` (PR 88).

## Setup

- Arena 10-10 v2.1.2, 20 panels, USB-C supply with a 5 V / 5 A contract (held through every test, 0 hard resets).
- Controller: env `teensy41-10-10-async-pd-boot` of this branch (identity sweep at boot).
- Panels 1 to 10: v0.5 table 7700, 9900, 16100, 11300 ns. Panels 11 to 20: v0.4 table 3200, 4500, 10200, 29900 ns.
- Tests 1 to 3 below ran with **only panel 3** on the PR 41 image (`bankon-v05-pr41.bin`, CRC 0x84EB9FA0).
  Afterwards all 20 panels were flashed and verified (see "All panels" at the end): panels 1 to 10
  `bankon-v05-pr41.bin`, panels 11 to 20 `bankon-v04-pr41.bin` (CRC 0x23E8FAC1, now `/firmware/panel.bin` on the SD card).
- Sensor: AS7343 (14 channels) on the Qwiic jack, facing panel 3 (panel sweep: panel 3 = 100 %, panel 4 = 49 %,
  panel 2 = 38 %, others at most 16 %). All light tests light panel 3 only.
- Trigger: AD3 W1, 0 to 5 V square, on "Digital IO 2 (5V)".
- Light numbers are the sensor's VIS channel in counts per ms at gain 1, lit minus dark at the same sensor setting.
  Current is the eFuse monitor (IMON), lit minus dark; a streamed frame alone costs about 67 mA.
- Sensor rule found here: **gain 32 or lower**. At gain 128 and above the AS7343's analog stage saturates on the
  display's microsecond pulses (two colors together read 4 to 7 % less than their sum; an "off" bank looked
  1 to 4 % lit). At gain 32, two colors add to within 0.2 to 0.5 %. Dim points use longer integration instead.

## Controller commands added

| Opcode | Command | Checked on the bench |
|---|---|---|
| 0xD0 action 2 | presence scan + identity sweep | yes: 20 panels asked, panel 3 read in full |
| 0xDC `[03 DC panel page]` | live read of page 0, 1, 2 | yes |
| 0xDE | stored identity: summary, per-panel record | yes; the boot sweep was read back with 0xDE after each boot (the debug-port print needs a DEBUG_SERIAL build and was not looked at) |
| 0xDF | set Triggered table: session, store, erase | yes on panel 3; limits refused (45000 ns each, 48000 ns sum); old-firmware panel 11 reports result 4 |
| 0xD9 | panel label: store (one panel), erase | yes on panel 3 (type 5, serial 1234 stored, read back, erased) |
| feature bit 11 | `feature_bit_panel_identity` | reported (features `ff0f0000`) |

Panel 3 identity: chip id `B3EA0A711F247DD4`, no label, configuration checksum 0x5790 (the host's own CRC-16 of
the reported tables gives the same). Log: `logs/panel_identity_20261220_092353.csv`.

Panel 3 was left as found: no stored Triggered table, no label, standard table 7700, 9900, 16100, 11300.

## Test 1: one color bank off reads dark. PASS

Only one color's pixels lit (level 15, duty 255), first with the full table, then with that color's window 0.
Off side read at the most sensitive setting (gain 2048 x 178 ms; valid here because there are no pulses).

| Color | On (VIS) | Window 0 (VIS) | Off / on | Current on | Current, window 0 |
|---|---|---|---|---|---|
| violet | 0.173 | 0.000008 | 4.8e-5 | 87 mA | 67 mA |
| blue | 0.209 | -0.000002 | < 2e-5 | 90 mA | 66 mA |
| green | 0.239 | 0.000003 | 1.1e-5 | 116 mA | 67 mA |
| yellow | 0.235 | 0.000002 | 0.8e-5 | 94 mA | 66 mA |

Dark-minus-dark repeats at the same setting: +-0.000004. So the off bank is dark to the noise floor (better than
1 part in 20 000) and its current falls to the frame overhead. All-zero table: 0.000.
This ran on panel 3's previous image through 0xDD (same window code as PR 41); on the PR 41 image the Triggered
test's "all zero" row and the dimming rows repeat it (0 light).
Logs: `logs/one-color-pattern_20261220_092200.csv`, `logs/bank-off*_20261220_09*.csv` (the first two bank-off
logs were taken at gain 128 and over-read by about 5 %; kept for the record).

## Test 2: Triggered windows under an external trigger. PASS

Triggered frames (arena display mode 2), panel 3, level 15, duty 255.

| Triggered table (ns) | Sum | VIS at 8 kHz | per ns, relative | VIS at 4 kHz | 4 kHz / 8 kHz |
|---|---|---|---|---|---|
| derived = standard / 3 (2567 3300 5367 3767) | 15001 | 0.1176 | 1.000 | 0.0589 | 0.500 |
| same values set with 0xDF | 15001 | 0.1176 | 1.000 | 0.0590 | 0.502 |
| x 2 | 30002 | 0.2350 | 0.999 | 0.1176 | 0.500 |
| x 1/2 | 7502 | 0.0584 | 0.992 | 0.0292 | 0.500 |
| x 1/4 | 3751 | 0.0281 | 0.956 | 0.0141 | 0.500 |
| x 1/16 | 936 | 0.0060 | 0.815 | 0.0030 | 0.500 |
| 2000 each | 8000 | 0.0649 | 1.034 | 0.0325 | 0.500 |
| 8000 each | 32000 | 0.2612 | 1.041 | 0.1307 | 0.500 |
| 12000 each (48 us, the limit) | 48000 | 0.3903 | 1.037 | 0.1958 | 0.502 |
| one bank only, 4000 | 4000 | 0.025 to 0.037 | (per color) | 0.012 to 0.019 | 0.500 |
| all zero | 0 | 0.000 | | 0.000 | |

- Light follows the Triggered table: doubling or halving the windows doubles or halves the light to 1 %; the
  equal-window tables differ by 3 to 4 % only because the color mix changes (VIS weights the colors unequally).
- Light follows the trigger rate: 4 kHz = 0.500 of 8 kHz at every table (0.499 to 0.502).
- A table set with 0xDF gives the same light as the panel's own derived table (0.02 %).
- No trigger: 0 light (a run with the AD3 output stopped, `logs/triggered-no-trigger_20261220_095049.csv`).
- Short windows lose light the same way as in test 3 (x 1/4: 4 % low, x 1/16: 19 % low).
- Not tested: timing of the pulse against the trigger edge (no fast photodiode), rates above 8 kHz.
Logs: `logs/triggered_20261220_094220.csv` (8 kHz), `logs/triggered_20261220_095227.csv` (4 kHz).

## Test 3: dimming range and linearity

Persistent frames, panel 3. "Ratio" = measured light / expected, with expected = window scale x duty/255 x level/15.
Nominal (full table, duty 255, level 15) = 0.849, 118 mA above the frame overhead.

| Dimming by | 1/2 | 1/4 | 1/8 | 1/16 | 1/32 | 1/64 | 1/128 | 1/256 and below |
|---|---|---|---|---|---|---|---|---|
| Window length, ratio | 0.998 | 0.994 | 0.977 | 0.929 | 0.848 | 0.796 | 0.905 | floor |
| Duty (128 ... 1), ratio | 0.999 | 0.994 | 0.963 | 0.930 | 0.842 | 0.795 | 0.901 | floor (duty 1) |

| Gray level | 14 | 12 | 10 | 8 | 6 | 4 | 3 | 2 | 1 |
|---|---|---|---|---|---|---|---|---|---|
| Ratio at the full table | 1.000 | 1.000 | 1.003 | 1.003 | 1.005 | 1.011 | 1.006 | 1.016 | 1.003 |

- **Window length and duty are the same control**: the two rows agree point by point (duty scales the pulse width).
- **Gray levels are linear over the whole 15:1 range** (within 1.6 %) at the full table.
- **Window or duty: linear to 1/4 (0.6 %), 2 to 4 % low at 1/8, 7 % low at 1/16.**
- **Floor**: at level 15 the light stops falling at 0.0051 = nominal / 167, for any window below about 60 ns or
  duty below 2: all four gray planes sit at the panel's minimum pulse (33 ns). Requests below that all give
  the same light.
- What sets the loss is the width of the shortest lit pulse, not which control made it short. Level 1 at the
  full table has a 513 ns pulse on the violet bank and is linear (1.003). Pulses of 64 to 134 ns give 74 % of the
  expected light (level 2 at 1/16 window: 0.740; level 1 at 1/8 window: 0.740). Pulses at the 33 ns clamp give
  47 % or a fixed amount.
- **100 times dimmer: yes.** Level 1 at 1/8 window = nominal / 162 (26 % below the ideal nominal / 120), and it is
  still above the floor of its own plane, so it still responds to the controls.
- **1000 times dimmer: only as the end stop.** Level 1 at 1/16 window with duty 16 = nominal / 1018, the lowest
  light the panel makes (one plane at the minimum pulse). Level 1 at 1/16 window, duty 255 = nominal / 512.
  There is no control left there.
- **Reasonable linear range: about 15:1 with gray levels alone, or 4:1 with window or duty (1 %); about 30:1
  if 3 % is acceptable** (level 1 with the window or duty at 1/2 is 3 % low; at 1/4 it is 11 % low, at 1/8
  27 % low: measured later, `logs/dimming-level1_20261220_113620.csv`. An earlier version of this report
  estimated 60:1 before that point was measured.)
  Below that the response is monotonic and repeatable but not linear, so it would need a lookup table.
  In Triggered mode the trigger rate is a further, exactly linear control (test 2).
- Display current tracks the light: 118 mA at nominal, 59 mA at 1/2, 31 mA at 1/4, down to the 67 mA frame
  overhead; below about 1/16 the lit-minus-dark current is within the IMON noise (a few mA).
- The overhead lights were turned off during this run (dark reading fell from 0.0032 to 0.0002); every point is
  lit minus its own dark, and the overlap rows across the change agree to 0.1 %.
Log: `logs/dimming_20261220_092609.csv`.

## All panels (after the go-ahead to flash them)

- All 20 panels programmed over SPI from the SD image and verified by CRC (about 5 s each); the 5 V / 5 A
  contract held, 0 hard resets.
- Identity sweep: **20 of 20 read in full**, 20 different chip ids, no labels, no stored Triggered tables.
  Configuration checksum 0x5790 on panels 1 to 10 and 0x3D29 on panels 11 to 20; the host's own CRC-16 of each
  panel's reported tables agrees. Log: `logs/panel_identity_20261220_101215.csv`.
- A session Triggered table set on panels 1 to 20 in one command: 20 of 20 OK, all 20 report it; erase: 20 of 20
  back to derived.
- **v0.4 panel (13; the sensor sees it at about a tenth of panel 3):**
  - Bank off: each off bank's share of its own spectrum is 0.0001 to 0.0010 (the leakage of the other colors'
    spectra into the fit), the other banks stay at 0.987 to 1.001, all-zero table 0.000. PASS.
    Log: `logs/bank-off_20261220_101519.csv`.
  - Triggered at 8 kHz: a table set with 0xDF equals the derived table (1.000); x 2 gives 2.02 times the light,
    x 1/2 gives 0.485, x 1/4 gives 0.228 (short pulses lose light, as on v0.5); all zero 0.000. PASS.
    The equal-window tables give 1.8 times more VIS per ns than this panel's own table because that table puts
    most of its time in yellow, which the VIS channel weights least. Log: `logs/triggered_20261220_102002.csv`.

## Automated tests

`tests/test_panel_identity.py` with `tests/panel_identity_codec.py` (run this file alone, never the whole serial suite):

```
G6_ID_PANEL=3 G6_ID_ALL=1 G6_ID_STORE=1 pixi run pytest tests/test_panel_identity.py --transport=serial --port <device>
```

- 3 codec tests (no hardware): checksum against the two bench values, page parsing, builders.
- 11 refusal tests (controller only): display running (lit with a gray-level-1 frame, not all-on), wrong
  lengths, page 3, bad ranges and actions, a label store on a range, window limits, 0xDE shape.
- 9 panel tests: page reads and checksum, session Triggered table and restore, store and erase of a Triggered
  table and of a label (only with `G6_ID_STORE=1`), sweep against live pages, sweep of every panel, refusal
  during a sweep.
- Result on the bench: **23 passed with `G6_ID_PANEL=3` (v0.5) and 23 passed with `G6_ID_PANEL=13` (v0.4)**;
  both panels read back as found afterwards.
- The two corrected older expectations pass (`test_panel_inventory.py::test_bad_action_rejected`,
  `test_panel_bank_windows.py::test_get_wrong_length`), and so do the nine other bank-window tests that neither
  store nor use all-on (`G6_BANK_PANEL=3 G6_BANK_RANGE=1-10`).

## Not done

- Dimming (test 3) was measured on the v0.5 panel only.
- No fake-transport tests of the bench scripts; the 0xDD and 0xDF/0xD9 handlers share duplicated wait and
  read-back code (Codex review, `.codex-review/report-20261220-panel-identity.md`). The new test files were
  written after that review and have not been through Codex.

## After the second Codex review

Changes made after the first bench session; flashed and checked on the bench afterwards (results below the list):

- Firmware: power-delivery service between the per-panel sends of 0xDD / 0xDF / 0xD9 (a 20-panel range held it
  off for 40 ms or more); programming a panel (0xC8) is refused during an identity sweep; a set or a reflash now
  drops that panel's stored identity record (state bit 6, "written to since the sweep") so 0xDE cannot show old
  tables as current.
- `light_tests.py triggered`: the Triggered tables, the display mode and the Digital IO 2 role are put back in
  a `finally`, per panel, including a session table a panel had; scan mode and the derived table are checked
  against the trigger period less 1 us latency.
- Tests: the all-panel sweep test compares the panels asked with the presence inventory; the session test no
  longer stores during its restore; the refusal-during-sweep test checks the sweep state before it skips;
  the bank-window tests wait for the boot identity sweep too.
- `gain_check.py` and its log now quote the state names; `panel_identity.py` checks the echoed opcode and range.

Bench check of these fixes (controller reflashed with commit 659f058 plus the cleanup fix below):

- `tests/test_panel_identity.py`: 23 passed on panel 3 and 23 on panel 13; the older affected tests pass.
- After a session set on panel 3, its 0xDE record reads state 0x48 with empty pages and the summary counts 19
  panels in full; the next sweep brings it back to 20.
- 0xC8 sent during a sweep is refused ("Panel identity sweep in progress").
- A Triggered store on panels 1 to 20 and the erase: 20 of 20 OK each, 0.57 s each, the 5 V / 5 A contract
  held, 0 hard resets, all 20 back to derived with nothing stored. (No power-delivery message was provoked
  during the store, so this shows no harm, not the fix itself.)
- A Triggered run interrupted twice in a row: the first attempt showed that a second interrupt cut the restore
  short; the cleanup now ignores further interrupts, and the panel's session table, the display mode and the
  Digital IO 2 role all came back.

Left open from that review: one shared send / wait / read-back routine for the three setters; the presence scan
(0xD0, all actions) still holds power-delivery service off while it runs; a label erase can take a range (a
store cannot); no fake-transport tests of the bench scripts; store and erase were not checked across a panel
power cycle; no chip-id-keyed backup before a store.
- PD servicing during a panel store is now called in the wait loops, but a PD message arriving mid-store was
  not provoked on the bench.

## How to repeat

```
/opt/homebrew/bin/python3.14 bench-10-10-v2/ad3_trigger.py 8000 &          # W1 on Digital IO 2, runs until stopped
pixi run python bench-10-10-v2/panel_identity.py <port> sweep
pixi run python bench-10-10-v2/light_tests.py <port> bank-off  --panels 3
pixi run python bench-10-10-v2/light_tests.py <port> dimming   --panels 3
pixi run python bench-10-10-v2/light_tests.py <port> triggered --panels 3 --rate 8000
```

## Is the sensor the limit at low light? No

`gain_check.py` read the same dim light at gain 32, 128, 512 and 2048 (712 ms integration), panel 3:

| State | Gain 32 (VIS) | Gain 128 / 32 | Gain 512 / 32 | Gain 2048 / 32 |
|---|---|---|---|---|
| window 1/16, level 15 | 0.0494 | 1.002 | 1.066 | saturated |
| window 1/16, level 1 | 0.00167 | 0.993 | 1.069 | 1.008 |
| window 1/128, level 15 | 0.00602 | 1.001 | 1.074 | 1.005 |
| full table, level 1 | 0.0570 | 1.002 | 1.081 | saturated |

- The dim readings do not depend on the sensor setting (gain 128 and 2048 agree with gain 32 to 1 %; gain 512
  reads a constant 7 % high, a gain-step calibration offset of the sensor). They repeat the dimming run's values
  (0.0493, 0.00166, 0.00599). So the non-linearity below 1/8 is the panel's light, not the meter.
- There is a lot of sensitivity in reserve: gain 2048 is 64 times the gain used, and the integration can go
  from 2.8 s to about 46 s a cycle. The dimmest state the panel can make (nominal / 1018) gave about 120 counts
  over a dark of 20 at gain 32 x 2.8 s, so nothing the panel does is near the sensor's floor.
- The gain limit of 32 only matters for bright states (pulses long enough to saturate the analog stage).
  When mixing gains, tie them together with an overlap reading because of the 7 % step at gain 512.
Log: `logs/gain-check_20261220_*.csv`.

## "Dim" mode: one-shot at a reduced refresh rate (measured 2026-12-20; open for a better linear scheme)

Nominal = Persistent frame, full v0.5 table, duty 255, gray level 15 = 1.

**Dim mode = display mode one-shot (0x1B mode 0) with the controller's refresh rate lowered (SET_REFRESH_RATE
0x16), then gray level, then duty.** Measured on panel 3 with `oneshot_rate.py` (the controller ran the
boot-scan branch build, main 5eaebdd plus; no panel-identity commands are needed for this). Log:
`logs/oneshot-rate_20261220_*.csv`.

There are three independent ways to dim:

1. **Fewer scans per second** (linear to 0.3 %, measured). A Persistent panel rescans the frame by itself, about
   967 times a second. In one-shot mode the panel shows a frame once each time it gets it, and **the controller
   re-sends a streamed frame at its refresh rate (400 Hz by default for Gray_16 on this board)**. So the light
   follows the controller's refresh rate; the rate at which the host streams makes no difference (0, 100, 200
   and 400 host frames a second gave the same light to 0.2 %, `logs/oneshot-host-rate_20261220.csv`).
   Triggered mode does the same with the trigger as the clock (8 kHz = 400 scans/s; 4 kHz gave 0.500 of 8 kHz).
2. **Gray level** (linear, 15:1, measured): level 1 = 1/15.
3. **Pulse width** = bank window x duty/255 (within 1 % only while the shortest lit pulse stays above about
   500 ns; never shorter than 33 ns).

| One-shot, refresh rate | Level | Duty | Light relative to nominal | Measured / proportional |
|---|---|---|---|---|
| (Persistent) | 15 | 255 | 1 | reference |
| 400 Hz (default) | 15 | 255 | 1 / 2.4 | reference for the rows below |
| 200 Hz | 15 | 255 | 1 / 4.8 | 0.998 |
| 100 Hz | 15 | 255 | 1 / 9.7 | 0.997 |
| 50 Hz | 15 | 255 | 1 / 19 | 0.997 |
| 200 Hz | 8 | 255 | 1 / 9.0 | 1.007 |
| 200 Hz | 4 | 255 | 1 / 18 | 1.016 |
| 200 Hz | 2 | 255 | 1 / 36 | 1.020 |
| **200 Hz** | **1** | **255** | **1 / 72** | **1.006** |
| 200 Hz | 1 | 128 | 1 / 148 | 0.975 |
| 200 Hz | 1 | 64 | 1 / 326 | 0.887 |
| 100 Hz | 1 | 255 | 1 / 144 | 1.008 |
| 50 Hz | 1 | 255 | 1 / 289 | 1.003 |
| 50 Hz | 1 | 128 | 1 / 595 | 0.972 |

- **Dim mode at 200 Hz: 72 times dimmer than nominal with everything proportional to 2 %** (refresh rate x gray
  level), 148 times with duty at 1/2 (2.5 % low). The 15 gray levels stay evenly spaced there.
- Lower refresh rates extend it in proportion (1/289 at 50 Hz, level 1, still within 1 %), at the cost of
  flicker; whether 100 or 50 Hz is acceptable is a question for the experiment, not the panel.
- Not proportional below that: duty or window under about 1/2 at level 1 (11 % low at 1/4). End stops, not
  measured in one-shot mode but following from the Persistent floor of 1/1018 (one gray plane at the 33 ns
  minimum pulse): about 1/4900 at 200 Hz, about 1/20 000 at 50 Hz.
- Display current in dim mode is at the frame overhead (within the monitor's noise).

Why 15 x 255 settings do not give a 3825:1 range: gray level and duty both act on the same thing, the pulse width
of a gray plane. Gray level 1 at the full table is already a pulse of only 0.5 to 1.1 us (bank window / 15).
Duty then has a factor of about 2 before the pulse is too short for the LED to follow in proportion (3 % low at 1/2, 11 % at 1/4), and a factor
of 15 to 30 before the panel clamps it at 33 ns. So most of the low level-and-duty combinations are distinct
requests that give nearly the same light: there are thousands of settings, about 1000:1 between the brightest
and the dimmest light, and about 15:1 to 30:1 of that is proportional. At level 15 the long planes carry most of the
light, which is why duty looks linear to 1/4 there: the short planes are already losing light but hardly count.

Open: a dim scheme that stays linear further down. Candidates: lower scan rate still (flicker limits it), a longer
base table for dim work so that level 1 pulses are longer, or a per-level lookup table for the short pulses.
