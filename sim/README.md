# Simulated controller, built from the firmware (trial, LAB-399)

The firmware's own code (19 of the 21 files of `src/`, with `setup()` and `loop()`; board and flags of the build `arena-10-10-v2`
in `platformio.ini`), with stand-ins for the hardware.
No firmware file is edited. One source, two builds: a program for Python and the firmware tests, and a WebAssembly
file for the web page. **This is a trial.**

It speaks the command frame, version 2 of 2026-12-31 (`F5`, length, request number, opcode, body, CRC-16; behind the
marker `F5` is sent as `F6 01` and `F6` as `F6 02`), because the firmware does. `test_frame.py` compares the firmware's
parser with the spec.

    python3 sim/build.py native             # Mac or Linux: needs clang++
    python3 sim/build.py web --emcc PATH    # needs Emscripten (tried with 7.0.5); also makes the folder sim/build/arena-sim-web
    python3 sim/build.py asan               # finds memory errors

GitHub's checks (`.github/workflows/ci.yml`) build it on Linux for every pull request and run its tests:
`pixi run sim-build`, `pixi run sim-test`, and on the web build `node sim/test-page.js`. They run neither the
firmware's controller tests on the simulator nor the comparison of the builds.

## When the firmware changes

What is in `FILES` in `build.py` is the firmware itself: a change there is in the simulator with the next build. The
checks on a pull request fail when something else has to be done:

| What changed | What fails | What to do |
|---|---|---|
| A function or a name that the simulator needs, or an expression that `build.py` replaces | The build | Change the stand-in, in the same pull request |
| A new file in `src/` | `test_linkage.py` | Add it to `FILES`; if it cannot run without the hardware, write a stand-in and add it to `BY_HAND` in `linkage.py` |
| `QwiicBus.cpp` or `DmaCache.cpp`, which the simulator has in a short form of its own, or `Health.cpp`, of which it has the watchdog and the CPU load | `test_linkage.py` | Compare the two, change the stand-in where needed, then `python3 sim/linkage.py --reviewed` |
| The message, table or reply code of the panel firmware on its `main` | "Panel model follows the panel firmware" | Compare it with `world.cpp`, then `python3 sim/linkage.py --panel DIR --reviewed` (a checkout of the panel repository), which also copies the files of `sim/panel/` again |

`linkage.json` holds the versions that were compared last. The checks see that a file changed, not whether the model is
right: that is the work of whoever notes the comparison. The last check looks at the panel firmware as it is today, so it
can fail on a pull request that has nothing to do with it: then the comparison comes first, in a pull request of its own.

## Get the web build without Emscripten

Each run of GitHub's checks keeps the folder `arena-sim-web` for 90 days: the WebAssembly file, `arena-sim-page.js`,
`world.txt`, and `built-from.json` with the firmware commit and the SHA-256 of each file. A project that uses the
simulator in a page gets the newest one from `main` into a new folder with

    gh run download -R reiserlab/LED-Display_G6_Firmware_Arena -n arena-sim-web -D NEW_FOLDER "$(gh run list \
      -R reiserlab/LED-Display_G6_Firmware_Arena -w ci.yml -b main -e push -s success -L 1 --json databaseId -q '.[0].databaseId')"

and keeps the four files in its own repository. Take it from `main` only: on a pull request the checks run on a
merge commit that is in no branch, and `built-from.json` names that one.

## Use it from Python

`--port` gives the program a software serial port (a link `…/arena-sim-XXXXXX/port` to `/dev/ttysNNN`). Whatever takes a port name can use it:

    P=tests/data/G6_2x10_grating_rotation_20px_range6.pat
    python3 sim/sim_port.py --rows 2 $P -- pytest tests/test_commands.py --transport=serial --port {port} --pat $P
    python3 sim/sim_port.py --rows 2 $P -- env ARENA_PORT={port} pytest -m hardware tests/test_hardware.py   # arena-interface

The firmware tests and `arena-interface` look for a controller by themselves when they get no port, and would then
open a real one. `sim_port.py` therefore refuses a command without `{port}`.

With `--port` the simulator follows the computer's clock. When the computer holds it up for more than 5 ms, its
clock stands still for that time. Without `--port`, time is virtual: the same input gives the same bytes in both builds.

    sim/build/arena-sim $P < sim/commands.txt
    node sim/run-web.js $P < sim/commands.txt   # same output

## Restart and cold start

