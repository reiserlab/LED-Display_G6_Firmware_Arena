"""Cross-platform USB serial monitor that also logs to log/<timestamp>_<variant>.log.

Wraps `pio device monitor` so the monitor-* pixi tasks work the same on Linux,
macOS and Windows (no bash, tee or date needed), and finds the arena's serial
port by its USB descriptor rather than a Linux-only /dev/serial/by-id glob.

    pixi run monitor-10-10-v2                  # auto-detect the arena
    pixi run monitor-10-10-v2 -- --port COM5   # explicit port
    pixi run monitor-10-14 -- --filter time    # anything else is passed to pio

Port detection is shared with the pytest conftests, see scripts/arena_port.py.
"""

import argparse
import datetime
import os
import signal
import subprocess
import sys

from arena_port import AmbiguousArenaPort, describe_usb_ports, find_arena_port


GRACE_S = 3.0  # how long each shutdown step may take before the next, harsher one


def stop_monitor(proc, grace=GRACE_S):
    """Stop `pio device monitor`, gentlest way first; return the output it still wrote.

    pio's console switches the terminal to raw mode (no echo) and restores it only
    on an orderly exit, so it gets an interrupt and time to finish before anything
    harsher. A monitor left running holds the serial port, so the next deploy or
    test cannot open it; that is why this escalates instead of giving up, and why
    a second Ctrl-C during the wait kills the monitor before it propagates.
    Its output is read while waiting: a child blocked on a full pipe cannot exit.
    """
    if proc.poll() is not None:
        return b""
    try:
        if os.name == "posix":
            # Ctrl-C in a terminal reaches pio too, but an interrupt sent to this
            # process alone does not. On Windows the console delivers Ctrl-C to both.
            proc.send_signal(signal.SIGINT)
        for harsher in (proc.terminate, proc.kill, None):
            try:
                return proc.communicate(timeout=grace)[0] or b""
            except subprocess.TimeoutExpired:
                if harsher is None:
                    raise
                harsher()
    except KeyboardInterrupt:
        proc.kill()
        raise


def _terminal_state():
    """The terminal settings to put back on exit, or None (no terminal, or Windows)."""
    try:
        import termios

        return termios.tcgetattr(sys.stdin.fileno())
    except Exception:
        return None


def _restore_terminal(state):
    if state is not None:
        import termios

        try:
            # TCSANOW: waiting for output to drain can block forever on exit
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW, state)
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("-e", "--environment", required=True, help="platformio.ini env")
    ap.add_argument("-p", "--port", help="serial port; auto-detected when omitted")
    args, passthrough = ap.parse_known_args()

    try:
        port = args.port or find_arena_port()
    except AmbiguousArenaPort as e:
        sys.exit(f"monitor.py: {e}")
    if not port:
        sys.exit(
            "monitor.py: no G6 arena found; pass --port <device>. "
            f"USB serial ports seen: {describe_usb_ports()}"
        )

    variant = args.environment.removeprefix("teensy41-")
    os.makedirs("log", exist_ok=True)
    log_path = os.path.join("log", f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{variant}.log")

    cmd = [sys.executable, "-m", "platformio", "device", "monitor",
           "-e", args.environment, "--port", port, *passthrough]
    print(f"monitor.py: port {port}, logging to {log_path}", flush=True)

    terminal = _terminal_state()
    with open(log_path, "wb") as log, subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    ) as proc:
        try:
            for chunk in iter(lambda: proc.stdout.read1(4096), b""):
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                log.write(chunk)
                log.flush()
            return proc.wait()
        except KeyboardInterrupt:
            return 130
        finally:
            # Ctrl-C or an error in the loop above: stop the monitor so the serial
            # port is free again, then undo pio's raw mode in case it was killed.
            # (A SIGTERM or SIGHUP to this process alone is not handled.)
            try:
                tail = stop_monitor(proc)
                if tail:
                    log.write(tail)
            finally:
                _restore_terminal(terminal)


if __name__ == "__main__":
    sys.exit(main())
