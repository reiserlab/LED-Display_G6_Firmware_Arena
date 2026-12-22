# Bench results: metronome, operating modes, range byte. First run on the 10-10 v2 bench arena, 2026-12-21

Answers `debug/metronome-modes-bench-request-2026-12-21.md` as far as it needs no instrument and
no person at the arena. Run by the firmware session (branch `claude/fw-modes-range-54bd3d`)
after Michael's "Flash and run", 17:12 to 18:21 EST.

**After this run (2026-12-21, evening): the metronome rate is fixed at 8 kHz** (Michael's
decision; finding 1 below is the reason) and the `-12k` environments are no longer on the
branch. The 12 kHz rows and logs stay here as the record of that comparison. Still open at
8 kHz: the Analog In noise with terminated inputs.

## Setup

- Controller: arena_10-10 v2 bench board, Teensy USB serial 20852340, on USB-C power with a PD
  contract of 5 V / 5 A (read from `0x9B` before and after each flash). 20 panels in arena rows
  0 and 1. Panel firmware: the range image `floor2` on all 20 panels (as reported by the panel
  session; not checked here).
- Firmware: commit `1c366ad`, `teensy41-10-10-async-pd-boot` (8 kHz) and
  `teensy41-10-10-async-pd-boot-12k` (12 kHz). `0xCB` reads sha `1c366ada`, flags 0xFC; `0xC2`
  feature bits 0 to 16; `0x1E` record version 2, mode 0, board id 2.
- Flashed with `bench-10-10-v2/flash_one.py 20852340 <hex>` because a second arena Teensy
  (serial 21605560) is on the same computer. Three flashes (8 kHz, 12 kHz, 8 kHz); each time the
  first loader attempt ended in "error writing to Teensy" and the second programmed the board.
  The other Teensy stayed running each time and was never opened.
- **No instrument and nobody at the arena.** Every result below is a status, a counter or a
  read-back of the controller. The light was not observed. The Analog In BNCs were not
  terminated.
- Before the first flash (`logs/controller_snapshot_before-flash_20261221_171258.txt`): build
  `8b1ef693` (dirty) from branch `feat/panel-trig-identity`, feature bits 0 to 11, **4 active
  rows, stored**, panel display mode 1, 400 frames/s. That build cannot be rebuilt byte for byte.
- Active rows during the runs: 2 (10 panel pairs, what the 20-panel arena needs) for the main
  runs, 4 (20 pairs, as found) for one short run per rate as a 40-panel data point. Left at 4.

## Results

| Request section | Result |
|---|---|
| 1. Flash, read back | 8 kHz and 12 kHz builds read back as above. |
| 2. Protocol tests, line 1 (`test_modes_metronome.py`, 16 tests) | 8 kHz: 16 passed at 10 pairs and at 20 pairs. 12 kHz: 16 passed at 10 pairs; **at 20 pairs M7 fails in Standard and 2P imaging: 201 frames in 1 s** (finding 1). |
| 2. Line 2 (`test_gh6_panel_display_mode.py`, `test_commands.py` without `test_all_on_acks`) | 8 kHz: 17 passed. |
| 3. 60 s per condition, `metronome_bench.py --range 4` | Table below. 8 kHz: all limits met at 10 and at 20 pairs. 12 kHz: all limits met at 10 pairs, not at 20 pairs. |
| 3. Analog In noise limit | **Not judged**: the inputs were open (finding 3). |
| 3. Supply current against the bench supply | Not judged: no reading of the supply was taken. The controller reads 921 to 930 mA dark, 1167 to 1196 mA all-on at range 4. |
| 3. 10 minute pattern run (`pattern_run.py`, Standard, 20-frame grating at range 6, 400 frames/s, polled 40 times a second) | 8 kHz: 240,002 frames in 600.0 s, 0 late slots, 0 skipped, 0 ticks lost, 0 conversions missed or skipped, 0 held samples, 0 samples lost by the poller, longest tick interrupt 4 us. 12 kHz: see the end of this section. |
| 3. Comparison with the firmware before (`0xA4` 1000 times) | **Not done**: the old build was not measured before the flash. |
| 4. Frame-start output | Not done (needs a scope). The frame length the counters report: 2340 us for 10 pairs (2.25 ms + one pair), 2465 us for 20 pairs at 8 kHz. |
| 5. Light: spread, Stop, trial change, 2P trigger phase | Not done (needs a photodetector). |
| 5b. Timed open-loop trials (`open_loop_trial.py --trials 60`) | 8 kHz and 12 kHz: **pass by the limit as changed after the first run; by the limit as first written it fails** (finding 2). Every trial that ran its 250 ms has exactly 100 frame records, indices in order (20-frame pattern, wraps five times), every interval 2500 us (4872 intervals at 8 kHz, 4871 at 12 kHz, min 2500, max 2500). First frame record 0.88 to 1.9 ms after the command record. |
| 6.1 Range refusals (`stage1_checks.py`) | Pass: `[02 FF 07]` status 1 and all-on stays at range 6; a stream frame with one block at range 7 status 1 and the stream goes on (80 frames in the next 0.2 s); `0x3A` with range 7 status 1, error display, telemetry glyph record code 3. |
| 6.2 Stop and the outputs (`stage1_checks.py --outputs`) | Pass by read-back: Analog Out register 2499 mV, Digital IO 1 high, PWM timer running; `0x00` leaves all three; `0x30` gives Analog Out 0 mV, Digital IO 1 low, PWM timer off, Digital IO 3 low. Voltages on the BNCs not measured. |
| 6.3 Trigger edge | **Edge not set.** `trig_edge_read.py`: all 20 panels give a Triggered page (format 2, table derived, edge in use 0, nothing stored; panels 1 to 10 windows 2567/3300/5367/3767 ns, panels 11 to 20 1067/1500/3400/9967 ns); `0xDF` with flags 0x02 is refused for the flags and panel 1's page is unchanged. Setting an edge for the session turns a derived table into a set one until the panel is power cycled, on panels the panel session is measuring: left to that session or to Michael. |
| 6.4 2P imaging dark on error | Pass by state: Standard status 1 "load failed", error display, glyph record (3, 0); 2P imaging status 1, arena state ALL_OFF, glyph record (3, 1). Also M11 and M12 of the protocol tests. |
| 6.5 Pattern files (`test_trial_range.py`, `test_gh18_pattern_info.py`, `test_lab385_open_loop_frames.py` at 400 frames/s for 20 s) | With a range file: 18 passed, 1 skipped. With an old duty file: 12 passed, 3 skipped (the old file is refused without a trial range and plays with one). |

