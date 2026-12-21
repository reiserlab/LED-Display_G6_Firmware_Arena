# Bench request: metronome, operating modes, range byte (controller stage 1), 2026-12-21

From the firmware session on branch `claude/fw-modes-range-54bd3d`. This request says what to
flash, what to measure and what passes. It was written before anything on the branch had run on
a controller. The parts that need no instrument were run on the 10-10 v2 bench arena on
2026-12-21: `debug/metronome-modes-bench-results-2026-12-21.md` has the results and says what
is still open (sections 4 and 5, the Analog In noise with terminated inputs, 6.3). The wire contract is
`controller-modes-range-contract-2026-12-21.md` in the planning session's notes folder; the
firmware side is described in README.md, "Operating modes and the metronome".

**Two modes only (decision of 2026-12-21, evening).** The mode table is Standard (value 0,
one-shot) and 2P imaging (value 1, triggered), both at 400 frames/s. Dim and High brightness
are gone, so this request has no Dim light measurement and no Persistent noise measurement. The
brightness range 0 to 6 is the one way to dim.

Rig: the arena_10-10 v2 bench arena (20 panels, USB-C power input). The 10-14 arena follows with
the same steps and the 10-14 environments.

## 0. Before anything is flashed

1. **Panels must run a range image.** This controller sends a brightness range (0 to 6) as the
   last byte of every display block and refuses anything larger. A panel that still reads that
   byte as a duty shows range 0 to 6 as almost dark. Note which panels run a range image and use
   only those for the light checks.
2. Record what is on the arena now, so it can be put back: the controller build (`0xCB`), the
   active rows and where they come from (`0xD2`), and for every panel whose trigger edge section
   6.3 will change, its whole Triggered table as the panel reports it now: `[03 DC panel 01]`
   with the display stopped, and keep all 21 bytes. Byte [1] must be 2 (the page format; panel
   firmware without pages answers with page 0). Byte [3] is the edge in use, bytes [4] to [11]
   the four windows in use, byte [12] the stored edge (0xFF = none stored), bytes [13] to [20]
   the stored windows. (`0xDE` is not the command for this: it returns the record of the last
   identity sweep, which a write makes stale.)
3. Hosts that still send a duty (Studio, YAML runs, old scripts) get status 1 on every stream
   frame and on all-on with a byte above 6. Use the scripts named below.
4. Pattern files on the SD card that store a duty are refused (error glyph 12) unless the trial
   names a range. `0x88` flags bit 0 marks such a file. Every pattern on the 10-10 v2 bench
   arena's card was such a file on 2026-12-21, and so are the files in `tests/data`.
   `python3 bench-10-10-v2/pat_to_range.py <in.pat> <out.pat> <range>` writes the same frames
   with a range in every block (block parity and frame CRC recomputed).

## 1. What to flash

Build in the worktree of the branch (`pixi run pio run -e <env>`), then upload. With one
controller on the computer: `pixi run pio run -e <env> -t upload`. **With more than one Teensy
attached do not use that command** (it ignores the port and can program either board): use
`pixi run python -u bench-10-10-v2/flash_one.py <USB serial> .pio/build/<env>/firmware.hex`,
which sends only the named board to its bootloader. The 10-10 v2 bench board's Teensy has USB
serial 20852340 (`bench-10-10-v2/validation-record.md`).

| Step | Environment | Metronome |
|---|---|---|
| A | `teensy41-10-10-v2-async-performance` | 8 kHz |
| B | `teensy41-10-10-v2-async-performance-12k` | 12 kHz |

If the bench arena runs the PD-at-boot bench build today, use `teensy41-10-10-async-pd-boot` and
`teensy41-10-10-async-pd-boot-12k` in place of A and B (same code plus PD at boot and the bench
panel commands). For the 10-14 arena: `teensy41-10-14-async-performance` and
`teensy41-10-14-async-performance-12k`. Never flash a v2 build on a v1.1.7 board.

