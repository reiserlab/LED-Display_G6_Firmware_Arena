"""Run the arena's LED scan (0xDB / 0xDA) on a few panels and record the current of every LED.

    pixi run python -u bench-10-10-v2/led_scan_check.py <port> <first panel> [<last panel>] [--mode 1]

Needs an arena_10-10 v2 with the build for that board (environment arena-10-10-v2) and panels
whose firmware has the single-LED hold command (0x04, the "-led" panel images). The tool asks
the controller's feature bits (0xC2) first and sends nothing more when bit 18 (LED scan) is
clear, not even Stop: on a build without the scan 0xDB is an unknown opcode, which lights the
error glyph. A build from before 2026-12-30 can have the scan and no bit; the tool refuses it
too. (0xC2 itself ends an LED scan that another client is running.)

The scan lights one LED at a time for 20 ms and takes the supply current with the LED on minus
the current with it off (src/LedScan.h). One panel takes about 15 s. This tool starts the scan,
reads the status record twice a second until the scan ends, reads the 20 rows of every panel,
writes all values to bench-10-10-v2/logs/led_scan_check_<time>.csv (panel, row, column, mA) and
prints per panel: how many LEDs were measured, lowest, median and highest current, and the
LEDs under half the panel's median.

Two verdicts, printed apart:
  scan     the scan ended by itself with no error code, for the mode and panels asked for, with
           400 values a panel, every panel answered, every LED has a value.
  current  every panel's median is 1 mA or more (a panel with less shows no LED current at
           all: dark panel, panel firmware without the hold command, or no current reading)
           and no LED is under half its panel's median. This is a coarse rule, not a
           characterized limit: on a panel with LEDs of several colors it compares unlike LEDs.

Run it only when the controller's start-up panel scan and sweeps are over (about 12 s after a
start on the bench arena; README, "When a scan can start"). The tool does not wait: a build
after commit a3edfcb refuses the scan until then ("Start-up panel scan not done yet") and the
tool aborts; on an older build the start-up scan ends the LED scan, which this tool then
reports as not complete. Any command from another client ends the scan too. It sends Stop first and last, and Stop ends a running trial and
turns the outputs off: do not run it on a controller that is in use.

Exit status: 0 both verdicts pass and the last Stop was acknowledged, 1 not, 2 aborted.
"""
import argparse
import os
import statistics
import struct
import sys
import time

sys.path.insert(0, ".")
from tests.commands import (FEATURE_LED_SCAN, GET_CONTROLLER_INFO_CMD, STOP_DISPLAY_CMD,  # noqa: E402
                            controller_features)
from tests.transport import SerialTransport  # noqa: E402

GET_LED_SCAN, LED_SCAN = 0xDA, 0xDB
STATES = ["idle", "running", "done", "stopped", "error"]
INVALID = -32768
LEDS = 400
MEDIAN_FLOOR_MA = 1.0


def parse_status(p):
    """The 36-byte status record of src/LedScan.h as a dict."""
    if len(p) != 36 or p[0] != 1:
        raise RuntimeError(f"LED scan status: {len(p)} bytes, version {p[0] if p else None}")
    ver, state, mode, first, last, panel, led, done, ms, no_answer, n_min, n_max, hold, lit, dark, settle, d0, err, late = \
        struct.unpack("<BBBBBBHIIQHHBBBBHBB", p)
    return dict(state=state, mode=mode, first=first, last=last, panel=panel, led=led, done=done, ms=ms,
                no_answer=no_answer, n_min=n_min, n_max=n_max, hold=hold, lit=lit, dark=dark, settle=settle,
                dark_ma=d0 / 10.0, error=err, late=late)


def scan_faults(s, mode, first, last):
    """What keeps an ended scan from counting as the whole scan that was asked for."""
    faults = []
    if s["state"] != 2:
        faults.append(f"state {STATES[s['state']] if s['state'] < len(STATES) else s['state']}, not done")
    if s["error"]:
        faults.append(f"error code {s['error']}")
    if (s["mode"], s["first"], s["last"]) != (mode, first, last):
        faults.append(f"the record is of mode {s['mode']}, panels {s['first']}..{s['last']}: another scan")
    if s["done"] != LEDS * (last - first + 1):
        faults.append(f"{s['done']} values, not {LEDS * (last - first + 1)}")
    if s["no_answer"]:
        faults.append(f"panels without an answer 0x{s['no_answer']:X}")
    return faults


