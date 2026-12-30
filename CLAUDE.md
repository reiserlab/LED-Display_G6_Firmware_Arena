# Arena-Firmware guidance for AI assistants

G6 Arena Controller firmware (Teensy 4.1). All builds, flashes, tests, and
bench tools run through **pixi** -- there is no separate manual toolchain
setup. See `README.md` for protocol/architecture details; this file is
about how to actually run things and how the repo is wired together for
that purpose.

## Prerequisites

Only [pixi](https://pixi.sh/) needs to be installed. The first `pixi run
<task>` in a fresh checkout fetches PlatformIO, the Teensy toolchain, and
Python automatically.

## Builds and boards

There is **one build per supported board** (since 2026-12-30), each with every
subsystem that board has. The board is selected at **build time** by an
`-DARENA_HW_*` flag -- there is no runtime detection or fallback. Building
without the flag fails to compile on purpose (see the `#error` in
`src/constants.h` and `src/ArenaConfig.h`).

| Board | Environment | Flags | In the build |
|---|---|---|---|
| arena_10-10 v2 (v2.1.2: USB-C power input with a FUSB302 PD controller, eFuse power-good and current monitor, Qwiic jack) | `arena-10-10-v2` | `ARENA_HW_10_10`, `ARENA_10_10_V2`, `PERF_ASYNC_FRAME`, `POWER_INPUT_PD_AT_BOOT`, `BENCH_PANEL_RAW`, `PANEL_IDENTITY_AT_BOOT` | USB-C PD at start-up, power input 0x9A / 0x9B (`src/PowerInput.*`), Qwiic bridge, LED scan 0xDA / 0xDB, raw panel message 0xD7, panel identity read after start-up |
| arena_10-14 (same grid and CS map as the 10-10; Qwiic jack; no PD controller, no current monitor) | `arena-10-14` | `ARENA_HW_10_14`, `PERF_ASYNC_FRAME`, `BENCH_PANEL_RAW`, `PANEL_IDENTITY_AT_BOOT` | as above without the power input, PD and LED scan. Not yet run on a 10-14 board |
| arena_10-10 v1.1.7 | `arena-10-10-v1` | `ARENA_HW_10_10`, `PERF_ASYNC_FRAME` | kept, not developed, not a target of the bring-up test |

All three have 4 rows x 10 columns (40 panel positions; per-board config in
`src/hw/ArenaConfig_10_10.h` / `_10_14.h`) and extend `env:teensy41-base`. The
first two are the builds the bring-up test runs against, on the way to a
release candidate. Never flash the v2 build on a v1.1.7 board. The first two
read the panels' identity after start-up: a panel whose firmware lacks the v3
query shows the PE04 glyph when asked.
`tests/test_build_matrix.py` pins the three environments, their flags and their
pixi tasks: change it together with `platformio.ini`, `pixi.toml` and this
table.

A host tells the builds apart at run time: `GET_CONTROLLER_INFO` (0xC2) feature
bits (16 power input, 18 LED scan, 19 raw panel message; `src/constants.h`) and
the board id in byte 15 of the operating-mode record (0x1E): 1 = 10-10 v1.1.7,
2 = 10-10 v2, 3 = 10-14. The id is the board the firmware was **built for**,
not a hardware detection. An opcode a build lacks ends a running display and
lights the error glyph on the arena (in 2P imaging mode the arena goes dark
instead), so check the bit and never probe with a command.

Every build is non-blocking (`-DPERF_ASYNC_FRAME`): everything periodic runs on
one timer, the metronome (`src/Metronome.h`): the spread send of the panel
pairs, the Analog In and supply-current conversions, and the operating modes
(`src/OperatingMode.h`, `0x1D` / `0x1E`). Its rate is one build constant,
8 kHz. README.md, "Operating modes and the metronome". Non-blocking is the
frame send, not the whole loop: the panel presence scan waits 50 ms for each
absent panel and a fingerprint step can block for seconds.

