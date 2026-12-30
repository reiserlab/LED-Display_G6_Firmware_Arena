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
| 03:12 | `5a79b9f` (committed bench build, flashed; build record `5a79b9fd`) | commit of the frame fix; six hardware test files through the runner (`suite4/`): trial tests, firmware version, serial, telemetry, analog sampler, health | all pass (12, 9, 8 with 1 skipped, 12 with 1 skipped, 12, 14) |
| 03:14 to 05:06 | `5a79b9f` (bench build) | soak, 113 min, seed 31, 40 % long runs (`soak-5a79b9f-bench.txt`) | **pass**: 641 trials (206 open loop, 156 closed loop, 73 show frame, 76 stream, 86 all-on, 44 mode changes), no failed check, pattern movement checked in all 362 pattern trials, 53.9 million panel replies matched, none wrong |
| 05:07 | `5a79b9f` | frame intervals of a pattern played backward and at other rates (`wrap_gap_probe.py`, log `backward-5a79b9f.txt`) | **fails** (finding 9): at -400 frames/s one frame of every trial is 2.5 ms late and the trial has 399 frames; at -200 frames/s every fourth frame is 2.5 ms late. Forward, 800 frames at 400 frames/s: all 2500 us |
| 05:12 | fix 9 (uncommitted build: the next frame is read ahead of time) | the same checks (`backward-fix9.txt`) | -400, -200 and 400 frames/s: every interval exact, every frame there (400 of 400, 200 of 200, 800 of 800). 133, 37 and -399 frames/s: only the long interval a rate that does not divide 400 must have (one in 133 frames at 133 frames/s) |
| 05:13 to 05:30 | fix 9 | the command, timing and noise run (`timing-run.sh fix9`), now with 40 backward trials | **all pass**. 40 trials forward and 40 backward: all 100 frames, every interval 2500 us. Metronome 3 x 60 s: all limits met, no late pair, tick interrupt 4 us at most. Pattern for 600 s: 240,004 frames, 400.00 per second, none late, 600,010 samples none held, longest card read 1210 us |
| 05:16 to 05:33 | (no port) | Codex review of the read-ahead, three passes | pass 1: the copy read ahead could have reached a `0x70` after Stop (blocking); fixed: only the playback's own step takes it. Pass 2 and 3: no blocking finding in the firmware; the checks were too weak in two places (fixed: the read-ahead is checked per trial, a failed read fails the run, the hardware test tells the builds apart and lets a playback use the copy), a failed read ahead now leaves a record. Not done: listed under "Open" below |
| 05:34 | fix 9c (the reviewed build, uncommitted) | 40 trials forward, 40 backward (`open-loop-fix9c.txt`, `open-loop-back-fix9c.txt`); six hardware test files (`suite5/`) | **all pass**: every interval 2500 us; 3287 of 3287 and 3288 of 3288 frames after a trial's first were read ahead; trial tests 12, firmware version 9, serial 8 (1 skipped), telemetry 12 (1 skipped), sampler 12, health 15 (with the new read-ahead test) |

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
