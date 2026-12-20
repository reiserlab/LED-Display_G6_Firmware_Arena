# Teensy Arena 10-10 v2.1.2: bench validation record

Started 2026-12-15. Firmware base: main @ 0d9e116, env `teensy41-10-10-async-performance`
(`ARENA_HW_10_10` + `PERF_ASYNC_FRAME`, added to `platformio.ini` on this branch, uncommitted).

## Design check (before power), from the netlist

Source: `reiserlab/LED-Display_G6_Hardware_Arena` origin/main @ 1e6c2ab,
`arena_10-10/arena_10-10_v2/` (schematic title block says v2.1.3; v2.1.3 differs from the
ordered v2.1.2 only in J35/J36 placement). Netlist exported with `kicad-cli` and compared
with `arena_10-14`.

- **Pin map: matches the 10-14 and `src/hw/ArenaConfig_10_10.h`.** All 20 CS pins, SCK/COPI/CIPO
  on both buses, EINT (D33), DIO1/2 (D37/D36, D35/D34), DIO3/4 (D41, D39, shared DIR D40),
  AIN (D14, D15), Wire (D18/D19), Qwiic on Wire1 (D16/D17). Each CS_xx fans out to the same
  column pair. No firmware pin change needed.
- **Only on v2:** PG -> D38 (10 k pull-up to 3.3 V), IMON -> D20/A6 (0.492 V/A, clamped),
  FUSB302 at 0x22 on Wire, MCP4725 behind a BSS138 level shifter (5 V side). Firmware on main
  reads none of PG, IMON, FUSB302.
- **Power path:** barrel jack J25 and USB-C J34 VBUS share one node (no diode) -> F11 8 A ->
  `IN` (D5 SMCJ20A) -> U111 TPS25982 eFuse -> `+5V` -> column PTCs, XT30 J26, JST PH J32,
  U82 (±15 V), Teensy VIN through jumper J2. No regulator: the input must be 5 V.
  UVLO on 4.49 V / off 4.11 V; OVP (U110) off at 5.40 V, back at 5.33 V; ILIM about 5.5 A
  (breaker, auto-retry). SW1 off = EN low.
- **3.3 V rail** comes only from the Teensy's regulator (88 buffers, FUSB302 VDD).
- **USB-C is power only** (D+/D- open). Without PD firmware the source stays at its 5 V
  default (3 A at most).

## Results

