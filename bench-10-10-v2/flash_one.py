"""Flash ONE Teensy 4.1, chosen by its USB serial number, when more than one is attached.

    pixi run python -u bench-10-10-v2/flash_one.py <serial> <firmware.hex>

Why: `pixi run pio run -t upload` (teensy-cli) ignores the port. With two controllers on the
computer its soft reboot can take either one, and a build for one board must never go on
another (CLAUDE.md, "Never flash a v2 build on a v1.1.7 board").

How: only the named Teensy is sent to its bootloader (its own serial port is opened at 134 baud,
the Teensy convention). The loader is then run without its soft-reboot option and without its
wait option, so it can only program a board that is in the bootloader at that moment. Before
every loader run this script requires: exactly one board in the bootloader, at the USB location
the target had, the target gone from the serial ports, and every other Teensy still running its
firmware. The loader itself cannot be told which board to take, so a board that enters its
bootloader in the fraction of a second between that check and the loader's start is not
excluded: do not press a program button on another board while this runs. macOS only (ioreg).

Afterwards read the build back (0xCB, bench-10-10-v2/controller_snapshot.py): this script only
knows that the loader reported success.
"""
import re
import subprocess
import sys
import time
from pathlib import Path

import serial
from serial.tools import list_ports

TEENSY_VID, SERIAL_PID, HALFKAY_PID = 0x16C0, 0x0483, 0x0478
LOADER = Path.home() / ".platformio/packages/tool-teensy/teensy_loader_cli"


def usb_devices():
    """Teensy USB devices as (product id, serial number or None, location id), from ioreg."""
    out = subprocess.run(["ioreg", "-p", "IOUSB", "-w0", "-l"], capture_output=True, text=True, check=True).stdout
    found = []
    for block in out.split("+-o ")[1:]:
        def field(name, block=block):
            m = re.search(rf'"{name}" = "?([^"\n]+)"?', block)
            return m.group(1) if m else None
        if field("idVendor") != str(TEENSY_VID):
            continue
        found.append((int(field("idProduct") or -1), field("USB Serial Number"), field("locationID")))
    return found


def teensy_ports():
    return {p.serial_number: p.device for p in list_ports.comports() if p.vid == TEENSY_VID and p.pid == SERIAL_PID}


def check_only_target_in_bootloader(want, location, others):
    """None when the one board in the bootloader is the target; else why not."""
    devs = usb_devices()
    boot = [d for d in devs if d[0] == HALFKAY_PID]
    running = {d[1] for d in devs if d[0] == SERIAL_PID}
    if len(boot) != 1:
        return f"{len(boot)} boards are in the bootloader (1 expected)"
    if boot[0][2] != location:
        return f"the board in the bootloader is at USB location {boot[0][2]}, the target was at {location}"
    if want in running:
        return "the target is running its firmware again"
    missing = set(others) - running
    if missing:
        return f"another Teensy left its firmware too: {missing}"
    return None


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    want, hex_path = sys.argv[1], Path(sys.argv[2])
    if not hex_path.is_file():
        raise SystemExit(f"{hex_path}: no such file")
    if not LOADER.exists():
        raise SystemExit(f"{LOADER}: not found (build once with pixi first)")
    ports = teensy_ports()
    devs = usb_devices()
    target = [d for d in devs if d[0] == SERIAL_PID and d[1] == want]
    if want not in ports or len(target) != 1 or not target[0][2]:
        raise SystemExit(f"no single Teensy with serial {want} is attached; serial ports {ports}, USB {devs}")
    location = target[0][2]
    others = sorted(d[1] for d in devs if d[0] == SERIAL_PID and d[1] != want)
    if any(d[0] == HALFKAY_PID for d in devs):
        raise SystemExit("a Teensy is already in its bootloader, and it cannot be told which board that is. "
                         "Restart that board (or program it yourself) and run this again.")
    print(f"target: serial {want} on {ports[want]}, USB location {location}; other Teensy boards, left alone: {others or 'none'}")

    # Only the target goes to its bootloader.
    try:
        serial.Serial(ports[want], 134).close()
    except serial.SerialException as e:
        raise SystemExit(f"could not open {ports[want]} (is a monitor, a test or a browser page holding it?): {e}") from None
    why = "no check was made"
    t0 = time.monotonic()
    while time.monotonic() - t0 < 8:
        time.sleep(0.25)
        why = check_only_target_in_bootloader(want, location, others)
        if why is None:
            break
    else:
        raise SystemExit(f"after 8 s: {why}. Nothing was programmed. If the target is in its bootloader, "
                         "power-cycle the arena to start its old firmware.")
    print("the target is in its bootloader, and it is the only one")

    # No -s and no -w: the loader may neither soft-reboot a board nor wait for one to appear.
    cmd = [str(LOADER), "-mmcu=TEENSY41", "-v", str(hex_path)]
    for attempt in (1, 2):
        why = check_only_target_in_bootloader(want, location, others)
        if why is not None:
            raise SystemExit(f"before loader attempt {attempt}: {why}. Stopped; the target's state is "
                             + ("unchanged" if attempt == 1 else "UNKNOWN (a first attempt failed): read its build back") + ".")
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        except subprocess.TimeoutExpired:
            raise SystemExit("the loader did not finish in 90 s. The target's programming state is UNKNOWN: it may hold "
                             "the old image, a partial one, or the new one. Power-cycle the arena and read the build "
                             "back (0xCB); if it does not start, program it again.") from None
        print(r.stdout.strip())
        if r.returncode == 0:
            break
        print(f"loader attempt {attempt} failed (rc {r.returncode}): {r.stderr.strip()}")
        if attempt == 2:
            raise SystemExit("not programmed after two attempts; the target's state is UNKNOWN: read its build back")
        time.sleep(0.5)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 20:
        time.sleep(0.5)
        now = teensy_ports()
        if want in now:
            gone = [s for s in others if s not in now]
            print(f"serial {want} is back on {now[want]}; other boards still running: {[s for s in others if s in now] or 'none'}"
                  + (f"; NOT SEEN: {gone}" if gone else ""))
            print("now read the build back: pixi run python -u bench-10-10-v2/controller_snapshot.py " + now[want])
            return 1 if gone else 0
    raise SystemExit("the loader reported success, but the target did not come back as a serial port within 20 s "
                     "(is the arena powered?)")


if __name__ == "__main__":
    sys.exit(main())