def panel_summary(values):
    """values: 400 ints in 0.01 mA (INVALID = not measured). (text, all measured, current ok)."""
    good = [v / 100.0 for v in values if v != INVALID]
    if not good:
        return "no LED measured", False, False
    med = statistics.median(good)
    weak = [(i // 20, i % 20, v / 100.0) for i, v in enumerate(values) if v != INVALID and v / 100.0 < med / 2]
    text = (f"{len(good)} of {len(values)} LEDs measured, {min(good):.2f} / {med:.2f} / {max(good):.2f} mA "
            f"(lowest / median / highest), {len(weak)} under half the median")
    if weak:
        text += ": " + ", ".join(f"r{r} c{c} {v:.2f}" for r, c, v in weak[:12]) + (" ..." if len(weak) > 12 else "")
    if med < MEDIAN_FLOOR_MA:
        text += f"; median under {MEDIAN_FLOOR_MA:.0f} mA: no LED current seen"
    return text, len(good) == len(values), med >= MEDIAN_FLOOR_MA and not weak


def ask(t, op, args=b"", timeout=5.0):
    st, echo, p, _ = t.command(op, args, timeout=timeout)
    if st != 0 or echo != op:
        raise RuntimeError(f"0x{op:02X} {bytes(args).hex()}: status {st}, echo {echo}, {bytes(p)[:60]!r}")
    return bytes(p)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("first", type=int)
    ap.add_argument("last", type=int, nargs="?")
    ap.add_argument("--mode", type=int, default=1, choices=[1, 2])
    ap.add_argument("--csv", help="where to write the values (default: bench-10-10-v2/logs/led_scan_check_<time>.csv)")
    a = ap.parse_args(argv)
    first, last = a.first, a.last if a.last is not None else a.first
    if not 1 <= first <= last <= 40:
        print("ABORTED, nothing sent: panels are 1..40, first <= last")
        return 2
    t = SerialTransport(a.port)
    scan_ok = current_ok = has_scan = False
    cleanup = []
    try:
        t.open()
        if not controller_features(ask(t, GET_CONTROLLER_INFO_CMD)) >> FEATURE_LED_SCAN & 1:
            raise RuntimeError("this build does not report the LED scan (feature bit 18 of 0xC2): nothing else sent")
        has_scan = True                # from here on the tool has taken the controller: Stop first and last
        ask(t, STOP_DISPLAY_CMD)
        s = parse_status(ask(t, LED_SCAN, bytes([a.mode, first, last])))
        if (s["state"], s["mode"], s["first"], s["last"]) != (1, a.mode, first, last):
            raise RuntimeError(f"the start was answered with another scan's record: {s}")
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} LED scan of panels {first}..{last}, mode {a.mode}", flush=True)
        t0 = time.time()
        while True:
            time.sleep(0.5)
            s = parse_status(ask(t, GET_LED_SCAN))
            if s["state"] != 1:
                break
            if time.time() - t0 > 30.0 * (last - first + 1) + 30.0:
                raise RuntimeError(f"the scan did not end: {s}")
        print(f"ended: state {STATES[s['state']] if s['state'] < len(STATES) else s['state']}, {s['done']} values in "
              f"{s['ms'] / 1000.0:.1f} s, error code {s['error']}, panels without an answer 0x{s['no_answer']:X}, "
              f"lit windows past the hold {s['late']}, conversions per lit window {s['n_min']}..{s['n_max']}, "
              f"times hold {s['hold'] * 10} lit {s['lit']} dark {s['dark']} settle {s['settle']} ms, "
              f"last dark current {s['dark_ma']:.1f} mA", flush=True)
        faults = scan_faults(s, a.mode, first, last)
        for f in faults:
            print(f"    scan: {f}", flush=True)
        scan_ok, current_ok = not faults, True
        path = a.csv or os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs",
                                     f"led_scan_check_{time.strftime('%Y%m%d_%H%M%S')}.csv")
        with open(path, "w") as out:
            out.write("panel,row,col,mA\n")
            for panel in range(first, last + 1):
                values = []
                for row in range(20):
                    p = ask(t, GET_LED_SCAN, bytes([panel, row]))
                    if len(p) != 40:
                        raise RuntimeError(f"row {row} of panel {panel}: {len(p)} bytes")
                    values += list(struct.unpack("<20h", p))
                for i, v in enumerate(values):
                    out.write(f"{panel},{i // 20},{i % 20},{'' if v == INVALID else f'{v / 100.0:.2f}'}\n")
                text, whole, cur = panel_summary(values)
                print(f"panel {panel:2d}: {text}", flush=True)
                scan_ok, current_ok = scan_ok and whole, current_ok and cur
        # the rows belong to this scan only if no other scan ran meanwhile
        s2 = parse_status(ask(t, GET_LED_SCAN))
        if (s2["state"], s2["done"], s2["ms"]) != (s["state"], s["done"], s["ms"]):
            print("    scan: the status record changed while the rows were read (another scan?)", flush=True)
            scan_ok = False
        print(f"values: {path}", flush=True)
    except (RuntimeError, OSError, struct.error) as e:
        print(f"ABORTED: {e}", flush=True)
        return 2
    finally:
        for name, op, args in (("scan stop", LED_SCAN, bytes([0])), ("Stop", STOP_DISPLAY_CMD, b"")):
            if not has_scan:
                continue                   # nothing was taken: no Stop, and 0xDB is an unknown opcode there
            try:
                if t.command(op, args, timeout=2.0)[0] != 0:
                    cleanup.append(name)
            except Exception:      # noqa: BLE001 (the port may be gone)
                cleanup.append(name)
        t.close()
        for name in cleanup:
            print(f"FAIL: {name} was not acknowledged at the end", flush=True)
    print(f"scan: {'PASS' if scan_ok else 'FAIL'}; current: {'PASS' if current_ok else 'FAIL'}", flush=True)
    ok = scan_ok and current_ok and not cleanup
    print("ALL PASS" if ok else "FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
