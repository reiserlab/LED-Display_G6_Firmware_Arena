# Overnight firmware test, 2026-12-30: results

Branch `claude/fw-modes-range-54bd3d`, arena 10-10 v2 (Teensy 20852340), 20 panels, Analog Out
on a tee to both analog inputs, no instrument. Plan: `debug/overnight-test-plan-2026-12-30.md`.
Logs: `bench-10-10-v2/logs/overnight-2026-12-30/` and `bench-10-10-v2/logs/`.

This file is written as the night goes on; the summary at the top is filled in at the end.

## Log

| Time | Firmware on the board | What | Result |
|---|---|---|---|
| 01:05 | `84ddb2f` → `ca55d94` (bench build) | flash, read back, `sampler_bench.py` | all pass; difference of the inputs SD 0.86 counts lit, 0.93 stopped |
| 01:07 | `ca55d94` | SD card: 20 files, all test files of earlier sessions; all downloaded to `sd-backup/` with checksums | done |
| 01:08 | `ca55d94` | hardware test files one by one, run 1 (44 files) | 24 passed, 20 with failures: my test pattern was an old-format file (trials refused, by design). **The card was formatted by `test_sd_files.py`**, which I had not put on the leave-out list (my mistake; the backup is complete) |
| 01:16 | `ca55d94` | run 2 (47 files, SD tests included, pattern converted to range 5) | 39 files pass. Failing: 11 tests that need Ethernet (no link), 1 debug-text test (not a debug build), 1 geometry constant for another board, 1 telemetry marker position (test bound), 1 sampler-misses check (see findings) |
| 01:24 | `ca55d94` | opcode sweep: 209 commands | all answered; every setter without its argument refused with a text; reads with extra bytes answered; median answer 0.1 ms, slowest 13 ms (Qwiic scan) |
| 01:24 | `ca55d94` | new tests for the trial end | 3 fail: **bug confirmed** (finding 1) |
| 01:26 | `ca55d94` | soak, 4 min, 77 trials | caught finding 1 (all-on after a stopped timed trial went dark) |
| 01:30 | fix 1 (uncommitted build) | trial duration tests | 7 of 7 pass |
| 01:31 | fix 1 | soak, 30 min, seed 21 | **pass**: 575 trials (203 open loop, 156 closed loop, 59 show frame, 65 stream, 60 all-on, 32 mode changes), no failed check, no lost tick, 12.8 million panel replies matched, none wrong |
| 01:40 | (no port) | review of the working tree (Codex, pass 1): the firmware fix is sound, the night tools needed guards | fixed: the suite runner refuses SD-formatting files without `--sd` however they are named and leaves out the reset + all-on test; the calibration tool refuses to write over a real calibration; the soak knows the closed-loop deadband and counts panel replies that did not come; 8 more offline tests (185 pass) |