| Step | Result | Notes |
|---|---|---|
| Visual | | |
| Resistance, rails to GND | pass (+5V not reported) | Barrel 2-4 MΩ with SW1 off, 0.97 kΩ with SW1 on (R226); 3.3 V 5 kΩ and climbing; +15 V 4.2 kΩ; -15 V 3.7 kΩ |
| First power, no Teensy USB | pass | Teensy removed, no panels, 5.0 V bench supply on the barrel jack. Michael: "readings as expected" (+5V, ±15 V, +10 V); individual values and current not recorded |
| UVLO / OVP thresholds | | |
| USB back-feed (Teensy VUSB trace) | mitigated, not measured | VUSB-to-VIN trace cut, J2 jumper fitted; Teensy runs from the arena supply only |
| Flash + enumerate | pass | Teensy serial 20852340, port `/dev/cu.usbmodem208523401`, product string "G6_Arena" (it already carried arena firmware). First upload "error writing to Teensy", retry OK |
| Version / controller info | pass | `test_firmware_version.py` 7 passed, 1 failed, 1 skipped. Reply: ver 2, 4 rows x 10 cols, flags 0xFD (dirty; not debug), sha 0d9e1163. The failure is a stale assertion on main (`EXPECTED_ROWS = 2`), not the board |
| Health, IO roles, DIO 3/4 commands, serial-only (no panels, no SD) | pass with two expected failures | `test_health` 11/1 (no SD card fitted), `test_io_roles` 10/0, `test_dio34` 6/0 (command level, no loopback), `test_serial_only` 7/1 (diag lines need a `DEBUG_SERIAL` build). Logs in `logs/` |
| Panels detected / display | pass | 20 panels (from the 10-14 bench) in arena rows 0 and 1, all 10 columns: inventory rescan finds 20 present and fingerprinted, 20 absent. Frames streamed to every panel in the current tests |
| Panel reply check | pass | `test_panel_reply.py` 5 passed |
| Power input: chip, PG, IMON (new firmware on this branch) | pass | FUSB302 id 0x91, PG high, I2C errors 0. IMON dark arena 940 mA nominal (uncalibrated; FNB58 comparison pending). Powered through USB-C via an FNB58 with its PD switch on: both CC lines read no source. Rechecked with the meter's PD switch off: still level 0 (below 0.2 V) on both lines, sampled on CC1 and CC2 (SWITCHES0 0x07 and 0x0B, STATUS0 0x80 each time), input voltage present. **Open:** either the meter path puts no pull-up on CC at the arena, or the firmware's CC reading is wrong. Netlist: CC1/CC2 go straight to the FUSB302 (TVS D7/D9, C162/C163), no external resistors. **Resolved:** charger direct C-to-C reads CC line 1 at level 3 (3 A offered), CC2 at 0 (STATUS0 0x83 / 0x80). The firmware's CC reading works; the FNB58 path does not present the source's CC pull-up to the arena |
| IMON resolution (2026-12-15, `imon_patterns.py`, 0.1 s windows, about 1 kHz sampling) | pass | Noise 0.68 mA per window dark; 0.40 mA per lit-minus-dark value (from two repeated runs of 400). One panel lit: 109.5-112.1 mA (arena row 0), 104.5-105.8 mA (arena row 1). One pixel row lit: resolved, but even and odd pixel rows differ: 4.0 / 7.1 mA (arena row 0), 1.8 / 8.9 mA (arena row 1), repeatable to 0.1 mA; explained by the panel firmware (answer from the panel firmware session, 2026-12-15): four color banks with unequal on-windows; an even pixel row holds banks 0+1, an odd row banks 2+3. Window tables: 7.7/9.9/16.1/11.3 us (arena row 0 panels, "v0.5" set) and 3.2/4.5/10.2/29.9 us (arena row 1, "v0.4" set) per 1 ms frame; predicted even/odd on-time ratios 0.64 and 0.19, measured current ratios 0.56 and 0.20. The scan is free-running, so this is true average current, not a sampling artifact. Implied peak LED current 22-26 mA. Within each group the spread equals the noise: no individual row stands out. CSVs in `logs/` |
| Analog in / out | | |
| DIO 1-4 | | |
| Qwiic | | |
| USB-C power input | partial | USB-C charger on J34, barrel unplugged, no panels: `+5V` = 5.117 V, Teensy booted and enumerated. The uptime watch for reset cycling was cut short (board unplugged to add a power meter) and logged nothing: repeat. PD contract above the 5 V default not testable without firmware |
| PG / IMON / FUSB302 | not supported by firmware on main | |

## Not tested

## USB-C PD, charger direct C-to-C (2026-12-15)

