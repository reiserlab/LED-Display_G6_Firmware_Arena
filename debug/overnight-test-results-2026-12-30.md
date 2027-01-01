# Overnight firmware test, 2026-12-30: results

Branch `claude/fw-modes-range-54bd3d`, arena 10-10 v2 (Teensy 20852340), 20 panels, Analog Out
on a tee to both analog inputs, no instrument. Plan: `debug/overnight-test-plan-2026-12-30.md`.
Logs: `bench-10-10-v2/logs/overnight-2026-12-30/` and `bench-10-10-v2/logs/`.

## Summary

Three firmware bugs were found and fixed in the night, each with tests, a Codex review and a
bench check. Commits on the branch (not pushed): `299ba18`, `21910cf`, `6e770b6`, `5a79b9f`,
`2a746e7`.

| Finding | What | Fixed in |
|---|---|---|
| 1 | A timed trial that was stopped early left its end time armed: the next display went dark when it passed (also on `main`) | `299ba18` |
| 8 | 40 panel positions, 16-level pattern, 400 frames/s: one frame of every trial went out twice and the trial lost a frame | `5a79b9f` |
| 9 | The same pattern played backward: frames one refresh period (2.5 ms) late | `2a746e7` |

What the firmware does on this bench after the fixes (10-10 v2, 20 panels, 4 active rows):

The numbers are for commit `2a746e7`, measured on both of its builds as committed: the bench
build (`teensy41-10-10-async-pd-boot`, runs of 05:42 and 07:49) and the production v2 build
(`teensy41-10-10-v2-async-performance`, runs of 06:45 to 07:39). The runs of 05:13 to 05:34
were on builds of the working tree before the commit (`fix9`, `fix9c`; their build record
reads `5a79b9fd`) and gave the same; they are in the log and not counted here.

- Commands: every command of the opcode sweep is answered (about 210 commands to 73 opcodes;
  18 opcodes are left out on purpose: SD format and file writes, panel programming, reset,
  the USB-C supply); every setter without its argument is refused with a text. The six hardware test files that cover trials, version, serial, telemetry, the
  analog sampler and health pass on both builds (68 tests, 2 of them skipped by design).
- Frame timing: every frame interval of 160 timed trials at 400 frames/s (40 forward and 40
  backward on each build, 13,163 intervals inside a trial) is 2500 us (2499 in two trials of
  one run). From the last frame of a trial to the first of the trial that replaces it: 2500
  to 3500 us. 600 s of pattern on each build:
  240,000 refresh frames sent each time, no late pair, no skipped frame start (this long
  run counts what was sent and reads the frame position four times a second; that every
  pattern frame came on time is what the timed trials show). Longest tick interrupt: 4 us.
- Analog inputs: 480,000 conversions a minute, none missed in any timing run; no sample held
  while a pattern plays. Noise, five runs of 12 rounds (three of them on earlier
  builds): the difference of the two inputs 0.59 to 0.74 counts (2.9 to 3.6 mV) standard
  deviation, the same with and without USB traffic; a single input 0.9 to 1.8 counts (4.5 to
  8.6 mV), changing from run to run and common to
  both inputs (the source on the tee, not the converter).
- Soaks of mixed short trials (open loop forward and backward, closed loop, show frame,
  stream, all-on, mode changes): 30 min on fix 1 (575 trials), 113 min on `5a79b9f` (641
  trials), 62 min on the bench build of `2a746e7` (361 trials), 35 min on its production
  build (201 trials); no failed check, every panel reply matched (53.9 million in the 113 min
  run, 29.7 and 16.7 million in the last two).
- One thing is not as clean as the rest (finding 10): while frames are streamed over USB, and
  now and then with other displays, single analog conversions are not started (about 1 in
  2000 at worst over a 10 min run). No 1 ms sample was without a conversion.

What went wrong on my side: the SD card was formatted by a test file at 01:08 (finding 6; the 20
pattern files were backed up before and are back on the card, anything else on the card is gone), two runs of the
whole suite lit the panels at full brightness (finding 5), and a temporary stack-depth probe
build did not answer commands at 05:40 (three tries; the committed build was flashed back; no measurement).