| 01:44 to 01:58 | (no port) | Codex passes 2 and 3 | the fix is sound; the per-trial range must end with the trial too (done, `endTrial()`); `0x70` inside a running trial defined as part of it; more guards in the tools; my reading of the sampler's `missed` counter corrected |
| 02:02 | fix 3 (uncommitted build) | 6 changed test files through the runner | all pass: trial tests 12 of 12, firmware version 9, serial 8 (1 skipped: not a debug build), telemetry 12 (1 skipped: reset test is opt-in), sampler 12, health 14 |
| 02:04 | fix 3 | old-file range tests (`test_trial_range.py`, 2) | pass |
| 02:04 | `ca55d94` (flashed back for this check) | the new tests on the firmware without the fix | 7 fail, as they must (6 trial-end, 1 range); then fix 3 flashed back |
| 02:07 | | commits `299ba18` (firmware fix and tests), `21910cf` (test and document corrections), `6e770b6` (bench tools) | 192 offline tests pass, both builds compile |
| 02:07 | `68d20be` ↔ `6e770b6`, four flashes | keep-and-mark of the Analog In 2 calibration (`cal_keep_mark.py`, log `keep-mark-6e770b6.txt`) | **all checks pass**: a calibration made on the old firmware is in force and marked on the new one (flags bit 6), through a deadband change, a reset and a new calibration of Analog In 1; a new calibration of Analog In 2 removes the mark; clearing Analog In 2 removes it and a reset keeps it removed. With the old points in force Analog In 2 reads 5.6 to 6.9 mV above Analog In 1 on the tee; after its own calibration 1.7 mV. One run ended early on a reply that did not come within 1 s (finding 7). The test calibration is cleared. |
| 02:09 | `6e770b6` | 12,000 timed analog reads (`slow_reply_repro.py`), then reply times after a reset (`after_reset_latency.py`) | reads: slowest 1.9 ms. After a reset: one reply of 1.26 s at 9.5 s uptime, replies of about 50 ms at 5.6 to 6.3 s and 10.8 to 11.6 s, fast from 11.6 s on |
| 02:11 to 02:28 | `6e770b6` | command, timing and noise run (`timing-run.sh`): opcode sweep, sampler, metronome 3 x 60 s, 40 open-loop trials, noise against USB traffic, pattern for 600 s | opcode sweep, sampler, metronome, noise and the 600 s run pass (240,011 frames, 400.00 per second, no late pair, no skipped frame start, no lost tick, 600,027 samples and none held). **The 40 open-loop trials fail**: every trial has one 5 ms frame interval and 99 frames in 250 ms (finding 8) |
| 02:30 to 02:52 | probe builds (`-DSLIP_PROBE`, not committed; the patch is `slip-probe.patch` in the log folder) | where the main loop's time goes while a pattern plays: state records with the time of each step | 16-level pattern, 40 positions: SD read 462 us, parity stamp for the display mode 331 us, parity stamp for the per-trial range 344 us, hand-over to the send 382 us (363 us of it the panels' expected reply check bytes). 1.52 ms in one pass; the playback clock leaves 1.25 ms. Main loop 80 % busy, longest pass 1.9 ms |
| 02:52 | fix 8 (uncommitted build) | the four probe variants (with and without a per-trial range, with and without a counter clear), 3 trials each | all 100 frames at 2500 us. Main loop 43 % busy, longest pass 1.0 ms |
| 02:54 to 03:11 | fix 8 | the command, timing and noise run again (`timing-run.sh fix8`) | **all pass**. 40 open-loop trials: every whole trial has 100 frames, all 3279 frame intervals are 2500 us. Metronome, 3 x 60 s: 24,004 frames each, no late pair, no skipped frame start, 480,000 conversions and none missed. 600 s pattern: 240,002 frames, no lost tick, 600,007 samples and none held. Noise: the difference of the two inputs 0.72 counts (3.5 mV) quiet and under USB polling; each input alone 1.4 to 1.6 counts in this run, 0.9 to 1.2 in the run before (the same on both inputs, so it comes from the source, not the converters) |
| 03:02 | (no port) | Codex review of the fix, two passes | the firmware change is sound in both; asked for the parity test up to the panel firmware page size and a line on who owns the buffer (both done). The review of my change to `cal_keep_mark.py` found more to do there than tonight allows: not committed, kept as a patch (follow-ups) |

## Findings

1. **A stopped timed trial left its end time armed** (firmware bug, also on main). A trial with a
   duration that was stopped early (Stop, all-off) or replaced by all-on, a streamed frame or a
   PSRAM frame took the display that followed dark when its own end time passed. The per-trial
   range outlived a replaced trial in the same way (found by the Codex review). Fixed in
   `299ba18`: `endTrial()` drops both on every display entry that is not the trial; `0x70` while
   a trial runs is part of that trial. Tests: `tests/test_gh4_trial_params_gain_duration.py`
   (12), `tests/test_trial_range.py`; they fail on the firmware without the fix.
2. **A panel fingerprint sweep costs analog samples** (by design; test and document corrected).
   On the metronome builds no conversion is started while a blocking panel exchange holds the
   bus (`src/Metronome.cpp`, `busBusy`), so a millisecond that falls inside one has no sample.
   Three sweeps of 20 panels: 141 ms without a sample, about 2.4 ms per panel. The display is
   stopped during a sweep, so no trial is affected, but a host that logs the analog inputs
   through a panel scan sees held values there. The same shows after every start: about 195 in
   the first 12 s. The test said "expect 0" (true for the blocking builds); it now bounds the
   loss and requires that it ends with the sweep. `docs/analog-in-sampling.md` says what
   `missed` means on these builds.
3. Not bugs, found by the sweep: a display command that is refused shows the error glyph (by
   design); `0xC3` without an argument means "on" (by design, documented in the handler).