| Check | Result | Notes |
|---|---|---|
| CC orientation and offer, PD off | pass | CC line 1, level 3 (3 A offered); CC2 level 0 |
| 120 s on USB-C power, PD off, 20 panels dark | pass | No restart (uptime continuous), PG high throughout, IMON 876-880 mA nominal. Log `logs/usbc_direct_pd_off_watch.csv` |
| PD negotiation (`pd-on`) | pass | Contract in under 2 s: 5000 mV / 5000 mA, source object 1. Source offers 5 V 5 A, 9 V 3 A, 12 V 2.25 A, 15 V 1.8 A; firmware requests only the 5 V object. No restart, PG high, no failed sends. Log `logs/usbc_direct_contract_watch_idle.csv` |
| Stop and restart PD (`pd-off force`, `pd-on`) | pass | Same contract again, no restart |
| Counters during negotiation | fixed, pass | Each `pd-on` had added 1 "hard reset" and 1 "I2C error". Cause found with a firmware event trace (`power_input.py trace`, `[02 98 03]`): the Request was written to the FUSB302 TX FIFO while the chip was still sending its automatic GoodCRC for Source_Capabilities; the chip NAKs that write (register 0x43), the Request was lost, and the charger answered the silence with a hard reset about 30 ms later (this charger kept VBUS up, so the arena did not restart; a source that drops VBUS would have restarted it). Fix: messages are queued and written on the next poll, about 1 ms later, when the CC line is quiet, with retries. After the fix: 4 negotiations, each 3 messages, 0 hard resets, 0 I2C errors, 0 failed sends |
| Opener when no capabilities arrive | changed | Was Soft_Reset at 200 ms. Now Get_Source_Cap at 200 ms, then Soft_Reset at 600 ms. Seen on this charger with a session left from before a Teensy restart: Get_Source_Cap is acknowledged but not answered (its MessageID repeats the last one), Soft_Reset is answered with Accept and capabilities. Fresh plug-in, `pd-on` about 12 s after power-up: same result (Get_Source_Cap acknowledged but not answered, Soft_Reset answered; contract at 886 ms, 4 messages, 0 hard resets, 0 I2C errors, no restart). By then the charger has stopped advertising on its own. Not tested: PD started within the first seconds after plug-in (the PD-at-boot build) |
| Contract under changing panel load, after the fix | pass | Same ramp and steps: contract held, PG high, no restart, counters unchanged (0 hard resets, 0 I2C errors) |
| FNB58 in line | note | With the meter in the path neither CC line shows a source (PD switch on or off), so PD cannot be negotiated through it as cabled |
| Contract under changing panel load (`contract_load_test.py`) | pass | Ramp 0/5/10/15/20 panels fully lit (5 s each), then 20 steps between all dark and all lit at 0.5 s, then dark. IMON nominal: 948 mA dark, 1546, 2150, 2710, 3276 mA with 20 lit (about 116 mA per panel). Contract stayed 5 V / 5 A throughout; PG never dropped; no restart; no new messages, failed sends or counter changes. Log `logs/contract_load_20261215_175614.csv`. IMON still uncalibrated |
| PD-at-boot build (`teensy41-10-10-async-pd-boot`), Teensy restart with the charger still in a session | pass | Flashed 2026-12-15. Contract 5 V / 5 A at 484 ms after PD start, at the end of setup(): Get_Source_Cap answered directly this time, 3 messages, 0 hard resets, 0 I2C errors. The wait in setup() was raised from 800 to 1500 ms (the Soft_Reset path needs about 0.9 s), with a watchdog kick before it. Not yet tested: this build after a fresh plug-in |
| PD-at-boot build, fresh plug-in | pass | Charger replugged, nobody asking: Source_Capabilities arrived on their own 143 ms after PD start (no opener needed), contract 5 V / 5 A at 424 ms, 3 messages, 0 hard resets, 0 I2C errors, PG high, no restart afterward (uptime continuous over a 15 s watch). One host command timed out (1 s) about 10 s after power-up, between two that answered; not reproduced, cause not looked into |

## Run 1: single test files, unattended (2026-12-15, PD-at-boot build, USB-C PD, SD card fitted, BNC DIO 1 to DIO 3)

Each file run alone with `pixi run pytest tests/<file>.py --transport=serial`; files that reference purge or format were not run (`test_lab79_sd`, `test_lab82_ao_lut`, `test_pr27_transfer_mutation_guards`, `test_sd_files`). Logs `logs/run1_*.log`. Pattern: `debug/G6_4x10_4x10_grating_rotation_20px_50pct.pat`.

