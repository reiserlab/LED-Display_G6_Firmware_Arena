# G6 Arena Slim

G6 Arena Controller firmware (Teensy 4.1, two SPI buses, G6 panel protocol) for the **arena_10-10 v2**, the **arena_10-14** and the arena_10-10 v1.1.7: 40 panel positions in a 4x10 grid. One build per board, see [Build](#build).

Structurally based on G4.1-ArenaSlim: single main loop, no QP framework, same response framing, same G4 host command opcodes (with G6-dropped commands rejected).

Current capabilities:

- **G4 display Modes 2, 3, 4, and 5.** Mode 5 streams full arena frames over USB; Modes 2/3/4 play `.pat` files from the SD card (open-loop auto-advance, host-commanded frame, and AIN0 closed-loop velocity).
- **Command transport: USB-CDC serial.** Current builds accept commands over USB-CDC only. A second transport, TCP (port 62222, the same wire framing and command set), is in the source. **TCP is not actively supported or tested; it worked in earlier firmware versions.** In the current builds the network start is commented out in `src/main.cpp`, so a controller does not answer on TCP — see [TCP transport](#tcp-transport--not-actively-supported).
- **`get-controller-info` (0xC2)** capability handshake and a **controller error display** ("CE / NN" glyph) for SD/CRC/parameter faults.
- **`get-health` (0xCA)** read-only telemetry (loop/SD/SPI/USB counters, reset cause) plus a **reset-surviving breadcrumb** for soak-testing the Mode-3 streaming wedge (issue #50) — see [Health + breadcrumb](#health--breadcrumb-get-health-0xca).
- **`get-firmware-version` (0xCB)** compiled-in **build identity** (git SHA, branch, dirty flag, UTC build date, arena rows×cols) so any controller can be pinned to the exact build it runs — see [Build identity](#build-identity-get-firmware-version-0xcb).
- **Telemetry ring (`SET_TELEMETRY` 0xA8 / `GET_TELEMETRY_BLOCK` 0xA9)** — a 64 KiB reset-surviving OCRAM event log (every command with its receive time + reply status, every displayed frame change with SD-load and SPI times, every state change / error glyph / slow SD read; overwrite-oldest, heap-guarded) drained live over USB-CDC with framed chunks and an ack cursor — the last seconds before a hang, without touching the SD card — see [Telemetry ring](#telemetry-ring-set_telemetry-0xa8--get_telemetry_block-0xa9).
- **The board is chosen at build time** (`ARENA_HW_*`, see [Build](#build)) — the panel-set table and CS pin map of each board are baked in (`src/hw/`); the number of panel rows in use is a stored setting (`SET_ACTIVE_ROWS` 0xD3). Multi-arena lookup via [`g6_arena_configs.h`](https://github.com/reiserlab/Modular-LED-Display/blob/main/docs/development/g6_arena_configs.h) is deferred.
- **25 MHz SPI**, MSB-first, **CPOL=1 / CPHA=1 (Mode 3)** per [`g6_01-panel-protocol.md`](https://github.com/reiserlab/Modular-LED-Display/blob/main/docs/development/g6_01-panel-protocol.md) § SPI framing. (Panels accept up to 30 MHz; the build's clock is `spi_clock_speed` in `constants.h`, and `0xC5` sets another one, 1 to 30 MHz, until the next restart.)
- **G6 v2 `.pat` format** ([`g6_04-pattern-file-format.md`](https://github.com/reiserlab/Modular-LED-Display/blob/main/docs/development/g6_04-pattern-file-format.md)) is the on-disk file format the SD reader consumes.
- **No CIPO confirmation validation.** Panel echoes are clocked out on every transfer but not inspected.

> **Docs live in a separate repo.** The protocol/spec documents referenced here are in
> [`reiserlab/Modular-LED-Display`](https://github.com/reiserlab/Modular-LED-Display) under `docs/development/`, not in this firmware repo. Links below are absolute.

## Quickstart

**You only need [pixi](https://pixi.sh/) installed.** Everything else — PlatformIO, the Teensy
compiler, Python — is fetched automatically the first time you run a `pixi run` task. The one
optional extra is a **Chromium-based browser** (Chrome / Edge / Opera / Brave) for the
[Arena Console](https://reiserlab.github.io/webDisplayTools/arena_console.html) (a browser-based
Web Serial control panel) in step 4.

1. **Connect the controller.** Plug the Teensy 4.1 on the G6 arena into your computer via USB.
2. **Flash the controller firmware** with the one task for your board (nothing checks the
   board; see [Build](#build)):

   | Board | Command |
   |---|---|
   | arena_10-10 v2 | `pixi run deploy-10-10-v2` |
   | arena_10-14 | `pixi run deploy-10-14` |
   | arena_10-10 v1.1.7 | `pixi run deploy-10-10-v1` |
3. **Install the panels.** Add G6 panels running the most recent panel firmware from
   [`reiserlab/LED-Display_G6_Firmware_Panel`](https://github.com/reiserlab/LED-Display_G6_Firmware_Panel).
4. **Open the [Arena Console](https://reiserlab.github.io/webDisplayTools/arena_console.html)**
   in a **Chromium-based** browser (Chrome / Edge / Opera / Brave — Web Serial is not in Firefox
   or Safari).
5. **Connect to the arena.** Click **Connect to G6 Arena** and pick the correct serial port from
   the chooser (typically `/dev/ttyACM*` on Linux, `COM*` on Windows, `/dev/cu.usbmodem*` on
   macOS). Close any other program holding the port (e.g. `pixi run monitor-10-10-v2`) first.
6. **Light it up.** Click any command — **All On** is a good first test. From there try the
   other buttons, the **Stream** presets, or upload a `.bin`/`.pat`.

## Build

The toolchain (PlatformIO, the Teensy compiler, Python, …) is installed automatically by pixi the
first time you run a task — you don't install any of it yourself.

One build per supported board, each with every subsystem the board has (`platformio.ini`):

| Board | Environment | Content |
|---|---|---|
| arena_10-10 v2 | `arena-10-10-v2` | USB-C PD at start-up, power input record, Qwiic jack, LED scan, raw panel message, panel identity at start-up |
| arena_10-14 | `arena-10-14` | the same without the power input, PD and LED scan (that board has no PD controller and no supply current monitor) |
| arena_10-10 v1.1.7 | `arena-10-10-v1` | kept, not developed, not a target of the bring-up test: no power input, Qwiic, LED scan, raw panel message or identity sweep |

All three send frames without blocking (metronome, operating modes).

```
pixi run build-10-10-v2     # compile (arena_10-10 v2)
pixi run deploy-10-10-v2    # compile and upload
pixi run monitor-10-10-v2   # USB serial monitor (logs to log/)

pixi run build-10-14        # the same three for the arena_10-14
pixi run deploy-10-14
pixi run monitor-10-14

pixi run build-10-10-v1     # and for the arena_10-10 v1.1.7
pixi run deploy-10-10-v1
pixi run monitor-10-10-v1
```

Never flash the v2 build on a v1.1.7 board: nothing checks the board, and two pins the v2
build reads are open there. `deploy-*` uploads to whichever Teensy answers; with more than
one attached, unplug the others or flash by serial number (`bench-10-10-v2/flash_one.py`,
macOS only).

`pixi run deploy-10-14` had another meaning before 2026-12-30 (the blocking debug build).
What a controller that ran an older build gets with the new one: Analog In 2 is converted by
the second converter: stored calibration points of that input stay in force and `0xA7` flags
bit 6 asks for a new calibration of it; the panel identity is read after start-up (panels without the v3 query
show PE04). The active-rows setting (`0xD3`) and the other stored settings stay.

The first two are the builds the bring-up test is run against, on the way to a release
candidate; not released. Known open points: the `arena-10-14` build has not run on a 10-14
board; USB-C PD at start-up has two unsolved power faults (`platformio.ini` names them); the
identity sweep at start-up needs panel firmware with the v3 query (an older panel shows the
PE04 glyph). The `arena-10-10-v1` build has not run on a v1.1.7 board since the metronome
went in (2026-12-21).

Retired on 2026-12-30 (the environments and tasks only; the source behind their flags is
still there): the blocking builds, the `DEBUG_SERIAL` builds, arena_12-18, G6_2x10, and the
other 10-10 v2 variants. For the debug prints (`DBG_PRINTF` output) add the flag for one
build: `PLATFORMIO_BUILD_FLAGS=-DDEBUG_SERIAL pixi run build-10-10-v2` (compiles for all
three; not run on a board; in the v2 build it leaves 57 KB for the stack instead of 97 KB). The `[spi] CIPO` rows of displayed frames come from the blocking
frame transfer only, so `pixi run all-on-serial` and `pixi run multi-capture` need the blocking
debug build of the `main` branch on GitHub (`teensy41-10-10`); with a build from here they say
NO DATA. Every retired environment is on `main`, among them the v2 build that does not
negotiate USB-C PD at start-up (`teensy41-10-10-v2-async-performance`) and the G6_2x10 builds.
A G6_2x10 controller (the CSHL course controllers) stays on its `main` build: the v1 build
here with 2 active rows has not been tried on one.

**Before a build from `main` goes on any calibrated controller: note its Analog In
calibration, and save nothing to the calibration while that build is on it.**

- Note it with `pixi run python scripts/analog_cal.py PORT status`. This is a note for a
  later comparison, not a backup: nothing reads it back in.
- Why: the builds here convert Analog In 2 on the second converter and say so in the record
  they save. The firmware on `main` (`0742da6`, 2026-12-22) does not know that mark. At its
  start it takes such a record for one of another raw scale and puts the calibration points
  of **both** inputs out of force (the deadbands stay); `GET_ANALOG_CAL` (0xA7) then reads
  "not calibrated" and Mode 4 runs on the nominal scale without any fault shown.
- The stored record is unchanged until that build saves it: a calibration commit, a clear
  or a deadband (`0xA6`), also from a test (`tests/test_analog_cal.py` sets and restores a
  deadband) or from the advice to write the deadband again to repair a copy. After such a
  save the points stay out of force on every build, and the input must be calibrated
  again. Without such a save, flashing a build from here again brings the calibration back
  (from the code; not tried on a controller).
- Which records: every record that a build from here has saved (a calibration of either
  input, a clear, a deadband), also one whose points were taken long before. The one
  exception is a record that still holds Analog In 2 points taken with an older build: it
  keeps the old mark and `main` reads it as before.
- After the build from here is back, check `0xA7` against the note before an experiment.

Details: `docs/analog-in-sampling.md`, `src/constants.h` at `ai_cal_adc_tag`.

The `monitor-*` tasks work on Linux, macOS and Windows and pick the arena's serial port
automatically. If more than one Teensy is attached, name the port explicitly:
`pixi run monitor-10-10-v2 -- --port COM5` (or `/dev/cu.usbmodem*`, `/dev/ttyACM*`).

## Source files

All source files live in `src/`.

| File | Purpose |
|------|---------|
| `main.cpp` | Setup, main loop, interrupt priorities, SD mount |
| `MessageSource.h` | Abstract command-source / response interface |
| `NetworkManager.h/.cpp` | TCP server, G4 binary protocol parsing, response buffer |
| `SerialManager.h/.cpp` | USB-CDC command source (same framing as TCP) |
| `SpiManager.h/.cpp` | Dual SPI bus setup, panel-set table iteration, parallel transfers |
| `Metronome.h/.cpp` | Non-blocking builds: the one timer (8 kHz) that paces the spread send and converts Analog In and the supply current between sends; 1 ms averages (`MsAverage.h`) |
| `SpreadSchedule.h` | Where each panel pair of a frame goes on the metronome's ticks; late and skipped slot counts (pure logic, host-tested) |
| `OperatingMode.h` | The operating-mode table: panel display mode, refresh rate and tick source per mode (`0x1D` / `0x1E`) |
| `SdManager.h/.cpp` | SD mount, `/patterns/*.pat` listing, v2 header + frame CRC validation |
| `CommandProcessor.h/.cpp` | Arena state machine, command dispatch, Mode 2/3/4/5 service, refresh timer |
| `IspController.h/.cpp` | Single-panel SPI in-system programming, verify, presence probe, fingerprint |
| `PanelInventory.h/.cpp` | Boot fleet inventory (presence + firmware fingerprint); `0xD0`/`0xD1` wire format |
| `BootDiag.h` | Sentinel-prefixed boot diagnostics that can't corrupt the USB-CDC response stream |
| `Crc.h` | CRC-8/AUTOSAR (header, panel reply check) + CRC-16/CCITT (per-frame) |
| `PanelReply.h/.cpp` | Panel reply check: compares what every panel answers on every frame with the block it was sent, counts the result (`GET_PANEL_REPLY_STATS` 0xD4 / `SET_PANEL_REPLY_CHECK` 0xD5), logs to the telemetry ring |
| `ErrorGlyph.h/.cpp` | Composes the 20x20 "CE / NN" controller error frame |
| `G6PanelProtocol.h` | G6 v1 header/parity, opcodes, block sizes |
| `ArenaConfig.h` | Selects the board's panel-set table (`src/hw/ArenaConfig_*.h`) by the `ARENA_HW_*` flag |
| `constants.h` | Hardware constants, panel geometry, timing, SD/Mode-4/error constants |
| `commands.h` | `ArenaCommands` enum (G4-compatible, G6-dropped commands marked) |
| `Version.h` | Build identity constants (git SHA / branch / dirty / date) injected by `scripts/build_version.py`; reported by `GET_FIRMWARE_VERSION` (0xCB) |
| `Telemetry.h/.cpp` | 64 KiB OCRAM telemetry ring (CMD / FRAME / STATE records), crash-dump keep-or-init at boot, ack-cursor drain for `SET_TELEMETRY` (0xA8) / `GET_TELEMETRY_BLOCK` (0xA9) |

## Host command protocol

Same wire framing as G4.1-ArenaSlim, accepted on USB serial (earlier firmware also accepted it over TCP):

- **Incoming binary:** `[length, cmd, params...]`
- **Incoming stream:** `[0x32, len_lo, len_hi, frame_data...]` — no `analog_x`/`analog_y` bytes (G6 dropped these)
- **Response:** `[length, status(0=ok), echo_cmd, payload...]` — `payload` is an ASCII message for most commands, or raw bytes for machine-readable ones (e.g. `GET_CONTROLLER_INFO`)

Unknown opcodes reply with `status = 1` and raise a `CE 01` error glyph.

The full, current opcode list (host→controller and controller→panel) lives in
[`g6_03-controller.md`](https://github.com/reiserlab/Modular-LED-Display/blob/main/docs/development/g6_03-controller.md#command-registry)
§ Command Registry — not duplicated here, so it can't drift out of sync with `commands.h` the
way an inline table would. `commands.h` is the source of truth for opcode values; the spec doc
tracks it and is updated alongside firmware changes.

### Replies, and what ends a pattern upload

**Keep reading replies.** The controller has one reply buffer per transport. A reply
normally goes to the USB send buffer at once, so commands written back to back are answered
in order (`tests/test_qwiic_i2c.py` writes 60 in one piece and reads 60 replies). When the
host does not read and the USB send buffer is full, a reply waits in that one buffer, the
next command is still read and run, and its reply is written over the waiting one: a command
ran and its reply is gone. The safe pattern is one command, read its reply, then the next;
the hosts of this project do that.
Measured on a 10-10 v2 controller from macOS (2026-12-31, `bench-10-10-v2/reply_flood_check.py`,
firmware-version queries written in one piece, reading from 0.5 s later), replies not
received of 1, 10, 100, 500 and 2000 queries, in three runs within 40 minutes: 0, 0, 0, 2, 0;
then 0, 0, 10, 4, 3 (the host computer was busy); then 0, 0, 1, 30, 5 (in this run a command
after each write showed that no reply came late). The tool counts what the host received;
it does not show where a reply went. No count is safe.

**A pattern upload (`SET_PATTERN_FILE` 0x85) that was accepted ends in one of three ways:**

| What happens | The controller | Reply |
|---|---|---|
| All announced bytes arrive | closes the file | status 0 |
| The SD card refuses a write | removes the file, discards the rest of the announced bytes for up to 5 s | status 1, "SD write error (card full?)" |
| No byte for 30 s | removes the file, discards input for up to 5 s more | status 1, "Upload timeout" |

Until one of these, every byte that arrives is file data. The controller does not check
that the removal worked: after a card fault the file may still be there.

**Known fault, not fixed: a USB host that stops in the middle of an upload.** The controller
does not notice that the program closed the port, so the upload stays open until 30 s have
passed without a byte, and input is discarded for up to 5 s more. Every byte that arrives
starts the 30 s again. A program that opens the port in that time has its first bytes taken
as the rest of the file: its command is not run. When those bytes complete the announced
count, the upload ends with status 0, and the new program reads `02 00 85` as the reply to
its own command. A file with wrong content is then on the card: the staging file for index
0, the pattern itself for another index. Seen on a 10-10 v2 controller on 2026-12-31 with a
gap of 0.5 s and of 0 s between close and open; `bench-10-10-v2/upload_cutoff_check.py`
shows it (the tool writes the card's staging file; read its notes first).

- What a host can do today: check the echo byte of every reply. A reply that echoes another
  opcode is not the answer to the command, and it does not say whether the command ran.
  If an upload may have been left open, send nothing for 40 s: every byte sent keeps it
  open and becomes file data, and left alone it ends by itself. Discard what arrived in
  that time, then send a read this build has and check its echo. Before repeating a
  command that changes something (a delete moves the indices of the files after it), read
  the state it would change. A staging file left by this fault is written over by the next
  upload to index 0.
- A change that ends the upload when the host's serial control lines (DTR, RTS) change was
  written on 2026-12-31 and not taken in. It needs a decision first: what the controller
  does with input that arrives while DTR is down.
- An upload that was refused (display running, index out of range, SD open failed) has its
  announced bytes discarded in one blocking call of up to 15 s, from whichever program
  sends them. A command or an upload header that was cut off before it was complete is
  dropped after 250 ms, and input is then discarded until the line has been quiet for 20 ms.
- An upload to an existing index removes the old file first, so an upload that ends in any
  way but the first leaves that pattern missing.

**Known fault, not fixed: a command left unfinished takes the next bytes.** A short command
is `[length, opcode, arguments]`, with no start marker and no check sum. When fewer bytes
arrive than the length byte announced, the controller waits for the rest. Whatever the host
writes next is that rest, also when it is a new command. Over USB serial the controller
drops an unfinished command, with no reply, once more than 250 ms have passed since it last
read a byte, and then discards input until it has seen 20 ms with no byte.

| The host wrote | and then, before the part is dropped | The controller runs |
|---|---|---|
| `02 FF` (all on, the range byte missing) | `01 30` (Stop) | `02 FF 01`: **all on at range 1**, half of full light. The `30` is left over as the length byte of a command of 48 bytes |
| `02` (a length byte alone) | `01 30` (Stop) | `02 01 30`: opcode 0x01, **the controller restarts** |
| `01` (a Stop cut after its first byte) | `01 30` (Stop) | `01 01`: a whole restart command, **the controller restarts** |

So a Stop that a host sends to clean up after a write it gave up can light the arena, and
it stops nothing. Every command without arguments starts with the byte `01`: as the missing
argument of an all on it is range 1, as an opcode it is the restart, and in a file index it
is the high byte: an unfinished delete of the staging file, `03 86 00`, becomes a delete of
pattern 256, which a full card has. The restart command does not check its length. What
follows the first row:

- The range 1 stays as the all-on range in memory: a later all on without a range byte
  uses it.
- As long as the host keeps writing within 250 ms of its last byte, its commands are the
  payload of the left-over `30` and get no reply. A host that repeats Stop every 100 ms
  gets no reply 23 times; the 24th Stop completes 49 bytes with opcode 0x01, and the
  controller restarts.

**No wait of the host is a protection in every case.** The 250 ms run from the main-loop
pass that read the last byte to a later pass that finds no new byte. They start again when
the command before the part is released, which a file transfer can delay by seconds. While
the main loop is held up, a Stop written seconds after the part is read together with it.
The loop is held up, a step at a time, by the panel scan and the sweeps after a restart
(they end about 13 s after it on the bench arena with 20 of 40 panels) and by a panel scan
or sweep the host asked for; one step can take about 3.4 s, and steps follow each other.
The discarding after a drop also ends only when the loop has seen the 20 ms: a Stop
written before that is lost without a reply.

How it is known: `tests/test_serial_framing_host.py` compiles `src/SerialManager.cpp` on
the host and shows each case above at the framing, with a model of a held-up loop. What
the command code then does (the reply "All-On Received", a mode record with a display
running at range 1, the reply "rebooting") was run on 2026-12-31 on the simulated
controller, the firmware's command code built for the host (branch
`claude/one-simulator-trial`, firmware source of `4e66698`). It was not tried on a
controller.

What a host can do today lowers the chance; it does not exclude the fault, and no reply
proves what ran. This is for short commands. When a pattern upload may have been left open,
send nothing and follow the 40 s rule above: a Stop sent into an open upload is file data.

- Write every command whole, in one write, and do not give one up in the middle.
- After a short command that was cut short, send nothing for 0.35 s (G6 Studio's hardware
  bridge does this), and for longer when the controller may be busy with its panels. Then
  send Stop.
- Read the reply to that Stop. Status 0 with echo `30`: a Stop ran. Status 1 with echo
  `30`: the display is stopped and Analog Out did not answer, so its voltage is not known.
  A reply that echoes another opcode is not the answer to the Stop; it may belong to the
  command that ran in its place (echo `FF` with status 0: an all on) or to an earlier
  command. No reply: the Stop was lost, or swallowed, or it ran and its reply was lost.
  In the last two cases what ran is not known: wait 0.35 s and send Stop again; commands
  repeated faster feed the left-over byte.
- Then read the state before going on: the mode record (`0x1E`) for a running display and
  the all-on range in memory, and the file list before a delete. The mode record does not
  show what the panels show or what the outputs give.

A real fix needs a command frame that marks its start and checks its content. That changes
the wire format and waits for a decision. A restart command that checked its length would
remove the restarts of the second row and of the repeated Stops, not the third row and not
the all on.

### PSRAM replay (`DISPLAY_PSRAM_INDEX` 0x3A) — test command

Show a frame that the panels hold in their own PSRAM. This is a **test
command**: it addresses the stored frames by a flat index and knows nothing
about patterns (which frames belong together, a start position inside a
pattern, direction). The host steps through frames by sending the command
again. A command set for experiments comes with the panel storage work.

| Command | Request | Effect |
|---|---|---|
| `DISPLAY_PSRAM_INDEX` 0x3A | `[04 3A index_lo index_hi range]` | the controller asks every panel, at the refresh rate, for stored frame `index` at brightness `range`, in the current panel display mode (triggered and gated modes show it only on their trigger or gate) |

- **`range` is required** (0 to 6: 0 = full, each step halves the light;
  [issue #40](https://github.com/reiserlab/LED-Display_G6_Firmware_Arena/issues/40)).
  A command of any other length is refused: status 1 and the `CE` glyph for a
  bad payload length. A range above 6 is refused with the bad-parameter
  glyph; nothing is sent. Firmware before feature bit 14 took a duty (0 to
  255) in this byte.
- The controller sends one 5-byte block per panel: V2 header `02`/`82`,
  panel opcode `0x60` to `0x63` (low two bits = the panel display mode, as for
  pixel frames), index u16 LE, range. The index-only opcodes `0x50` to `0x53`
  are no longer sent.
- **Hosts gate on 0xC2 feature bit 14** (`range_byte`). With bit 5 alone the
  last byte is a duty; firmware without bit 5 accepts the same three bytes,
  ignores the last one and answers status 0.
- The controller does not know how many frames the panels hold, which panel
  firmware they run or what they stored, and does not check the index.
  Status 0 means the request is being sent, not that a frame is shown.
- The latest index wins: a command that arrives before the previous index
  was sent replaces it. A host that steps faster than the refresh rate skips
  frames.
- **Long chip-select hold for these blocks.** A 5-byte block at 25 MHz keeps
  chip-select low for under 3 µs, and a panel sometimes misses so short a
  pulse: it then reads two blocks as one message, shows `PE03` for 3 s and
  ignores the replay meanwhile (bench 2026-12-13: about one glyph per 8000
  blocks, on every panel). The controller therefore holds chip-select low for
  at least 50 µs after a block of 8 bytes or less (`CS_HOLD_SHORT_BLOCK_NS` in
  `constants.h`; 0 = off). Pixel frames are not affected. The cost is 50 µs
  per panel set per frame: 0.5 ms with 10 sets, 1.2 ms with 24, so a PSRAM
  replay cannot run faster than about 1500 Hz (10 sets) or 700 Hz (24 sets),
  and a higher refresh rate is accepted but not reached. In the non-blocking
  build the hold is a busy wait in the DMA interrupt (50 µs each). Tested at
  400 Hz. The panel-side fix (latch the chip-select edge) would let this go.
- `PSRAM_PLAY` (0x3B, controller-side auto-advance through `start`, `count`
  at `fps`) was removed with the same change; it now answers as an unknown
  command. The value is retired, not free.

### Boot sequence and panel inventory

1. **Power settle.** `SpiManager::begin()` waits `panel_power_settle_ms` before touching the SPI
   peripherals or any CS line, so panel supplies are up before the controller drives the bus.
2. **Presence scan.** About 3.5 s after reset (with the late boot blank), every panel gets a
   `COMM_CHECK` liveness probe; an absent panel costs ~50 ms, not a stall. A host that starts
   a display before that step cancels the boot scan and owns the inventory from then on: `0xD1`
   reports `presence_valid` clear until the host rescans with `0xD0` when idle, so a pending
   boot scan never lands in an inter-trial gap.
3. **Fingerprint sweep.** From the main loop, one panel per pass, and only
   while the display is stopped: `ISP_ENTER` + `ISP_VERIFY_CRC` CRCs each panel's running app
   flash, over `/firmware/panel.bin`'s length when that image is on SD (so it doubles as a
   match check), else over a 64 KB prefix. No panel reboot. Each step runs inside the
   long-operation watchdog window (a step on an unresponsive panel can take ~3.4 s).

`DEBUG_SERIAL` builds log the result at boot, e.g.
`[boot] panel fw: all 40 panels identical, crc 0x1A2B3C4D over 131072 B (= SD panel.bin)`.
Hosts read it with **`GET_PANEL_INVENTORY` (0xD1)** and rescan with **`PANEL_INVENTORY_SCAN`
(0xD0)**, both gated on feature bit 0 (`panel_inventory`) of the `GET_CONTROLLER_INFO` feature
bitmap; the request/reply layout is specified in `src/PanelInventory.h`.

### Display modes

| Mode | Name | Behavior |
|---|---|---|
| 2 | Open loop | Load frames from SD and auto-advance at `frame_rate` |
| 3 | Show frame | Host sets the frame index via `SET_FRAME_POSITION` |
| 4 | Closed loop | Integrate AIN0 (D14) velocity at 500 Hz to advance frames — `fps = V · gain/10` (`gain` is a signed int16 in tenths of fps per volt: 10 = 1 fps/V, 1000 = 100 fps/V; the loop input is Analog In 1, or Analog In 1 − Analog In 2 with trial-params `param[12] = 1`; EWMA-smoothed input, per-board calibration + deadband from the 0xA6/0xA7 record when present). With Analog In 1 active in the background sampler (0x90, [docs/analog-in-sampling.md](docs/analog-in-sampling.md)) the loop takes every second 1 kHz sample instead of converting for itself |
| 5 | Streaming | Host streams raw arena frames (the `0x32` path); no SD access |

Mode is selected by the `TRIAL_PARAMS` payload (`mode`, `pattern_id`, `frame_rate`, `gain`, `init_pos`; see `commands.h` / `CommandProcessor.cpp` for the byte layout, which is still being reconciled with the host). Mode 1 (TSI Position Function) is **not** implemented — it is a v2 / PSRAM feature.

**What a trial owns.** A trial's duration (`TRIAL_PARAMS` Duration, ticks of 10 ms; 0 = no end) and its per-trial range (`param[11]`) belong to that trial and end with it. A `0x70` while the trial runs is part of the trial, whatever its mode: a Mode 2 or 4 trial goes on as Mode 3, and the end time and the range stay. Stop (`0x30`), all-off (`0x00`), all-on, a streamed frame, a PSRAM frame and the error glyph end the trial: the display they start is not cut by the old end time, and a later `0x70` on the still open pattern gets the range byte stored in the file. A new trial sets its own end and range. (Before 2026-12-30 a trial stopped early left its end time armed, and a display started inside the remaining time went dark when it passed.)

### Operating modes and the metronome (non-blocking builds, feature bit 15)

The non-blocking builds (`PERF_ASYNC_FRAME`) have one timer, the metronome
(`src/Metronome.h`). Its rate is one build constant, 8 kHz
(`metronome_hz` in `src/constants.h`). Everything periodic happens on its ticks.

- **Spread send.** A frame period is a whole number of ticks. A frame's panel
  pairs (one chip select = one panel on each SPI bus) go out on evenly spaced
  ticks, at most one per tick (`src/SpreadSchedule.h`): at 8 kHz and 400
  frames/s, 20 panels use every second tick and 30 panels three ticks in four.
  (The schedule follows from the rate: at a slower rate set with `0x16` the
  pairs are spread over the whole longer period.) The main loop
  hands the next frame to a second buffer; the tick interrupt takes it at the
  next frame boundary, or sends the frame on display again. Frames are whole:
  one that started is sent to its last pair. When a display stops or is
  replaced (Stop, a new trial, all-on, a reset) the rest of the frame in
  flight is sent at once, one pair per tick; Stop lets no further frame
  start before it turns the outputs off, then sends the dark frames. The
  frame clock starts on the tick where the first frame of a display is ready.
  Pattern playback (open loop) sets its own clock from that moment, 0.5 ms
  ahead of the frame boundaries (`playback_lead_us` in `src/constants.h`; half
  a refresh period until 2026-12-30), so each frame is handed over
  before the boundary it is due at. The SD card is not in that time:
  the main loop reads the frame that is due next ahead of time, in the passes
  after the frame before it was handed over, and at the step of the clock
  only copies it, sets the display mode and range in its blocks, writes the
  frame-number output and hands it over (about 0.2 ms for the largest frame,
  40 panels at 16 levels, 8120 bytes). The frame-number output on Analog Out
  therefore changes at the step: at a frame rate that divides the refresh
  rate, about 0.45 ms before the frame's first panel pair goes on the wire
  (an estimate, not measured at the output: the step starts 0.5 ms before,
  measured 0.43 to 0.50 ms, and the write of the converter follows the copy
  and the patches). A frame whose read ahead failed is read at the step and
  is then always a refresh period late. The lead is not smaller
  because the step itself takes 0.2 ms, half of it that write, and the main
  loop was seen busy for up to 0.14 ms when the step was due (a lead of
  0.2 ms gave late frames on the bench); a frame
  handed over after its boundary goes out a refresh period late. The read itself takes 0.46 ms when the
  frame follows the last one in the file and 0.85 to 1.2 ms when it does not
  (the wrap of a pattern, every frame of a pattern played backward); it has
  the frame period less that 0.2 ms: 2.3 ms at 400 frames/s. Only that step
  of the playback takes the frame read ahead; `0x70`, a new trial and every
  other display read the card themselves. A frame that is not ready in time
  goes out a refresh period late or more, and the frame before it is sent
  again; a card that stalls for longer than a frame period makes the
  playback step over frames to keep its clock. No counter shows a late
  frame, the telemetry FRAME records do (an interval longer by one or more
  refresh periods; flags bit 2 says the frame was read ahead). A frame rate
  that does not divide the refresh rate has long intervals by design: the
  frame goes out at the first boundary after it is due (133 frames/s at
  400 Hz: intervals of 7.5 ms and, about once in 133 frames, 10 ms). Bench
  2026-12-30, `debug/overnight-test-results-2026-12-30.md`.
  The rule counts
  ticks, not time: a pair that is on the wire for longer than a tick takes
  two or more, and a frame that then does not fit its period loses frame
  starts (counted in `0x95`; the display command is still accepted). At the
  build's SPI clock (25 MHz) a pair is on the wire for about 93 us of the
  125 us tick, and 20, 30 and 40 panels fit at 400 frames/s (16-level blocks
  of 203 bytes; 40 panels use every tick). With a slower clock set with
  `0xC5` (below about 16 MHz by arithmetic, not measured, a pair is longer
  than a tick) 40 panels do not fit: every second frame start is dropped
  while a pair takes two ticks, more at still slower clocks.
- **Analog In and supply current.** Converted between sends, never during one,
  and averaged into one sample per millisecond, whether or not a display runs.
  The two analog inputs are converted at the same moment (Analog In 1 on
  ADC1, Analog In 2 on ADC2), once per tick, and taken as a pair. On a board
  with the supply-current input every seventh tick is a slow slot: both
  inputs rest and the supply current is converted (a second slow signal, such
  as a supply voltage, has room there on ADC1). So a 1 ms sample is the mean
  of 7 conversions of each input (6 in one millisecond of seven) and of one
  of the supply current (two in one of seven); without a slow signal, of 8.
  Seven, because no frame length is a multiple of it: the slow slots take
  every tick of a frame in turn, each once in 7 frames at any refresh rate,
  and not always the same point of the load ripple (`src/MsAverage.h`). That
  is the schedule: a slot whose conversion is skipped (a panel pair too long
  for its tick) is not made up for. The
  calibration record says which converter its Analog In 2 points were taken
  on; points from before this scheme (2026-12-22, taken on ADC1) stay in
  force (3 to 6 mV off on the one board measured, positive voltages only), and
  `GET_ANALOG_CAL` (0xA7) sets flags bit 6: repeat the calibration of Analog
  In 2 (`docs/analog-in-sampling.md`).
  `0xA4`, `0xA5`, Mode 4 and the `0x90` log use these samples;
  `GET_ANALOG_SAMPLES` (0x97) reads the last 4096 of them. Sampling never
  stops: the `0x90` mask selects only the channels that are logged. The
  supply-current window of `0x9B` is made of the same 1 ms means. Sample
  numbers are 32-bit and wrap after 49.7 days of uptime (not handled;
  `0xFFFFFFFF` as a start number means "the latest").
- **Operating mode.** `SET_OPERATING_MODE` (0x1D) selects one row of
  `OpMode::table`, only while the display is stopped:

  | Value | Mode | Panel display mode | Refresh |
  |---|---|---|---|
  | 0 | Standard (after boot) | one-shot | 400 /s |
  | 1 | 2P imaging | triggered | 400 /s; an error makes the display dark, no glyph |

  There are two modes (decision of 2026-12-21): the brightness range 0 to 6
  is the one way to dim, and mode values 2 and above are refused. In 2P imaging
  use ranges 0 to 4 with the panels' default Triggered table: ranges 5 and 6
  are accepted there but are brighter than 1/32 and 1/64 (measured on the
  panels 2026-12-21, kept as a documented limit). `0x1B` and
  `0x16` still work; when the panel display mode or the refresh
  rate then differs from the selected row, the mode reads back as custom
  (0xFF). Persistent and Gated are reached only that way. "Dark on error"
  follows the mode last selected, also in custom: Triggered set with `0x1B`
  under Standard still shows the glyph, and one-shot set with `0x1B` under 2P
  imaging still goes dark. The `0x1E` record is version 2 (version 1 was the
  four-mode table of the same day, never flashed: there 1 was Dim and 3 was
  2P imaging). `0x16` takes only a rate that divides the metronome rate and leaves
  one tick per panel pair (0 is refused); a change of the active rows (`0xD3`) drops a rate
  set with `0x16` that the new panel count cannot send. All frame types
  refresh at the mode's rate (the blocking builds keep 1200 /s for 2-level
  frames). 2P imaging: where the controller would show its own error glyph,
  the display goes dark instead; the error is in the command's reply and in
  telemetry. Not covered: a streamed frame refused for its range (the display
  stays as it was; one of the wrong size stops the display, as before) and
  the panels' own error glyphs.
- **A display that cannot start is not acknowledged.** All-on, a streamed
  frame, `0x3A` and the pattern commands reply status 1 and leave the display
  dark when the refresh cannot start (the metronome did not start at boot).
- **Counters.** `GET_METRONOME` (0x95): ticks, lost ticks (must stay 0),
  frames, late slots (a pair sent after its tick), skipped slots and frames (a
  frame not finished at the next frame boundary keeps going and the frame due
  there is dropped), conversions taken, skipped and missed. `SET_METRONOME`
  (0x94) bit 0 clears them.
- **Telemetry FRAME records.** `t_us` is the moment the frame's first pair
  went on the wire; `spi_us` is the length of the frame sent before it (first
  slot to last pair), not of the frame itself.
- **Board id.** Byte 15 of the `0x1E` record is the board this firmware was
  built for: 1 arena_10-10 v1.1.7, 2 arena_10-10 v2, 3 arena_10-14,
  4 arena_12-18, 5 G6_2x10 (`src/constants.h`). It comes from the build
  flags, not from the hardware: a build flashed on the wrong board reports
  the build's board.
- **Faults.** A panel pair that does not finish within 100 ms, or a metronome
  whose tick count does not move for 100 ms, stops the main
  loop and the watchdog resets the controller, also with a static display.
  The metronome does not start when the timer and DMA interrupts do not all
  have the same priority (telemetry `timer_fail`, code 2).
- **Frame-start output.** A Digital IO port in role 3 (`0xAC`) rises at the
  first slot of a frame and falls when its last pair was sent.

The byte layouts are in `src/commands.h` and `tests/metronome_codec.py`. The
blocking builds have none of this: they keep the refresh timer, the 2 kHz
analog-in timer and feature bit 15 clear.

### Health + breadcrumb (`GET_HEALTH`, 0xCA)

[Issue #50](https://github.com/reiserlab/LED-Display_G6_Firmware_Arena/issues/50): during Mode-3
host streaming (`SET_FRAME_POSITION` 0x70 at 100–286 Hz over USB-CDC) the controller sometimes
degrades from ~2 ms to 100–500 ms per command and never recovers without a power cycle.
`GET_HEALTH` is the read-only, O(1), no-SD-I/O opcode a soak harness polls (~1 Hz, and after a
fault) to see the controller's side of that. Advertised by **capability bit 7 (`0x80`)** in
`GET_CONTROLLER_INFO` (0xC2). Request `[01 CA]`; framed reply `status 0` + a 66-byte
little-endian payload (`src/Health.h`, `CommandProcessor::handleGetHealth`; Python decoder in
`tests/test_health.py`):

| Off | Type | Field | Meaning |
|---|---|---|---|
| 0 | u8 | `ver` | payload schema version, `1` |
| 1 | u8 | `flags` | bit0 `sd_mounted`, bit1 `pattern_open`, bit2 `display_active` (state ≠ ALL_OFF), bit3 `breadcrumb_valid` |
| 2 | u32 | `uptime_ms` | `millis()` |
| 6 | u32 | `loop_count` | `loop()` iterations since boot |
| 10 | u32 | `loop_max_us` | longest `loop()` iteration since boot |
| 14 | u32 | `loop_max_1s_us` | longest iteration in the most recent *completed* 1 s window (rolling, firmware-maintained) |
| 18 | u32 | `sd_reads` | `SdManager::readFrame()` calls since boot |
| 22 | u32 | `sd_read_max_us` | longest `readFrame()` since boot |
| 26 | u8 | `sd_err` | SdFat card `errorCode()` (0 = none; the driver's cached last error, not a card query) |
| 27 | u32 | `sd_err_data` | SdFat card `errorData()` |
| 31 | u32 | `frames_sent` | frames pushed to panels (same counter as `GET_FRAMES_SENT` 0x33) |
| 35 | u32 | `isr_count` | refresh-timer ISRs since boot (non-blocking builds: frame starts) |
| 39 | u32 | `cmd70_count` | `SET_FRAME_POSITION` commands received since boot (rejected ones included) |
| 43 | u8 | `state` | `ArenaState` (0 ALL_OFF, 1 ALL_ON, 2 STREAMING_FRAME, 3 OPEN_LOOP, 4 SHOW_FRAME, 5 CLOSED_LOOP, 6 PSRAM_PLAY, 7 ERROR_DISPLAY) |
| 44 | u16 | `cur_frame` | current frame index |
| 46 | u32 | `reset_cause` | `SRC_SRSR` captured once at boot, then cleared so the next boot reports only its own cause |
| 50 | u8 | `prev_breadcrumb` | previous boot's `last_op` (see codes below; 0 = idle / none) |
| 51 | u32 | `prev_breadcrumb_us` | `micros()` stamp of that op in the previous boot |
| 55 | u8 | `prev_breadcrumb_arg` | opcode when `prev_breadcrumb` = 4 (command dispatch), else 0 |
| 56 | u8 | `prev_slow_op` | previous boot's single slowest op |
| 57 | u32 | `prev_slow_us` | …and its duration |
| 61 | u8 | `slow_op` | this boot's single slowest op so far |
| 62 | u32 | `slow_us` | …and its duration |

Breadcrumb op codes (`Health::LastOp`): `0` idle, `1` SD `readFrame`, `2` SPI `transferFrame`,
`3` USB-CDC response write (`flushResponses`), `4` command dispatch (opcode in the arg byte),
`5` SD `openPattern`.

Semantics:

- **Nothing is clear-on-read.** Counters and maxima are cumulative since boot; a poller diffs
  successive samples. `loop_max_1s_us` is the only rolling value.
- **Breadcrumb.** Each potentially blocking call site stores its op code + `micros()` immediately
  before the call and resets to idle after (innermost call wins when nested; the dispatch mark
  brackets every handler). The record lives in uninitialized OCRAM (one cache line just below
  PJRC's `CrashReport` area, flushed on every write) with a magic word + checksum, so it
  **survives `SYSTEM_RESET` (0x01, `SCB_AIRCR` SYSRESETREQ) and a CPU lockup reset, but not a
  power-on** — after a power cycle `breadcrumb_valid` is 0 and every `prev_*` field is 0. Because
  a host-commanded reset is itself a dispatched command, `prev_breadcrumb` after a 0x01 reads
  `4` / `0x01`; the `*slow_op` / `*slow_us` fields carry the "what was wedging" answer.
- Hot-path cost per mark/clear is a few stores, one `micros()`, and a one-line dcache flush;
  `handleSetFramePosition`'s SD/timer logic is untouched beyond the counter and marks.

### Watchdog, sub-op / ISR breadcrumbs, CrashReport passthrough (diagnostic build, 2026-09-12)

The #50 wedge reproduced on the ring build (`c47ee68`, 15:44 ET) and was captured through the
bootloader route: breadcrumb `OP_CMD`/`0x70` stamped 3.3 ms after the last `FRAME` record, no
STATE records or slow SD reads in the tail, total USB silence, **no reboot** (so not a plain CPU
fault — the core's fault handler reboots 8 s later). `clear()` after a nested op leaves `OP_IDLE`,
so `OP_CMD`/`0x70` means the loop stopped **between `Health::mark(OP_CMD)` in
`handleBinaryCommand` and `Health::mark(OP_SD_READ)` in `loadFrame`** — the `handleSetFramePosition`
preamble (`patternOpen` check, `spi_.disarmRefreshTimer()` = `IntervalTimer::end`, index store) — OR
the main loop was preempted forever by an ISR-level spin / an interrupts-disabled wait / LOCKUP.
This commit adds three things so the next occurrence answers that:

**1. Hardware watchdog (RTWDOG / `WDOG3`, 2 s).** `Health::watchdogBegin()` runs LAST in `setup()`;
`Health::loopTick()` refreshes it every `loop()` iteration — **never from an ISR**; the bounded
main-loop spins that can outlast 2 s (`sendRaw`'s 5 s/2 s waits, `drainBulkData` up to 15 s on a
rejected 0x85/0xE0, the synchronous 0xE0 upload loop with its 30 s idle deadline) kick from inside,
deadlines unchanged. The one **unbounded** spin, `SpiManager::transferPanelSet`'s
`while (!dmaComplete_)`, is deliberately NOT kicked — if the SPI DMA completion ever fails to
arrive, the watchdog is what gets us out, and `wdog_pc` will point at it. On expiry the
RTWDOG asserts a system reset through the SRC (`SRC_SRSR` bit 7 `wdog3_rst_b`, already in
`GET_HEALTH.reset_cause` and in the telemetry `STATE(boot).code`), which is the same reset domain as
`SYSRESETREQ`: OCRAM2 (`0x20200000..`) is not powered down, so the **telemetry ring and the
breadcrumb survive exactly as they do for `SYSTEM_RESET`** (PJRC's CrashReport relies on the same
property). Bench verification: `SET_TELEMETRY` flags **bit4 + bit5 = starve** stops the kicks (the check lives inside
`watchdogKick()`, so every kick path honours it) → reset in 2 s → `GET_HEALTH` must show
`wdog_flags` bit1 (previous reset was the watchdog), bit2 (PC captured), `breadcrumb_valid`, and the
ring's `boot_count` incremented with the pre-reset records intact. **Clock gate — the bench finding on the first flash (`wdog_flags = 0x49`, config failed):** the RTWDOG's
bus clock is gated at boot (`imxrt.h`: *WDOG3 requires `CCM_CCGR5_WDOG3`*) and the Teensy core's
`startup.c` never opens it, so every unlock/CS write was silently ignored. `rtwdogProgram()` now sets
`CCM_CCGR5 |= CCM_CCGR5_WDOG3(ON)` first, records the CS reset default once (`wdog_cs_boot`), then
follows the NXP order — unlock key(s) → `TOVAL`, `WIN`, `CS` **immediately** (no polling inside the
128-bus-clock window) → wait `RCS` (≤ 2 LPO clocks) — and verifies the readback (`EN`, `TOVAL`)
before declaring success; the refresh key width follows the `CMD32EN` bit actually in effect
(32-bit `0xB480A602`, or `0xA602`/`0xB480`). Programming: `CS =
CMD32EN | CLK(LPO 32 kHz) | PRES(/256) | UPDATE | INT | EN`, `TOVAL = 250` (125 Hz ticks → 2.000 s),
unlock `0xD928C520` (or the 16-bit pair `0xC520`, `0xD928` when CMD32EN is clear);

**Fourth bench round (320e26d) — two points fit a line; the 500 Hz conclusion was wrong.** `TOVAL`
1000 expired **6.37 s** after the last kick; `TOVAL` 254 had expired in 0.52 s. Slope
(1000 − 254)/(6.37 − 0.52) = **127.5 Hz** — the comparator runs at exactly the rate `WDOG3_CNT` reads
(32.768 kHz ÷ 256; the CNT measurement was right) — and intercept **≈ 190 ticks (~1.5 s)**: expiry ≈
(`TOVAL` − 190)/127.5 s, as if the counter already held ~190 ticks at the moment kicks stop. The
mechanism is not identified yet (does the refresh not zero the counter? are refreshes only honoured
intermittently — e.g. one per N counter ticks?), so this build (a) **calibrates**
`TOVAL = tick_hz × seconds + 190` with the tick rate measured at boot (`444` ≈ 2.0 s, `4000` ≈ 30 s;
fallback 127 Hz), and (b) **instruments the kick path**: `WDOG3_CNT` is read immediately before and
after every refresh and the min/max since boot are in the ver 5 tail. Expected readings if refreshes
zero the counter: `cnt_after_min/max` = 0..1 and `cnt_before_max` = the longest loop gap in ticks
(a 129 ms SD read ≈ 16). `cnt_after_max` ≈ 190 would mean the refresh does *not* zero the counter
(it resets to some base); `cnt_before_max` ≈ 190 with small `after` values would mean refreshes are
being ignored for ~1.5 s at a time. Bench check: a starve must now drop the port ≈ 2.0 s after the
reply. The paragraph below records the (wrong) intermediate conclusion for the audit trail.

**Third bench round (54b57d0) — the counter you can read is not the counter that expires.** With
the CNT-measured rate (127 Hz = 32.768 kHz ÷ 256) `TOVAL` was set to 254 for "2.0 s", yet the starve
reset still came 0.52 s after the reply — `TOVAL` 254 expiring in ≤ 0.5 s means the comparator runs at
≥ 500 Hz (= 128 kHz ÷ 256, or 32.768 kHz ÷ 64), **4× the rate `WDOG3_CNT` reads advance at**. The RT1060
RM calls `CLK = 01` the 32 kHz LPO, which matches what CNT shows but not what the timeout does; whether
CNT reads are decimated or the comparator is fed differently cannot be told from software. Conclusion
and what the firmware does: `TOVAL` is derived from the **empirical expiry rate**
`Health::watchdog_tick_hz = 500` (`1000` ticks = 2.0 s, `15000` = 30 s); the CNT measurement stays
in the health tail as a diagnostic (`wdog_tick_hz`, expect ~127). Bench check for the constant: a
starve (`SET_TELEMETRY 0x31`) must now drop the CDC port **~2.0 s** after the reply (+0.3 s to
re-enumerate); if it is 8 s the two rates are the same after all and the constant should be 127.

**Second bench round (86eeb4a) — two more findings, both fixed here.** (a) **The tick is ~500 Hz, not
128 Hz:** the "LPO" feeding the RTWDOG on this silicon is 128 kHz, so `TOVAL = 250` expired in
~0.5 s (the starve test's CDC port vanished 0.5 s after the reply) — short enough to clip SdFat's
1 s busy timeouts. `Health::begin()` now arms the RTWDOG early with a long provisional `TOVAL`
(`0xFFFF`, > 2 min) so the whole boot is protected but never clipped, and `watchdogBegin()` (end of
`setup()`) measures the counter (`WDOG3_CNT` edge-synced, ≥ 64 ticks or 400 ms) — reported as
`wdog_tick_hz` — and programs `TOVAL` for 2.0 s / 30 s (see the third round above for why the
measured rate is a diagnostic only and the timing uses the empirical 500 Hz). (b) **`wdog_flags` bit6 was a false negative:** `RCS` is already 1 in the reset
default and after any earlier configuration, so a spin on it returned before the reconfiguration
latched and the `TOVAL` readback still showed the old value. Success is now judged from the `EN` +
`TOVAL` readback after a 300 µs settle (RCS is advisory), with one retry using the other unlock key
width. Observed CS values: reset default `0x2520`; after programming **`0x35E0`** (CMD32EN, PRES,
RCS, CLK=LPO, EN, INT, UPDATE); after a **watchdog reset `0x31E0`** — the block keeps its registers
across the reset it causes (EN still set, RCS clear), which is why the early arm first refreshes a
still-running watchdog before reprogramming it. `UPDATE=1` keeps it reconfigurable: **runtime disable** (flags bit4 + bit6) and the
nesting-safe **long-operation window** `watchdogSuspend()/Resume()`, which re-programs `TOVAL` live
to **30 s** (3750 ticks) for the operation and back to 2 s afterwards — the watchdog is **never
fully off** during SD format / ISP / image upload, only slower. Every reprogramming (unlock →
TOVAL → CS → RCS) is a few µs with IRQs masked and refreshes the counter immediately. Both spins
are bounded — a mis-programmed RTWDOG can never brick boot. If a reprogramming FAILS the hardware
state is unknown: it is reported as still armed (`wdog_flags` bit6 "last reprogramming failed"),
`watchdogSuspend/Resume/SetEnabled` return false, and the caller proceeds anyway after appending a
telemetry `STATE(telemetry, code 0xEE, arg = opcode)` so the trace shows it.
Compile-time switch `HEALTH_WATCHDOG` (default 1). **Pre-reset PC capture:** `INT=1` raises
`IRQ_RTWDOG` (priority 0) 128 bus clocks before the reset; the naked ISR stores the stacked
**PC/LR of the preempted context** (the hung main loop, or the ISR that was spinning) into the
**separate ISR/watchdog record** (`wdog_pc`/`wdog_lr`/`wdog_stamp_us`, `wdog_fired = 1`,
`isr_last = 3`) and seals it. Limits: an equal-priority
ISR (the LPSPI IRQs are also priority 0) or an interrupts-disabled spin cannot be preempted — then
only the reset happens and `isr_last`/`prev_breadcrumb` carry the answer. Long synchronous handlers
open the 30 s window for their dispatch: `PURGE_MEMORY` 0x8F (SD format), `G6_PROGRAM_PANEL` 0xC8 /
`G6_VERIFY_PANEL` 0xC9 (ISP), `GET_SD_ARCHIVE` 0x8A (entry collection), `SET_FIRMWARE_FILE` 0xE0
(synchronous image upload). Everything else must finish in well under 2 s — a 129 ms SD read is
fine. **Watchdog policy bits are applied only when `SET_TELEMETRY` bit4 ("watchdog bits present")
is set**; a plain logging enable/disable (`0x01` / `0x00`) never touches the watchdog.

**2. Finer breadcrumbs.** Sub-ops inside the 0x70 handler, `op_arg = 0x70`: `6 OP_CMD_DISARM`
(around `disarmRefreshTimer`), `7 OP_CMD_PRELOAD` (before `loadFrame`), `8 OP_CMD_ARM`
(`armRefreshTimer`), `9 OP_CMD_RESPOND` (`sendResponse`). The main-loop breadcrumb keeps its v1
layout. **ISR / watchdog record**: a SEPARATE 32-byte OCRAM line at `0x2027FF20` (below the
breadcrumb at `0x2027FF40`) with its own magic `'H6IR'` + checksum — `isr_last` (set at entry /
cleared at exit of `SpiManager::refreshISR` = 1 and `SpiManager::dmaISR` = 2, 3 = watchdog ISR),
`isr_count`, `wdog_fired`, `wdog_pc`, `wdog_lr`, `wdog_stamp_us`. It is written and sealed ONLY
from interrupt context (under a brief IRQ mask so nested ISRs cannot leave a stale checksum) and
harvested at boot independently of the breadcrumb: a main loop caught mid-`mark()` (checksummed
fields dirty) can no longer invalidate the PC capture, and vice versa. SdFat/USB ISRs live in the
core and are not hooked.
`GET_HEALTH` is now **ver 6, 140 B** — offsets never move; tails appended (ver 2: 66–88, ver 3: 89–96, ver 4: 97–105, ver 5: 106–113, ver 6: 114–139).

**CPU load estimate (ver 6, always on).** `loop()` never sleeps, so the load is the share of each
window spent above the idle floor: per section, cycles minus passes × the shortest pass seen this
boot. It includes time spent waiting inside a section (SPI transfer, slow SD read) and interrupt
time. It shows how much of the loop is still free and where the rest goes; it is not a deadline
check. Limits (no idle floor after a boot straight into streaming, sections follow `loop()` not
subsystems, long operations drop a window) are in `src/Health.h`, "CPU load ESTIMATE". Values are
for the last completed window.

| Off | Type | Field | Meaning |
|---|---|---|---|
| 114 | u16 | `busy_permille` | all sections together, permille of the window; 1000 = no time at the idle floor |
| 116 | u16 | `busy_permille_max` | highest window since boot |
| 118 | u16 | `isr_permille` | time inside wrapped interrupts (already included in `busy`) |
| 120 | u16 ×5 | `section_permille` | busy share of: input, commands, display (SD + SPI), background, output |
| 130 | u32 | `loops_per_s` | loop passes per second |
| 134 | u16 | `window_ms` | length of that window; 1000 when the loop is healthy, longer under heavy load |
| 136 | u16 | `windows` | completed windows since boot (saturates); 0 = nothing published yet |
| 138 | u16 | `windows_dropped` | windows dropped because one section ran over 6 s (cycle counter wrap) |

Ver 2–5 tails:

| Off | Type | Field | Meaning |
|---|---|---|---|
| 66 | u8 | `prev_isr_last` | ISR the previous boot was inside when it died (0 none, 1 refresh, 2 dma, 3 wdog, 4 usb, 5 sdhc, 6 lpspi, 7 pit) |
| 67 | u32 | `prev_isr_count` | ISR entries in the previous boot |
| 71 | u32 | `prev_wdog_pc` | stacked PC captured by the watchdog pre-reset IRQ (valid when `wdog_flags` bit2) |
| 75 | u32 | `prev_wdog_lr` | stacked LR at that moment |
| 79 | u8 | `wdog_flags` | bit0 armed, bit1 previous reset was the watchdog, bit2 previous boot captured pc, bit3 compiled in, bit4 long-op window (30 s) active, bit5 starving (test), bit6 last RTWDOG reprogramming failed (state unknown) |
| 80 | u8 | `isr_last` | this boot: ISR currently inside (live) |
| 81 | u32 | `isr_count` | this boot: ISR entries |
| 85 | u32 | `wdog_kicks` | this boot: watchdog refreshes |
| 89 | u32 | `wdog_cs_boot` | (ver 3) raw `WDOG3_CS` as found before the first programming — this silicon's reset default, expected `0x2520` (UPDATE, CLK=LPO, RCS, CMD32EN) |
| 93 | u32 | `wdog_cs_now` | (ver 3) live `WDOG3_CS` readback: EN bit7, UPDATE bit5, INT bit6, CLK bits 8–9, RCS bit10, ULK bit11, PRES bit12, CMD32EN bit13, FLG bit14 |
| 97 | u32 | `wdog_tick_hz` | (ver 4) measured `WDOG3_CNT` tick rate — ~127 Hz on this silicon, and per the two-point bench fit also the comparator's rate (fallback 127 if unmeasurable, `wdog_verify` bit3) |
| 101 | u32 | `wdog_toval_now` | (ver 4) live `WDOG3_TOVAL` = `tick_hz × s + 190` offset ticks: `444` = 2.0 s normally, `4000` = 30 s inside a long-op window |
| 105 | u8 | `wdog_verify` | (ver 4) last programming: bit0 RCS timeout (advisory), bit1 EN mismatch, bit2 TOVAL mismatch, bit3 tick-rate measurement fell back to 127 Hz, bit4 retried with the other unlock key width |
| 106 | u16 | `wdog_cnt_before_max` | (ver 5) `WDOG3_CNT` read just **before** a refresh, max since boot — the longest gap between kicks, in ticks |
| 108 | u16 | `wdog_cnt_after_min` | (ver 5) `WDOG3_CNT` read just **after** a refresh, min since boot — 0..1 if the refresh zeroes the counter |
| 110 | u16 | `wdog_cnt_after_max` | (ver 5) … max since boot — anything large means refreshes are not zeroing / not being honoured; this is the field that should explain the ~190-tick anomaly |
| 112 | u16 | `wdog_cnt_now` | (ver 5) live `WDOG3_CNT` |

The telemetry `STATE(boot).arg` low byte gains **bit1 = previous boot ended in the watchdog ISR**
(bit0 stays `prev_valid`; high byte = previous breadcrumb op).

**3. `GET_CRASHREPORT` 0xCC.** `[01 CC]` → the raw **128 B** at `0x2027FF80..0x20280000`: PJRC's
`arm_fault_info_struct` `{len@0, ipsr@4, cfsr@8, hfsr@12, mmfar@16, bfar@20, ret@24, xpsr@28,
temp(float)@32, time@36, crc@40}` (`len` is in **words**: 11 when a fault is recorded, 0 when none. That RAM can hold arbitrary bytes after an upload or a power-up, so at boot the firmware zeroes the record when `len` is neither 0 nor 11. A record with `len` 11 is never changed: check its CRC, a mismatch means a damaged or interrupted capture) followed by PJRC's own breadcrumb
words at `0x2027FFC0`. Readable without `DEBUG_SERIAL`; **never cleared by this read**. Caveat: the
`DEBUG_SERIAL` boot banner prints `CrashReport`, and the core's `printTo` clears it — so the debug
build hands over an already-cleared record; the performance build preserves it until the next fault.
Gate on **0xCB `flags` bit 3** (`crashreport`, also implies `GET_HEALTH` ver 2) — not on bit 2: a
rollback to the ring build c47ee68 has the ring but neither 0xCC nor the v2 tail.

**Deferred (recorded, not planned for this diagnostic build):** temp-file pattern replacement;
a recovery-mode boot path / consecutive-watchdog-reset failure counter; a versioned crash envelope
wrapping breadcrumb + ISR record + CrashReport; ISR hooks bracketing core driver code (SdFat, USB,
LPSPI/DMA); dual ring headers.

**Investigated and dropped:** the ELF string `beginCycles` from `IntervalTimer::beginCycles` is the
symbol name; `cores/teensy4/debug/printf.h` compiles `printf(...)` to nothing unless
`PRINT_DEBUG_STUFF` is defined, and `objdump` shows no call out of `beginCycles` — no `_write`
override is needed. `platformio.ini`: `-DDEBUG_SERIAL` belongs to `[env:teensy41]` only; the
performance env carries no `build_flags`.

### Free-running refresh timer (wedge #5 fix candidate, 2026-09-13)

**Evidence.** Wedge #5 (23:51, build 4860fef) was the first one caught by the watchdog:
`prev_breadcrumb = OP_CMD_DISARM / 0x70`, `prev_isr_last = 3` (the core was preemptible),
`prev_wdog_pc = 0x212F4` = `IntervalTimer::end()` at `str r1, [r3, #8]` — the `channel->TCTRL = 0`
store into the PIT — `lr = 0x212EB`. Two readings fit: the **leading mechanism** is the core's `IntervalTimer::end()` race (see "The core
race" below — a null-callback PIT interrupt storm starving the main context exactly at that store);
the **alternative** is a peripheral-bus hang on the PIT write itself (USB and SD queue behind it, no
fault because nothing faults). The kind 8/9 ring records at the next capture decide between them. Independently, at 286 Hz
`SET_FRAME_POSITION` the display was starving: every 0x70 disarmed and re-armed the refresh timer,
which **restarts the refresh period** on each command, so with a 3.5 ms command interval against a
3.33 ms period the tick rarely fired before the next restart (~20 displayed frames/s).

**Change.** `SpiManager::armRefreshTimer` is now **idempotent** — it tracks the rate the PIT channel is
running at and does nothing when asked for the same rate; a different rate re-begins the channel.
A **valid, steady-state 0x70 never touches the PIT**: `handleSetFramePosition` validates,
`loadFrame`s into `frame_buf_`, sets `state_ = SHOW_FRAME`, arms only when entering SHOW_FRAME from
another state or when the refresh rate differs, and replies. `showError()` (a rejected 0x70), rate
changes and state transitions still program the PIT — now through the guarded disarm below. FRAME telemetry is unchanged (it is emitted at the
transfer). **Audit of disarm/arm sites:**

| Site | Before | Now | Why |
|---|---|---|---|
| `handleSetFramePosition` (0x70, per command) | disarm + arm | **none in steady state** (idempotent arm at state entry / rate change only; a rejected 0x70 still goes through `showError`) | the hot path; the churn that wedges #2–#5 sat in |
| `handleDisplayPsramIndex` (0x3A, per index) | disarm + arm | idempotent arm only | same per-command churn on the PSRAM path |
| `SET_REFRESH_RATE` (0x16) | disarm + arm | arm (re-begins only if the rate changed) | rate change is the point |
| `enterPatternMode` (trial start, 0x08/0x03) | disarm + arm | **kept** (guarded) | explicit transition semantics — the display pauses while the pattern opens and the geometry (GS2/GS16) may change; not a concurrency guard (the PSRAM paths change `block_byte_count_` without disarming) |
| `enterStreamingFrame` (0x32 size/state change) | disarm + arm | kept (guarded; already gated on `need_rearm`) | explicit transition: stream geometry / rate change |
| `enterAllOn`, `showError`, `enterAllOff` (STOP) | disarm (+ arm) | kept (guarded); STOP's disarm carries the `OP_CMD_DISARM` crumb (arg 0) | explicit transitions: all-on / glyph / display off |

**ISR breadcrumb coverage (same commit).** The one interpretation-killer for a watchdog PC is an
interrupt storm at a priority the main loop cannot preempt — the core's `usb_isr` (USB-CDC), USDHC
(SdFat's SDIO), or an LPSPI IRQ. At the end of `setup()`, `wrapDriverVectors()` saves the handler
found in `_VectorsRam` for `IRQ_USB1` / `IRQ_SDHC1` / `IRQ_LPSPI3` / `IRQ_LPSPI4` and installs a thin
trampoline that marks `isr_last` = **4 usb / 5 sdhc / 6 lpspi** (and **7 pit** via `Health::wrapPitVector`, see below) on entry (nesting-safe: exit restores
the previous id) and counts entries. These use `Health::isrEnterLite`: a byte store, a count, and an
incremental XOR update of the record checksum — **no cache flush** per interrupt; the memory copy is
refreshed by the sealing refresh/DMA hooks (≥ 300 Hz) and by the watchdog ISR. A vector still pointing
at the core's `unused_interrupt_vector` is left alone (nothing attached — the `DEBUG_SERIAL` banner
prints which were wrapped; on this firmware expect usb = 1, sdhc = 1, lpspi3/4 = 0 because the SPI
DMA path completes through DMA-channel ISRs, not LPSPI IRQs). **`setupInterruptPriorities()` no longer
pins LPSPI3/4 to priority 0**: nothing attaches those vectors, so it was dead configuration, and at
priority 0 such an interrupt could not have been preempted by the watchdog IRQ (also 0) — they stay
at the core default 128.

**The core race — leading mechanism candidate (2026-09-13).** Verified in the installed core
(framework-arduinoteensy 1.160.0, `cores/teensy4/IntervalTimer.cpp`): `end()` stores
`funct_table[index] = nullptr` **before** `channel->TCTRL = 0; channel->TFLG = 1;`, and `pit_isr()`
clears a channel's `TFLG` **only** when its `funct_table` entry is non-null. If the PIT interrupt is
taken between the two stores, `pit_isr` runs with a null callback, never clears `TFLG`, and re-enters
forever at priority 128 — the main context is starved with its stacked PC exactly at the `TCTRL`
store (`0x212F4`, what wedge #5 captured). SDHC runs at priority 96 (`setupInterruptPriorities`) and
preempts the storm outright; USB (IRQ 113, priority 128) wins the equal-priority NVIC tie-break
against the PIT (IRQ 122, lower number first) between storm iterations — which is why USB stayed
enumerated and the bootloader route worked. The free-running
change above **reduces exposure** by removing the hot-path disarm (the 286 Hz × 3.3 ms lottery);
`SpiManager::disarmRefreshTimer()` now **closes the remaining sites** (`enterPatternMode`,
`enterStreamingFrame`, `enterAllOn`, `showError`, `enterAllOff`) by running `IntervalTimer::end()`
with **only the PIT masked at the NVIC** (`NVIC_DISABLE_IRQ(IRQ_PIT)` → `dsb; isb` → `end()` → `dsb` →
`NVIC_ENABLE_IRQ(IRQ_PIT)`), nothing else inside. Not PRIMASK: that would also mask the watchdog IRQ,
and if the alternative reading (a genuinely stalled peripheral store) were true we would lose the PC
capture exactly where it matters. A PIT interrupt that pends during the window runs `pit_isr`
afterwards with a null callback and an already-cleared `TFLG` — no storm.
`begin()`'s order (`funct_table` set before `TCTRL = 3`) has no such window. Two more probes make the
next capture conclusive: **ISR id 7 = PIT** — the core's `pit_isr` vector (IRQ 122) is wrapped by an
`isrEnterLite` trampoline via `Health::wrapPitVector()`, re-installed from `armRefreshTimer()` after
every `IntervalTimer::begin()` (which re-attaches `pit_isr` and would otherwise remove the wrapper);
the ISR record now keeps **per-id entry counts**, and after a watchdog reset the ring receives
`STATE(9 prev_isr_count)` per busy id (arg in units of 4096 entries — 300 Hz × 60 s ≈ 4 units, a
multi-MHz storm for 2 s ≈ 1000+). **Watchdog context** — the pre-reset IRQ also stores the stacked
xPSR and its EXC_RETURN in the ISR record (grown to 96 B at `0x2027FEC0`; `GET_HEALTH` unchanged), and
the ring receives `STATE(8 wdog_context)` with code = EXC_RETURN low byte (`0xF9` = thread mode was
preempted, `0xF1` = a handler was) and arg = IPSR in bits 0–8 (0 = thread, `138` = the PIT interrupt)
**| the `isr_last` that was active when the watchdog fired, in bits 9–15** (the watchdog IRQ itself
writes `isr_last = 3`, so the prior value is captured first — wedge #5 only told us "watchdog"). A
PIT storm would read `wdog_context code 0xF1, IPSR 138, prior isr 7` + `prev_isr_count id 7 ≫
uptime × 300 Hz`. Both the lite hooks and the full refresh/DMA hooks update the record under a
PRIMASK-preserving critical section and save/restore the previous id (SDHC at priority 96 preempts
them; a callback inside the wrapped `pit_isr` must not clobber the PIT trampoline's marker). The
record's **line 0 carries the context plus its own checksum** and is sealed and flushed **first** by
the watchdog ISR, the count lines after — a capture cut short by the reset still yields
pc/lr/xPSR/EXC_RETURN (counts then read 0). The old 32-byte record location (`0x2027FF20`, builds
fb11681–eca07f6) has its magic cleared at boot so a rolled-back firmware never harvests it as "the
previous boot"; kinds 8/9 are emitted only when **this boot's** `SRC_SRSR` says watchdog. A failed
`IntervalTimer::begin()` (no free PIT channel) leaves the timer un-armed and appends
`STATE(10 timer_fail, arg = rate)`. Decoders classify EXC_RETURN by **bit 3** (`0xF9/0xE9/0xFD/0xED`
= thread preempted, `0xF1/0xE1` = a handler; the `E` forms mean FP state was stacked, normal on this
floating-point firmware) — offline fixtures in `tests/test_telemetry_codec.py`.

**Race analysis (why the disarm was never needed for buffer safety).** `SpiManager::refreshISR`
only sets `refreshFlag`. The transfer (`transmitOnRefresh → transferFrame`, which spins for SPI-DMA
completion) and `loadFrame` (SD → `frame_buf_`) both run in `loop()`, so they are strictly serialized
by construction: a tick that lands during `loadFrame` merely defers the transfer to the next
`serviceDisplay()`. The disarm/arm pairs that remain are **explicit transition semantics** (pause the display while a
pattern opens, switch to the glyph, go dark), not concurrency protection — the PSRAM paths already
changed `block_byte_count_` without disarming and were never unsafe for that reason. No double
buffer is required. Those remaining sites now run `IntervalTimer::end()` under the guarded critical
section described under "The core race".

**Expected bench effects.** At 286 Hz commands the displayed-frame rate should rise from ~20/s to
≈ min(refresh 300 Hz, distinct requested frames ≈ 200/s). Semantics are **latest-request-wins**: the
next free-running tick transfers whatever `frame_buf_` holds; command→display latency is SD load +
loop work + the wait for the next tick + the transfer — a quantity to be **measured** from the
CMD/FRAME telemetry pairs, not a guaranteed bound. At the next wedge the watchdog PC either **moves**
(→ the alternative bus-hang reading, PC in `loadFrame`/SD or the USB write) or the wedge
**disappears** / the kind 8/9 records show the PIT storm (→ the core race). Identity: 0xCB `flags`
bit4.

### SD fast path + stall attribution (2026-09-13, 0xCB flags bit 5)

**Why.** A night of Mode-3 soak logs (fw #50 campaign, 9.9 M `SET_FRAME_POSITION`s) split the SD read
cost by index step: a sequential +1 frame costs ~620 µs (the card's open multi-block stream), any other
step ~1.18 ms on an 81 KB pattern but 1.46–2.0 ms on an 813 KB one — the extra is SdFat's
`FatFile::seekSet` re-walking the FAT chain from the first cluster on backward seeks (an extra FAT-sector
read whenever the chain spans more than one FAT sector; the ARM build keeps a separate FAT cache, so
this is a chain-length effect, not data-read eviction). Separately, the card itself stalls for
quantised 23/33/41/67/89 ms every ~24.5k reads of the large file (clusters of 3–4, card-internal
read-count maintenance; not firmware-addressable — see `webDisplayTools/docs/development/sd-read-jitter-2026-09-13.md`).

**What changed.**
- `SdManager` holds the pattern as an SdFat `FsFile` and calls `contiguousRange()` once at open: on a
  contiguous file SdFat sets `FILE_FLAG_CONTIGUOUS` and every later seek is arithmetic. A fragmented
  file keeps the old path; `STATE(sd_layout)` says which (code bit0) plus the cluster size.
- A `SET_FRAME_POSITION` for the index already in `frame_buf_` (loaded by a successful `loadFrame`,
  not overwritten since — glyph / all-on / dark / stream / PSRAM / AO-mode / AO-LUT changes invalidate
  it) is answered **without an SD read** (`Health::stats.cmd70_same_index`, RAM only). ~24 % of
  closed-loop commands repeat the index.
- `readFrame` times seek / body / CRC-trailer separately; a read over **10 ms** records `sd_slow` with
  the slowest phase in the code byte and an `sd_slow_ctx` record (SdFat `errorCode()`, `errorData()`)
  so a card hold can be told from a driver error/retry.
- FRAME records grow to **26 B** (`req_age_us`, `superseded`, `flags`; ring layout **v2** — a kept
  ring of the other version is re-initialised at boot rather than truncated). `STATE(sd_reads)` at
  STOP / the next trial start reports the read count of the pattern being left (the host cannot
  derive it once same-index commands skip the read).

### SD card identity (`GET_SD_INFO`, 0xCD)

Every stall measurement and card comparison must be attributable to a specific card. Request `[01 CD]`;
framed reply status 0 (1 when no card is mounted — the payload is still sent) + a **30-byte** payload,
O(1) (SdFat caches CID/CSD at mount; no card traffic). Gated on 0xCB flags bit 5.

| Off | Type | Field | Meaning |
|---|---|---|---|
| 0 | u8 | `ver` | payload schema version, `1` |
| 1 | u8 | `flags` | bit0 mounted, bit1 CID valid, bit2 CSD valid |
| 2 | u8 | `card_type` | SdFat `type()`: 0 none, 1 SD1, 2 SD2, 3 SDHC/SDXC |
| 3 | u8 | `fat_type` | 12 / 16 / 32, 64 = exFAT, 0 unknown |
| 4 | u32 | `sectors` | capacity in 512 B sectors (CSD) |
| 8 | u32 | `bytes_per_cluster` | volume cluster size |
| 12 | u8[16] | `cid` | raw CID register: MID @0, OID @1–2, PNM @3–7, PRV @8, PSN @9–12 (BE), MDT @13–14, CRC @15 |
| 28 | u8 | `sd_status_maint` | SD 6.0 §4.18 maintenance-support bits (SD_STATUS b328/329); `0xFF` = not read (SdFat 2.1.2 has no ACMD13 reader) |
| 29 | u8 | `sd_diag` | `SET_SD_DIAG` (0xCE): bit0 legacy seek requested (next open skips `contiguousRange()` → FAT-chain-walking seeks), bit1 no same-index skip, **bit2 legacy seek applied to the open file**. Bench A/B switches for the causal test of the card stalls; both OFF at boot; each arm switch also leaves a `STATE(telemetry, code 0xCE, arg = flags)` marker and every `sd_layout` record carries bits 2/3 |

Arena Studio reads it at link-up into `run_metadata.sd_card`; `tests/test_firmware_version.py` decodes it.

### SD fast-path A/B switches (`SET_SD_DIAG`, 0xCE) — bench only

`[02 CE flags]`, reply status 0 + the flags in force (1 B). bit0 **legacy seek**: the next `openPattern` skips
`contiguousRange()`, so `FatFile::seekSet` walks the FAT chain again (the pre-fast-path behaviour); bit1 **no
same-index skip**: every `SET_FRAME_POSITION` reads its frame. Both OFF at boot; bits 2–7 refused. Each switch
appends `STATE(telemetry, code 0xCE, arg = flags)`; every later `sd_layout` record carries bits 2/3;
`GET_SD_INFO` byte 29 reports the flags (bits 0–1 requested, **bit 2 = legacy seek applied to the currently open
file** — `openPattern` reopens a same-pattern restart when the requested seek mode differs). On exFAT volumes the
library sets the contiguous flag at open by itself, so the legacy arm only reproduces the chain walk on FAT16/32
(`sd_layout` bit1). Purpose: the causal test of the card stalls on one build without reflashing (webDisplayTools
`docs/development/sd-stall-causal-test-plan-2026-09-13.md`). **Gate on 0xCB flags bit 6** (`sd_diag`), not bit 5.

### Build identity (`GET_FIRMWARE_VERSION`, 0xCB)

Every build embeds the git identity of the checkout it was compiled from, so a controller in the
field can be pinned to an exact build (issue #50 could not be: `GET_CONTROLLER_INFO` 0xC2 carries
only a protocol version byte — always `1` — plus the capability bitmap and MAC, and 0xE3 describes
the *panel* image on the SD card, not the controller). Request `[01 CB]`; framed reply `status 0`
+ a **46-byte** payload. Read-only, O(1), no SD I/O — every field except `rows` is a compile-time constant
(`src/Version.h`, `CommandProcessor::handleGetFirmwareVersion`; Python decoder in
`tests/test_firmware_version.py`). ASCII fields are right-padded with spaces, never NUL-terminated:

| Off | Type | Field | Meaning |
|---|---|---|---|
| 0 | u8 | `ver` | payload schema version, `2` (2: `rows` is the active row count and `GET/SET_ACTIVE_ROWS` 0xD2/0xD3 answer — **hosts gate 0xD2/0xD3 on `ver` ≥ 2**) |
| 1 | u8 | `rows` | the **active** panel rows (see Active panel rows); the row count the build was compiled for is `GET_ACTIVE_ROWS` byte 1. Re-read after `SET_ACTIVE_ROWS` |
| 2 | u8 | `cols` | `panel_count_per_frame_col` |
| 3 | u8 | `flags` | bit0 `dirty` (tracked files modified at build time), bit1 `debug` (`DEBUG_SERIAL` build), bit2 `telemetry` (telemetry ring compiled in — `SET_TELEMETRY` 0xA8 / `GET_TELEMETRY_BLOCK` 0xA9 answer; **hosts gate 0xA8 on this bit**, not on 0xC2 bit 7), bit3 `crashreport` (`GET_CRASHREPORT` 0xCC + `GET_HEALTH` ver ≥ 2 present; **hosts gate 0xCC on this bit** — a rollback to c47ee68 has bit2 but not bit3), bit4 `freerun_refresh` (free-running refresh timer: a valid steady-state `SET_FRAME_POSITION` never disarms/re-arms the PIT; transitions/glyph/rate changes use the guarded disarm — variant marker so run logs can tell which build ran), bit5 `sd_fastpath` (contiguous-file O(1) seeks, same-index `SET_FRAME_POSITION` skips the SD read, FRAME records 26 B = ring v2, STATE kinds 11–13, `GET_SD_INFO` 0xCD answers — **hosts gate 0xCD on this bit**), bit6 `sd_diag` (`SET_SD_DIAG` 0xCE + STATE kind 14 — **hosts gate 0xCE on this bit**) |
| 4 | char[8] | `sha` | short git SHA, lowercase hex (`git rev-parse --short=8`); `unknown ` when git was unavailable |
| 12 | char[10] | `date` | build date, UTC, `YYYY-MM-DD` |
| 22 | char[24] | `branch` | git branch, truncated to 24; `detached` for a detached HEAD; `unknown` when unavailable |

How it gets in: `scripts/build_version.py` is a PlatformIO `pre:` extra script (listed in
`platformio.ini` after the USB-string script). On every `pio run` it runs
`git rev-parse --short=8 HEAD`, `git rev-parse --abbrev-ref HEAD`, and
`git status --porcelain --untracked-files=no` (untracked files do not make a build dirty), stamps
the UTC date, and appends `FW_GIT_SHA` / `FW_GIT_BRANCH` / `FW_BUILD_DATE` / `FW_GIT_DIRTY` as
`-D` macros; `src/Version.h` provides `"unknown"` fallbacks so a build without git still compiles.
Because pre: scripts re-run on every build, **rebuilding after a commit picks up the new SHA** —
and because the macros are on the compile command line, that rebuild is a full one (SCons
re-compiles every object when its command changes), not incremental. The `DEBUG_SERIAL` boot
banner prints the same identity (`=== G6 arena controller fw <sha> (<branch>) built <date> … ===`).

Hosts: Arena Studio reads 0xCB at connect and records it in every run log as
`run_metadata.firmware`. 0xCB is gated by the same **capability bit 7 (`health`)** in 0xC2 as
`GET_HEALTH` — both shipped in the same build, and older firmware flashes a `CE 01` error glyph
on any unknown opcode, so a host must check the bit before asking.

### Active panel rows (`GET_ACTIVE_ROWS` 0xD2 / `SET_ACTIVE_ROWS` 0xD3)

One build serves an arena that is populated with fewer panel rows than the
board has positions for, for example 3 of the 4 rows on arena_10-14. The row
count is a stored setting, not a build variant (`src/ArenaRows.h`).

| Command | Request | Reply payload |
|---|---|---|
| `GET_ACTIVE_ROWS` | `[01 D2]` | `[active rows, rows of this build, cols, source]` |
| `SET_ACTIVE_ROWS` | `[02 D3 rows]` | same four bytes, after the change |

- `rows` is 1 to the row count of the build; `rows` = 0 erases the setting.
  `source` is 0 when no setting is stored (all rows of the build, the behavior
  before this setting existed), 1 when the value comes from the EEPROM, and 2
  when a record was found but is damaged (all rows of the build).
- The setting lives in the Teensy's EEPROM. It survives power cycles and
  firmware uploads and stays with the controller, not with the SD card. It is
  written as two copies, so a reset in the middle of a write leaves the old or
  the new value, never a different one. A firmware without the setting
  ignores the record; flashing this firmware again brings it back.
- `SET_ACTIVE_ROWS` is refused while the display runs (`CE_DISPLAY_ACTIVE`) or
  an SD transfer is in flight. Send `STOP_DISPLAY` first.
- Everything follows the setting: a frame carries `active rows x cols` panel
  blocks (row-major, so it is the first rows of the full frame); a streamed
  frame (0x32) must have exactly that size; `GET_FIRMWARE_VERSION` (0xCB)
  reports the active rows.
- **An SD pattern needs the build's columns and the active rows or more**
  (feature bit 17, `larger_pattern`, of the `0xC2` feature bitmap). A pattern
  file holds its frames row by row, panel row 1 first. Of a file with more rows
  than the controller drives, the blocks of rows 1 to `active rows` of each
  frame are sent and the blocks of the other rows are skipped: they are read
  (the frame's CRC-16 covers them, so a damaged frame is still refused) and
  never sent, and their range bytes are not looked at. Frame count, frame
  position (0x72) and the playback clock are the file's. `GET_PATTERN_INFO`
  (0x88) reports the file's rows and columns, so a host can warn that part of
  the pattern is not shown; the telemetry record `sd_layout` of the open has
  bit 4 set, so the log of an experiment says that rows were skipped. A file
  with fewer rows or other columns is refused
  (`CE_ARENA_MISMATCH`), and the reply of 0x08 / 0x03 names both sizes:
  `TRIAL_PARAMS: load failed: the pattern is 1 x 10 panels, the controller
  drives 2 x 10 (...)`. A pattern file has 48 panels at most. Firmware without
  bit 17 refuses every size but its own. Source: `src/PatternFit.h`.
- Rows above the setting are never addressed: no frames, no blanking, no
  single-panel transfer (so no panel programming or verify there either).
  Their chip selects stay driven HIGH. The setting describes which rows are
  populated; it is not a way to switch off panels that are present.
- Hosts gate both commands on `GET_FIRMWARE_VERSION` `ver` ≥ 2. Do not probe
  with 0xD2: an older firmware answers an unknown command with the error
  display.

Fewer rows cost less: on arena_10-14 at 25 MHz a 16-level frame takes about
1.17 ms to send to 3 rows against 1.55 ms to 4.

### Panel reply check (`GET_PANEL_REPLY_STATS` 0xD4 / `SET_PANEL_REPLY_CHECK` 0xD5)

In every SPI transaction a panel returns 3 bytes that confirm the previous
message it received: `{header, cmd, chk}`, where `chk` is CRC-8/AUTOSAR over
that message with the header's parity bit cleared and the header carries even
parity over the three. A panel that rejected the previous message, or
restarted, returns `81 00 00`.

The controller receives those bytes from every panel on every frame and compares them with what it
computed for the block it sent that panel one transaction earlier
(`src/PanelReply.h`). **The check only counts and logs: a bad reply never
stops or changes a frame.** The check itself costs CPU time on every frame (a
CRC-8 over every block before the send, two compares per panel set), the same
for good and bad replies; `SET_PANEL_REPLY_CHECK` switches it off for a
comparison. It is on at boot.

Each checked reply falls in one class:

| Class | Value | Meaning |
|---|---|---|
| match | 0 | the 3 bytes are the expected ones, with the received bytes shifted left by 0, 1 or 2 bits (the buffered return path delays the reply by one bit at 20 MHz and more) |
| empty | 1 | `81 00 00`: the panel rejected the previous block (parity, length, unknown command, or its error display was up), restarted, or had not finished handling the block when the next transaction began |
| none | 2 | the first 4 received bytes are all `00` or all `FF`: nothing drove the return line (no panel, no power, a return-path fault) |
| mismatch | 3 | anything else: the panel confirmed a different message than was sent, or the reply was corrupted |
| psram_empty, psram_none, psram_mismatch | 5, 6, 7 | the same three classes (value + 4) when the previous block was a 4- or 5-byte PSRAM index block. Counted apart from the pixel-frame classes. For the 5-byte block (0x60 to 0x63, the only one this firmware sends) they are error counts like the others; for the old 4-byte block the reply does not line up (Known limits, below) |

A match says the panel accepted a block with this command and CRC-8. It does
not identify the transaction (a panel that confirms the same block twice looks
the same) and says nothing about the light output.

empty, none and mismatch are the "bad" replies. A reply is **not judged**
(counted as `unchecked`) when the controller does not know what the panel
received last: the first transaction after boot or after the check was
switched on, the first frame after a single-panel transaction (ISP,
COMM_CHECK, verify; both panels of that chip select). A panel in a row above the
active-rows setting is never addressed, so never checked.

A "none" reply from a panel that the panel inventory's last presence scan
found absent is counted as `absent`, not as a bad reply, and is not logged, so
an arena with empty positions does not report an error per frame. The mark
is dropped as soon as the position drives the return line; from then on a
"none" from it is a bad reply. Without a valid inventory (a display started
before the boot scan, or the active rows changed) no panel is marked absent;
`PANEL_INVENTORY_SCAN` (0xD0) sets it. The inventory cannot tell an empty
position from a fitted panel without power or with a broken return line, so
check `absent` and the inventory page against the arena you expect.

**Known limits** (arena 10-14, 20 panels, 2026-12-12, 100 to 500 frames per
second; the same results with this blocking send and with the non-blocking
send of the performance branch):

- **SPI clock.** The check reads replies correctly at 20 and 25 MHz (every
  reply a match, at a 1-bit shift). At 10 MHz about a third of the replies
  are read with single bits smeared into the next bit and count as
  `mismatch`, very unevenly per panel: the reply is sampled on its edge.
  That is a limit of the return path, not a sign that the panels displayed
  wrong frames. At 30 MHz no reply matches and most read like the empty
  reply, so the panels may reject the frames there. Use the counters as
  error counts at 20 and 25 MHz only.
- **PSRAM playback.** The reply to the 5-byte index-plus-duty block (0x60 to
  0x63) lines up: every reply is a `match` at 25 MHz, 400 Hz (2026-12-13,
  960,000 replies in a 120 s replay and 100 interleaved 8 s trials with the
  non-blocking send, 65 trials with the blocking send, all with the 50 µs
  chip-select hold). A `psram_empty` then means the
  panel did not take the block, most often because an error glyph was up: a
  stored-frame index out of range gives `PE05` and about 3 s of
  `psram_empty` on every panel. The reply to the old 4-byte block (0x50 to
  0x53, no longer sent) lined up for about one reply in five only.
- **Empty positions** need a valid inventory (above) to stay out of the
  `none` count.

| Command | Request | Reply |
|---|---|---|
| `GET_PANEL_REPLY_STATS` | `[01 D4]` | summary, below |
| `GET_PANEL_REPLY_STATS` | `[02 D4 panel]` (panel 1-based) | one panel, below |
| `SET_PANEL_REPLY_CHECK` | `[02 D5 flags]`: bit0 check on, bit1 clear the counters. `[03 D5 flags period]` (feature bit 8) also sets the panel temperature log period, see "Panel reply tail" | summary |

Hosts gate both on feature bit 3 (`panel_reply_check`) of the
`GET_CONTROLLER_INFO` (0xC2) feature bitmap. Nothing is
clear-on-read. `SET_PANEL_REPLY_CHECK` is allowed while the display runs.

Summary, 69 + 2 × `panels_max` bytes, little-endian. The counters are 32-bit
and wrap; pollers take differences:

| Off | Type | Field | Meaning |
|---|---|---|---|
| 0 | u8 | `ver` | `1` |
| 1 | u8 | `flags` | bit0 the check is on |
| 2 | u8 | `panels` | panels the controller addresses (active rows × cols) |
| 3 | u8 | `panels_max` | panels of this build |
| 4 | u32 | `checked` | replies judged = the sum of the eight counters that follow |
| 8 | u32 | `match` | |
| 12 | u32 | `empty` | |
| 16 | u32 | `none` | |
| 20 | u32 | `mismatch` | |
| 24 | u32 | `psram_empty` | |
| 28 | u32 | `psram_none` | |
| 32 | u32 | `psram_mismatch` | |
| 36 | u32 | `absent` | "none" from a panel the inventory found absent (not an error) |
| 40 | u32 | `unchecked` | replies not judged |
| 44 | u32 × 3 | `shift` | matches by bit shift 0, 1, 2 |
| 56 | u8 | `last_bad_panel` | 0-based panel of the last bad reply; `0xFF` = none |
| 57 | u8 | `last_bad_class` | 1, 2 or 3; `0xFF` = none |
| 58 | u8 × 4 | `last_bad_raw` | its first 4 bytes as received (not realigned) |
| 62 | u8 × 3 | `last_bad_exp` | the 3 bytes that were expected |
| 65 | u32 | `last_bad_ms` | `millis()` of that reply |
| 69 | u16 × `panels_max` | `bad` | empty + none + mismatch per panel, row-major, saturating at 65535 |

One panel, 43 bytes: `ver` u8, `panel` u8, `flags` u8 (bit0 the controller
addresses this panel, bit1 its expected reply is known, bit2 the inventory
found it absent), `last_class` u8
(class of its last reply that was not a match, `0xFF` = none), then u32
`match`, `empty`, `none`, `mismatch`, `psram_empty`, `psram_none`,
`psram_mismatch`, `absent`, then `last_raw[4]` and `last_exp[3]`.

The telemetry ring gets STATE records of kinds 16 and 17 (below): the first
reply that is not a match is logged at once, then at most once per second, so
a dead panel cannot fill the ring. Codec:
`tests/panel_reply_codec.py`; tests: `tests/test_panel_reply_codec.py` (no
hardware), `tests/test_panel_reply.py`.

### Panel reply tail (temperature, status flags, error events)

Bytes 4-5 of a panel's normal 5-byte reply can carry a 16-bit message from the
panel (`src/PanelTail.h`; spec `panel-reply-tail-spec-2026-12-14.md`, draft 2,
not yet in the protocol documents). Panel firmware `panel-fw-v1.4.0` and
later sends it. Older panel firmware sends `00 00`, which means "no message".

| Bits of `(byte4 << 8) \| byte5` | Field |
|---|---|
| 15 | marker: 1 = temperature, 0 = typed message |
| 14-5 (marker 1) | temperature in 0.1 °C; 0 = 0 °C or below, 1022 = 102.2 °C or above, 1023 never sent |
| 14-12 (marker 0) | type: 0 nothing, 1 status flags, 2 error event, 3-6 unassigned, 7 reserved |
| 11-5 (marker 0) | payload, 7 bits |
| 4-2 | CRC-3 (x^3 + x + 1, initial value 0) over bits 15-5 |
| 1-0 | unused (a reply arrives up to 2 bits late, so a 5-byte block does not deliver them) |

The controller decodes a tail only from a reply whose first 3 bytes are the
expected confirmation or the empty reply, in a transaction of 5 bytes or
more, and only while the reply check is on. A tail that fails its check is
counted and ignored; it is never a bad reply. A temperature or status on a
panel's first reply after a pause of 100 ms or more is not taken (the panel
queued it before the pause), so a display slower than 10 frames a second
delivers neither. A temperature more than 5 °C from the previous one is taken
only when the next value agrees with it. The controller keeps each
panel's latest temperature, status flags and error event, and writes them to
the telemetry ring as STATE records of kinds 20, 21 and 22 (below) while
telemetry events are on. Every record carries the time its value arrived
from the panel. Hosts gate on feature bit 8 (`panel_tail`) of the
`GET_CONTROLLER_INFO` (0xC2) feature bitmap. `GET_PANEL_TAIL` (0xD8, below)
returns the latest values at any time; the telemetry ring holds the history.

What is logged:

- **Status flags** (kind 21): when a panel's flags change, and every 60 s
  while status messages arrive.
- **Error events** (kind 22): one record per event, with its code.
- **Temperature** (kind 20): one record per panel each second by default.
  `[03 D5 flags period]` sets the period per panel in units of 100 ms: `10` =
  1 Hz (the value after a controller reset), `1` = 10 Hz (the rate a panel
  reports at), `0` = on change only (a panel's first value, then a change of
  0.5 °C or more, and at least every 10 s). The setting is not stored. At
  1 Hz, 20 panels write 280 B a second into the 64 kB ring; at 10 Hz about
  2.8 kB a second, so the host must read the ring every few seconds or the
  oldest records of every kind are overwritten.


#### `GET_PANEL_TAIL` (0xD8): the latest values

A question to the controller only: it answers from its memory, sends nothing
to the panels, and is allowed while the display runs. It needs neither
telemetry nor a stopped display, so it is the quick check ("what is every
panel's temperature now, has any panel raised a flag"). The values are those
of the last reply tails received, so they are current only while the display
runs with the reply check on: read the age.

| Command | Request | Reply |
|---|---|---|
| `GET_PANEL_TAIL` | `[01 D8]` | table of every panel, 4 + 4 × `panels_max` bytes (196 for 48 panels, the largest reply) |
| `GET_PANEL_TAIL` | `[02 D8 panel]` (1-based) | one panel's record, 41 bytes |

Table, little-endian:

| Off | Type | Field | Meaning |
|---|---|---|---|
| 0 | u8 | `ver` | `1` |
| 1 | u8 | `flags` | bit0 the reply check is on (off = no tails are received), bit1 telemetry events are on (off = nothing is logged) |
| 2 | u8 | `temp_period` | temperature log period, 100 ms units (0 = on change) |
| 3 | u8 | `panels` | panels the controller addresses; a record follows for every panel of the build: `panels_max` = (length − 4) / 4 |
| 4 + 4i | u16 | `temp` | 0.1 °C; `0xFFFF` = this panel has never sent one |
| 6 + 4i | u8 | `status` | status flags (bit0 restarted, bit1 error showing, bit2 error event, bit3 queue drop, bit4 scan fault, bit5 PSRAM missing); `0xFF` = never sent |
| 7 + 4i | u8 | `temp_age` | age of the temperature, 100 ms units; 254 = 25.4 s or more; `0xFF` = no temperature |

One panel: `ver` u8, `panel` u8, `flags` u8 (bit0 the controller addresses
this panel, bit1 the inventory found it absent), `temp` u16, `status` u8,
`last_error` u8 (0 = ERR, 1-99 = PE01-PE99, 100-127 = CE, `0xFF` = none), then
u32 ages in ms of the temperature, the status and the error event
(`0xFFFFFFFF` = none), then u32 `accepted`, `rejected` (wrong check, or a
temperature jump that was not confirmed), `stale` (first reply after a
pause), `unknown` (a message type this build does not know), u16
`error_events`, and u32 `match` (the reply check's count for this panel: a
panel with many matches at a display rate of 10 frames a second or more and
`accepted` 0 most likely has no tail firmware). The counts are
cleared with the reply-check counters (`0xD5` bit1) and by a reset; the latest
values stay until a reset. The table has no age for the status flags: they
are current when the temperature is (a panel sends both over the same path),
and the one-panel record has the exact age. Ages wrap after 49.7 days. The
rows of a table are read one after the other, not at one instant. Every 0xD8
request writes a CMD record to the telemetry ring like any other command, so
poll about once a second, not faster, while events are logged. Feature bit 8
was never in a released build without 0xD8. Codec: `tests/panel_tail_codec.py` (`parse_table`,
`parse_one`); tests: `tests/test_panel_tail_codec.py` (no hardware),
`tests/test_panel_tail.py`.

### PWM on Digital IO 3/4 (`GET_DIO34_PWM` 0x93 / `SET_DIO34_PWM` 0x92)

Pulse-width modulation on the "Digital IO 3 (5V)" and "Digital IO 4 (5V)"
BNCs, for slow loads: a heater through a MOSFET, LED power. Only while the
pair is in output mode (`SET_DIO34` 0xAE mode 1). Hosts gate on feature bit 9
(`dio34_pwm`) of the `GET_CONTROLLER_INFO` (0xC2) feature bitmap; `flags`
bit0 of the reply says whether this board has the ports. Details and limits:
`src/DioPair.h` ("PWM").

| Command | Request | Reply |
|---|---|---|
| `GET_DIO34_PWM` | `[01 93]` | state, 16 bytes |
| `SET_DIO34_PWM` | `[04 92 channel duty]`: duty of port 3 or 4 (u16, thousandths, 0-1000) | state |
| `SET_DIO34_PWM` | `[05 92 period_us]`: period of both ports (u32, 100-1,000,000 us = 10 kHz-1 Hz) | state |
| `SET_DIO34_PWM` | `[08 92 channel duty period_us]`: both; nothing is applied when either is out of range | state |
| `SET_DIO34_PWM` | `[02 92 timeout_s]`: host timeout in seconds (u8, 0 = off); allowed in every mode | state |

State, little-endian: `ver` u8 (`1`), `flags` u8 (bit0 the build drives the
ports, bit1 the pair is in output mode, bit2 the timer runs, bit3 a duty was
dropped by the host timeout and none was set since), `duty3` u16,
`duty4` u16, `period_us` u32, `periods` u32 (periods started since boot, for
checking the frequency), `timeout_s` u8, `timeouts` u8 (drops since boot,
saturating at 255).

- The period is 1000 us (1 kHz) after a reset and is shared by both ports.
  Both go HIGH at the start of the period.
- Duty 0 is a static LOW and 1000 a static HIGH. `SET_DIGITAL_OUT` (0xAA) on
  channel 3 or 4 is the same as duty 0 or 1000, so it ends PWM on that port.
- A new duty takes effect at once; a new period restarts the period.
- The Teensy pins of these ports have no hardware PWM, so the edges are
  written in a timer interrupt (GPT1, 24 MHz). An edge is normally late by
  well under 1 us. A HIGH or LOW time shorter than about 1 us (duty 1 or 999
  at 1 kHz, more steps at a shorter period) is not accurate and can be
  skipped. At 10 kHz one duty step is 0.1 us, so the useful resolution there
  is about 1 %.
- PWM stops and both duties return to 0 when the pair goes back to inputs
  and at a reset. Stop (`STOP_DISPLAY` 0x30) sets both duties to 0 and the
  ports low (feature bit 14); `ALL_OFF` 0x00 does not touch them.
- **Host timeout, 10 s after a reset.** A duty set with `SET_DIO34_PWM`
  (anything above 0, 1000 included) drops to 0 when the controller has
  received no command from any host, on USB or (in firmware with TCP on) Ethernet, for `timeout_s`.
  A complete command counts when it arrives, and so do bytes that really
  move in a file transfer, so a host that polls anything at all keeps the
  output alive (and so does any second client); a host that only listens
  does not. A stalled transfer, or a command that keeps the controller busy
  longer than the timeout (formatting the SD card), does not renew it. The drop sets `flags` bit3, counts in `timeouts` and
  writes a STATE record of kind 23 (`pwm_timeout`: `code` bit0 port 3, bit1
  port 4; `arg` the timeout in seconds). The setting is not stored.
- A level set with `SET_DIGITAL_OUT` is a static output and is **not**
  dropped by the timeout.
- The timeout does not cover a host that keeps talking with a wrong duty. A
  heater that can overheat needs its own thermal cutoff.

Tests: `tests/test_dio34_pwm.py` (no instrument: frequency from the period
count, duty from reading the pin level).

### Bank-window table of the panels (`GET_PANEL_BANK_WINDOWS` 0xDC, `SET_PANEL_BANK_WINDOWS` 0xDD)

A four-color panel lights one LED bank at a time inside each row slot; the
bank-window table says for how long (ns at duty 255): violet, blue, green,
yellow-orange. The table and the scan mode are per panel and can be stored in
the panel's flash. Hosts gate on feature bit 10 (`panel_bank_windows`).

| Request | Reply |
|---|---|
| `[02 DC panel]` (panel 1-based) | status 0: `[panel status, payload[20]]` |
| `[0D DD first last action mode w0 w1 w2 w3]` (panels 1-based, windows u16 LE ns) | status 0: `[first, last, panels OK, result per panel]` |

- **Only for panels whose firmware has the panel commands 0x05/0x06** (panel
  `main` 9d9f5b4 or later). Older panel firmware shows an error glyph. The
  panels of an arena can carry different LEDs and so different tables: name
  the panels a table belongs to, do not send one table to the whole arena
  unless every panel is the same.
- **The display must be stopped** (status 10 otherwise), and the fingerprint
  sweep of the panel inventory must have ended (status 1).
- `GET` payload (after the panel status byte, which is 0), format 1:

| Offset | Type | Field |
|---|---|---|
| 0 | u8 | format = 1 |
| 1 | u8 | flags: bit0 the scan runs the active table, bit1 a stored record exists, bit2 active == stored, bit3 active == build default, bit4 the last store or erase failed |
| 2 | u8 | active mode: 0 legacy scan, 1 bank windows |
| 3 | 4 x u16 | active windows, ns |
| 11 | u8 | stored mode, 0xFF = no stored record |
| 12 | 4 x u16 | stored windows, 0 without a record |

- `SET` actions: 0 = apply in RAM (lost at the panel's next reboot), 1 = apply
  and store, 2 = erase the stored record and return to the panel's build
  default (send mode and windows as 0). Limits, checked by the controller
  before anything is sent (status 1): one window at most 45000 ns, the four
  together at most 48000 ns, mode 0 or 1.
- The controller adds the panel message's check byte, sends the message to
  every panel of the range, keeps away from the panels while they write flash
  (0.4 s after action 1 or 2; a panel is deaf for about 0.2 s and blinks
  once), then reads every panel back and compares. A panel that gives no
  valid reply after a store or erase is asked once more 1.5 s later (the
  first store on a panel formats its filesystem, about 1 s). The command
  answers when all of that is done: allow 5 s.
- Result per panel: 0 = read back and as requested, 1 = no valid reply (empty
  position, or firmware without the command), 2 = read back but not as
  requested, 3 = the panel reports a failed store or erase (actions 1 and 2
  only; the panel's flag stays set until its next good store), 4 = the panel
  answered with a non-zero status, 5 = the panel holds the table but its scan
  does not run it yet (flag bit0 clear after a second read 0.1 s later).
  "As requested" includes flag bit0: the scan runs the table. **Status 0 only says the exchange ran:
  check that "panels OK" equals the number of panels.**
- After result 1 the panel may still be busy or waiting for its read: send
  `STOP_DISPLAY` and read the panel with `0xDC` before using the display. A
  range is not atomic: every panel gets the message before any is read back,
  so after a lost reply read the panels (`0xDC`) to see what each holds.
- **Before a store, save what `0xDC` returns for each panel.** Erase returns
  a panel to its firmware's build default, not to its previous stored table.
- The analog-in log keeps running during the waits.
- A stored record outlives a panel firmware update. A RAM table (action 0)
  is gone after the panel's next power cycle.
- Codec and tests: `tests/panel_bank_codec.py`, `tests/test_panel_bank_windows.py`.

### Panel diagnostics query (`GET_PANEL_DIAG` 0xD6)

Asks **one** panel for its diagnostics record (temperature and counters).
Hosts gate on feature bit 6 (`panel_diag`) of the `GET_CONTROLLER_INFO` (0xC2)
feature bitmap.

| Request | Reply |
|---|---|
| `[02 D6 panel]` (panel 1-based) | status 0: `[panel status, payload[20]]` |

- **Only for a panel whose firmware has the query.** Panel firmware without
  it takes the query as a wrong protocol version and shows the `PE04` glyph.
  The controller cannot tell which firmware a panel runs; the host decides
  which positions to ask.
- **The display must be stopped** (status 10 otherwise), and the background
  fingerprint sweep of the panel inventory must have ended (status 1).
- On the wire, to that panel only: a 202-byte `COMM_CHECK` frame, 2 ms, a
  5-byte query (header `03`/`83`, opcode `02`, three zero bytes), 2 ms, then
  a 24-byte read at 2 MHz. The `COMM_CHECK` frame empties the panel's reply
  queue and does not change the picture: an ISP exchange (verify,
  fingerprint, program) leaves one byte queued on the panel, and without the
  frame the next diagnostics reply arrived one byte late and failed its CRC
  every time (bench 2026-12-13). The panel's answer
  is `[status, payload[20], CRC-8]`; the controller checks the CRC-8 and
  drops it.
- Status 1 with `no valid reply:` and 48 hex digits (the 24 bytes as read):
  no reply with a valid CRC-8, for example an empty position or a panel on
  older firmware.
  The controller reads once and does not retry. After a failed query the
  panel may still be waiting for its read and would take the next block sent
  to it as that read: send `STOP_DISPLAY` (three dark frames) before the next
  query or display command.
- The payload belongs to the panel firmware and is not interpreted by the
  controller. Format 1, little-endian (`tests/panel_diag_codec.py`):

| Offset | Type | Field | Meaning |
|---|---|---|---|
| 0 | u8 | `format` | 1 |
| 1 | i16 | `temp_avg` | average temperature, 0.1 °C; -32768 = no sample yet |
| 3 | i16 | `temp_last` | last temperature sample, 0.1 °C |
| 5 | u16 | `samples` | temperature samples taken |
| 7 | u32 | `msg_count` | messages received |
| 11 | u16 | `queue_drops` | |
| 13 | u16 | `errors_shown` | |
| 15 | u16 | `frames_skipped` | |
| 17 | u8 | `sample_us_max` | longest sample time, µs |
| 18 | u16 | `scan_faults` | |

- The query is not confirmed by the panel the way a frame is: the panel's
  reply to the first frame after a query is not judged by the panel reply
  check.

### LED scan (`LED_SCAN` 0xDB / `GET_LED_SCAN` 0xDA) and the raw panel message (`PANEL_RAW` 0xD7)

**LED scan, feature bit 18** (`led_scan`) of the `GET_CONTROLLER_INFO` (0xC2) feature bitmap:
the arena lights one LED at a time and measures the supply current it adds, for every LED of
a range of panels. It finds dead and weak LEDs. Only the build for the arena_10-10 v2 has it
(it measures with that board's supply current monitor), and the panels need a firmware with
the single-LED hold command (0x04, the "-led" panel images). Without the bit both opcodes are
unknown commands. Source and record layouts: `src/LedScan.h`.

| Request | Reply |
|---|---|
| `[04..08 DB mode first last [hold_10ms lit_ms dark_ms settle_ms]]` | starts a scan of panels `first..last` (1-based). `mode` 1 = panel by panel, 2 = one LED position on each panel in turn. Times 0 or absent = defaults (hold 20 ms, lit window 15 ms, dark window 12 ms, settle 3 ms). Reply: the status record |
| `[02 DB 00]` | stops a running scan; the values measured so far stay. Reply: the status record |
| `[01 DA]` | the 36-byte status record: state (idle, running, done, stopped, error), mode, panel range, panel and LED in progress, values done, elapsed ms, panels that did not answer, times, last dark current, error code |
| `[03 DA panel row]` | one pixel row of results: 20 x int16 LE in 0.01 mA, lit minus dark; -32768 = not measured |

- The display must be stopped (`CE_DISPLAY_ACTIVE`, status 10, otherwise). The start is
  also refused, with status 1 and a message, while the controller's own panel traffic is due
  or running: the start-up panel scan ("Start-up panel scan not done yet": the first seconds
  after a start of the controller, and until its one retry when a panel did not answer), a
  panel fingerprint sweep, an identity sweep (this build starts one after the boot
  fingerprints). These come before the check of the arguments, and a refused start leaves
  the results of the last scan as they were.
- **When a scan can start**, with the display stopped: flags 0x20 (start-up scan due) and
  0x04 (fingerprints running) of the `0xD1` reply are clear, and flag 0x02 (sweep running)
  of the `0xDE` summary is clear. Wait for these three, with a time limit, and not for the
  "valid" or "completed" flags: a display started before the start-up scan cancels it, and
  then no sweep runs at all. Read `0xD1` before the start only: it ends a running scan
  (`0xDE` does not).
- A build of commit `a3edfcb` or older accepts a scan while the start-up panel scan is due,
  and that scan then ends it: state stopped, error code 0.
- **Any command other than a plain status read ends a running scan** (`0xC2` included), so
  read the feature bits before the start, not during the scan.
- One panel takes about 15 s with the default times. A panel that is not there ends the
  scan with error code 2 or shows in the no-answer bitmap.
- Host example: `bench-10-10-v2/led_scan_check.py`.

**Raw panel message, feature bit 19** (`panel_raw`): `[n D7 panel read_len msg...]` sends
one panel (1-based) the 1 to 32 message bytes as given (the host sets the header parity),
then, if `read_len` > 0 (32 at most), waits 2 ms and clocks `read_len` bytes; the reply is
those bytes. Display must be stopped. It sends whatever the host gives, panel commands that
write the panel's stored tables included, with none of the checks of `0xDD` / `0xDF` / `0xD9`
(limits, wait for the store, read-back): a tool for tests and bring-up, not for experiments.
The controller forgets the identity it had read from that panel (`0xDE`), since it cannot
know what the message changed; read it again with `0xD0` action 2.

### Telemetry ring (`SET_TELEMETRY` 0xA8 / `GET_TELEMETRY_BLOCK` 0xA9)

The breadcrumb above says what the controller was doing at the instant it wedged; the telemetry
ring says what led up to it — and, in normal runs, gives the exact controller-side timing of
every command and every displayed frame (the data the
[ring-buffer proposal](https://github.com/reiserlab/webDisplayTools/blob/main/docs/development/controller-telemetry-ring-buffer-proposal.md)
§ 3.1 asks for). Every dispatched command, every displayed frame *change*, and every state
transition appends a small binary record to a **64 KiB byte ring in OCRAM**; a host drains it live
over the single USB-CDC link with **framed, chunked replies ("framing A")** and an **ack cursor**,
so the drain is lossless regardless of link hiccups. Nothing here touches the SD card. Both
opcodes were reserved by fw PR #47 for exactly this stream. There is no 0xC2 capability bit for
them (the byte is full; bit 6 is `ai_cal`, bit 7 `health` is the last) — a host must gate
`SET_TELEMETRY` on **`GET_FIRMWARE_VERSION` (0xCB) `flags` bit2 `telemetry`**: health-only firmware
(22b756d) answers an unknown 0xA8 with a `CE 01` error glyph on the arena.
Source: `src/Telemetry.h` (layout, all constants), `src/Telemetry.cpp`,
`CommandProcessor::handleSetTelemetry` / `handleGetTelemetryBlock`; Python codec in
`tests/telemetry_codec.py`; HIL tests in `tests/test_telemetry.py`; bench drainer
`scripts/telemetry_drain.py`.

**Memory (crash-dump semantics).** Fixed OCRAM region, in no linker section (like the breadcrumb):
ring base `0x2026F000`, size `0x10000`, end `0x2027F000` — below the breadcrumb (`0x2027FF40`)
and PJRC's `CrashReport` (`0x2027FF80`). At boot: if the header's magic + checksum validate and the
cursors are in range, the contents are **KEPT** (`boot_count++`), the record chain from `read_off`
is walked and **truncated at the first inconsistent record** (a partially written trailing record
is ignored — a valid header is never a reason to wipe), and a `STATE(boot)` record is appended.
That is the crash dump after a `SYSTEM_RESET`, a lockup reset, or the bootloader's program-button
reboot (RAM is preserved). A power-on leaves garbage → the ring is initialised.

**Heap guard (the address-range assumption, and how it is enforced).** OCRAM ("RAM2") is
`0x20200000..0x20280000`; `.bss.dma` (`DMAMEM`) occupies its bottom 55.7 KB in this build and the
heap grows up from there (`_heap_start` = end of `.bss.dma`) — but the Teensy linker script puts
`_heap_end` at the **top** of OCRAM, so `malloc` can in principle grow into the fixed region. This
firmware's heap use is small and static (SdFat, Wire); the heap would need ~390 KiB to reach the
ring. Nothing enforces that, so `Telemetry::begin()` **and every append** (and `loop()`'s
`Telemetry::service()`) compare the live heap break (`__brkval`, the core's `_sbrk` cursor) against
`ring base − 4096`. If the heap gets that close the ring is **disabled for the rest of the boot**
(events off, no ring access at all — the header at the ring base is the first thing the heap would
clobber), a `STATE(ring_overrun, code 0xFF)` is appended first if the ring is still intact, and the
0xA9 reply reports **`flags` bit2 = disabled: heap collision** (header only, counters 0). At boot,
a heap already inside the guard band leaves the region untouched (a valid ring stays in RAM for the
next boot).

**Overflow = overwrite oldest.** The ring is first a crash recorder: the lead-up to a hang matters
more than unread old history. When a record does not fit, `read_off` is advanced past the oldest
record(s) until it does and `dropped` counts every evicted record; the host sees the **seq gap**
plus the counter, and one `STATE(ring_overrun, code 0, arg = evicted since the last marker)` marks
each eviction *episode* (evictions ≥ 1 s apart start a new episode). A host that polls at ~10 Hz
and loops on `more` never lets it fill.

**Commit ordering (reset safety).** An append (1) publishes any eviction first — the header with the
advanced `read_off` is flushed *before* a byte of the old records is overwritten; (2) writes the
PAD (if any) and the record bytes beyond `write_off` and flushes them — invisible until (3) the
header (`write_off`, `next_seq`, `checksum`) is flushed. A reset at any point leaves the header
pointing at the last complete record.

**`telemetry_flags` / cache note.** OCRAM is mapped write-back (`MEM_CACHE_WBWA` in the Teensy
core's `startup.c`), so an unflushed append could sit in a dirty D-cache line and be lost when a
reset invalidates the cache — exactly the most recent records a crash dump wants. Every append
therefore `arm_dcache_flush`es the record bytes just written (1–2 lines) **and the 32-byte header
line** (`write_off` / `next_seq` / `flags` / `dropped`, sealed by the checksum); `ack` flushes the
header again when `read_off` moves. Same reasoning and cost class as the breadcrumb: ~0.2 µs per
record, < 0.02 % CPU at 286 Hz Mode-3 streaming. Making the region uncached via an MPU region was
rejected (the base is not 64 KiB-aligned, and the drain reads faster cached).

**Layout** (all little-endian). Header, 32 B at the ring base:

```
RingHeader (at base, 32 B): magic u32 = 0x47365452 ('G6TR'), ver u8 = 2 (1 = 20 B FRAME builds; a kept ring of another version is re-initialised at boot), flags u8 (bit0 events_enabled), reserved u16,
  write_off u32, read_off u32 (host ack cursor), next_seq u32, dropped u32, boot_count u32, checksum u32 (sum of the other fields)
Records (from base+32 to base+0x10000, byte ring, wrap-around; a record never splits: if the tail can't fit
  the next record a PAD record `len=remaining, type=0` fills it and writing wraps to 0)
Record: len u8 (total incl. this byte), type u8, seq u32, t_us u32 (micros()), payload
  type 1 CMD   : cmd u8, status u8, plen u8, payload[plen ≤ 8]      (recorded after dispatch; t_us = receipt time before dispatch)
  type 2 FRAME : idx u16, pattern u16, sd_load_us u32, spi_us u16, req_age_us u32, superseded u8, flags u8   (26 B; recorded in transmitOnRefresh when cur_frame_index_ or pattern changed since the last FRAME record)
  type 3 STATE : kind u8, code u8, arg u16
      kinds: 1 boot (code = reset_cause & 0xFF, arg = prev breadcrumb op<<8 | prev_valid), 2 state_change (code = new ArenaState, arg = pattern_id),
             3 error_glyph (code = CE code, arg = 0), 4 sd_slow (code = phase, bit 7 = the read failed, arg = read µs/100; when a readFrame > 10 ms, and for a read ahead of time that failed),
             5 ring_overrun (code 0: arg = records evicted since the last marker; code 0xFF: ring disabled, heap collision, arg 0),
             6 telemetry (code = SET_TELEMETRY flags, arg = synthetic rate), 7 sd_open (code = CE result, arg = pattern_id),
             8 wdog_context (boot after a watchdog reset: code = EXC_RETURN & 0xFF — bit 3 set = thread preempted (F9/E9/FD/ED), clear = a handler (F1/E1);
                             arg bits 0-8 = xPSR IPSR (0 = thread, else exception number — PIT = 138), arg bits 9-15 = isr_last when the watchdog fired),
             9 prev_isr_count (boot after a watchdog reset, one per ISR id with entries: code = ISR id, arg = min(65535, entries >> 12)),
             10 timer_fail (IntervalTimer::begin() failed, timer left un-armed: code = 0, arg = requested refresh Hz),
             11 sd_layout (after every sd_open: code bit0 = pattern file contiguous, bit1 = exFAT, bit2 = legacy seek forced (0xCE), bit3 = same-index skip disabled (0xCE), bit4 = the pattern file has more panel rows than the controller sends (feature bit 17: rows 1 to `active rows` shown, the others skipped); arg = sectors per cluster),
             12 sd_slow_ctx (follows every sd_slow: code = SdFat card errorCode() — sticky, 0 = no driver error this boot; arg = errorData() >> 16 = USDHC IRQSTAT error bits 16-31 saved at the driver's LAST error, may predate this read),
             13 sd_reads (at STOP / next trial start: reads = arg << code, readFrame calls while that pattern was open),
             14 sd_reads_ckpt (every 30k reads while a pattern is open: cumulative so far = arg << code — a lower bound if the run dies before kind 13),
             16 panel_reply (panel reply check: the first reply that is not a match is logged at once, then at most once per second. code = panel (0-based) of the first such reply since the last record, arg bits 15-12 = its class (1 empty, 2 none, 3 mismatch; 5, 6, 7 = the same after a PSRAM index block), bits 11-0 = min(4095, replies of that group since the last record, all panels); the bad replies (1-3) and the replies after a PSRAM block (5-7) are two groups, each with its own record),
             17 panel_reply_raw (follows every panel_reply: code = byte 0 of that first reply as received, arg = byte 1 | byte 2 << 8),
             20 panel_temp (panel reply tail; t_us = when the value arrived: code = panel (0-based), arg = panel temperature in 0.1 °C, 0 = 0 °C or below, 1022 = 102.2 °C or above; at the period set with 0xD5, 1 Hz per panel by default),
             21 panel_status (panel reply tail: code = panel (0-based), arg bits 6-0 = status flags now (bit0 restarted, bit1 error showing, bit2 error event, bit3 queue drop, bit4 scan fault, bit5 PSRAM missing), bits 14-8 = every flag seen since that panel's previous status record; logged when the flags changed and every 60 s),
             22 panel_error (panel reply tail, one record per error event: code = panel (0-based), arg bits 7-0 = the error (0 = ERR, 1-99 = PE01-PE99, 100-127 = CE, clamped), bits 15-8 = min(255, error events of any panel that were dropped between the previous panel_error record and this one because 63 were already waiting)),
             23 pwm_timeout (Digital IO 3/4 PWM dropped to duty 0 by the host timeout: code bit0 port 3, bit1 port 4; arg = the timeout in seconds),
      sd_slow code byte (ring v2): bits 0-1 = slowest phase of the read (1 seek, 2 body, 3 CRC trailer), bit7 = the read returned an error; threshold 10 ms (was 20 ms)
```

| Off | Type | Header field | Meaning |
|---|---|---|---|
| 0 | u32 | `magic` | `0x47365452` (`'G6TR'`) |
| 4 | u8 | `ver` | `2` (ring v2, 26 B FRAME; `1` = 20 B FRAME builds) |
| 5 | u8 | `flags` | bit0 `events_enabled` (forced on at every boot) |
| 6 | u16 | `reserved` | 0 |
| 8 | u32 | `write_off` | next byte to write, offset into the 65,504-byte record area |
| 12 | u32 | `read_off` | host ack cursor — oldest unacked byte |
| 16 | u32 | `next_seq` | seq of the next record (starts at 1; `first_seq = 0` in a block means "none") |
| 20 | u32 | `dropped` | records evicted (overwrite-oldest) since init |
| 24 | u32 | `boot_count` | boots that kept this ring (0 = initialised this boot) |
| 28 | u32 | `checksum` | sum of the seven u32 words above |

Record offsets: `len` @0, `type` @1, `seq` @2 (u32), `t_us` @6 (u32), payload @10.
CMD payload: `cmd` @10, `status` @11, `plen` @12, request bytes @13.. (the first ≤ 8 bytes after
`[len, cmd]`); CMD records are 13–21 B. FRAME payload: `idx` @10 (u16), `pattern` @12 (u16),
`sd_load_us` @14 (**u32** — 129 ms SD reads have been observed; u16 would clip at 65 ms),
`spi_us` @18 (u16), `req_age_us` @20 (**u32**: dispatch of the `SET_FRAME_POSITION` that requested this
frame — `loadFrame` entry for Mode 2/4 — to the SPI start; excludes USB/host queueing; u32 so a 30–90 ms
card stall is representable), `superseded` @24 (u8: frames loaded into `frame_buf_` but replaced before
any transfer since the last FRAME record), `flags` @25 (bit0 frame came from an SD read, bit1 the
pattern file is contiguous = O(1) seek path, bit2 open-loop playback read the frame ahead of time:
`sd_load_us` is then that earlier read and not a part of `req_age_us`); **26 B total** (ring v2; 20 B in v1 — decoders read the
first 10 payload bytes and treat the rest as optional). STATE payload: `kind` @10, `code` @11, `arg`
@12 (u16); 14 B total. `t_us` is raw `micros()` (wraps every 71.6 min; the host unwraps using `seq` and the block's
`t_now_us`).

**What gets recorded** (producer hooks, all in `CommandProcessor.cpp`):

- `CMD` — in `handleBinaryCommand`: `t_us` = `micros()` at receipt (before dispatch); after the
  dispatch switch the record carries the opcode, the reply's status byte
  (`MessageSource::lastResponseStatus()`, 0xFF if none was queued) and the first ≤ 8 request bytes.
  `GET_TELEMETRY_BLOCK` (0xA9) itself is **not** recorded (a poller looping on `more` would fill the
  ring with records of reading the ring); 0xC2/0xCA/0xCB/0xA8 are. Not recorded: 0x32 stream frames
  and the 0x85/0xE0 bulk-upload headers (different dispatch paths), and `SYSTEM_RESET` 0x01 (it
  resets before the record would be appended — the next boot's `STATE(boot)` marks it).
- `FRAME` — in `transmitOnRefresh`, when `cur_frame_index_` or `pattern_id_` differs from the last
  FRAME recorded (reset at every `enterPatternMode`, so the first frame of a trial is always
  recorded). `t_us` = start of `SpiManager::transferFrame` (what the panels latch), `spi_us` = its
  duration, `sd_load_us` = the duration of the `readFrame` that produced this frame (`Health::stats.last_sd_read_us`),
  `req_age_us` = SPI start − the request's dispatch time (`superseded` counts loads that never reached
  the panels). A held frame re-sent every refresh tick costs nothing.
  Metronome builds: `t_us` = the frame's first panel pair on the wire, and `spi_us` = the length
  of the frame sent before it (first slot to last pair), because this frame is still going out
  when the record is written. Each panel of a frame gets its block at its own slot, up to one
  frame period minus one slot after `t_us` (`GET_OPERATING_MODE` gives ticks per frame and pairs).
- `STATE` — `boot` in `Telemetry::begin()`; `sd_open` (+ `state_change` on success) in
  `enterPatternMode`; `state_change` in `enterAllOff` (STOP / ALL_OFF / trial timer / glyph
  timeout), `enterAllOn`, `enterStreamingFrame`, and on an actual change in `handleSetFramePosition`
  / the PSRAM handlers; `error_glyph` in `showError`; `sd_slow` (+ `sd_slow_ctx`) in `readFrameCounted` when
  a `readFrame` exceeds 10 ms, or when a read ahead of time (open-loop playback) fails; `sd_layout` after a successful `sd_open`; `sd_reads` in `enterAllOff` /
  the next `enterPatternMode` for the pattern being left; `telemetry` in `SET_TELEMETRY`;
  `ring_overrun` from the ring itself.
- **Synthetic producer** (bench test T1, drain throughput): `SET_TELEMETRY` flags **bit7** turns on
  a dummy CMD-type record — `cmd 0xFE, status 0, plen 4, payload = counter u32` (restarts at 0 on
  each enable) — generated from `loop()` (`Telemetry::service()`) at `rate` records/s, paced by
  `micros()` accumulation (no timer; catch-up after a loop stall is capped at 256 records per
  call). Not gated by events bit0, so a pure synthetic stream is a valid setup. **Off at boot.**

**Opcodes.**

- `SET_TELEMETRY` **0xA8** — `[04 A8 flags rate_lo rate_hi]`, or the 2-byte form `[02 A8 flags]`.
  `flags` bit0 = record events (default **ON** at every boot — recording costs nothing until
  drained), bit7 = synthetic producer on at `rate` records/s (u16; `rate` 0 = off), bits 1..6
  reserved (analog ticks come later). The 2-byte form leaves `rate` unchanged. Reply: status 0, no
  payload. Records `STATE(telemetry, flags, rate)` — before the gate closes on a disable, after it
  opens on an enable — so the transition is always in the log. Ignored (stays disabled) once the
  heap guard has tripped.
- `GET_TELEMETRY_BLOCK` **0xA9** — `[08 A9 ack_seq u32 LE, max_bytes u16 LE, flags u8]` (`flags`
  reserved; the byte may be omitted). The controller **first advances `read_off` past every record
  with `seq ≤ ack_seq`** (`ack_seq = 0xFFFFFFFF` means "no ack"), **then replies** with the header
  plus as many *whole* records from `read_off` as fit in `min(max_bytes, 178)` bytes **without
  advancing `read_off`** — they are freed only by a later ack. PAD records are skipped, never
  returned. Reply payload = 18-byte header + records verbatim:

| Off | Type | Field | Meaning |
|---|---|---|---|
| 0 | u32 | `t_now_us` | controller `micros()` at reply time (pair with the host receive time to fit a clock) |
| 4 | u32 | `first_seq` | seq of the first returned record; 0 if none |
| 8 | u16 | `n_records` | records in this block |
| 10 | u32 | `dropped` | records evicted since the ring was initialised |
| 14 | u8 | `more` | 1 if unread records remain after this block — ask again immediately |
| 15 | u8 | `flags` | bit0 `events_enabled`, bit1 contents survived a reboot (`boot_count > 0`), bit2 ring disabled: heap collision, bit3 synthetic producer on |
| 16 | u16 | `boot_count` | boots that kept this ring (saturates at 65535) |

  Why 178 and not 180: `sendResponse` accepts a payload only while `3 + payload_len < 200`
  (`RESP_BUF_SIZE`), i.e. ≤ 196 B, and the header takes 18. A maximal CMD record is 21 B, so a
  block always carries at least one record when any is pending.

**Ack semantics / lossless drain.** The host keeps the last seq it has *stored* and sends it as
`ack_seq` on the **next** request: a reply that is lost or times out is re-served unchanged on the
re-ask (same `first_seq`, same bytes), because nothing is freed until the host says so (or the ring
overflows — then the seq gap and `dropped` say exactly what was lost). A lower or repeated ack is a
no-op; acking frees exactly the records with `seq ≤ ack_seq`. Drain loop:
`ack = 0xFFFFFFFF; loop { reply = 0xA9(ack, 178); store records; ack = last seq; if !more: break }`,
then one final `0xA9(ack, 0)` frees the last block. At 286 Hz Mode-3 streaming the ring fills at
~10 KB/s, so a poller must loop on `more` (~56 chunks/s), not take one chunk per poll.

**Cost.** Recording is a few dozen byte stores + two one-to-three-line dcache flushes per record
(see the cache note above) and one heap-break compare, gated by one DTCM boolean; nothing runs when
events are disabled. Ring capacity: 65,504 B ≈ 3,000–4,000 records ≈ 6 s at the worst case above,
≥ 50 s of a typical Mode-2 run, indefinitely for an idle controller.

**Semantics and known limitations (read before interpreting a drain).**

- **FRAME records describe SD-playback frames only** (Modes 2/3/4: `loadFrame` → `transmitOnRefresh`).
  Streamed (0x32, Mode 5) and PSRAM (0x3A) frames are not tracked — they re-send a held
  buffer whose `cur_frame_index_`/`pattern_id_` do not change. Known limitation; frame-generation
  tracking for those paths is deferred ([#54](https://github.com/reiserlab/LED-Display_G6_Firmware_Arena/issues/54)).
- **`t_us` semantics.** CMD `t_us` = **dispatch entry** (`handleBinaryCommand` start), not the byte's
  arrival on USB; FRAME `t_us` = **start of the SPI transfer**, not the moment the LEDs change (add
  `spi_us` + the panel latch). In the metronome builds do not add `spi_us` (it belongs to the
  frame before): a panel changes at its own slot after `t_us`, see the FRAME record above. **`seq` is the append order, and `t_us` may be non-monotonic within
  one dispatch**: a CMD record is appended *after* its handler ran, so the STATE records that
  handler produced (e.g. `sd_open`, `state_change`, `telemetry`) precede the CMD in `seq` while
  carrying a later `t_us`. Sort by `seq` for causality, by `t_us` for timing — do not assert one from
  the other.
- **Retention.** At the ~10 KB/s worst case (286 Hz Mode-3, CMD + FRAME per step) the ring holds
  ≈ 6 s. Under sustained overflow the `STATE(ring_overrun)` marker written at the first eviction is
  itself evicted after another ring-full — it is **not guaranteed to survive**. The durable contract
  is `dropped` in the block header plus the `seq` gap (gap == records evicted, PADs excluded; the
  marker's own eviction is counted).
- **Single-copy header.** The 32-byte header is one copy, flushed after every append. A reset that
  lands *during* the header write (a ~100 ns window) can leave a header that fails the checksum, and
  the boot then initialises the ring — losing the history. Accepted for this diagnostic build: the
  #50 wedge is a *hang*, the program-button reboot happens minutes later with no append in flight.
  Dual headers / a linker-reserved region / 64-bit cursors / per-transport (TCP) read cursors are
  recorded as deferred, tracked in [#54](https://github.com/reiserlab/LED-Display_G6_Firmware_Arena/issues/54).
- **Ack guard.** An `ack_seq ≥ next_seq` (never generated by this incarnation — e.g. a host still
  holding an ack from before a power cycle re-initialised the ring) is ignored, so a stale ack can
  never free unseen records; `seq` 0 and 0xFFFFFFFF are never emitted. The heap guard runs on the
  ack/peek/configure paths as well as on append.

**Host tooling.** `scripts/telemetry_drain.py --port …` is a pyserial drainer that prints every
record as a JSON line, tracks seq gaps, and summarises on Ctrl-C (`--raw-out` also writes the raw
blocks with a host receive stamp — the proposal's § 7 sidecar); `tests/telemetry_codec.py` is the
decoder both it and the HIL tests use.
### Qwiic / STEMMA QT jack (I2C bridge)

The arena_10-10 v2 and the arena_10-14 have a Qwiic jack (as the retired arena_12-18, J2): GND, +3.3 V, SDA → Teensy D17 (SDA1), SCL → D16 (SCL1),
i.e. `Wire1` — separate from the MCP4725 AO DAC on `Wire` (D18/D19). The board has no pull-ups
on it (the breakouts carry 10k each); the firmware runs it at 100 kHz. Two commands expose the
bus to a host so sensors can be validated without sensor-specific firmware:

- `GET_I2C_SCAN` (0xB0): `[01 B0]` → `[count, addr...]`, the 7-bit addresses (0x08–0x77) that ACK.
  A bus error, or a scan running past 500 ms, returns `status = 4` instead.
- `I2C_TRANSFER` (0xB1): `[len B1 addr wlen w... rlen]` → the `rlen` bytes read. Writes `wlen`
  bytes, then reads `rlen` under a repeated start; `wlen = 0` is a plain read, `rlen = 0` a plain
  write, both zero an ACK probe. `rlen ≤ 64`. Status: 1 bad framing, 2 address NACK, 3 data NACK,
  4 bus error/timeout, 5 short read.

Builds with the jack set feature bit 1 (`qwiic_i2c`) in the `0xC2` feature bitmap; hosts gate
0xB0/0xB1 on it. arena_10-10 builds without `-DARENA_10_10_V2` and 2x10 builds (no jack) leave it clear and answer both with
`status = 1`. Both block the control loop for the
transaction (≲ 12 ms for a full scan) — bench use, not the display hot path. `pixi run qwiic-probe`
(`scripts/qwiic_probe.py`) scans the bus, maps PCA9548 mux channels, identifies the LAB-211 sensors
(AS7343, TSL2591, VEML7700) and takes readings; `pixi run qwiic-read` streams all of them
continuously (paced to the slowest integration, ~6.7 Hz with the AS7343, Ctrl-C for stats);
`tests/test_qwiic_i2c.py` covers the same under pytest and skips whatever is not plugged in.

The LAB-214 peripherals are host-side too — register maps in `tests/qwiic_peripherals.py`, nothing
sensor-specific in firmware: SHT4x temperature/humidity (0x44), LSM6DSOX 6-axis IMU (0x6A; tilt
from the gravity vector plus a latched "bumped since last read" flag via the wake-up detector), and
the PCA9685 servo driver (0x40; also answers all-call 0x70, reads included, until `configure()`
clears it, which collides with a PCA9548 mux's default — `locate_devices()` reads MODE1 to tell them
apart; the SparkFun pHAT's logic needs its own USB-C power, it is not fed by the Qwiic 3.3 V). `pixi run qwiic-probe` identifies and reads them alongside
the light sensors; `pixi run qwiic-env` is a 1 Hz temperature / humidity / tilt / bump readout
(`-- --csv`); `pixi run qwiic-servo -- --channel 0 --us 1500` positions a servo (servo power from
the driver board's own supply, never the Qwiic 3.3 V); `pixi run qwiic-soak` hammers every attached
device with read-only transfers and reports error counts, latency and the controller's
`loop_max_1s_us` — the bus-limit check for device count, cable length and clock; `pixi run
qwiic-display-soak` runs the same traffic against an ALL_ON display and reports frames pushed
vs. expected (bench 2026-10-12: 400 fps held, no frame lost, loop gap grows by the wire time).
`tests/test_qwiic_peripherals.py` covers all of it under pytest. The bus clock is a build-time
constant with an override for bench work: `PLATFORMIO_BUILD_FLAGS=-DQWIIC_I2C_CLOCK_HZ=400000
pixi run deploy-10-10-v2` (or `deploy-10-14`). Bench results: `docs/development/qwiic-bench-2026-10-12.md`.

## SD pattern playback (Modes 2/3/4)

Patterns are `/patterns/*.pat` files on the built-in SD card, in the v2 `G6PT` format
([`g6_04-pattern-file-format.md`](https://github.com/reiserlab/Modular-LED-Display/blob/main/docs/development/g6_04-pattern-file-format.md)):
18-byte header + per-frame `"FR"` prefix + panel blocks + CRC-16 trailer. Files are sorted
alphabetically and addressed by a **1-based pattern ID** (`TRIAL_PARAMS` `pattern_id`). The reader
validates the **header CRC-8** on open and the **per-frame CRC-16** on each frame read, and checks
that the pattern has the build's columns and at least the active rows (of a pattern with more
rows, rows 1 to `active rows` are shown: "Active panel rows" above, feature bit 17).

On any SD/CRC/parameter fault the controller shows a **"CE / NN" error glyph** on all panels for ≥750 ms
(codes in `constants.h` `ControllerError`, e.g. `04` = no card, `06` = header CRC, `07` = frame CRC,
`08` = arena geometry mismatch) and replies with `status = 1`.

## Checks without a controller (CI)

Three checks need no controller and open no serial port. `.github/workflows/ci.yml`
runs them on every pull request and on every push to `main`:

```sh
pixi run check-commands   # the firmware's opcodes and feature bits against tests/commands.py
pixi run test-host        # every test of tests/ that needs no controller
pixi run build-10-10-v2   # the three builds (also build-10-14, build-10-10-v1)
```

- **Command check** (`scripts/check_commands.py`): every opcode of `src/commands.h` and
  every feature bit of `src/constants.h` must be in `tests/commands.py` with the same name
  and the same value, and the other way round; a value used by two names is reported too,
  and a line the check cannot read stops it. What it does not see: the tables of other hosts
  (webDisplayTools, the Python library), the opcode constants some scripts define for
  themselves, a value changed in both files at once (there is no record of the values
  released firmware uses), and which feature bits a build reports.
- **Host tests**: `--host-only` makes `tests/conftest.py` leave out every test that takes
  the `transport` fixture (by itself or through `pat`). The fixture refuses as well, and so
  do the transports of `tests/transport.py` (the run sets `ARENA_HOST_ONLY=1`, which a
  program started by a test inherits), so the tests and bench tools that use them cannot
  open a controller's port even with an arena attached. A `--transport` given after the
  flag does not undo it. A script that opens a serial port by other means is not covered.

## Hardware-in-the-loop tests

`tests/` is a pytest suite that drives a live controller over USB-CDC (see
`tests/conftest.py` for the transport options; the TCP option is kept, but TCP is not
actively supported or tested). **The automated suite formats the SD card** and changes stored
settings; run it on a spare card. Eleven tests of the serial suite also open a TCP
connection to the controller (in `tests/test_gh16_bulk_download.py` and three
`tests/test_pr27_*.py` files: the guards against two hosts at once) and fail on the current
builds; some of them have changed the card before they get that far.

```sh
pixi run test-serial            # automated suite over USB-CDC
pixi run test-tcp -- --ip 10.0.0.x   # TCP: not actively supported, no answer from the current builds
pixi run test-serial-visual     # opt-in guided tests (human at the arena; -s already set)
pixi run -e debugad3 test-serial-ad3   # opt-in AD3-instrumented tests (Analog Discovery 3)
```

Guided-visual tests are marked `visual` (need `--visual`), AD3-instrumented
tests `ad3` (need `--ad3` plus the `debugad3` pixi environment and the
Digilent WaveForms runtime; wiring in `tests/ad3_row_probe.py`). Both are
skipped by default.

`tests/test_pr15_stuck_row_timeout.py` additionally needs one panel flashed
with Panel-Firmware's `pico_v031_twopiotimeouttest` forced-fault build; its
module docstring is the full walkthrough (flash command, why the arena's
display-mode patching makes the `0x1B` step mandatory, and why brightness,
not shape, is the pass/fail discriminator).

## Host tooling

- **[Arena Console](https://reiserlab.github.io/webDisplayTools/arena_console.html)** — the
  browser-based Web Serial control panel (buttons for every command, stream presets, raw-hex
  send, and `.bin` / `.pat` upload-and-stream), in webDisplayTools.
- `scripts/all_on.py`, `controller_info.py`, `play_pattern.py`, `probe.py` — standalone
  TCP clients (no `arena_interface` dependency); for firmware with the TCP transport on, which
  the current builds do not have.
- `scripts/all_on_serial.py`, `scripts/multi_port_capture.py` — USB-CDC bench tools for the
  CIPO diagnostic (blocking `DEBUG_SERIAL` builds; no environment builds one now, see Build): drive all-on over serial and capture/parse the
  `[spi] CIPO` stream on the same pipe. `multi_port_capture.py` additionally taps both panels'
  `SPI_DIAG` heartbeats on their own ports to confirm per-panel frame reception.
- `scripts/telemetry_drain.py` — USB-CDC drainer for the telemetry ring (0xA9 with ack cursor):
  JSON-lines records, seq-gap tracking, Ctrl-C summary; `scripts/soak_mode3.py` — browser-free
  Mode-3 soak driver for issue #50.

## TCP transport — not actively supported

TCP is not actively supported or tested; it worked in earlier firmware versions. In the
current builds the network start (`net.begin()`) and the TCP service calls are commented out
in `src/main.cpp`, because the start hung a board without an Ethernet link, so a controller
does not answer on TCP. The code (`NetworkManager`), the `test-tcp` tasks and the TCP
clients in `scripts/` are kept for a later return. What was known when it worked:

**Throughput limitation.** TCP upload throughput (host → controller → SD) is capped at approximately **84 kB/s** — about 16× slower than the USB-CDC serial path (~1370 kB/s; this text said 6× until 2026-12-30, which does not fit the two figures) — and is unaffected by reducing LWIP's delayed-ACK timer (`TCP_TMR_INTERVAL`). The root cause was thought to lie inside QNEthernet's connection receive-buffer management (an explanation from that time, not proven): each call to `client_.available()` / `client_.read()` appears to expose only one LWIP pbuf worth of data at a time (~1 TCP segment ≈ 1460 bytes), regardless of how many segments have actually arrived from the host. Because the firmware must cycle through `readBulkBytes` → SD write (~3 ms) → `readBulkBytes` for every such chunk, and each cycle triggers two `Ethernet.loop()` passes whose overhead is non-trivial, throughput stalls well below what the network or SD card could sustain. The download direction (controller → host, ~5000 kB/s) is unaffected because there the bottleneck is the 100 Mbps Ethernet link, not the receive path. Closing the upload gap would require either patching QNEthernet's `ConnectionManager` to deliver all buffered pbufs in a single `read()` call, or restructuring the file-transfer path to use UDP datagrams (eliminating the receive-buffer issue entirely at the cost of application-level sequencing).