The controller restarts after a Reset (0x01), when its main loop stands still for 2 s (the watchdog; setting `busy MS`), and
when its power is switched off and on (setting `power-cycle`, while it runs). The firmware then starts from nothing: the
program runs itself again, and a page puts the simulator's first memory back. Only what a board keeps is handed over:

| | Reset, watchdog | Power off and on |
|---|---|---|
| Card, EEPROM, cables, settings | kept | kept |
| Trace, crash record, the previous run's record (0xCA), registers of the DAC and the USB-C chip | kept | lost |
| Panels | go on, with their tables | start again, with their stored tables |

The firmware stops in the middle of what it does, as on the board: a command that the watchdog cuts off gets no reply, and only
what it had done by then stays.

To the host it looks like this:

- The port is gone at the reset and back after 0.3 s, under the same name. What the host had not read by then is lost
  (with `--port` it gets up to 0.1 s for it). A program has to close the port and open it again. The name behind the link can be another one.
- The first answer comes about 3.5 s after the reset (3.2 to 3.8 s with 20 panels), and the panel checks go on after it.
- In a page, the port of `installFakeSerial` ends its streams with a `NetworkError`, tells `disconnect` and `connect`, and
  cannot be opened in between. Without it, `onUsb(there)` tells the same, and `usb()` says how it is now.

A simulator that is started is past all this: it has run for 15 s. `--port --cold`, and the option `coldStart: true` of a
page, begin with a power-on instead: the port is there, and nothing is answered yet. What is not stored on a board (Analog Out,
PWM) is then off, and the page's options for it are named in `untranslated`.

    python3 sim/sim_port.py --cold --world sim/world.txt $P -- YOUR_PROGRAM {port}

Without `--port` the restart takes virtual time only: the next line of the input meets a controller that has started.

## What is connected: one settings file

`world.txt` says which panels answer, which cables are plugged in, what the inputs read, how much current the arena
draws and what is on the card. The same lines work in Python, in the tests and in a web page:

    python3 sim/sim_port.py --world sim/world.txt $P -- pytest tests/test_commands.py --transport=serial --port {port} --pat $P

From Python a line can also be sent while the simulator runs, and the panels can be read:

    sim = SimPort('--world', 'sim/world.txt')
    with sim as port:
        sim.set('panel 7 absent')
        sim.state()['panels'][0]['light']

A setting that is refused changes nothing. A second cable on a port adds to the first: "cable dio1 dio2" joins two lines. To move a plug, `unplug` it first.

    node sim/run-web.js --world sim/world.txt $P < sim/commands.txt    # the same settings on the web build

Without a settings file nothing is connected: no panel answers, and the inputs stand still. USB-C power is then a 5 V,
5 A contract, and no CPU load is reported.

Three settings are for the failure paths of a program:

- `power …` says what the USB-C power supply does: contract, no contract, no PD, nothing on the cable, or a power chip that
  does not answer. The firmware's own `PowerInput.cpp` finds that out through a model of the chip (`usb_c.cpp`), so its states,
  times, registers and trace (0x9A, 0x9B) are real; they follow within milliseconds to 2 s.
- `busy MS` stops the main loop: no command is taken and no reply is made. USB still takes 4096 bytes; then a write waits,
  in a page as well (`port.writable`). After 2 s the watchdog restarts the controller.
- `load PERCENT` is the CPU load that the health record (0xCA) then reports, once a second. It does not follow what the controller does.