| Area | Result | Notes |
|---|---|---|
| SD card | pass | `test_health` 14 passed (12 without `--pat`), `test_sd_stall_stats` 5 passed; pattern upload and playback tests below all use the card |
| Commands, active rows, IO roles, partial command | pass | 14, 6, 10 (1 skipped), 4 passed |
| DIO 3/4 incl. edge logging loopback (DIO 1 to DIO 3 cable) | pass | 7 passed with `DIO34_LOOPBACK=1` |
| Panels: reply check, inventory, diagnostics, display mode | pass | 5, 12 (2 skipped), 4 (1 skipped), 4 passed. `test_panel_reply` fails if run right after `test_active_rows` (which discards the inventory); passes after an inventory scan |
| Streaming and trigger | pass | 2 passed |
| Pattern playback: trial params, pattern id, pattern info, trial duty, open-loop frames, PSRAM replay, closed-loop input | pass | 3, 3, 3, 3, 5, 1, 9, 3 (4 skipped) passed. `test_gh5_set_pattern_id` had 2 upload errors (status 10) inside the batch and passed alone |
| Analog-in sampler (inputs open) | pass | 12 passed |
| Controller restart by command (inside `test_panel_inventory`) | pass | PD renegotiated at boot: contract, 0 hard resets, 0 I2C errors |
| Telemetry | 1 fail | `test_overfill_evicts_oldest_and_reports_dropped`: overflow marker at record 2675 of 3853, test expects the first half. Same on two runs. Not yet checked on a build without the power-input module |
| Ethernet-dependent tests | not tested | `test_gh16_bulk_download` (2), `test_pr27_archive_async` (2), `test_pr27_upload_consume` (2) need an Ethernet link; none connected |
| Qwiic | not tested | 14 skipped: nothing on J2 |
| Known, not this board | - | `test_firmware_version` stale 2-row assertion on main; `test_serial_only` diag-line test needs a DEBUG_SERIAL build |
| First command after boot | note | A host command sent within a few seconds of a restart sometimes times out (1 s); seen three times, always right after boot |

## Runs 2-4: PD robustness, shared I2C bus, timing (2026-12-15, unattended)

| Check | Result | Notes |
|---|---|---|
| 50 PD stop/start cycles (`pd_cycle.py`) | pass | 50 of 50: contract in about 0.49 s, opener Get_Source_Cap only, 0 hard resets, 0 I2C errors, 0 failed sends. Log `logs/pd_cycle_20261215_212539.csv` |
| 30 cycles with DAC writes on the same I2C bus (`pd_cycle.py --dac`) | pass | About 1350 analog-out writes during each negotiation; every negotiation clean, DAC read-back correct, 0 I2C errors. Log `logs/pd_cycle_dac_20261215_212615.csv` |
| Telemetry overflow test on the build without the power-input module | fails the same | So the failure in run 1 is not caused by this branch's changes |
| Command timeout shortly after boot | seen on all three builds | Also on the build without the power-input module, so not caused by it. Timing runs wait for 25 s of uptime |

Loop timing, 15 s per condition (`timing_compare.py`, `logs/timing_compare.csv`). Streaming = all-dark GS16 frames as fast as the host sends them.

| Build | Condition | Loop passes per s | Worst loop pass (1 s maximum, median / worst) | Frames per s |
|---|---|---|---|---|
| no power-input module | idle | 545,000 | 8 / 9 µs | - |
| no power-input module | streaming | 235,000 | 424 / 424 µs | 1028 |
| power input, PD off | idle | 507,000 | 178 / 178 µs | - |
| power input, PD off | streaming | 195,000 | 504 / 601 µs | 1149 |
| power input, PD off | streaming + IMON window sampling | 167,000 | 522 / 681 µs | 1106 |
| power input, in contract | idle | 446,000 | 325 / 325 µs | - |
| power input, in contract | streaming | 191,000 | 747 / 748 µs | 1113 |
| power input, in contract | streaming + IMON window sampling | 162,000 | 827 / 829 µs | 1075 |

The module does not lower the frame rate (the host limits it), but it lengthens the worst loop pass: about +0.17 ms with PD off and +0.32 ms in contract (the status read of the PD chip over I2C every 10 ms; INT_N is not wired, so the chip must be polled). Open: whether that matters for the display path, and whether to shorten the read.

## Soak on USB-C PD (2026-12-15, PD-at-boot build before the review fixes): FAIL, restarts under load

