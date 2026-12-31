# Simulated controller, built from the firmware (trial, LAB-399)

The firmware's own command code (14 files of `src/`, build `arena-10-10-v2`), with stand-ins for the hardware.
No firmware file is edited. One source, two builds: a program for Python and the firmware tests, and a WebAssembly
file for the web page. **This is a trial. Nothing uses it yet.**

    python3 sim/build.py native             # Mac: needs clang++
    python3 sim/build.py web --emcc PATH    # needs Emscripten (tried with 7.0.5)
    python3 sim/build.py asan               # finds memory errors
    sim/build/arena-sim tests/data/G6_2x10_grating_rotation_20px_range6.pat < sim/commands.txt
    node sim/run-web.js tests/data/G6_2x10_grating_rotation_20px_range6.pat < sim/commands.txt   # same output

| File | What it is |
|---|---|
| `arena_sim.cpp` | The stand-ins, the start-up and main loop, the functions both builds offer |
| `stub/` | Headers in place of the Teensy core, SD, SPI, Wire, EEPROM and Ethernet libraries |
| `build.py` | The builds. Copies of two files get five expressions replaced: fixed Teensy addresses, and the reset loop |
| `run-web.js` | The command-line program on the WebAssembly build |
| `arena-sim-page.js` | Puts the simulator behind `navigator.serial` for G6 Studio (`?sim=1`) |
| `replay_recording.py` | Sends a recorded session with a real controller to the simulator and compares the replies |
| `commands.txt`, `random_commands.py` | Input to compare the builds |

Time is virtual: the same input gives the same bytes in both builds.

**Not modeled:** panels (none is found), analog and digital inputs, supply current, Qwiic, USB-C power, watchdog,
Ethernet, and how long SPI and SD take. After a reset (0x01) the controller stays silent. It cannot prove timing or light. `loopOnce()` and
`sim_begin()` in `arena_sim.cpp` repeat the order of `src/main.cpp` by hand: a change there must be made here too.

**Known gap: uploads.** The firmware's file upload (0x85) waits inside one call for the rest of the bytes. In the
browser nothing can arrive while it waits, so an upload that the page sends in pieces ends in a timeout.

**Comparing two builds shows that they agree with each other, not with a real controller.** `replay_recording.py`
does the second; its card files come from the recording, so file blocks agree by construction.

## Trial result (2026-12-31)

The browser build works. The program and the WebAssembly file gave the same bytes for six random lists (about 8,300
replies, 89 commands). G6 Studio, in a scratch copy, connected, listed the card, played a pattern and stopped; with
its STOP call removed, the check failed, as it should.

Before anything uses it:

- Some stand-ins accept what the firmware refuses, for example a wrong Digital IO 3/4 mode (0xAE). Keep the
  firmware's own checks and replace only the pins, or answer "not modeled".
- The feature list (0xC2) still names features that are not modeled.
- Uploads in pieces (above), and an upload that is cut off by closing the port.
- Tests with expected replies. The start-up and main-loop order should come from the firmware, not from a copy.
- The build number is "unknown" (`src/Version.h` gets it from a PlatformIO script).
- Panels, analog inputs and supply current, from one settings file.