`metronome_bench.py`, all-on at range 4, display mode and counters per condition:

| Build, pairs | Condition | Frames | Late slots | Skipped slots / frames | Conversions (skipped, missed) | Held | Tick interrupt | Frame | Supply |
|---|---|---|---|---|---|---|---|---|---|
| 8 kHz, 10 | stopped, 60 s | 0 | 0 | 0 / 0 | 480,006 (0, 0) | 0 | 1 us | | 921 mA |
| 8 kHz, 10 | Standard, 60 s | 24,003 | 0 | 0 / 0 | 480,071 (0, 0) | 0 | 4 us | 2340 us | 1167 mA |
| 8 kHz, 10 | 2P imaging, 60 s | 24,002 | 0 | 0 / 0 | 480,040 (0, 0) | 0 | 4 us | 2340 us | 951 mA |
| 8 kHz, 20 | Standard, 30 s | 12,001 | 0 | 0 / 0 | 240,036 (0, 0) | 0 | 4 us | 2465 us | 1196 mA |
| 8 kHz, 20 | 2P imaging, 30 s | 12,002 | 0 | 0 / 0 | 240,053 (0, 0) | 0 | 4 us | 2465 us | 974 mA |
| 12 kHz, 10 | stopped, 60 s | 0 | 0 | 0 / 0 | 720,025 (0, 0) | 0 | 1 us | | 929 mA |
| 12 kHz, 10 | Standard, 60 s | 24,001 | 0 | 0 / 0 | 480,021 (240,011, 0) | 0 | 4 us | 2341 us | 1169 mA |
| 12 kHz, 10 | 2P imaging, 60 s | 24,003 | 0 | 0 / 0 | 480,065 (240,032, 0) | 0 | 4 us | 2340 us | 954 mA |
| 12 kHz, 20 | Standard, 20 s | **4,001** | **76,015** | **80,020 / 4,001** | 160,026 (80,016, 0) | 0 | 4 us | 3257 us | 1099 mA |
| 12 kHz, 20 | 2P imaging, 20 s | **4,001** | **76,012** | **80,020 / 4,001** | 160,033 (80,014, 0) | 0 | 4 us | 3263 us | 945 mA |

In 2P imaging no trigger source was on the line as far as this session knows (the AD3 was not
driven by this session), so the panels stayed dark: the supply current is the dark current plus
the sends.

12 kHz pattern run, 10 minutes, 10 pairs (`logs/pattern_run_12k-2rows_20261221_181225.txt`):
240,001 frames in 600.0 s (400.00 per second), 0 late slots, 0 skipped slots or frames, 0 ticks
lost, 0 conversions missed, 2,400,019 conversions skipped (a third, as in the 60 s run), 0 held
of 600,004 stored samples, 0 samples lost by the poller, longest tick interrupt 4 us, frame
2341 us, supply 1082 mA, 0 SD errors, longest SD read 608 us. Pass. The health record counts
244,945 SD reads since that boot: the run's 240,001 frames plus the 60 open-loop trials before
it (about 4,900 frames).