`soak.py`, seed 2, stopped by me after 51 minutes (planned 2 h) to read the reset cause. Log `logs/soak_20261215_213624.csv`.

| Item | Result |
|---|---|
| Trials | 763 (238 stream, 246 pattern playback, 97 all-on, 155 all-off, plus the failed ones) |
| First 21 minutes | clean: no restart, PG high, contract held, no PD counter change |
| Minutes 21 to 46 | **11 controller restarts** (USB port disappeared, then came back): 7 during all-on (about 3.3 A nominal), 3 during stream, 1 during pattern playback |
| Reset cause after the last restart | `reset_cause` 0x1 (power-on reset), breadcrumb and watchdog record empty: the Teensy lost power; not a watchdog or software reset |
| PD after each restart | Contract again at boot, 0 hard resets, 0 I2C errors. The charger answered Get_Source_Cap straight away with its session still in rev 2.0 form, as it does after a Teensy-only restart and unlike a fresh plug-in. So the charger most likely did not cycle its output; the `+5V` rail on the board dropped (eFuse output off, then auto-retry). This is an inference, not a measurement |
| Panel replies | no new reply errors in the trials that completed (bad count stayed at 160 from before the soak) |
| Peak IMON before the first restart | 3353 mA nominal, far below the 5.5 A limit (IMON uncalibrated) |