What this does not show: 40 real panels (20 here, 20 positions absent), Ethernet, a second
board, timing on an instrument (all times are the controller's own), absolute accuracy of the
analog inputs, a card that stalls, the stack depth. The list of open points is at the end.


State of the board at the end (08:10): the committed bench build `2a746e7`
(`teensy41-10-10-async-pd-boot`, build record `2a746e71`), restarted, display stopped, Standard mode, 400
frames/s, 4 active rows (stored, as found), both analog inputs not calibrated (as found). SD
card: the 20 pattern files of 01:07 under their old names and numbers, each downloaded again
and compared (`sd-restore.txt`, `sd-restore-2.txt`), and one file more, number 21, `zz_overnight_range5.pat`: the
night's test pattern (20 frames, 16 levels, 4 rows, range 5). Of the 20 old files, 11 are for 4
rows and hold the old duty byte (this firmware plays them only with a per-trial range; the
bench tools pass them over), and 9 are for 2 rows, which this controller, set to 4 active
rows, does not play. The bench tools need the new file.

## Log

| Time | Firmware on the board | What | Result |
|---|---|---|---|
| 01:05 | `84ddb2f` → `ca55d94` (bench build) | flash, read back, `sampler_bench.py` | all pass; difference of the inputs SD 0.86 counts lit, 0.93 stopped |
| 01:07 | `ca55d94` | SD card: 20 files, all test files of earlier sessions; all downloaded to `sd-backup/` with checksums | done |
| 01:08 | `ca55d94` | hardware test files one by one, run 1 (44 files) | 24 passed, 20 with failures: my test pattern was an old-format file (trials refused, by design). **The card was formatted by `test_sd_files.py`**, which I had not put on the leave-out list (my mistake; the backup is complete) |
| 01:16 | `ca55d94` | run 2 (47 files, SD tests included, pattern converted to range 5) | 39 files pass. Failing: 11 tests that need Ethernet (no link; added later: the network start is commented out in this firmware, so a link would not have helped), 1 debug-text test (not a debug build), 1 geometry constant for another board, 1 telemetry marker position (test bound), 1 sampler-misses check (see findings) |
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
| 03:12 | `5a79b9f` (committed bench build, flashed; build record `5a79b9fd`) | commit of the frame fix; six hardware test files through the runner (`suite4/`): trial tests, firmware version, serial, telemetry, analog sampler, health | all pass (12, 9, 8 with 1 skipped, 12 with 1 skipped, 12, 14) |
| 03:14 to 05:06 | `5a79b9f` (bench build) | soak, 113 min, seed 31, 40 % long runs (`soak-5a79b9f-bench.txt`) | **pass**: 641 trials (206 open loop, 156 closed loop, 73 show frame, 76 stream, 86 all-on, 44 mode changes), no failed check, pattern movement checked in all 362 pattern trials, 53.9 million panel replies matched, none wrong |
| 05:07 | `5a79b9f` | frame intervals of a pattern played backward and at other rates (`wrap_gap_probe.py`, log `backward-5a79b9f.txt`) | **fails** (finding 9): at -400 frames/s one frame of every trial is 2.5 ms late and the trial has 399 frames; at -200 frames/s every fourth frame is 2.5 ms late. Forward, 800 frames at 400 frames/s: all 2500 us |
| 05:12 | fix 9 (uncommitted build: the next frame is read ahead of time) | the same checks (`backward-fix9.txt`) | -400, -200 and 400 frames/s: every interval exact, every frame there (400 of 400, 200 of 200, 800 of 800). 133, 37 and -399 frames/s: only the long interval a rate that does not divide 400 must have (one in 133 frames at 133 frames/s) |
| 05:13 to 05:30 | fix 9 | the command, timing and noise run (`timing-run.sh fix9`), now with 40 backward trials | **all pass**. 40 trials forward and 40 backward: all 100 frames, every interval 2500 us. Metronome 3 x 60 s: all limits met, no late pair, tick interrupt 4 us at most. Pattern for 600 s: 240,004 frames, 400.00 per second, none late, 600,010 samples none held, longest card read 1210 us |
| 05:16 to 05:33 | (no port) | Codex review of the read-ahead, three passes | pass 1: the copy read ahead could have reached a `0x70` after Stop (blocking); fixed: only the playback's own step takes it. Pass 2 and 3: no blocking finding in the firmware; the checks were too weak in two places (fixed: the read-ahead is checked per trial, a failed read fails the run, the hardware test tells the builds apart and lets a playback use the copy), a failed read ahead now leaves a record. Not done: listed under "Open" below |
| 05:34 | fix 9c (the reviewed build, uncommitted) | 40 trials forward, 40 backward (`open-loop-fix9c.txt`, `open-loop-back-fix9c.txt`); six hardware test files (`suite5/`) | **all pass**: every interval 2500 us; 3287 of 3287 and 3288 of 3288 frames after a trial's first were read ahead; trial tests 12, firmware version 9, serial 8 (1 skipped), telemetry 12 (1 skipped), sampler 12, health 15 (with the new read-ahead test) |
| 05:37 | `2a746e7` | commit of the read-ahead; both builds compile; 194 offline tests pass | |
| 05:38 to 05:42 | a temporary build of mine (stack-depth probe, never committed) | flashed three times to measure how deep the stack goes | **the probe build did not answer commands** (my fill of the free memory under the stack broke the start, cause not found). `2a746e7` flashed back each time and read back (build record `2a746e71`, health normal). No measurement; the probe is deleted |
| 05:42 to 06:44 | `2a746e7` (committed bench build) | soak, 62 min, seed 41, 40 % long runs (`soak-2a746e7-bench.txt`) | **pass**: 361 trials (117 open loop, 102 closed loop, 27 show frame, 48 stream, 40 all-on, 27 mode changes), no failed check, pattern movement checked in 218 of 219 pattern trials, 29.7 million panel replies matched, none wrong |
| 06:45 | `2a746e7` production v2 build (`teensy41-10-10-v2-async-performance`, flashed; build record `2a746e71`) | the command, timing and noise run (`timing-run.sh 2a746e7-v2perf`) | **all pass**. Opcode sweep: `0xDA` is not in this build (error glyph, stopped, by design), all else as on the bench build. 40 trials forward and 40 backward: every interval 2500 us (3289 and 3287), every frame after a trial's first read ahead. Metronome 3 x 60 s: all limits met, 24,003 to 24,004 frames, no late pair, tick interrupt 4 us at most. Pattern for 600 s: 240,000 frames, 400.00 per second, none late, 600,000 samples none held, longest card read 1209 us, no card error. Noise: difference of the inputs 0.71 to 0.74 counts, a single input 1.40 to 1.65 counts |
| 07:02 | `2a746e7` production v2 build | six hardware test files through the runner (`suite6/`) | all pass: trial tests 12, firmware version 9, serial 8 (1 skipped), telemetry 12 (1 skipped), sampler 12, health 15 |
| 07:04 to 07:38 | `2a746e7` production v2 build | soak, 35 min, seed 53, 40 % long runs (`soak-2a746e7-v2perf.txt`) | **pass**: 201 trials (59 open loop, 52 closed loop, 37 show frame, 16 stream, 27 all-on, 10 mode changes), no failed check, pattern movement checked in all 111 pattern trials, 16.7 million panel replies matched, none wrong |
| 07:39 | `2a746e7` production v2 build | when are conversions skipped (`conv_skip_probe.py`, log `conv-skip-probe-2a746e7-v2perf.txt`): all-on, four phases of 30 s with different command traffic | no skipped conversion in any phase, 30 s each (finding 10: the same traffic can run without a skip; too short to rule a command out) |
| 07:42 | `2a746e7` (committed bench build, flashed back; build record `2a746e71`) | end state: SD card (first version of `bench-10-10-v2/sd_restore.py`: 11 files of the night deleted, 20 files of the backup written, all 20 downloaded and compared with the index), the range-5 test pattern added as file 21, calibration read (`final-snapshot.txt`) | 20 of 20 files match; both inputs not calibrated; display stopped |
| 07:45 to 08:05 | (no port) | Codex review of this file, the sampling document line and the night's scripts | asked for: the summary to say which build each number is from (done, and the runs repeated on the committed bench build, next row); the restore tool to refuse an index that is not whole and to delete last and only when told (done, moved to `bench-10-10-v2/sd_restore.py` with a backup action and 12 offline tests); the keep-and-mark runner to read the calibration before its first flash (done); exit status and telemetry checks in the probes (done); finding 10 to say what is measured and what is read from the code (done). `overnight_suite.py`: its timeout path could end with a permission error on macOS (fixed; it showed as one test failing now and then) |
| 07:49 to 08:06 | `2a746e7` (committed bench build) | the command, timing and noise run (`timing-run.sh 2a746e7-bench`) | **all pass**. 40 trials forward and 40 backward: 3290 and 3297 intervals, all 2500 us (2499 in two trials); every frame after a trial's first read ahead. Metronome 3 x 60 s: all limits met, no conversion skipped. Pattern for 600 s: 240,000 frames, none late, 600,002 samples none held, no conversion skipped, longest card read 1225 us. Noise: difference of the inputs 0.66 to 0.67 counts, a single input 1.5 to 1.8 counts |
| 08:06 | `2a746e7` (committed bench build) | Qwiic light sensor (AS7343) read through the I2C bridge (`scripts/qwiic_read.py`, log `qwiic-read-final.txt`): display stopped, then all-on at range 4 | the sensor answers at 6 reads a second; visible channel 2.4 counts dark, 164 lit. The firmware has the bridge only (`0xB0`, `0xB1`): it does not read a sensor by itself |
| 08:07 | `2a746e7` (committed bench build) | six hardware test files through the runner (`suite7/`) | all pass: trial tests 12, firmware version 9, serial 8 (1 skipped), telemetry 12 (1 skipped), sampler 12, health 15 |
| 08:08 | `2a746e7` (committed bench build) | SD card again, with the tool as committed (`sd-restore-2.txt`): the 4 files the test run left deleted, the 20 of the backup compared; then a restart, so that no pattern file is open, and the end state read (`final-snapshot.txt`) | 20 of 20 files match, file 21 kept; both inputs not calibrated; display stopped |
| 08:10 to 08:35 | (no port) | Codex review, second pass | the restore tool could still take an index that lost its last lines (fixed: end line with the count, the folder is compared with the index, names and sizes checked; `--keep` given twice kept only the last name, fixed); a card that lists no file gave an empty backup (now refused); the suite runner must not take a refused signal for an ended process group (fixed); the calibration scripts refuse a board with any calibration and a board that runs the old firmware; report wording corrected (which of the 20 old files play, the 2499 us intervals, trial hand-over times). 213 offline tests pass. Not reviewed again after these fixes. Left open by the review: the restore tool numbers files by the sorted list, so another client that changes the list meanwhile can make it address the wrong file (needs a firmware command that takes the name or the list generation) |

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
   Fix (`5a79b9f`): the parity folds the bytes with XOR, four at a time, and counts the bits
   once (the same bit, tested against a bit-by-bit count for every length up to 300 bytes);
   the check bytes are computed from the caller's buffer, which holds the same bytes in cached
   memory. Now: 26 us and 29 us for the two stamps, 99 us for the hand-over, 0.62 ms for the
   pass (1.0 ms at the wrap). Main loop load with this pattern 43 % (was 80 %).
   What was left after this fix: at the wrap of the pattern the frame was ready about 250 us
   before its boundary, and a pattern played backward did not fit: finding 9.
9. **A pattern played backward showed frames one refresh period late** (performance bug, same
   cause as finding 8; found at 05:07 with `wrap_gap_probe.py` at negative rates, which no
   earlier check of the night used at 400 frames/s with 40 positions). A frame that does not
   follow the last one read in the file costs the card 0.85 to 1.2 ms (three card commands, not
   one): that is the wrap of a pattern played forward and every frame of one played backward.
   With the 0.16 ms of patches and hand-over the longest of them did not fit the 1.25 ms. At
   -400 frames/s one frame per trial went out 2.5 ms late and the pattern ran one frame behind
   from there (399 frames in 1 s; the clock then sat 2.4 ms ahead of the boundary and nothing
   else was late). At -200 frames/s every fourth frame went out 2.5 ms late and the next one
   on time (intervals of 7.5 and 2.5 ms, not 5 and 5).
   Fix (fix 9): the main loop reads the frame that is due next ahead of time, into a buffer of
   its own (`readAhead`, `src/CommandProcessor.cpp`), in the passes after the frame before it
   was handed to the send. At the step of the playback clock `loadFrame()` copies it and does
   the patches, the frame-number output and the hand-over: about 0.2 ms, whatever the card
   needs. The read has the frame period less that: 2.3 ms at 400 frames/s. Only the next step
   of that playback takes the copy, and only for the frame asked for, the file it was read from
   (a count of the files opened) and an unchanged pattern list; every `loadFrame()`, Stop and
   every other display end it (the Codex review found that a `0x70` after Stop could otherwise
   have shown the copy of a file that was replaced in between; the copy can no longer reach a
   `0x70`, tested by read counts in
   `tests/test_health.py::test_frame_read_ahead_is_for_the_playback_step_only`. What a `0x70`
   reads after an upload replaced the open file is an older question, not tested: follow-up). After a read
   that failed the frame is read again at the step and the error shows as before. Cost: 8124
   bytes of RAM (47.7 KB left for the stack, 55.9 KB before; the stack depth is not measured),
   and a read that is never shown when a display stops after it.
   Three things change with it that a host can see, all small:
   - The frame-number output on Analog Out (and the Analog Out table) is written about 0.06 ms
     after the step of the playback clock. Before, it was written after the card read, 0.5 to
     1.2 ms after the step, the time changing with the read. At a frame rate that divides the
     refresh rate it now leads the frame's first pair on the wire by a fixed 1.2 ms (before:
     0.05 to 0.7 ms). At other rates the step moves against the frame boundaries, as it always
     did, and the lead goes through 0.2 to 2.7 ms. Not measured on the output itself: these
     are the controller's own times.
   - `sd_reads` (STATE kind 13, health) counts the reads ahead: it can be one higher than the
     frames shown.
   - FRAME records: flags bit 2 marks a frame that was read ahead; its `sd_load_us` is that
     earlier read and is not part of `req_age_us`.
   Not covered: a card that stalls for longer than a frame period (one frame of read-ahead
   does not absorb it; the playback steps over frames as before), fragmented files, other
   cards. A read ahead that fails leaves a STATE `sd_slow` record with the error flag, whatever
   it took (second Codex pass), since the step reads the frame again and may succeed.