### The scripts changed after these runs, and were run again

A second review (Codex) of the bench scripts found checks that could pass without proving what
they name. None of the passes above rests on one of them (checked against the raw numbers), but
the scripts were changed and then run once more at 8 kHz, 18:19 to 18:21:

- `open_loop_trial.py` read its last telemetry after it sent Stop, and Stop writes the same
  ALL_OFF record as a trial that ends by itself. It now reads before Stop. Run again with 12
  trials: pass (`logs/open_loop_trial_20261221_181931.txt`; 1003 intervals all 2500 us, 5 trial
  changes, 2 of them with the one counted frame).
- `pattern_run.py` read the frame position once a second: 400 frames, a whole number of cycles
  of the 20-frame pattern, so a moving pattern gave nearly the same position each time (5
  values in 599 reads in the 10 minute runs) and a pattern that stood still after three reads
  would have passed. It now reads every 263.7 ms at its own times and fails when the position
  is the same for 10 s. Run again for 60 s: pass, 20 of 20 positions seen in 227 reads, 24,000
  frames, every counter 0 (`logs/pattern_run_8k-2rows-recheck_20261221_182038.txt`). **The two
  10 minute runs prove that 240,000 frames were sent (counters) and, at 12 kHz, that the SD
  card was read once per frame (the count since boot above). That the pattern on the panels
  moved for the whole 10 minutes is not proven by the position reads of those runs (the 8 kHz
  log holds none, the 12 kHz log 5 values in 599 reads).**
- `stage1_checks.py` did not acknowledge the last telemetry block it threw away (an old record
  could show up in the next check), changed the PWM period to 1000 us without putting it back
  (it was 1000 us as found on this board) and put the ports back in one sequence that a single
  failed command would have cut short. Fixed; run again with `--outputs` at 4 active rows: pass
  (`logs/stage1_checks_20261221_181916.txt`).
- The session's cleanup now fails when the display runs at its last read or Stop answers with
  an error, and does not write the old settings back after a restart it has seen (a changed
  boot count in telemetry, a sample number that went back; a restart after the last such read
  is not seen). `pat_to_range.py` checks
  the header as the controller does and cannot overwrite a file. `tests/test_bench_tools.py`
  (53 tests, no hardware) covers these.

A third review led to small changes that were **not run on hardware afterwards** and not
reviewed again (offline tests only): the scripts play only a pattern whose stored range is 4 to
6, `pattern_run.py` also fails on a frame position outside the pattern and marks a changed mode
before its last reads, `active_rows.py` sends nothing after an unanswered `0xC2`.

Not changed, and still true of these scripts: they keep a whole run in memory and write the
log only at the end; they do not notice a second host that drives the same controller unless
the mode record changes, and their cleanup sends Stop also then; a killed script leaves the
outputs of `stage1_checks.py --outputs` as they were at that moment; `open_loop_trial.py` does
not check when a trial's ALL_OFF record came; the stored range of a pattern is known for frame
0, panel 0 only; `pat_to_range.py` does not check the panel command of each block; the scripts
import from the test modules. Review records: `.codex-review/` in the worktree (not committed).

## Findings

1. **12 kHz cannot send a 40-panel frame at 400 frames/s, and the controller accepts the mode.**
   A pair is on the wire for about 93 us, a 12 kHz tick is 83 us, so every pair takes two ticks:
   20 pairs need 3.26 ms, every second frame start is dropped, and the arena shows 200 frames/s
   (skipped frames = frames, about half the light: 1099 mA against 1196 mA at 8 kHz). `0x1D`
   and all-on return status 0; only `0x95` shows it. `SpreadSchedule.h` says so in a comment
   (`rate_valid` counts ticks, not time). With 20 panels (10 pairs) 12 kHz meets every limit,
   but a pair then blocks the tick after it, so a third of the conversion ticks are skipped
   (240,011 of 720,000 in 60 s; none missed, no sample held). 8 kHz meets every limit with 10
   and with 20 pairs and skips no conversion. On these counters 8 kHz is the rate to keep; the
   Analog In noise, the other half of the decision, was not measured.
