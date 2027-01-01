# Simulated controller, built from the firmware (trial, LAB-399)

The firmware's own command code (16 files of `src/`, build `arena-10-10-v2`), with stand-ins for the hardware.
No firmware file is edited. One source, two builds: a program for Python and the firmware tests, and a WebAssembly
file for the web page. **This is a trial.**

It speaks the command frame, version 2 of 2026-12-31 (`F5`, length, request number, opcode, body, CRC-16; behind the
marker `F5` is sent as `F6 01` and `F6` as `F6 02`), because the firmware does. `test_frame.py` compares the firmware's
parser with the spec.

    python3 sim/build.py native             # Mac or Linux: needs clang++
    python3 sim/build.py web --emcc PATH    # needs Emscripten (tried with 7.0.5)
    python3 sim/build.py asan               # finds memory errors

GitHub's checks (`.github/workflows/ci.yml`) build it on Linux for every pull request and run its tests:
`pixi run sim-build`, `pixi run sim-test`, and on the web build `node sim/test-page.js`. They run neither the
firmware's controller tests on the simulator nor the comparison of the builds.

## Use it from Python

`--port` gives the program a software serial port (`/dev/ttysNNN`). Whatever takes a port name can use it:

    P=tests/data/G6_2x10_grating_rotation_20px_range6.pat
    python3 sim/sim_port.py --rows 2 $P -- pytest tests/test_commands.py --transport=serial --port {port} --pat $P
    python3 sim/sim_port.py --rows 2 $P -- env ARENA_PORT={port} pytest -m hardware tests/test_hardware.py   # arena-interface

The firmware tests and `arena-interface` look for a controller by themselves when they get no port, and would then
open a real one. `sim_port.py` therefore refuses a command without `{port}`.

With `--port` the simulator follows the computer's clock. When the computer holds it up for more than 5 ms, its
clock stands still for that time. Without `--port`, time is virtual: the same input gives the same bytes in both builds.

    sim/build/arena-sim $P < sim/commands.txt
    node sim/run-web.js $P < sim/commands.txt   # same output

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

Without a settings file nothing is connected: no panel answers, and the inputs stand still.

| File | What it is |
|---|---|
| `arena_sim.cpp` | The stand-ins, the start-up and main loop, the software serial port, the functions both builds offer |
| `world.txt`, `world.cpp`, `world.h` | The settings file with every setting explained; the panel model, cables and supply behind it |
| `stub/` | Headers in place of the Teensy core, SD, SPI, Wire, EEPROM and Ethernet libraries |
| `build.py` | The builds. Copies of two files get six expressions replaced: fixed Teensy addresses, the reset loop, and one function that the simulator asks too |
| `sim_port.py` | Starts the program and gives its port to a command, or to a Python `with` block |
| `test_sim.py`, `test_world.py` | Tests of the simulator itself, with expected replies: `pytest sim/test_sim.py sim/test_world.py` |
| `frame.py`, `test_frame.py` | The frame and its reading rules, written from the text of the spec; the firmware's parser and file commands against them and against the spec's vectors (`tests/data/host_link_vectors.json`): `pytest sim/test_frame.py` |
| `test-page.js` | Tests of `arena-sim-page.js` on the web build: files byte for byte, faults, state: `node sim/test-page.js` |
| `run-web.js` | The command-line program on the WebAssembly build |
| `arena-sim-page.js` | The names of the older JavaScript simulator (`createController`, its options, its `state`) on this one, for G6 Studio (`?sim=1`) |
| `old-names-server.js` | The same for the bring-up script, in the place of its `sim_server.js` |
| `gap-list-2026-12-31.md` | What fails when the older simulator's tests run on this one, and why |
| `replay_recording.py` | Sends a recorded session with a real controller to the simulator and compares the replies; for recordings from before the command frame |
| `commands.txt`, `random_commands.py` | Input to compare the builds |