10. **Single analog conversions are not started, now and then, while a display runs** (small;
   no documented limit is broken; cause read from the code, not measured). **Traced and
   changed the same day: see "Follow-up of the same day", point 4. The guess about USB below
   was wrong.** The counter is
   `conv_skipped` of `0x95`. The firmware counts there in three places
   (`src/Metronome.cpp`): the SPI bus is held by a blocking exchange, a pair is still on the
   wire at the next tick, or a pair ends with less than 26 us of the tick left
   (`kAdcBudgetUs`). With 20 pairs at 400 frames/s a pair ends about 35 us before the next
   tick (from the frame time of 2465 us), so the third case has a margin of about 10 us. All
   interrupts have one priority (on purpose), so my reading is that an interrupt which runs
   when the pair ends (USB) delays the start by that much. No instrument was on the board, so
   this is not shown. Measured:
   - Frames streamed over USB (`0x32`): 0.5 per second on the bench build, 1.0 on the
     production build, in every soak, before and after tonight's fixes.
   - Other displays on the bench build: none in 6500 s of the first long soak, 11 in one
     all-on trial of the second, none in the 600 s pattern run of 07:56.
   - Other displays on the production build: 181 in 2000 s of its soak, in stretches (two
     minutes of the 35 hold 103 of them); 207 in 60 s of all-on in the metronome run; 2331
     in the 600 s pattern run (1 in 2060 conversions); none in 120 s of all-on with four kinds
     of command traffic 50 min later. That short probe does not rule a command out; it shows
     that the same traffic can run for two minutes without a skip. What decides the
     stretches is not found; my guess is the USB interrupts drifting against the tick.
   - No conversion missed, no 1 ms sample held, in any run: a sample that loses a conversion
     is the mean of 6 (or 5) and not 7.
   Whether the two builds really differ I cannot say from one night: the margin is the same
   10 us in both. Not changed. Ways to make room, each to be measured: start the conversion
   with less than 26 us left if the conversion is shorter than that, or end the pair sooner.

