# Arena-Firmware guidance for AI assistants

G6 Arena Controller firmware (Teensy 4.1). All builds, flashes, tests, and
bench tools run through **pixi**; only [pixi](https://pixi.sh/) needs to be
installed, and the first `pixi run <task>` in a fresh checkout fetches
PlatformIO, the Teensy toolchain, and Python. See `README.md` for protocol and
architecture details; this file is about how to run things and how the repo is
wired together for that purpose.

## Builds and boards

There is **one build per supported board** (since 2026-12-30), each with every
subsystem that board has. The board is selected at **build time** by an
`-DARENA_HW_*` flag. Building without the flag fails to compile on purpose
(see the `#error` in `src/constants.h` and `src/ArenaConfig.h`).

| Board | Environment | Flags | In the build |
|---|---|---|---|
| arena_10-10 v2 (v2.1.2: USB-C power input with a FUSB302 PD controller, eFuse power-good and current monitor, Qwiic jack) | `arena-10-10-v2` | `ARENA_HW_10_10`, `ARENA_10_10_V2`, `PERF_ASYNC_FRAME`, `POWER_INPUT_PD_AT_BOOT`, `BENCH_PANEL_RAW`, `PANEL_IDENTITY_AT_BOOT` | USB-C PD at start-up, power input 0x9A / 0x9B (`src/PowerInput.*`), Qwiic bridge, LED scan 0xDA / 0xDB, raw panel message 0xD7, panel identity read after start-up |
| arena_10-14 (same grid and CS map as the 10-10; Qwiic jack; no PD controller, no current monitor) | `arena-10-14` | `ARENA_HW_10_14`, `PERF_ASYNC_FRAME`, `BENCH_PANEL_RAW`, `PANEL_IDENTITY_AT_BOOT` | as above without the power input, PD and LED scan. This build has not yet run on a 10-14 board |

Both have 4 rows x 10 columns (40 panel positions; per-board config in
`src/hw/ArenaConfig_10_10.h` / `_10_14.h`) and extend `env:teensy41-base`. They
are the builds the bring-up test runs against, on the way to a release
candidate, and read the panels' identity after start-up: a panel
whose firmware lacks the v3 query shows the PE04 glyph when asked. Never flash
the v2 build on a v1.1.7 board. The arena_10-10 v1.1.7 has no build here: its
last one is `arena-10-10-v1` at the tag `last-10-10-v1-build` (`e66fa08`), with
the host link of that time.

**Which build is on a controller.** The firmware cannot detect the board it
runs on; it reports what it was built for. `GET_FIRMWARE_VERSION` (0xCB) gives
the commit and the dirty flag, `GET_CONTROLLER_INFO` (0xC2) the feature bits
(16 power input, 18 LED scan, 19 raw panel message, 20 framed host link;
`src/constants.h`), and
byte 15 of the operating-mode record (0x1E) the board id: 1 = 10-10 v1.1.7,
2 = 10-10 v2, 3 = 10-14 (a build from `main` has no such record). If a board
behaves unexpectedly, read these first (the snapshot under "Flashing"; not
while an LED scan runs, which it would end) rather than assuming a code bug. An opcode a
build lacks ends a running display and lights the error glyph on the arena (in
2P imaging mode the arena goes dark instead), so check the bit and never probe
with a command.

**The host link is in frames** (version 2, since 2026-12-31; README.md, "Host
link"). A build with it does not answer the tools of an older build, nor the
other way around: use the tools of the checkout the controller was built from.
While a file upload is open only Stop, the upload commands and the reads run;
any other command gets status 15. An upload left open ends after 30 s, or with
`0x8D`. When commands seem to get lost, read `GET_LINK_COUNTERS` (`0x9C`) first.

Every build is non-blocking (`-DPERF_ASYNC_FRAME`): one timer, the metronome
(`src/Metronome.h`, 8 kHz, one build constant), paces the spread send of the
panel pairs and the Analog In and supply-current conversions, and the
operating modes (`src/OperatingMode.h`, `0x1D` / `0x1E`) build on it.
README.md, "Operating modes and the metronome". Non-blocking is the frame
send, not the whole loop: the panel presence scan waits 50 ms for each absent
panel and a fingerprint step can block for seconds.

**Retired on 2026-12-30** (environments and tasks only; the source behind their
flags is still in `src/`, built by nothing): the blocking builds, the
`DEBUG_SERIAL` environments, arena_12-18 (`ARENA_HW_12_18`), G6_2x10
(`ARENA_HW_2_10`, the CSHL course controllers) and the other 10-10 v2 variants.
They are on the `main` branch on GitHub (all but the LED-scan variant of
2026-12-30, which is only in this branch's history). Do not add an environment
back without being asked. Michael's direction: work on non-blocking builds
only, and prefer configuration over separate code paths.

`src/ArenaConfig.h` is a thin selector that includes the right per-board
header based on the flag. `src/constants.h` selects `panel_count_per_frame_row/col`
and the board id the same way. Everything else (SPI mode, block byte counts,
command opcodes) is shared and lives outside the `#if` blocks.

## pixi tasks

Every build has the same three tasks. `tests/test_build_matrix.py` pins the
environments, their flags and these tasks.

```
pixi run build-10-10-v2     # compile only (arena-10-10-v2)
pixi run deploy-10-10-v2    # compile and upload
pixi run monitor-10-10-v2   # USB serial monitor, logs to log/ (-- --port X to override)

pixi run build-10-14        # arena-10-14
pixi run deploy-10-14
pixi run monitor-10-14
```

### Flashing

- **`deploy-*` uploads to whichever Teensy answers**, so unplug the other
  controllers first (`--upload-port` is ignored by the `teensy-cli` protocol).
  Where that cannot be done, flash by serial number: build, then
  `pixi run python -u bench-10-10-v2/flash_one.py <serial> .pio/build/<env>/firmware.hex`
  (macOS only; it checks which board is in its bootloader, but the loader
  itself cannot pick one, so nothing else may flash or press a program button
  meanwhile).
- **Read the build back after any flash**, about 13 s later:
  `pixi run python -u bench-10-10-v2/controller_snapshot.py <port>`. Check the
  commit and the flags (`build record`: bit 0 set = built from a modified
  tree, bit 1 set = `DEBUG_SERIAL` build; 0xFC = clean, no debug), the
  board id (`OperatingMode(... board_id=...)`) and the feature bits; the two
  builds of one commit differ only in the last two. The snapshot sends
  commands: it ends a running LED scan.
- **The upload can only soft-reboot a board whose firmware is still servicing
  USB.** It runs PJRC's `teensy_reboot -s` and then `teensy_loader_cli -w -s`;
  if the running firmware is hung or the board never enumerated, neither can
  reach it and the loader sits at "Waiting for Teensy device...". The symptom
  text differs by OS ("Unable to soft reboot with USB error" on Linux, "Soft
  reboot is not implemented for Win32" / "for OSX" elsewhere), the remedy does
  not: press the Teensy's program button or power-cycle it with the arena
  powered, then run the task again. The board only reaches the bootloader once
  the **arena is powered**, so an unpowered arena looks like this hang too.
- Nothing else may hold the serial port during the upload (Studio Web Serial,
  a `monitor-*` task, a test run), or the soft reboot never happens.
- The first attempt often ends in "error writing to Teensy" after the board
  has entered HalfKay; a second attempt usually finds the bootloader up and
  succeeds (`flash_one.py` tries twice by itself). When `flash_one.py` stops
  with the target's state UNKNOWN (two failed attempts, or a loader that did
  not finish), do what its message says: power-cycle, read the build back,
  program again if it does not start.
- The `monitor-*` tasks find the arena's port themselves (`scripts/monitor.py`,
  by USB product string, then Teensy VID:PID); pass `-- --port <device>` if
  more than one Teensy is attached.

### Debug prints

There is no `DEBUG_SERIAL` environment. For the `DBG_PRINTF` output (the macro
is in `constants.h`) add the flag for one build:
`PLATFORMIO_BUILD_FLAGS=-DDEBUG_SERIAL pixi run build-10-10-v2` (compiles for
both builds; not run on a board; the v2 build then has 165 KB for the stack
instead of 173 KB). The prints are muted until a host turns them on
(`SET_DIAG_OUTPUT`, 0xC3, argument 1; off after every start) and come as
frames with request number 0.

The `[spi] CIPO` rows of displayed frames come from the blocking frame
transfer only (`SpiManager.cpp`'s `transferFrame`, which a non-blocking build
calls only for the dark frames at Stop). So `pixi run all-on-serial` and
`pixi run multi-capture` need the blocking debug build of `main`
(`teensy41-10-10`, GitHub `main` at `0742da6`; read the calibration gotcha
below first); with a build from
here they report NO DATA. Both tools show all-on at the all-on range in force.

### Tests and tools

Read these before running a test against a controller:

- **The automated suite formats the SD card** (`PURGE_MEMORY`) and changes
  stored settings, and `pixi run test-serial -- <paths>` still runs the whole
  suite. For one file use `pixi run pytest <file> --transport=serial`, and
  know what that file does: `tests/test_sd_files.py`, `tests/test_lab79_sd.py`
  and `tests/test_lab82_ao_lut.py` format the card by themselves, and others
  upload, rename or delete pattern files, some through the shared `pat`
  fixture of `tests/conftest.py`. Before a run on a card that matters, list
  the candidates and read them (a list to start from, not a proof; a spare
  card is the safe way):
  `grep -El 'PURGE_MEMORY_CMD|DELETE_PATTERN_FILE_CMD|upload|rename_file|[,(] *pat[,)]' tests/*.py`
- **The pytest suite opens a serial port by itself.** Any test that takes the
  `transport` fixture makes `tests/conftest.py` find an attached arena and
  open it, even when you only wanted the offline tests of a mixed file. To run
  without touching a controller, use `pixi run test-host`: it runs every test
  that needs none, and opens no port.
- **A test run that is interrupted can leave a stored setting changed.** Read
  a snapshot afterward (active rows, modes), and the calibration with
  `pixi run python scripts/analog_cal.py PORT status` (the snapshot does not
  read it).
- **TCP is not actively supported or tested; it worked in earlier firmware
  versions.** The builds here have no network service (the Ethernet library
  only supplies the MAC address); its code is in the history, last at `e66fa08`.
- `tests/test_arena_12_18_column_sweep_visual.py` is skipped (no build with 12
  columns).

```
pixi run check-commands             # opcodes and feature bits: firmware against tests/commands.py
pixi run test-host                  # every test that needs no controller
pixi run test                       # = test-serial (default automated suite)
pixi run test-serial                # HIL pytest suite over USB-CDC, excludes visual
pixi run test-serial-visual         # guided visual tests; needs a human at the arena
pixi run -e debugad3 test-serial-ad3   # AD3-instrumented tests (needs Digilent WaveForms)
pixi run all-on-serial -- --port /dev/ttyACM0   # USB-CDC CIPO bench tool
pixi run multi-capture              # dual-port CIPO + panel SPI_DIAG capture
```

All but the first two talk to whatever is plugged in and flashed. CI
(`.github/workflows/ci.yml`) runs those two and both builds.

### The simulator follows the firmware

`sim/` is a simulated controller built from `src/` (its `setup()` and `loop()`
too), for the Python tools, the tests and G6 Studio. GitHub's checks build and
test it on every pull request. **A firmware change that breaks it, or that makes
it wrong, brings the change of `sim/` in the same pull request**:

- A new `src/*.cpp` goes into `FILES` in `sim/build.py`.
- `src/QwiicBus.cpp` and `src/DmaCache.cpp` are mostly hardware, and the
  simulator has its own short form of them, as of the watchdog and the CPU load
  of `src/Health.cpp`. After a change there, `sim/test_linkage.py` fails until
  someone has compared the two and noted it with
  `python3 sim/linkage.py --reviewed`. Never note it without comparing.
- The panels follow the panel firmware (another repository): `sim/panel/` holds
  exact copies of its files that need no hardware, the rest is a model. Never
  edit the copies here. The check "Panel model follows the panel firmware"
  fails when that firmware changed on `main`, on any pull request.
- A command or a mode that only hardware can answer gets a line in
  `sim/README.md`, "What it cannot do".

`sim/README.md`, "When the firmware changes", has the steps.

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
   id (a number is never reused) and `qwiic_present`. The power input, PD and
   LED scan are tied to `ARENA_10_10_V2` today: a new board with that
   hardware needs those conditions widened, or it compiles without them.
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
  (`handleStreamCommand` in `CommandProcessor.cpp`). The number of rows in use
  is a stored setting (`GET_ACTIVE_ROWS` 0xD2 / `SET_ACTIVE_ROWS` 0xD3, kept
  in the Teensy's EEPROM across uploads). Any host software that streams
  frames (webDisplayTools, maDisplayTools, the pytest suite's frame builders)
  must match. What a host sees otherwise: a wrong length gets status 1 "Bad
  stream-frame size" and **the display goes dark**; a frame above the
  largest length (N 8125) is dropped before the command is read (a timeout); a frame
  with a range byte above 6 gets status 1 and the display stays as it was.
- **SCK on bus B0 shares a pin with `LED_BUILTIN`** (Teensy D13) on every
  board. The boot blink in `main.cpp` runs before the SPI bus starts; after
  that never `digitalWrite(LED_BUILTIN, ...)`, it glitches the SPI clock. Use
  a spare GPIO for status.
- **`enterAllOff()` sends an explicit all-dark frame three times** (with the
  Persistent opcode, so the panels hold dark) rather than just stopping
  transmission: a panel in Persistent display mode holds its last received
  frame. If you add a new idle or safe-state path, follow the same pattern
  rather than assuming "stop sending" is enough to blank the display.
- **A build from `main` can put a controller's Analog In calibration out of
  force.** The builds here mark the record they save (Analog In 2 is on the
  second converter; only a record that still holds Analog In 2 points of an
  older build keeps the old mark); the firmware on `main` (`0742da6`) reads a marked record
  as one of another raw scale and ignores the points of both inputs, and its
  next save makes that permanent. Before a `main` build goes on a calibrated
  controller, note the calibration
  (`pixi run python scripts/analog_cal.py PORT status`; a note, not a backup)
  and save nothing to the calibration while it is on: no commit, clear or
  deadband, and not `tests/test_analog_cal.py`. When the build from here is
  back, read the calibration again and compare it with the note. README.md's
  Build section has the rule in full.
- **arena_10-10 v2 power faults with a USB-C PD contract**
  (`bench-10-10-v2/validation-record.md`): releasing a large load at once
  makes the supply overshoot past the board's 5.40 V over-voltage lockout and
  the controller restarts (reset cause 0x1). The step that trips it depends on
  the supply: about 2.2 A on one charger measured and 1.7 A on another; other
  supplies are not measured. And a main-loop pass that blocks for more than
  about 15 ms while PD is on can make the source cut power. Keep bench all-on
  at a dim range, or expect restarts.