## What it cannot do

- **Panels** answer, hold their tables and show frames, but the model is written by hand from the message formats: it
  is not the panel's firmware. A panel firmware update, frames stored in the panel, and trigger or gate signals are
  missing. The light is a sum over pixels and range, with no color and no timing.
- **Supply current** is computed from that light, and with a fixed number of mA for an LED held on in an LED scan.
  The numbers in `world.txt` are examples, not measurements. The Qwiic bus is empty.
- **The web page does not read `world.txt`.** `arena-sim-page.js` turns the older simulator's options into the same lines.
- **A web page that does not read** never stops the controller: its stream takes every reply. With `--port` it does stop, as USB would, and drops a reply after 1 s.
  The setting `host-pause MS` (while it runs) makes any host, a page too, take nothing for that long: the controller then drops replies, and
  the host gets the start of a cut one.
- **SD and SPI take no time.** The simulator cannot prove timing.
- **USB-C power** always reports a 5 V, 5 A contract. **CPU load and watchdog** are not modeled. The feature list (0xC2) still names them.
- **After a reset (0x01) the controller stays silent.** `tests/test_panel_inventory.py` restarts it and cannot run.
- **Fault paths of the hardware** never run: the DAC always answers, the card is never full, interrupt masks and
  priorities do nothing.
- With `--port` the controller has already run for 15 s: the panel checks after power-on are over.
- `loopOnce()` and `sim_begin()` in `arena_sim.cpp` repeat the order of `src/main.cpp` by hand: a change there must
  be made here too.

**Comparing two builds shows that they agree with each other, not with a real controller.** `replay_recording.py`
does the second, for recordings from before the command frame. Its card files come from the recording, so file blocks
agreed by construction; 0x8C has other arguments since the frame.

## Results on the command frame, version 2 (2026-12-31, firmware `9884f90`)

All on the simulator, none on a controller.

| Check | Result |
|---|---|
| `pytest sim` (parser, vectors, files, panels, cables), with `FRAME_SEEDS=50` | 205 passed |
| of these, broken traffic (cut, split, damaged frames, noise): firmware against `frame.py`: request number and opcode of the commands answered, and the link counters (not what a command did) | 2,000 sequences, none differs |
| `node sim/test-page.js` | 37 passed (one needs `WEB_DISPLAY_TOOLS`) |
| Native, WebAssembly and memory-checked builds on five command lists, without and with `world.txt` | same bytes, no memory error |
| The firmware's own controller tests, unchanged, with `world.txt` and the switches below; at `7b4ba96`, not repeated (the commit after it changes only USB-C code that is not built here) | 528 passed, 7 failed, 28 skipped (57 files) |

Six of the failures come from the simulator or its settings: 3 the CPU load or the watchdog, 1 a card read that takes time,
2 in `test_stream_trigger.py`, which sends frames for 4 rows (both pass with `--rows 4`). On a busy
computer a test of a PWM frequency can fail too (970 instead of 1000 Hz, one run of three): probably because the
simulator's clock stands still when the computer holds it up. The seventh here, `test_m10_samples_continuous[all-on]`, is
probably the same: it counts samples against the computer's clock, the computer was busy, and it passed five times of five afterwards.

**The simulator does not show:** a restart (a commit sent again after one), a reply that comes later from the Qwiic bus, debug text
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
- Take the supply readings from the firmware's own sampling (`src/PowerInput.cpp`). Here they are taken every 1 ms or 40 us,
  not weighted as in the firmware, and an LED scan does not take the converter from the metronome.
- Show it when two outputs drive one cable. Now the high one wins.
- Take the start-up and main-loop order from the firmware, not from a copy.
- A restart (0x01).
- Compile the panel's own table and reply code (`bank_store_logic.h`, `diag_logic.h` of the panel repo need no
  Arduino) in the place of the hand-written model.
- Correct the feature list (0xC2) for what is not modeled.