## Follow-up of the same day (Michael's five points, 08:20 to 09:30)

Changes are in the commit after `ff16816`. Logs: `bench-10-10-v2/logs/overnight-2026-12-30/`
(`lead-probe-*`, `conv-skip-timeline-*`, `open-loop-*lead500*`, `wrap-gap-lead500*`,
`pattern-run-lead500*`, `soak-lead500-v2perf.txt`).

1. **Analog Out frame-number lead: 0.5 ms** (`playback_lead_us` in `src/constants.h`; it was
   half a refresh period, 1.25 ms). The playback step now starts 0.5 ms before its frame's
   first pair goes on the wire; the write of the converter comes about 0.05 ms into the step,
   so the output leads by about 0.45 ms (an estimate: no instrument was on the output).
   Measured (FRAME records, request age = step start to first pair):
   - bench build, one trial of 60 s: 23,999 frames, all on time, 476 to 497 us; 40 trials
     forward and 40 backward (`open_loop_trial.py`): every interval 2499 or 2500 us, every
     frame there; -400, -200, 133 and 200 frames/s (`wrap_gap_probe.py`): pass.
   - production v2 build, 60 trials of 1.5 s without the converter write: no late frame, 429
     to 498 us; 40 trials with the write in every step (`--ao`): no late frame, 420 to 497 us.
     The smallest values (4 trials of 60, 2 of 40) are trials in which something held the
     step for up to 75 us, most likely the power-input poll (point 4).
   - **Why not smaller.** Temporary production builds (never committed), 40 trials each,
     without the converter write: 300 us, no late frame, but one step started 138 us late and
     had 162 us left; 200 us, a frame a refresh period late in 2 of 40 trials; 100 us, every
     frame a refresh period late. The step takes 0.1 to 0.2 ms (0.2 ms with the converter write, from the night's
     probe), and the main loop was seen to hold it for up to 0.14 ms. So 0.5 ms
     leaves about 0.15 ms; 0.3 ms would not hold with the write on. To go lower the write of
     the converter (a blocking I2C transfer of 0.1 ms in the main loop) has to leave the step,
     or the step has to run from the tick: a design change, not a constant.
   - Costs, from the review: a frame whose read ahead failed is read at the step (0.46 to
     1.2 ms) and is now always a refresh period late (the half period sometimes held it). At a
     frame rate that does not divide the refresh rate, the old weakness stays: the trial-end
     rule can let the output step to a frame that the trial's end then keeps from the panels;
     which trials meet it has changed. A change of the refresh rate while a pattern plays does
     not set the playback clock again (older).