4. The nominal (uncalibrated) scale reads 300 mV high at 4.5 V, not 100 to 150 mV as at 0 to
   2.5 V. No change needed; the calibration removes it.
5. **My two runs of the whole test suite (01:08, 01:16) lit the panels at full brightness
   several times**, against my own limit for the night ("all-on only at range 4 or dimmer").
   The suite sends all-on with no range in about 20 places; that is the range in the
   controller's memory, and after a start it is 0, full brightness. `test_panel_inventory.py`
   resets the controller, and the files after it (`test_panel_reply.py`, `test_panel_tail.py`
   and others) then light all 20 panels at range 0 for seconds at a time;
   `test_stream_trigger.py` streams a white frame at range 0 and `test_trial_range.py` runs
   trials at range 0. This is what the suite always does, but I had not read it for that
   before I started it. The board came through (no restart except the tests' own resets). After
   that I ran only named files that I had read. The runner now takes an explicit file list
   and has a `--full-brightness` gate. The default itself (`all_on_range_default = 0`) is a
   decision for Michael.
6. **The SD format at 01:08 took everything on the card, not only the patterns.** The backup
   holds the 20 pattern files the controller listed. If the card held anything else (a panel
   firmware image under `/firmware`, an archive), it is gone and I cannot tell: the listing
   command shows patterns only.
7. **In the first 12 s after a start a command can wait more than a second** (by design, worth
   a line in the host contract). The panel scan runs 3.5 s after a start and once more 4 s
   later when panels are absent; a panel position that does not answer costs 50 ms, with the
   main loop blocked. This bench is set to 4 active rows with 2 rows of panels fitted, so 20
   positions are absent: one reply took 1.26 s (9.5 s after the start), and the fingerprint
   steps make replies of about 50 ms. From 11.6 s on every reply is fast (1389 reads, none over
   20 ms). A host with a 1 s timeout that talks to a controller right after its start can see
   one missing reply; the inventory page's "boot scan pending" flag (feature bit 12) says when
   it is over. With the active rows set to what is fitted there is no absent position and no
   long step. I left the setting as I found it.
8. **With 40 panel positions a 16-level pattern at 400 frames/s lost one frame at the start of
   every trial** (performance bug, in the firmware since 9d50f23 of 2026-12-11 for the first
   part; found by `open_loop_trial.py`). One frame went out twice (a 5 ms interval), the
   pattern ran one frame behind from there, and a 250 ms trial showed 99 frames, not 100. With
   a per-trial range it was the second frame; without one it was the first wrap of the pattern,
   where the SD read is longer (843 us against 465 us). The runs of 2026-12-21 had 2 active
   rows (20 positions, half the bytes) and passed.
   Cause: the time the main loop needs for one frame. The playback clock asks for the next
   frame half a refresh period (1.25 ms) before the frame boundary it is due at. For a 16-level
   frame of 40 panels (203 bytes a panel, 8120 bytes) the main loop needed 1.52 ms:
   - 462 us SD read (with the frame's CRC-16);
   - 331 us and 344 us for the header parity of every block, once after the display mode is
     set and once after the per-trial range: a bit count per byte, 25 processor cycles a byte;
   - 382 us to hand the frame to the send, 363 us of it the check bytes for the panel reply
     check, computed from the staging buffer. That buffer is in the DMAMEM area, which 9d50f23
     took out of the data cache (the USB stale-read fix): a byte loop there is 5 times slower.
     The same 382 us was spent once more per frame period, when the main loop hands the
     unchanged frame over again.
   Fix (this commit): the parity folds the bytes with XOR, four at a time, and counts the bits
   once (the same bit, tested against a bit-by-bit count for every length up to 300 bytes);
   the check bytes are computed from the caller's buffer, which holds the same bytes in cached
   memory. Now: 26 us and 29 us for the two stamps, 99 us for the hand-over, 0.62 ms for the
   pass (1.0 ms at the wrap). Main loop load with this pattern 43 % (was 80 %).
   What is left: at the wrap of the pattern the frame is ready about 250 us before its
   boundary, with this SD card and the largest frame the build can send. A slower card or a
   fragmented file can send a frame twice there again, and no counter shows it (the frame
   records do: one interval of two refresh periods). Two ways to get more room, neither done:
   let the open-loop clock ask for the frame earlier than half a period before the boundary, or
   stamp the parity once for both patches.
