# Overnight firmware test, 2026-12-30: plan

Branch `claude/fw-modes-range-54bd3d`. Asked by Michael on 2026-12-30 about 01:00: the most
thorough test that can run overnight without help; follow bugs and test fixes. Goal: a working
firmware that supports all needed features, with low noise and timing jitter, and the complete
set of serial commands handled correctly.

Results go to `debug/overnight-test-results-2026-12-30.md`; logs and raw data to
`bench-10-10-v2/logs/overnight-2026-12-30/`.

## The bench as it stands

- Arena 10-10 v2, Teensy USB serial 20852340, the only Teensy attached. 20 panels (2 rows).
- Analog Out on a BNC tee to Analog In 1 and Analog In 2. Qwiic light sensor at the top row.
- No AD3, no logic analyzer, no meter, nobody at the arena.

## Limits I keep (no one is there to ask)

- Only this board, only builds of this branch for the 10-10 v2 board
  (`teensy41-10-10-async-pd-boot`, `teensy41-10-10-v2-async-performance`), flashed with
  `bench-10-10-v2/flash_one.py`. Port checked free (`lsof`) before every use.
- All-on only at range 4 or dimmer. Every script ends with Stop.
- The SD card is not formatted: tests that send `PURGE_MEMORY` (0x8F) are left out. The file
  list is read before and after. Test files a test uploads are deleted by that test.
- Not sent: `SET_POWER_INPUT` (0x9A, changes the USB-C supply), `SET_ETHERNET_IP_ADDRESS`
  (0xC0), panel programming (0xC7 to 0xC9, 0xE0), `SET_PANEL_INFO` (0xD9), a trigger edge for
  the panels (0xDF with a stored edge), `SYSTEM_RESET` only where a test needs a restart.
- Calibration: test calibrations are stored in EEPROM for the keep-and-mark test (Analog Out
  loopback on the tee) and cleared at the end, so the board ends as it began: not calibrated.
- Settings a test changes are put back; a controller snapshot is taken before and after.

## What can and cannot be measured here

| Question | How, without instruments | Not covered |
|---|---|---|
| Commands answered correctly | hardware pytest files one by one; an opcode sweep with right and wrong lengths | commands in the list above |
| Frame timing | frame counters against the controller clock and the host clock; telemetry frame records (time stamps); metronome counters (ticks lost, ISR time, slots skipped) | the SPI lines themselves, panel-side timing, trigger outputs (needs the AD3) |
| Analog noise | 1 ms samples of both inputs with Analog Out as source, in every mode and load | absolute accuracy (needs a meter), negative voltages |
| Closed loop | Analog Out drives both inputs: frame rate against the commanded voltage | a real sensor |
| Light output | Qwiic sensor, coarse | photodiode timing |
| Robustness | soak with hundreds of short mixed trials, and long single-mode runs | 40 panels, a second board, network clients (unless the Ethernet link is up) |

## Steps

1. **Commit keep-and-mark**, flash it (`async-pd-boot`), snapshot, `sampler_bench.py` as a
   sanity check against the numbers of 2026-12-29.
2. **Command coverage.** Every hardware test file alone with
   `pixi run pytest <file> --transport=serial` (never `test-serial`). Each failure is sorted:
   stale test, bench set-up (20 panels, no AD3), or firmware bug. Then a table: every opcode
   in `src/commands.h` against the tests that send it; a sweep script fills gaps for the
   opcodes that are safe to send (reply length, status on a wrong length, state unchanged,
   controller still up).
3. **Keep-and-mark on the board.** Flash `68d20be` (Analog In 2 on ADC1), calibrate both
   inputs by loopback, flash the new build: points kept, flags bit 6 set, residual measured;
   deadband save, restart, Analog In 1 commit (mark stays); Analog In 2 commit and clear (mark
   gone); failed paths. Clear both inputs at the end.
4. **Timing and noise by mode.** For Standard, 2P imaging and each display path (all-on,
   stream 0x32, SD pattern open loop at several rates, show-frame, closed loop, PSRAM frame if
   the panels have one): 60 s records of frames, metronome counters, 1 ms samples, supply
   current. Limits: frame count within 1 frame of rate x time, no tick lost, no slot skipped,
   ISR below 40 us, input SD below 2 counts, no restart. Same with heavy USB traffic (pattern
   download during a display). The noise-by-group finding (sample number mod 7) gets longer
   records and two host poll rates, to test the USB-beat guess.
5. **Soak.** 2 h of short trials in random order (open loop, closed loop, stream, all-on,
   mode changes, Stop in the middle), checks after every trial; then 30 min each of the three
   main displays. Both the bench build and `v2-async-performance`.
6. **Bugs.** Each one: smallest fix, offline tests, Codex review, commit, flash, the failing
   test again, then the tests around it.
7. **Report**, with what passed, what failed and was fixed, what is still open, and the board
   state.