2. **RAM1.** The archive index (`ar_entries_`, 44 KB) is the table of the SD archive
   download (`0x8A`): one entry per file with its name, size, check sum and place in the ZIP
   stream, for the 2 manifests and up to 256 patterns. It was a local static and is used only
   while an archive is sent. Moved to RAM2 it would be read a little slower (RAM2 is not
   cached in this firmware) at a place where the card and USB set the pace, and it must be
   filled before it is read (RAM2 is not zeroed at start; the code fills it when an archive
   starts). Nothing else is lost. **Moved to RAM2 later the same day**, on Michael's word (see
   "Second follow-up" below). The 4 KB of zeros are
   moved to flash (`PROGMEM`): RAM1 variables 214,336 -> 210,240 bytes, 4 KB more stack.
   The bench build's code now ends **76 bytes** under the 32 KB step (production v2 build:
   4.4 KB); the next code in the bench build takes 32 KB of stack (51.8 -> 19.8 KB) unless
   the index moves first.
   Sizes, `origin/main` against this branch (bytes; FLASH code, RAM1 code, stack, RAM2):
   production v2 build 273,440 / 258,116 / 51,904 / 56,224 on main, 286,608 / 257,700 /
   51,904 / 105,248 here; bench build 277,888 / 262,356 / 19,072 / 88,224 on main (main's
   bench build is already past the step), 291,176 / 262,068 / 51,840 / 137,248 here; blocking
   10-10 performance build 264,592 / 249,268 / 61,536 / 56,224 on main, 270,984 / 243,012 /
   57,792 / 56,224 here (at `ff16816`). The branch is 13 KB
   larger in flash and 49 KB in RAM2 (by my reading mostly the store of 1 ms samples and
   the read-ahead buffer), not smaller: it adds the modes, the metronome and the 1 ms sampler and removes nothing yet
   (the blocking path is still compiled for the blocking environments).
3. **Default all-on range: 2** (a quarter of full; each range step halves the light).
   Read back after a start (`0x1E` byte 13 = 2). A host that wants full sends `[02 FF 00]`,
   and that stays in memory until a restart.