| File | What it is |
|---|---|
| `arena_sim.cpp` | The stand-ins, the start-up and main loop, the software serial port, the functions both builds offer |
| `world.txt`, `world.cpp`, `world.h` | The settings file with every setting explained; the panel model, cables and supply behind it |
| `kept.h` | Writes and reads what a restart keeps |
| `usb_c.cpp`, `usb_c.h` | The USB-C power chip (FUSB302) and the supply on the cable, as the firmware sees them |
| `panel/` | Exact copies of the files of the panel firmware that need no hardware; `world.cpp` compiles them |
| `linkage.py`, `linkage.json`, `test_linkage.py` | Say when firmware that is written again by hand here has changed (above) |
| `stub/` | Headers in place of the Teensy core, SD, SPI, Wire, EEPROM and Ethernet libraries |
| `build.py` | The builds. In copies of a few files it replaces expressions that only a Teensy can run: fixed addresses, the crash handler, and functions that the simulator asks too (`PATCHES`) |
| `sim_port.py` | Starts the program and gives its port to a command, or to a Python `with` block |
| `test_sim.py`, `test_world.py` | Tests of the simulator itself, with expected replies: `pytest sim/test_sim.py sim/test_world.py` |
| `test_restart.py` | Tests of the restart: what stays, the watchdog, the port, the cold start: `pytest sim/test_restart.py` |
| `frame.py`, `test_frame.py` | The frame and its reading rules, written from the text of the spec; the firmware's parser and file commands against them and against the spec's vectors (`tests/data/host_link_vectors.json`): `pytest sim/test_frame.py` |
| `test-page.js` | Tests of `arena-sim-page.js` on the web build: files byte for byte, faults, state: `node sim/test-page.js` |
| `run-web.js` | The command-line program on the WebAssembly build |
| `arena-sim-page.js` | The names of the older JavaScript simulator (`createController`, its options, its `state`) on this one, for G6 Studio (`?sim=1`) |
| `old-names-server.js` | The same for the bring-up script, in the place of its `sim_server.js` |
| `gap-list-2026-12-31.md` | What fails when the older simulator's tests run on this one, and why |
| `replay_recording.py` | Sends a recorded session with a real controller to the simulator and compares the replies; for recordings from before the command frame |
| `commands.txt`, `random_commands.py` | Input to compare the builds |

## What it cannot do

- **Panels** answer, hold their tables and show frames. Their message lengths, types, tables with checks and answers, diagnostics
  record and reply tail are the panel firmware's own code (`sim/panel/`, from its `main` of 2027-01-01, `7950e1a`, the release
  `g6-panel-v0.9.0`). The rest is a model written by hand after it. A panel has the label of a four-color v0.5 panel if `world.txt` does not
  say another `type`. An error glyph is a dark panel that takes only queries and a label for 3 s. Storing in a panel never fails. A panel firmware update, frames stored in the panel, and trigger or gate signals are
  missing. The light is a sum over pixels and range, with no color and no timing.
- **Supply current** is computed from that light, and with a fixed number of mA for an LED held on in an LED scan.
  The numbers in `world.txt` are examples, not measurements. The Qwiic bus is empty.
- **The web page does not read `world.txt` by itself.** `arena-sim-page.js` turns the older simulator's options into the same
  lines, or takes the text of a settings file as the option `world`, which then alone says what is connected. Patterns
  come from the option `patterns`; a line `card FILE` names one of them.
- **A web page that does not read** never stops the controller: its stream takes every reply. With `--port` it does stop, as USB would, and drops a reply after 1 s.
  The setting `host-pause MS` (while it runs) makes any host, a page too, take nothing for that long: the controller then drops replies, and
  the host gets the start of a cut one.
- **SD and SPI take no time.** The simulator cannot prove timing.
- **The USB-C supply** is a simple one: 5, 9, 12 and 15 V, it takes every request that it can meet, and it keeps the 5 V on
  after a hard reset (0x9A 3), where a real one may restart the controller. **The CPU load** is what the setting says.
- **The feature list (0xC2)** is the firmware's. Each bit says how the controller takes commands, and that is true here.
  Two of them do less than on an arena: the Qwiic bus answers as one with nothing plugged in, and a frame stored in the
  panels (0x3A) is accepted but no panel shows it.
- **A crash** of the firmware cannot be shown: the address in the record of a watchdog reset is made up (`51515151`), and the
  times of a restart are estimates from the code and the Teensy core, not measured on a board. A reset while the card is written harms no file.
- **The start-up after a reset runs at once**, and then the controller is silent until the clock is there. So the panels and the
  power supply are at once as they will be after the start-up (an arena goes dark at the reset, not seconds later), and a
  setting that is sent meanwhile comes after it.
- **An endless loop** of the firmware that never looks at the clock hangs the simulator too: the watchdog cannot end it.
- **Fault paths of the hardware** never run: the DAC always answers, the card is never full, interrupt masks and
  priorities do nothing.

**Comparing two builds shows that they agree with each other, not with a real controller.** `replay_recording.py`
does the second, for recordings from before the command frame. Its card files come from the recording, so file blocks
agreed by construction; 0x8C has other arguments since the frame.

## Results (2027-01-01, firmware `aa9d3ee`)

All on the simulator, none on a controller.