Not established: which protection acts. Candidates: input undervoltage (UVLO off at 4.11 V: cable and connector drop plus the charger's dip on a 2.4 A load step, worse when warm), overvoltage (5.40 V, overshoot when the load is removed), eFuse or charger thermal behavior (nothing in the first 21 minutes). The PG-drop counter cannot show it, because it is lost in the restart. Next: measure `IN` (before the eFuse) and `+5V` during all-on steps on a warm board, by meter/scope or by wiring them to Analog In 1 and 2; repeat the soak on the barrel supply to separate charger and cable from the board.

## Review fixes (2026-12-15, after the Codex cross-review, report `.codex-review/report-20261215-2200.md`)

Applied and flashed (PD-at-boot build); all four variants compile: automatic GoodCRC turned off in `begin()` (a Teensy-only restart no longer leaves the chip acknowledging); the register dump no longer reads the clear-on-read interrupt registers while PD is on; `pdStop()` checks its I2C writes and reports `bus_error` instead of "off" when they fail; RX FIFO flushed after a failed body read; a message queued or replaced during a poll is written on the next poll; second watchdog kick after the PD-at-boot wait; reply-opcode comment corrected. Re-check: contract at boot, register dump during a contract leaves the session intact, 40 PD cycles (20 with DAC writes) all clean.

Not changed, open: PD is serviced only from loop(), so the long blocking operations (panel presence scan about 2.4 s, fingerprint step up to 3.4 s, calibration 200 ms) leave a source message unanswered; no automated tests of the PD state machine; one charger only.

### Restart cause: evidence so far (2026-12-15 evening)

- Michael's meter, USB-C power, 20 panels: 5.182 V with all panels lit, 5.136 V dark (probe point to be confirmed). The voltage is higher under load, so the charger raises its output with load (cable-drop compensation).
- Soak log: all 11 restarts fall in an all-on trial (which ends by switching the panels off) or in the trial straight after one. `load_steps.py` (3 s all-on, 1 s dark): first restart after 11 steps, in the "off" phase, reset cause 0x1 again.
- So the restarts happen when a large load is removed, not when it is applied. Working explanation, not yet measured: with the load gone, the cable drop disappears while the charger is still at its raised output, the input overshoots, and the overvoltage lockout (U110, off at 5.40 V) switches the eFuse off. Steady margin is only about 0.22 V (5.18 V against 5.40 V).
- Design point if confirmed: USB allows VBUS up to 5.5 V at 5 V nominal, so a 5.40 V lockout is inside the range a compliant charger may deliver.
- To confirm: peak of the input (barrel jack center pin) at the moment the panels go dark, by scope or meter max capture; expect above 5.4 V at a restart.

### Restart cause: CONFIRMED, overvoltage lockout on load release (AD3 capture, 2026-12-15 22:48)

AD3 scope: 1+ on the barrel jack center pin (input, before the eFuse), 2+ on `+5V`, triggered on `+5V` falling through 4.3 V, 500 kS/s (`ad3_rail_capture.py`). `load_steps.py` (3 s all-on, 1 s dark): 24 restarts in 149 steps over 20 minutes, every one in the dark phase, each a power-on reset. Five trips captured, all alike (`logs/ad3_trip_20261215_224755_*.npz`, plot `logs/ad3_trip_overvoltage.png`):

| Time relative to the `+5V` drop | Input | `+5V` |
|---|---|---|
| panels lit (-30 to -3 ms) | 5.16 to 5.20 V | 5.12 to 5.16 V |
| -2.8 ms: panels go dark (about 2.4 A removed) | starts to rise | follows |
| -2.0 ms | 5.41 V | 5.40 V |
| -1.4 ms | **5.55 V (peak)** | falling: eFuse off |
| +5 ms | 5.49 V | 2.2 V |
| +30 ms | 5.32 V | 0.96 V |

- The input rises 0.37 V in about 1 ms when the load is removed, crosses the overvoltage lockout (U110 TLV6710, 0.4 V x (150k + 12k)/12k = 5.40 V), and the eFuse switches `+5V` off. The Teensy and the panels lose power; the eFuse turns on again when the input falls below 5.33 V.
- It is not a short spike: unloaded, the charger stays near 5.5 V and decays slowly (5.32 V after 30 ms). The charger raises its output with load and backs off slowly.
- 0.37 V for 2.4 A is an effective source resistance of about 0.15 ohm (cable plus the charger's compensation).
- USB allows up to 5.5 V on a 5 V supply; this charger reached 5.55 V at the board for a moment.
- Not every load release trips (24 of 149); the first 21 minutes of the soak had none, so the charger's level drifts with temperature.

Options (decision for Michael, Will, Frank):
1. Raise the lockout: R225 12k to 11k gives 5.85 V (11.3k: 5.71 V; R223 150k to 165k: 5.90 V). Check first what the parts on `+5V` tolerate (Teensy VIN, panel parts, U82).
2. A charger without load compensation, or the barrel supply. Not a fix for the board.
3. Firmware cannot fix it in general (any bright-to-dark frame is a load release); a ramp on ALL_OFF would only cover that one case.

### Second charger (2026-12-15 23:00)

Second charger on USB-C (make to be noted by Michael; it offers the same four objects: 5 V 5 A, 9 V 3 A, 12 V 2.25 A, 15 V 1.8 A, but times its messages differently, so a different unit or model).

| Check | Result |
|---|---|
| PD at boot | pass: capabilities 47 ms after PD start, contract 5 V / 5 A at 168 ms, 3 messages, 0 hard resets, 0 I2C errors. Second charger with a clean negotiation |
| Input, panels dark / lit | 5.17 V / 5.22 V (first charger: 5.12 to 5.14 V / 5.16 to 5.20 V) |
| Load release (3 s all-on, 1 s dark) | **trips on every release**: restart at each of the first load releases; three captured, input peak 5.59, 5.61, 5.59 V about 1.4 ms before `+5V` falls (first charger: 5.55 V, 24 trips in 149 releases). Files `logs/ad3_trip_20261215_2303*.npz` |

So the overvoltage trip is not peculiar to one charger; the second one is worse. A lockout raised to 5.71 V (R225 11.3k) would leave only 0.1 V above the highest peak seen; 5.85 V (11k) leaves about 0.25 V.

Chargers (Michael, 2026-12-15): first = RasTech generic version of the Raspberry Pi 27 W USB-C supply; second = the official Raspberry Pi 27 W USB-C supply. Both are the same class: nominal 5.1 V / 5 A (advertised as a 5 V, 5 A object), built to run a little above 5 V. A different make of charger has not been tried; most other USB-C PD chargers offer only 3 A at 5 V.

### Partial load to off (2026-12-15 23:30, RasTech charger, 20 panels, PD contract 5 V / 5 A)

All 20 panels at one gray level (streamed frame, duty 255) for 3 s, then ALL_OFF for 1 s. AD3 recording both rails at 20 kS/s (`ad3_rail_record.py`, `logs/ad3_rec_level*_15cycles.npz`). "Load" = lit current as a share of full white (2.33 A above the 0.95 A dark level, IMON nominal).

| Gray level | Load | Current lit (nominal) | Step removed | Cycles | Lockouts | Input peak at release |
|---|---|---|---|---|---|---|
| 6 | 41 % | 1.91 A | 0.96 A | 15 | 0 | 5.26 V |
| 8 | 54 % | 2.21 A | 1.26 A | 50 + 15 | 0 | 5.30 V |
| 10 | 68 % | 2.55 A | 1.60 A | 15 | 0 | 5.34 V |
| 12 | 82 % | 2.83 A | 1.88 A | 15 | 0 | 5.37 V |
| 15 (ALL_ON) | 100 % | 3.28 A | 2.33 A | 149 | 24 | 5.55 V after the trip (the trip also removes the dark load); about 5.42 V expected without it |

- The peak follows the size of the current step: about 5.15 V + 0.115 V per ampere removed. The lockout is at 5.40 V, which corresponds to a step of about 2.2 A on this charger.
- The recorder's summary line reports one "trip" per file; that is an artifact at the first sample (filter edge), not a restart. The controller log shows 0 restarts in all four sets.
- The official Raspberry Pi supply sits about 0.05 V higher, so its limit would be a step of about 1.7 A.
- These are amperes, not percent: a 40-panel arena at 40 % removes about 1.9 A, the same as 20 panels at 82 %.

### Single-LED hold current (2026-12-15 23:35, RasTech charger, PD contract 5 V / 5 A)

Panel firmware from the panel session (not released): `bankon-v05-led.bin` (CRC32 0xA37172D6), which adds HOLD_SINGLE_LED (0x04) and the stored bank windows (0x05 / 0x06). Tools: `panel_led.py` (inventory, upload, program, verify, diag), `single_led.py` (get, hold, measure).

| Step | Result |
|---|---|
| Which image the panels ran | panels 1 to 10 `bankon-v05-tail` (0x099BAC8C), panels 11 to 20 `bankon-v04-tail` (0xF443FA11); found by storing the v0.5 tail image as SD reference and running verify (0xC9) on panels 1 and 11. All 20 share the 64 KiB prefix fingerprint 0x43C27A9D |
| Upload to `/firmware/panel.bin` (0xE0) | pass: host adds the 32-byte G6PANFW footer; file CRC returned by the controller matches. The card had no panel image before |
| Flash panel 1 over SPI ISP (0xC8) | pass, 4.9 s (stream 669 ms, verify 31 ms, commit 2002 ms, boot 2259 ms, 556 pages) |
| Verify panel 1 (0xC9) | pass: running flash CRC 0xA37172D6 |
| First boot after ISP | pass: diagnostics query (0xD6) answered; GET_BANK_WINDOWS: flags `09`, mode 1, windows 7700, 9900, 16100, 11300 ns, no stored record; reply aligned (0-bit shift) |
| Hold one LED, read IMON | **pass: every LED gives a clear step** of 24 to 34 mA on a dark level of 886 mA |

Method: display stopped (ALL_OFF), `PANEL_RAW_CMD` 0xD7 sends `[hdr] 04 row col 19` (250 ms hold) to panel 1; IMON window average over 0.17 s of the hold, minus the mean of 0.15 s dark windows before and after. Pixel rows 0 to 3, all 20 columns, each LED twice (160 holds). File `logs/single_led_20261215_233532.csv`.

| Pixel row, column parity | LEDs | Mean | SD across LEDs | Range |
|---|---|---|---|---|
| even row, even col | 20 | 27.2 mA | 0.33 | 26.4 to 28.2 |
| even row, odd col | 20 | 25.4 mA | 0.76 | 23.7 to 26.5 |
| odd row, even col | 20 | 33.7 mA | 0.41 | 32.5 to 34.4 |
| odd row, odd col | 20 | 24.6 mA | 0.35 | 23.9 to 25.2 |

- The four positions of the 2 x 2 color cell separate cleanly; which position is which color was not checked here (nobody was asked to look).
- Repeatability: the second pass differs from the first by 0.47 mA SD (largest 1.2 mA), so one reading is good to about 0.33 mA; the spread inside the "even row, odd col" group (0.76 mA) is real LED-to-LED difference.
- The values are input current at 5 V from IMON at the nominal 0.492 V/A (not calibrated); absolute values carry that error, ratios do not.
- After the 160 holds panel 1 answers the diagnostics query and still reports flags `09`.

State left on the bench:
- Panel 1 runs `bankon-v05-led`; panels 2 to 20 are unchanged. To put panel 1 back: `panel_led.py <port> upload <notes>/panel-temp-query-images/bankon-v05-tail.bin`, then `program 1`.
- `/firmware/panel.bin` on the SD card is `bankon-v05-led`, so an inventory scan now reports panels 2 to 20 as "differs".
- The arena runs `teensy41-10-10-async-pd-boot` with `-DBENCH_PANEL_RAW` added: `PANEL_RAW_CMD` 0xD7 (`[n D7 panel read_len msg...]`, sends the given bytes to one panel, optionally clocks a reply; provisional opcode, bench only, compiled out without the flag). Code in `src/IspController.*`, `src/CommandProcessor.cpp`, `src/commands.h`. Not reviewed, not committed.

Not tested: HOLD seen by eye; panels on the v0.4 table (11 to 20); a stored bank-window record (0x05) and a power cycle after it; streaming at 400 Hz with the `-led` image on panel 1.

### Note (2026-12-16): bench state changed by the soak session

As reported by the soak session (worktree `adoring-haslett-7743dc`, branch `claude/adoring-haslett-7743dc`; not checked from this session): the arena now carries that session's build (firmware LED scan, IMON on ADC2), all 20 panels carry the `-led` images, and night 1 (01:12 to 07:00, 2,876 trials, 400 frames/s one-shot with a 2.4 A cap, USB-C PD) ended with 0 restarts and the input between 4.975 and 5.275 V. Results: `bench-10-10-v2/overnight-soak-plan.md` and `bench-10-10-v2/firmware-led-scan-plan.md` in that worktree. The "State left on the bench" list above is superseded. The planned fast-mode pass over panel 1 from this session was not run; that session's four full scans of all 8,000 LEDs cover it.

## Note (2026-12-19): firmware prepared as a pull request

Branch `feat/10-10-v2-power-input`, off main f26c0b6. Differences from the builds the measurements above were made with:

- **Opcodes:** power input is now set 0x9A / get 0x9B (was get 0x98 / set 0x99): set even / get odd as the rest of the 0x90 block, and on unused numbers, so a script with the old numbers gets "unknown command" and cannot start PD by reading registers. The scripts in this folder that are in the branch (`power_input.py`, `single_led.py`) use the new numbers; older copies and the soak scripts do not.
- **Build flag:** the power-input module and the Qwiic jack need `-DARENA_10_10_V2`. Environments: `teensy41-10-10-v2-async-performance` (PD on a host command only) and the bench build `teensy41-10-10-async-pd-boot`.
- **Changes after review:** a second PD start in a session is refused, a hard reset drops the cached source objects, an expired IMON window is cleared, a failed ADC read is no longer counted as a sample, the LED scan stops for stream and bulk commands, marks an LED whose lit window ran past the hold (-32768), and asks the panel with the same exchange as GET_PANEL_BANK_WINDOWS (0xDC).
- **Not on hardware yet:** this branch has been built for all variants but not flashed. Nothing above was re-measured with it.