4. **Finding 10, traced.** A probe build (`conv-probe.patch`, never committed) recorded every
   pair's end, every skipped conversion with the interrupts before it, and the main-loop step
   that was running (`conv_skip_timeline.py`). Production v2 build, pattern at 400 frames/s:
   - The tick is 125 us. A pair of 40 panels goes on the wire at the tick; the first bus is
     done at 77 us, the second at 88 us, the replies are checked, and the pair is done at
     91 us (nine in ten), 93 to 95 us otherwise. One conversion of the two inputs takes
     20.9 us (measured). The firmware asked for 26 us, so a pair had to be done by 99 us: 4
     to 8 us to spare.
   - **Every skip that was not behind a blocking transfer came while the main loop was in the
     power-input service** (120 of 120, and 80 of 80 with the converter write on). A v2 board
     without a PD contract reads the USB-C controller over I2C every 250 ms. While that
     exchange runs, the pair on the second bus is done 5 to 9 us later (96 to 100 us). The
     interrupts are not late (the tick interrupt started within 1 us in 280,000 ticks, and in
     116 of the 120 no other interrupt ran in that tick): the transfer itself is longer. My reading, not shown: the I2C
     wait loop keeps the processor on the peripheral bus and the SPI data movers fall behind.
     Result: 2 to 4 skips a second, exactly 250 ms apart, when the late pairs fall past 99 us
     (in one probe build they fell at 96 to 97 us and none was skipped, which fits the
     stretches of the night). (Corrected later the same day: this line said the bench build has a
     PD contract and does not poll like this. It has none on this bench, see "Second
     follow-up": both builds are in the PD-off state and poll every 250 ms. Why the skips
     showed on the production build only is not explained; the bench build's pairs may end a
     few us earlier, as in the probe build named above. No run on this bench had a PD
     contract, so the timing with a contract is not measured.)
   - The other source: the three dark frames of a Stop or of a trial's end are blocking
     transfers: 13 skipped and at most 1 missed in 5.5 ms, every time, by design.
   - The frame-number write of the converter (I2C, once a frame) moves one pair a frame to
     94 or 95 us and skips nothing.
   - **Change: the budget is 23 us** (`kAdcBudgetUs`; a pair may be done by 102 us). A
     conversion that is not finished at the next tick is stopped there and counted as missed,
     so it cannot run into a send. Production v2 build after the change: 180 s of pattern,
     **0 skipped, 0 missed** (it was 2331 in 600 s). The 20.9 us are from one board; the
     converters run from their own oscillator, so on another board watch `conv_missed`.
   - Soak of the production v2 build with all of today's changes (09:00 to 09:14, seed 61,
     `soak-lead500-v2perf.txt`): **pass**, 81 trials in 13.8 min (31 open loop, 19 closed
     loop, 11 show frame, 10 stream, 4 all-on, 6 mode), no failed check, 6,606,460 panel
     replies matched, none wrong. Conversions skipped inside the trials: 0 in 308 s of
     all-on, 375 s of closed loop, 84 s of open loop and 38 s of show frame; 1 in 17 s of
     streamed frames (it was 0.5 to 1 a second; the streamed case was not traced, so why
     it fell is my guess: the same margin).
5. **Feature comparison with `origin/main`** (read of the code by a subagent, spot-checked;
   nothing was built for it). The branch removes no command, file or environment. What a
   host of main's firmware meets on this branch:
   - Brightness is a range 0 to 6 where main took a duty 0 to 255: all-on (`0xFF`), streamed
     frames (`0x32`, last byte of a block above 6 is refused), PSRAM frames (`0x3A`), the
     per-trial value (`0x08` param 11: 1 to 7 = range 0 to 6).
   - Pattern files written with a duty (stored byte above 6) are refused (`CE_OLD_PATTERN`)
     unless the trial names a range; `0x03` cannot name one, so it cannot play them.
   - `0x88` answers 13 bytes (12 on main).
   - Stop also turns the outputs off (Analog Out 0 V, programmable digital outputs low, PWM
     off).
   - Non-blocking builds: the refresh rate must divide 8000 and leave a tick per panel pair
     (40 panels: 400, 320, 250, 200, 160, 125, 100 and lower; 300, 500, 1000 and 1200 are
     refused), where main took any rate; the default is 400 for 2-level frames too (main:
     1200); the panel display mode after a start is one-shot (main: persistent); Analog In
     samples always and `0xA4`/`0xA5` give 1 ms means; Analog In 2 is on the second
     converter, and a calibration saved by these builds reads as none on main's firmware.
   - The frame-scan output is high for the whole spread frame, not one burst.
   - No non-blocking environment exists for the 2-10 (CSHL) and 12-18 boards, on main or
     here; Ethernet is compiled out of the main loop on both.
   - Not in the README yet: the range byte on `0xFF`/`0x32`/`0x08`, the 13-byte `0x88`
     reply, `CE_OLD_PATTERN` (they are in `src/commands.h` and the contract note).
   Not determined here: what Studio, webDisplayTools and maDisplayTools send today, and
   which pattern files in the lab store a duty.

Review of these changes (Codex, one pass, 2026-12-30 08:54): no defect found in the firmware
changes; it asked for the lead to be tested with the converter write on (done, above), found
that the lead probe dropped a trial's first interval (fixed) and that the conversion probe
called late pairs skips (labels fixed), and advised against merging the lead change before
the trial-end rule goes by frame boundaries and the output's timing is measured at the BNC.
Not re-reviewed after those fixes. The probes have no tests.

## Second follow-up (09:30 to 10:00): archive index in RAM2, a build with the LED scan

Michael: "Move the index into ram2 and then let's handover to bring up test", then "is
single-led current check in the production build? need it for bring up".

**Archive index.** `ar_entries_` is now a static member of `CommandProcessor`, placed in RAM2
(`DMAMEM`). RAM2 is not zeroed at start; `handleGetSdArchive()` writes every field of an entry
before `serviceArchive()` reads it, and only counted entries are read. Sizes (bytes):

| Build | RAM1 variables | Stack (free for local variables) | RAM2 |
|---|---|---|---|
| `teensy41-10-10-v2-async-performance` | 210,240 -> 164,832 | 51,904 -> 97,312 | 105,248 -> 150,688 |
| `teensy41-10-10-async-pd-boot` | 210,304 -> 164,896 | 51,840 -> 97,248 | 137,248 -> 182,688 |

The bench build's code still ends close under a 32 KB step (140 bytes); crossing it now
leaves 64 KB of stack and not 20 KB. One side effect: the part of RAM2 that this firmware
keeps out of the data cache (`src/DmaCache.cpp`) is the smallest power of two that covers the
DMAMEM section, so in the production build it grows from 128 to 256 KiB (the bench build had
256 KiB all night), and the first heap blocks are uncached there too.