2. **A trial started while another shows may count one "superseded" frame in its first
   record.** 4 of 29 and 11 of 29 trial changes in two runs at 8 kHz (2 of 5 in a third, short
   one), 11 of 29 at 12 kHz. The replaced trial's next
   frame was read from the card and handed to the send, and the new trial replaced it before
   its frame boundary; the firmware counts that on purpose. The new trial's own frames are all
   there (index 0 first, intervals 2500 us). The request's limit ("superseded 0 in the first
   record of the next trial") was relaxed for this case after the run, and the request says so:
   **by the limit as first written, 5b fails.** Whether the count belongs in the new trial's
   first record is a question for the wire contract, not settled here.
   The gap from the last frame of the old trial to the first frame of the new one was 1.4 to
   3.5 ms (8 kHz) and 1.7 to 3.5 ms (12 kHz): the frame clock restarts with the new trial, so
   the first frame is not on the old trial's 2.5 ms grid.
3. **Open Analog In inputs read about 150 mV with a standard deviation of 22 to 38 mV in the
   1 ms samples,** with the display stopped as well as running, the same on both inputs
   (correlation 0.88). The samples alternate in a pattern with a period near 2.5 samples (a
   line near 400 Hz that drifts by a few Hz: an alias of something faster, not locked to the
   controller's clock, not the power line). The spread between runs (22 mV in one, 38 mV in the
   next) is larger than any difference between conditions or rates, so these numbers say
   nothing about 8 against 12 kHz. Needs 50 ohm terminators or shorts on both BNCs.
4. **In the first seconds after boot the sampler skips and misses conversions and holds
   samples:** 8 kHz, 4.6 s after boot: 1901 conversions skipped, 89 missed, 86 of 4588 samples
   held. 12 kHz, 8.9 s after boot: 5516 skipped, 252 missed, 119 of 8887 held. After that, with
   the display stopped or running, missed and held stay at 0 (the counters were cleared before
   every record). Probably the boot panel scan or the PD negotiation holding the bus; not
   looked into. A host that reads `0x95` without clearing first sees these counts.
5. **Every pattern file on this arena's SD card stores a duty (128)**, and so do the files in
   `tests/data`. The controller refuses them without a trial range, as designed. For the pattern
   runs one test file was converted with `bench-10-10-v2/pat_to_range.py` (range 6) and uploaded
   by the test suite; it is on the card as `X009_conftest.pat` (2 x 10 panels), and the old
   2 x 10 grating is `conftest.pat`.
6. The health record's longest main-loop pass since boot was 1.2 s after the pattern upload
   (not during a display run). Not looked into.
7. `tests/test_stream_trigger.py` builds frames for 40 panels (a constant): it fits the arena
   only at 4 active rows and was not run.
8. **Stop does not cancel the end of a timed trial (found by review, not seen on the bench;
   the same on `main`).** `trial_end_ms_` is cleared only when it passes or by the next trial.
   A trial with a duration that is stopped early (`0x30` or `0x00`) leaves its deadline armed:
   an all-on or a stream started before that time goes dark when it passes
   (`serviceTrialTimer` calls `enterAllOff` in any state). `pattern_run.py` arms a deadline 10 s
   after its planned end and then sends Stop, so the window is real after that script. Fix
   proposed, not made: clear `trial_end_ms_` in `enterAllOff()` and when another display starts,
   with a test that starts all-on after an early Stop. Not in this branch: the arena runs
   `1c366ad` without it.

## Not done

Sections 4 and 5 (scope, photodetector), the 2P trigger-phase measurement, the Analog In noise
limit (terminators; the 8 against 12 kHz noise comparison is retired with the 12 kHz build), the run at the brightest range,
the battery run, the comparison with the old firmware's `0xA4`, setting a trigger edge (6.3),
looking at the arena during M11/M12 (glyph, then dark), the 10-14 arena.

## How the arena was left

Read back at 18:21 (`logs/controller_snapshot_left-8k-final_20261221_182052.txt`): 8 kHz build
of `1c366ad` (`teensy41-10-10-async-pd-boot`), 4 active rows stored (as found), display stopped,
operating mode Standard (one-shot, 400 frames/s; the build before was in Persistent), Analog
Out 0 V, port roles as after boot, PD contract 5 V / 5 A. The active rows were written six
times in all (4, 2, 4, 2, 4, 2, 4); a row change empties the controller's panel identity
record, so the panels were read again at the end (`panel_identity.py sweep`, reads only): 20
panels asked, 20 read in full, every Triggered table derived
(`logs/panel_identity_20261221_182050.csv`). The controller now refuses a last block
byte above 6: a host that still sends a duty gets status 1 on every stream frame. The SD card
has two more files (finding 5). Panels: nothing stored was changed; no Triggered table or edge
was written.

## Files

`bench-10-10-v2/logs/`: `controller_snapshot_*_20261221_*.txt`, `panel_identity_20261221_182050.csv`, `metronome_{8k,12k}-{2,4}rows_*`
(summary CSV, console output, raw 1 ms samples as `.csv.gz`), `pattern_run_*`,
`open_loop_trial_*`, `stage1_checks_*`, `trig_pages_*`, `pytest_8k_2rows_*`.