After each flash read `0xC2`: feature bits 14 and 15 must be set (and 16 on the v2 board), and
`0x1E` must report record version 2 (byte 0; version 1 is a build of the four-mode table,
commit e05a268: do not use it with these scripts), the metronome rate of the build (8000 or
12000), mode 0 (Standard), **10
panel pairs** for the 20-panel arena, and in byte 15 the board the build is for (2 on a 10-10 v2
build, 3 on a 10-14 build; the id comes from the build flags, not from the hardware). A controller with no stored row count sends all rows of
its build (20 pairs on a 10-10 build): set the active rows (`0xD3`) first, or every timing limit
below is for the wrong panel count. `pixi run python -u bench-10-10-v2/active_rows.py <device> [rows]`
reads or stores the row count (a write discards the controller's panel inventory).

## 2. Protocol tests (about 2 minutes per build, no instrument)

```
pixi run pytest tests/test_modes_metronome.py --transport=serial --port <device>
pixi run pytest tests/test_gh6_panel_display_mode.py tests/test_commands.py -k "not test_all_on_acks" --transport=serial --port <device>
```

Do not use `pixi run test-serial -- <paths>`: it runs the whole suite and formats the SD card.
`test_modes_metronome.py` shows all-on at range 6 for a few seconds, and in M11 and M12 the
controller's error glyph on every panel (Standard) and then nothing (2P imaging). These two
tests check the controller's state (glyph or dark), not the light and not the 0.75 s hold: look
at the arena. It leaves the
display stopped and the mode as found, and the all-on range at 6: send `[02 FF range]` and Stop
to set another. Passes: every test passes. M7 is the first check of the spread send: no late or
skipped slot and no lost tick in one second of all-on in Standard, in 2P imaging (the frames
go out the same way; the panels stay dark without a trigger) and at 100 frames/s set with
`0x16` (no mode has that rate; it is the one slow-rate check left), and the frame length the
schedule predicts. `test_modes_metronome.py` and the bench script check the mode record
against their own table before they light anything, and refuse a version 1 record. The other
two files do not: run the second line only after the first passed. The second line leaves out
`test_all_on_acks`: it sends all-on with no range, which is the range in force, and that is
**0 (full) after a restart of the controller**. All-on with a range is covered by the first
line.

`tests/test_analog_sampler.py` can be run the same way: in these builds the sampling flag of
`0x91` is set from boot and the mask only selects the logged channels.

## 3. Analog In noise, late slots, conversions: per mode, at 8 and at 12 kHz

Setup: put both analog inputs at a quiet, known level. Best: a 50 ohm terminator or a short on
each BNC (0 V). An open input reads the positive end of the range and the numbers are void (the
script says so). For one extra run, feed Analog In 1 from a battery (about 1.5 V) to see the
noise away from 0 V. Do not use the Analog Out loopback as the quiet source: Analog Out follows
the 5 V rail.

Run, for build A and then build B:

```
pixi run python -u bench-10-10-v2/metronome_bench.py <device> --label 8k  --seconds 60 --range 4 --raw
pixi run python -u bench-10-10-v2/metronome_bench.py <device> --label 12k --seconds 60 --range 4 --raw
```

The script records 60 s of the 1 ms samples (`0x97`) with the display stopped and then with
all-on in each of the two modes, and reads the metronome counters (`0x95`) for each. In 2P
imaging the panels wait for a trigger: with none they stay dark and draw little, so that
condition measures the sends without the LED load (with a trigger source on the line it
measures both; say which was the case). Nothing else may send commands to the controller
during a record (a second tool's `0x1B` or `0x16` changes the display under it). The script
reads `0x1E` and the arena state (`0xCA`) at the end of each condition and fails the condition
when the settings moved or all-on is no longer on display; a change that was put back before
the end is not seen, so keep other tools off the controller. It writes
`bench-10-10-v2/logs/metronome_<label>_<time>.csv` and the raw samples beside it. The script
ends each condition with Stop, which also turns every output off (Analog Out 0 V).

Repeat once at the brightest range the supply and the board are known to take, because the
supply noise grows with the load. Each condition ends with a full load release (all-on, then
Stop). `bench-10-10-v2/validation-record.md` records that this v2 board restarted on load
release with two chargers on 2026-12-15 (overvoltage lockout). So use `--range 0` only with a
supply and board that the bench session has since verified against a full-load release;
otherwise take the brightest range that record allows, and say which. A restart during the run
shows as a failed command or as sample numbers that start again from 0.

Then one long run per build with the display the experiments use: Standard, a moving pattern from
the SD card in Mode 2 for 10 minutes, with a Studio page or a script polling `0x97` 40 times a
second. Read `0x95` before and after.
`pixi run python -u bench-10-10-v2/pattern_run.py <device> --label 8k` does this (it clears the
counters, plays the first pattern on the card that fits the arena and stores a range, polls, and
checks the limits of the table below except the Analog In noise). The frame count it checks is
frame starts: a display that repeats one frame would pass it, so the script also reads the frame
position about four times a second (every 263.7 ms, a period that is no multiple of a short
pattern's cycle) and fails when it is the same for 10 s.

What passes (defaults; the script's exit status covers every row but the supply current):

| Quantity | Passes when |
|---|---|
| Analog In noise | SD of the 1 ms samples with a display running, in every mode, is at most 1.5 times the SD with the display stopped, or at most 2 mV, whichever is larger. Report the SD and peak-to-peak of all three conditions for both builds. |
| Held samples | Under 1 % of the 1 ms samples have an input (either one) without a conversion. |
| Conversions | `conversions missed` = 0. `conversions skipped` is reported, not judged: it shows how often a pair left no room. |
| Late slots | 0 in the 60 s runs (nothing else talks to the panels). In the 10 minute run with a poller: 0. |
| Skipped slots and frames | 0 always. One skipped frame is a failed run. |
| Frames | `frames` = refresh rate times the run time, within 1 %. |
| Lost ticks | 0 always (`0x95` offset 7). A lost tick means the tick interrupt started a whole period late: keep the `0x95` and `0xCA` records and say what else ran (USB traffic, SD reads, Ethernet). If it is not 0 with the display stopped and nothing else going on, suspect the counter itself (it compares the timer with the CPU cycle counter) and report that. |
| Tick interrupt | `longest tick interrupt` under 40 us at 8 kHz and under 30 us at 12 kHz. Report it. It times the handler body only (not the interrupt entry, the health bookkeeping around it or the DMA-complete interrupts), so it is a lower bound of the time taken from each tick. |
| Supply current | Present on the v2 board (flag bit 2 of `0x97`); mean within 5 % of the bench supply's reading. |

Which rate wins: the one with the lower Analog In SD in Standard at the experiment's range, as
long as it has no late or skipped slots and no missed conversions. If both pass and the SDs differ
by less than 10 %, keep 8 kHz (more room per tick).

Also compare with the firmware that was on the arena before: read `0xA4` 1000 times with the
display stopped and with all-on on the old build before step 1, and the same on build A. The new
value is a 1 ms mean, the old one a single conversion, so the new SD should be lower. If it is
not, say so in the report.

## 4. Frame-start output (oscilloscope or AD3 on a Digital IO BNC)

Set Digital IO 1 to role 3 (`0xAC`, `out_debug_framescan`). Use port 1, not port 2: with J30
fitted, Digital IO 2 also drives the panels' trigger line. With all-on in Standard and in 2P
imaging (both 400 frames/s):

| Period | High time (20 panels, 10 pairs) |
|---|---|
| 2.500 ms | 2.25 ms plus one pair (about 0.09 ms): 2.3 to 2.4 ms |

Passes when the period is as listed with edge-to-edge jitter under 20 us peak to peak over 10 s,
the high time is in the window, and the line is low with the display stopped. The same numbers
hold at 12 kHz (the last pair starts on tick 27 of 30).

With a second channel on a chip-select line of the first panel pair and of the last: the first
goes low within 20 us of the rising edge, the last about 2.25 ms after it. At 8 kHz the chip
selects of consecutive pairs are 250 us apart.

## 5. Light: spread, Stop and trial change (photodetector on a panel that runs a range image)

Same detector and capture as the range reports (`bench-10-10-v2/report-2026-12-21`). All-on at one
range in Standard.

Passes when:

1. There is one light burst per 2.500 ms (one-shot frames).
2. Two panels in different panel pairs light at different times: the offset between them is the
   difference of their slots times 250 us (20 panels at 8 kHz). Move the detector, or use two.
3. Stop makes the panel dark within one frame period and it stays dark. (Stop first sends the
   rest of the frame in flight, one pair per tick: at most 1.25 ms for 10 pairs at 8 kHz.)
4. A trial change (start a second trial while the first shows): the last frame of the first
   trial is finished at once (its remaining pairs one per tick), and the first frame of the
   second trial starts within 2.5 ms of the command's reply plus the time to load the frame.
   Report the gap seen between the two.

For 2P imaging (triggered panels) one more check, because the panels of a frame get their
blocks up to 2.25 ms apart: with a moving pattern and two detectors on panels of the first and
of the last pair, sweep the trigger phase against the frame-start output and note whether both
panels always show the same frame of the pattern at a trigger. This is a measurement to report,
not a pass limit: the answer decides how the line-clock tick (a later stage) must be placed.

## 5b. Open-loop frame sequence (telemetry, no instrument)

In Standard, play a pattern open loop at 400 frames/s for a timed trial of 250 ms (100 frames)
and read the FRAME telemetry records: `pixi run python -u bench-10-10-v2/open_loop_trial.py <device>`
(60 trials with `--trials 60`; every second trial is replaced while it shows, which the script
reads from telemetry, not from its own timing). Passes
when: 100 records, the indices 0 to 99 in order with none repeated or missing (with a shorter
pattern: the index modulo its frame count; the 20-frame test pattern wraps five times, so use a
pattern of 100 frames or more to see 100 different indices), every interval
between records 2.500 ms (the first one too: the first frame is not shown twice), `superseded`
0 in every record of a trial and in the first record of a trial that follows one that ended by
itself, and the last index of the trial is recorded. A trial that replaces one still showing
has as many records as fit before the next trial's command, and the trial after it may count 1
in its first record: the replaced trial's next frame was read and never sent. **This exception
was added after the first run** (11 of 29 trial changes at 8 kHz, 2026-12-21); the firmware
counts that frame on purpose (`noteSendStopped`), but whether the count belongs in the next
trial's first record is a question for the wire contract.

## 6. Checks of the first commit (range, Stop, trigger edge)

`pixi run python -u bench-10-10-v2/stage1_checks.py <device>` runs parts 1 and 4 as far as the
controller's own read-backs go (statuses, arena state, telemetry error records), and with
`--outputs` part 2 (Analog Out register, port levels, PWM timer). Give `--outputs` only when
nothing drives the Digital IO 1, 3 and 4 BNCs from outside: the script makes them outputs. The
light and the voltages on the BNCs still need a person or an instrument. Analog Out set to
2500 mV reads back 2499 (12-bit DAC).

1. Range refusals: `[02 FF 07]` returns status 1 and the display does not change; a stream frame
   with one block ending in 7 returns status 1 and the frame on display stays; `0x3A` with range
   7 shows glyph 3.
2. Stop: set Analog Out to 2.5 V, a Digital IO 1 output high and PWM on Digital IO 3. `0x30`:
   Analog Out reads 0 V, the outputs are low, the PWM is off. `0x00` instead leaves them as they
   were.
3. Trigger edge, on one panel, this session only. `0xDF` always writes the four windows
   together with the edge, so send the windows that step 0.2 recorded as in use (bytes [4] to
   [11]): `[0D DF panel panel 00 w0 w1 w2 w3 01]` (each window 2 bytes as read, action 0 = this
   session only, flags 1 = rising edge). Then `[03 DC panel 01]`: byte [3] = 1, the windows in use unchanged, and the
   stored edge and windows (bytes [12] to [20]) exactly as recorded. Put it back with the same
   command and the edge recorded in step 0.2, and read the page again: all 21 bytes as
   recorded. Do not use action 1 or 2 here: they change what the panel has stored. If the
   panel's flags (byte [2]) had bit 3 set in step 0.2 (no table set, the windows are derived),
   an action 0 write sets a table for this session; a power cycle of the panel puts it back,
   so note it in the report.
   `pixi run python -u bench-10-10-v2/trig_edge_read.py <device>` does the part that changes
   nothing: it writes down the Triggered page of every panel and checks that a flags byte with
   another bit set is refused with nothing sent (`--pages-only` leaves that request out). The
   display must be stopped already.
4. 2P imaging: select mode 1 (`[02 1D 01]`), start a trial with a pattern id that does not exist. The reply is
   status 1, the arena stays dark (no glyph), and telemetry holds an error record with arg 1. In
   Standard the same request shows the glyph. (M11 of section 2 checks the reply and the state;
   look at the arena and the telemetry record here.)
5. Pattern files: `pixi run pytest tests/test_trial_range.py tests/test_gh18_pattern_info.py --transport=serial --port <device> --pat <file>`.

## 7. What to send back

The CSV files of section 3, the scope or AD3 captures of sections 4 and 5, the pytest output, and
for each "passes when" a yes or no with the number. If a counter is not 0 where 0 is required,
keep the `0x95` record and the `0xCA` health record of that run.

## 8. Putting the arena back

Flash the build noted in step 0.2, or leave build A if it passed and the bench session wants it.
The active rows and the Triggered table (edge and windows in use) of any panel changed in 6.3
go back to what step 0.2 recorded; read `[03 DC panel 01]` again to confirm.