**Single-LED current check.** The LED scan (`0xDB` start, `0xDA` status and rows,
`src/LedScan.h`) is compiled only with `-DBENCH_PANEL_RAW`, so the production build does not
have it. New environment `teensy41-10-10-v2-async-ledscan`: the production flags plus that
flag (no PD at boot, no identity sweep at boot). The scan has no feature bit, so a host cannot
ask whether a build has it.

**USB-C PD.** On this bench the power input record (`0x9B`) shows power good, VBUS present,
no CC line, no Type-C current and no contract, on the production build and on the PD-at-boot
build alike. (An earlier version of this section said "the supply in use is not a PD source".
That was a wrong conclusion: Michael has used this supply for PD tests many times.) What the
logs show:

- 2026-12-21 17:25 to 18:20, commit `1c366ad`: CC line 1, Type-C current 3 A, contract 5 V /
  5 A, four source objects (`controller_snapshot_*_20261221_*.txt`).
- 2026-12-29 23:48, the same commit `1c366ad`, as found before this session flashed
  anything: no CC line, no contract. Every snapshot logged since reads the same: 33 snapshots
  on 10 commit hashes (the build record does not name the environment; by the flash history
  three environments). Between the two dates the arena's cables were taken off and put back.
- Raw FUSB302 registers, 2026-12-30 about 09:56 (`[02 9B 01]`, six reads,
  `bench-10-10-v2/logs/overnight-2026-12-30/fusb302-raw-dda5264.txt`): Switches0 alternates
  0x07 / 0x0B (pull-downs on both CC lines, measuring CC1 then CC2), Power 0x07, Status0
  0x80 on both: VBUS good, and neither CC line reads an advertised current (both under the
  comparator's lowest level, nominally 0.2 V).

Observed: VBUS and power good, no source current level on either CC line, no contract.
Inferred: the firmware reads CC as it did on 2026-12-21, and the change came with the
re-cabling. Not found out: the cause. Two things that give exactly this picture are on
record in `bench-10-10-v2/validation-record.md`: power through USB-C **via the FNB58 meter**
(the same register values, Switches0 0x07 / 0x0B and Status0 0x80; the charger direct C to C
then read CC line 1 at 3 A), and the **barrel jack**, which shares the input node with the
USB-C VBUS, so "VBUS good" does not say that the power comes in on USB-C. Also possible: a
cable that does not carry CC, a weak pull-up, a fault on the board's CC lines or in the
chip. A voltmeter on the CC pins would tell these apart; a brief contact that comes and goes
would not show in snapshots. With no CC at the start, the PD start at boot ends at once and
is not tried again until a host asks (`0x9A`).

**USB-C PD, settled the same morning: the first supply or its cable.** Three more reads with
`bench-10-10-v2/logs/overnight-2026-12-30/pd_read.py` (`0x9B` and the raw registers; the
PD-at-boot build `dda5264` throughout, no meter in line, Michael at the bench):

| Time | Change | CC line | PD messages | Contract | Log |
|---|---|---|---|---|---|
| 10:13 | first supply straight into the wall outlet | none | 0 | none | `pd-read-wall-direct.txt` |
| 10:15 | the USB-C plug turned over | none | 0 | none | `pd-read-plug-flipped.txt` |
| 10:33 | **another supply** | 1 | 3, none failed | 5 V / 3 A | `pd-read-second-supply.txt` |

With the second supply the controller negotiated at start-up as built: flags 0x7F, Type-C
current 3 A, six source objects (5, 9, 12 and 15 V at 3 A, 20 V at 3.25 A, one adjustable),
Status0 0x93. So the board's CC path, the FUSB302 and the firmware work, and the PD code is
the code of 2026-12-21 (no change to it since `73fe36f`; only the supply-current reading
changed). What the first supply and its cable do differently is not found out: both plug
orientations fail, so it is not one broken CC wire. Not known: whether the cable was changed
with the supply. The second supply offers 3 A at 5 V; the first gave 5 A on 2026-12-21.

Bench checks (new tools `bench-10-10-v2/archive_check.py`, reads only, and
`bench-10-10-v2/led_scan_check.py`; logs in `bench-10-10-v2/logs/overnight-2026-12-30/`):

| Build (working tree before the commit) | Check | Result |
|---|---|---|
| production v2 | archive `0x8A` 3 times, then 2 times after a pattern run: whole ZIP, each of the 21 files equal to its single-file download and to the backup, all archives the same bytes | pass (19,519,861 bytes, 23 entries, 1.4 s each), `archive-check-index-ram2-v2perf.txt` |
| production v2 | pattern 60 s | pass: 24,001 frames, none late, no conversion skipped or missed, tick interrupt 4 us, `pattern-run-index-ram2-v2perf.txt` |
| production v2 | playback lead, 20 trials of 1.5 s with the Analog Out write | pass: 12,000 frames, none late (258 conversions skipped and 25 missed at the 20 trial ends, the known cost of the three dark frames), `lead-probe-index-ram2-v2perf-ao.txt` |
| `v2-async-ledscan` | LED scan of panel 1 | pass: 400 LEDs in 14.8 s, 21.4 / 26.1 / 32.7 mA lowest / median / highest, `led-scan-check-ledscan-build.txt` |
| PD-at-boot bench build | archive 2 times | pass, same bytes as on the production build, `archive-check-index-ram2-bench.txt` |
| PD-at-boot bench build | LED scan of panels 1 and 2 | pass: 800 LEDs in 29.7 s, 21.1 to 34.7 mA, `led-scan-check-bench-build.txt` |
| PD-at-boot bench build | pattern 60 s | pass: 24,000 frames, none late, no conversion skipped or missed, `pattern-run-index-ram2-bench.txt` |

Not tested: an archive of an empty card or of more than 21 files, a short archive after a
long or a broken one (the index keeps old entries; only counted entries are read), the
archive's stall and second-request paths (code not changed), the LED scan on more than two
panels or in mode 2, the `v2-async-ledscan` build beyond the snapshot and that one scan. The
stack's real depth is still not measured.

Review (Codex, one pass, 2026-12-30 09:43): no defect in the firmware change (it checked the
index's address and size in the built file and every read of an entry). In the two new bench
tools it found verdicts that could pass wrongly: `--times 0`, a scan record of another scan,
rows with another opcode, a panel with no current at all, a failed Stop at the end; and wrong
words ("reads only" for a tool that sends Stop, opcode `0x89` for `0x84`). Fixed: the
arguments are checked before the port is opened, the LED tool takes only the record of the
scan it started with 400 values a panel, has a second verdict for the current (median 1 mA or
more, no LED under half the median) and writes all values to a CSV, both tools fail when the
last Stop is not acknowledged. Not done: the manifests' content and the ZIP data descriptors
are not compared, the archive tool holds everything in memory, the LED scan has no feature
bit and comes with the raw panel command `0xD7`, a start-up panel scan that is still pending
ends an LED scan (the tool then reports the scan as not complete). Its advice: merge the
index move, hold the tools as acceptance evidence until those are settled. The fixes were not
reviewed again.

## Open

For Michael to decide (points 1 and 3 were decided on 2026-12-30, see the follow-up above;
point 2: the zero block and the archive index are moved):

1. **Analog Out frame-number lead.** After `2a746e7` the output changes 1.2 ms before the
   frame's first pair goes on the wire (was 0.05 to 0.7 ms, changing with the card). The step
   now costs 0.2 ms, so the playback clock could sit closer to the frame boundary and bring
   the lead down to about 0.5 ms. Not changed: it is a timing a host may rely on.
2. **RAM1 is close to a step** (as written in the night; since then both blocks named here
   were moved out of RAM1, see the two follow-ups: crossing the step now leaves 64 KB of
   stack). The code of the bench build (`teensy41-10-10-async-pd-boot`)
   ends 140 bytes under a 32 KB block boundary; the production v2 build has 4.5 KB to go. The
   next code that crosses it takes 32 KB from the stack: 15 KB left with the read-ahead
   buffer, 23 KB without. Cheap room: the archive index `ar_entries_` (44 KB, not time
   critical) and the 4 KB of zeros `kZeros` (constant data that Teensy keeps in RAM) can
   leave RAM1. The stack depth is not measured.
3. **Default all-on range** is 0, full brightness, after every start (`all_on_range_default`).
4. **Old points, unchanged:** `0xA4`/`0x97`/telemetry carrying the calibration mark; Mode 4
   with mixed calibration states; `0xC2` not in the LED-scan allow list; a calibration point
   blocks the main loop for 200 ms; `CLAUDE.md` line 44 still names the `*-12k` environments
   (proposed: "constant, 8 kHz (`metronome_hz` in `src/constants.h`).").

Follow-ups (not done):

- A switch to turn the read-ahead off (a bit in `SET_SD_DIAG`), for A/B runs and as a way
  back without a new build.
- Fault tests: a card read that fails or stalls during playback (read ahead and at the step),
  Stop while the card stalls. One frame of read-ahead does not absorb a stall longer than a
  frame period; the playback then steps over frames, and for a pattern shorter than the stall
  the catch-up loop comes back to the same frame.
- An upload that replaces the pattern file a stopped display still has open: the handle stays
  open on the old file (older than tonight's work; a `0x70` then reads through it).
- The playback period is a whole number of microseconds: 133 frames/s is 133.014, 399 is
  399.04 (older than tonight's work).
- `cal_keep_mark.py`: its wait for the controller is a fixed 13 s; a rework with a readiness
  check is kept as `cal-keep-mark-readiness-wip.patch` in the log folder (the review found
  more gaps, so it is not committed).
- A hardware pytest for frame intervals (today the bench tool `open_loop_trial.py`, forward
  and `--backward`, is the check; it needs a 16-level pattern for 4 rows on the card).
- The mixed soak did not catch finding 9: its movement check allows 2 % and two frames.
- `src/Telemetry.h` line 54: the comment on the size of DMAMEM is out of date.
- `bench-10-10-v2/sd_restore.py`: deletes and writes by file number; a firmware command that takes
  the file name or the pattern-list generation would close the gap to another client. The
  one-off calibration scripts in the log folder have no tests.
- Skipped conversions (finding 10): a time line of `conv_skipped` over a long pattern run on
  the production build, to find what the stretches follow; then the margin.
- The large raw logs of the night (1 ms samples, 3 to 4 MB each: `sampler_bench_*.csv`,
  `noise_usb_*.csv`), the hex files and the SD backup are in `bench-10-10-v2/logs/` on this
  Mac and not in the commit.
- Not testable on this bench: Ethernet and TCP tests (11), AD3 timing, 40 real panels, a
  second board, negative voltages, PSRAM content.