| Check | Result |
|---|---|
| `pytest sim` (parser, vectors, files, panels, cables, power, load, restart, the link to the firmware) | 259 passed |
| `node sim/test-page.js` | 47 passed (one needs `WEB_DISPLAY_TOOLS`) |
| Native, WebAssembly and memory-checked builds on seven command lists, three of them with restarts | same bytes, no memory error |
| The same with g++ 15 and for an x86 processor (six of the lists) | same bytes, but for the build's own name (0xCB) |
| The firmware's own controller tests, unchanged, each file on a simulator of its own, with `world.txt`, the switches below and `TELEMETRY_RESET_OK=1` | 548 passed, 10 failed, 37 skipped (56 files) |

The ten failures:

- `test_panel_identity.py` (4): it computes the checksum of a panel as before the panel types (`g6-panel-v0.9.0` also counts the dead
  times), and stores a label with type 5, which that firmware does not know. A real panel with this firmware would fail them too.
- `test_health.py`: the CPU load does not follow the frames (1).
- `test_stream_trigger.py` sends frames for 4 rows (2; both pass with `--rows 4`).
- `test_telemetry.py`: a frame goes to the panels in less than 1 us of the computer's clock, and the test wants more than 0;
  and a test that counts records allows for 10 others, where 20 panels have just reported their temperatures (2).
- `test_telemetry.py`, `test_ring_survives_system_reset` (1): it wants bit 6 of the reset cause after 0x01. In the header of the chip
  that is the JTAG bit, and a software reset sets bit 1, as here. It also wants 0x01 as the last step, but the firmware has
  noted the end of that step before it restarts. Not checked on a controller.

The tests of one file can take away a pattern that another file needs: give each file its own simulator. On a busy computer tests that
compare the simulator with the computer's clock can fail as well (a PWM frequency, samples without a gap).

**The simulator does not show:** a reply that comes later from the Qwiic bus, debug text
(the build has none), and the exact edge of the 30 s of an upload (tested 20 ms on either side). The 1 s of a reply is shown to
the millisecond of the simulator's clock: a host that reads after 999 ms loses nothing, after 1000 ms it does.

A page's stream has no limit, as in the browser: a page that never reads keeps every reply in memory.

## Results before the command frame (2026-12-31, `6fafa9e`)

From firmware with the old form of commands; not repeated on the frame.

| Check | Result |
|---|---|
| The firmware's own controller tests, unchanged, with `world.txt` and the switches for panels and cables on | 360 passed, 15 failed, 37 skipped (48 files) |
| `arena-interface` hardware tests (`254b8a4`), unchanged, with `world.txt` | 15 passed, 4 skipped |
| The older simulator's tests: G6 Studio browser check, bring-up | see `gap-list-2026-12-31.md` |
| G6 Studio in Chrome on the WebAssembly build: connect, play, stop | 7 of 7 |
| Native, WebAssembly and memory-checked builds on seven command lists, and four with `world.txt` | same bytes, no memory error |
| Replay of four recorded sessions with the real 10-10 (about 25,400 commands); at `1ffeb9b`, not repeated | status differs only for the Qwiic sensor (0xB1) and a panel query (0xDC) |

The switches: `G6_BANK_PANEL=1 G6_BANK_STORE=1 G6_BANK_RANGE=1-10 G6_DIAG_PANEL=1 G6_ID_PANEL=1 G6_ID_ALL=1
G6_ID_STORE=1 DIO34_LOOPBACK=1`. The 15 failures: 11 need Ethernet, 3 the CPU load or the watchdog, 1 a card read that takes
time. Not run: `test_panel_inventory.py` (it restarts the controller), `test_bench_tools.py`, `test_arena_port.py`,
`test_usb_input_soak.py` and the visual tests. In the replay many replies have other contents: counters, times,
samples, panel and supply data.

What the simulator shows of the firmware itself: when a host stops in the middle of a pattern upload (0x85) and
another connects within 30 s, the next command is taken as file data. When a host sends many commands without reading,
replies are lost. The firmware session confirmed both on the 10-10 v2 bench controller on 2026-12-31 (its commit `a3edfcb`). The
number of lost replies differs there: the board loses a few of 100 to 2000, the simulator all that do not fit.

## Before anything uses it

- Give the controller's state a place in `arena_sim.cpp`: `arena-sim-page.js` copies the whole memory for each look at
  it. (The request log and the refused Stop are behind the firmware's parser already.)
- Show it when two outputs drive one cable. Now the high one wins.
- Compile more of the panel: its order of checks and errors (`messenger.cpp`) is still written again in `world.cpp`. That
  needs a file without Arduino in the panel repository.