**Retired on 2026-12-30** (environments and tasks only; the source behind their
flags is still in `src/`, built by nothing): the blocking builds, the
`DEBUG_SERIAL` environments, arena_12-18 (`ARENA_HW_12_18`), G6_2x10
(`ARENA_HW_2_10`, the CSHL course controllers) and the other 10-10 v2 variants.
They are on the `main` branch on GitHub (all but the LED-scan variant of
2026-12-30, which is only in this branch's history). Do not add an environment
back without being asked. **Before a build from `main` goes on a calibrated
controller, note its calibration** (`pixi run python scripts/analog_cal.py PORT status`):
older firmware drops Analog In calibration points that a newer build saved
(`docs/analog-in-sampling.md`). Michael's direction: work on non-blocking builds only, and prefer
configuration over separate code paths.

`src/ArenaConfig.h` is a thin selector that includes the right per-board
header based on the flag. `src/constants.h` selects `panel_count_per_frame_row/col`
and the board id the same way. Everything else (SPI mode, block byte counts,
command opcodes) is shared and lives outside the `#if` blocks.

## pixi tasks

Every build has the same three tasks; keep them in sync if you add a build
or change what any of them does.

```
pixi run build-10-10-v2     # compile only (arena-10-10-v2)
pixi run deploy-10-10-v2    # compile and upload
pixi run monitor-10-10-v2   # USB serial monitor, logs to log/ (-- --port X to override)

pixi run build-10-14        # arena-10-14
pixi run deploy-10-14
pixi run monitor-10-14

pixi run build-10-10-v1     # arena-10-10-v1
pixi run deploy-10-10-v1
pixi run monitor-10-10-v1
```

`deploy-*` uploads to whichever Teensy answers, so unplug the other
controllers first. Where that cannot be done, flash by serial number: build,
then
`pixi run python -u bench-10-10-v2/flash_one.py <serial> .pio/build/<env>/firmware.hex`
(macOS only; it checks which board is in its bootloader, but the loader itself
cannot pick one, so nothing else may flash or press a program button
meanwhile). After any flash read the build back, about 13 s later:
`pixi run python -u bench-10-10-v2/controller_snapshot.py <port>` and check the
commit and the dirty flag (`build record`: flags 0xFC = clean tree), the board
id (`OperatingMode(... board_id=...)`) and the feature bits. The three builds
of one commit differ only in the last two. The snapshot sends commands: it
ends a running LED scan.

There is no `DEBUG_SERIAL` environment. For the `DBG_PRINTF` output (see
`constants.h`'s `DBG_PRINTF` macro) add the flag for one build:
`PLATFORMIO_BUILD_FLAGS=-DDEBUG_SERIAL pixi run build-10-10-v2` (compiles for
all three builds; not run on a board; the v2 build then has 57 KB for the
stack instead of 97 KB). The prints are muted until a host turns them on
(`SET_DIAG_OUTPUT`, 0xC3, argument 1; off after every start). The `[spi] CIPO` rows of displayed
frames come from the blocking frame transfer only (`SpiManager.cpp`'s
`transferFrame`, which a non-blocking build calls only for the dark frames at
Stop), so `pixi run all-on-serial` and `pixi run multi-capture` need the
blocking debug build of `main` (`teensy41-10-10`); with a build from here they
report NO DATA. Both tools show all-on at the all-on range in force.

Other pixi tasks. **The automated suite formats the SD card**
(`PURGE_MEMORY`) and changes stored settings; `pixi run test-serial -- <paths>`
still runs the whole suite. For one file use
`pixi run pytest <file> --transport=serial`, and know what that file does:
`tests/test_sd_files.py`, `tests/test_lab79_sd.py` and
`tests/test_lab82_ao_lut.py` format the card by themselves.

```
pixi run test                       # = test-serial (default automated suite)
pixi run test-serial                # HIL pytest suite over USB-CDC, excludes visual
pixi run test-tcp -- --ip 10.0.0.x  # same, over TCP
pixi run test-serial-visual         # guided visual tests; needs a human at the arena
pixi run test-tcp-visual -- --ip 10.0.0.x
pixi run -e debugad3 test-serial-ad3   # AD3-instrumented tests (needs Digilent WaveForms)
pixi run webserial                  # serve the Arena Console web UI + open a browser
pixi run all-on-serial -- --port /dev/ttyACM0   # USB-CDC CIPO bench tool
pixi run multi-capture              # dual-port CIPO + panel SPI_DIAG capture
```

All test/tooling tasks are board-agnostic at the pixi layer -- they just
talk to whatever is plugged in and flashed. A test run that is interrupted can
leave a stored setting changed (active rows, calibration): read a snapshot
afterward. `tests/test_arena_12_18_column_sweep_visual.py` is skipped (no build
with 12 columns).

**The pytest suite opens a serial port by itself.** Any test that takes the
`transport` fixture makes `tests/conftest.py` find an attached arena and open
it, even when you only wanted the offline tests of a mixed file. To run
without touching a controller, name only files that have no hardware tests
(`tests/test_stage1_host.py`, `tests/test_metronome_codec.py`,
`tests/test_panel_tail_codec.py`, `tests/test_panel_reply_codec.py`,
`tests/test_pattern_rows_codec.py`, `tests/test_telemetry_codec.py`,
`tests/test_bench_tools.py`, `tests/test_build_matrix.py`), or pass
`--transport=tcp` with no `--ip` (the hardware tests then fail before any port
is opened).

## Adding a new board

The plan is one build per board, with boards of the same design differing by
configuration only (10-10 v3 and 10-14 v2 are expected to share their
hardware). Only 10-column designs are supported.

1. Derive the new board's CS/panel map (see `src/hw/ArenaConfig_12_18.h`'s
   header comment for how that one was net-traced from the KiCad
   schematics) and its panel grid geometry.
2. Add `src/hw/ArenaConfig_<name>.h` with `panel_set_count` and
   `panel_sets[]`, following the existing files' shape exactly (they
   rely on being `#include`d inside `ArenaConfig.h`'s `namespace AC { ... }`
   block, with `PanelSet` already declared -- don't include them directly).
3. Add an `#elif defined(ARENA_HW_<NAME>)` branch to `src/ArenaConfig.h`
   and to the geometry block in `src/constants.h`, with the next free board
   id (a number is never reused) and what the board has (`qwiic_present`,
   power input).
4. Add one `arena-<name>` environment to `platformio.ini`, extending
   `env:teensy41-base` with `-DARENA_HW_<NAME>`, `-DPERF_ASYNC_FRAME` and the
   flags of the subsystems the board has.
5. Add the matching `build-<name>` / `deploy-<name>` / `monitor-<name>`
   tasks to `pixi.toml`, and the build to `tests/test_build_matrix.py`.
6. Update the table above, `README.md`'s Build section, and the board table
   of the host tools that read the board id.

## Gotchas specific to this repo

- **Frame-size constants are part of the wire protocol.** A streamed frame
  (`STREAM_FRAME_CMD`) carries the active rows only: its length must be the
  prefix plus `ArenaRows::panels()` blocks of the 2-level or the 16-level size
  (`handleStreamCommand` in `CommandProcessor.cpp`). The number of rows in use is
  a stored setting (`GET_ACTIVE_ROWS` 0xD2 / `SET_ACTIVE_ROWS` 0xD3, kept in
  the Teensy's EEPROM across uploads). Any host software that streams frames
  (webDisplayTools, maDisplayTools, the pytest suite's frame builders) must
  match. What a host sees otherwise: a wrong length gets status 1 "Bad
  stream-frame size" and **the display goes dark**; a frame longer than the
  receive buffer is dropped before the command is read (a timeout); a frame
  with a range byte above 6 gets status 1 and the display stays as it was.
- **SCK on bus B0 shares a pin with `LED_BUILTIN`** (Teensy D13) on every
  board. Never `digitalWrite(LED_BUILTIN, ...)` for
  status -- it glitches the SPI clock. Use `ETH_LED` or another spare GPIO.
- **`enterAllOff()` pushes an explicit all-dark frame three times**
  rather than just stopping transmission, because panels run in
  Persistent mode and hold their last received frame. If you add a new
  idle/safe-state path, follow the same pattern rather than assuming
  "stop sending" is enough to blank the display.
- **No runtime hardware autodetection.** The firmware cannot tell which board
  it runs on; it reports the board it was built for (0x1E byte 15) and the
  build (`GET_FIRMWARE_VERSION` 0xCB: commit, dirty flag, rows x cols). If a
  board behaves unexpectedly, read those first (`controller_snapshot.py`, not
  while an LED scan runs) rather than assuming a code bug.
- **arena_10-10 v2 power faults with a USB-C PD contract**
  (`bench-10-10-v2/validation-record.md`): releasing a large load at once
  makes the supply overshoot past the board's 5.40 V over-voltage lockout and
  the controller restarts (reset cause 0x1). The step that trips it depends on
  the supply: about 2.2 A on one charger measured and 1.7 A on another; other
  supplies are not measured. And a
  main-loop pass that blocks for more than about 15 ms while PD is on can make
  the source cut power. Keep bench all-on at a dim range, or expect restarts.
- **`pixi run deploy-*` can only soft-reboot a board whose firmware is
  still servicing USB.** The `teensy-cli` upload runs PJRC's
  `teensy_reboot -s` and then `teensy_loader_cli -w -s`; if the running
  firmware is hung or the board never enumerated, neither can reach it
  and the loader just sits at "Waiting for Teensy device...". The symptom
  text differs by OS ("Unable to soft reboot with USB error" on Linux,
  "Soft reboot is not implemented for Win32" / "for OSX" elsewhere, since
  `teensy_loader_cli`'s own `-s` only exists in its libusb build), but the
  remedy is the same everywhere: press the Teensy's program button or
  power-cycle it with the arena powered, then re-run the deploy task. The
  board only reaches the bootloader once the **arena is powered**, so an
  unpowered arena also looks like this hang. Nothing else may hold the
  serial port during the upload (Studio Web Serial, a `monitor-*` task,
  a test run), or the soft reboot never happens. The first attempt
  often ends in "error writing to Teensy" after the board has entered
  HalfKay (seen on Windows and macOS); running the same task again finds
  the bootloader already up and succeeds. `--upload-port`
  is ignored by the `teensy-cli` protocol on every OS. The `monitor-*`
  tasks find the arena's port themselves (`scripts/monitor.py`, by USB
  product string, then Teensy VID:PID) on every OS; pass
  `-- --port <device>` if more than one Teensy is attached.
