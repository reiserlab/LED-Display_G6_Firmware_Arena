"""How many replies arrive when a host sends many commands and reads late.

    pixi run python -u bench-10-10-v2/reply_flood_check.py <port> [--n 500 ...] [--wait 0.5]

Writes N firmware-version queries (`01 CB`, a status read with a 49-byte reply)
in ONE write, waits, then reads until the line is quiet and counts the replies.
The controller has one reply buffer: a reply that finds no room in the USB send
buffer waits, and the next command's reply writes over it (README, "Replies,
and what ends a pattern upload"). The tool measures where that happens on a
board; the result depends on the host.

After each write and its read, one Stop must be answered as itself: a reply
that came late would show there, and the run ends.

Sends Stop first, after each write and last (Stop ends a display and turns the
outputs off). The tool changes no setting and no file. START IT 40 s OR MORE
AFTER THE LAST PROGRAM LEFT THE PORT: if a pattern upload was left open, the
tool's first command becomes file data (README, same section). The queries go
into the controller's telemetry ring like any command (2,611 with the default
counts) and can push older records out of it: read the ring first if it holds
something to keep.
The tool counts what the host received. It does not show where a missing
reply went; the single reply buffer is what the source says.
Exit status: 0 the counts were taken and Stop was acknowledged (replies not
received are the measurement, not a failure), 2 anything else: the port, a
failed Stop, or a stream that held more than whole version replies and
diagnostic lines (then a count means nothing).
"""
import argparse
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.commands import GET_FIRMWARE_VERSION_CMD, STOP_DISPLAY_CMD  # noqa: E402
from tests.transport import DIAG_SENTINEL, SerialTransport  # noqa: E402


REPLY_LEN = 49      # [len, status, echo] + the 46-byte build record
QUIET_S = 3.0       # a write's replies are taken as over after this long without a byte


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def count_replies(buf):
    """(version replies, other whole frames, diagnostic lines, bytes left over) of what a flood returned.

    Frames are [len, status, echo, payload...]; a diagnostic line runs from 0xFF to a newline
    (tests/transport.py). A frame that is not a good version reply is counted apart, not as a reply.
    """
    n = other = diag = i = 0
    while i < len(buf):
        if buf[i] == DIAG_SENTINEL:
            nl = buf.find(b"\n", i)
            if nl == -1:
                break
            diag, i = diag + 1, nl + 1
            continue
        size = buf[i] + 1
        if i + size > len(buf):
            break
        if size == REPLY_LEN and buf[i + 1] == 0 and buf[i + 2] == GET_FIRMWARE_VERSION_CMD:
            n += 1
        else:
            other += 1
        i += size
    return n, other, diag, len(buf) - i


def flood(t, n, wait, limit=30.0):
    """Send n queries in one write and count. -> (replies received, True when the count can be trusted)"""
    t._ser.reset_input_buffer()
    t._ser.write_timeout = 10.0
    t0 = time.monotonic()
    t._ser.write(bytes([1, GET_FIRMWARE_VERSION_CMD]) * n)
    t._ser.flush()
    sent = time.monotonic() - t0
    time.sleep(wait)
    buf, quiet, end = bytearray(), time.monotonic() + QUIET_S, time.monotonic() + limit
    while time.monotonic() < min(quiet, end):
        chunk = t._ser.read(max(1, t._ser.in_waiting))
        if chunk:
            buf.extend(chunk)
            quiet = time.monotonic() + QUIET_S
    cut = quiet > end                    # still receiving when the read limit came
    got, other, diag, left = count_replies(bytes(buf))
    odd = "".join(f", {k} {name}" for k, name in ((other, "frames that are not a version reply"),
                                                 (diag, "diagnostic lines"), (left, "bytes of no whole frame")) if k)
    good = not (other or left or cut or got > n)
    say(f"{n} queries in one write ({sent * 1000:.0f} ms), reading from {wait:g} s later: {got} replies"
        f" ({len(buf)} bytes{odd}); not received {n - got}"
        + ("" if good else "  [NOT A COUNT: " + ("the read limit came while bytes still arrived" if cut else
                                                  "the stream was not only version replies") + "]"))
    return got, good


def must(t, op):
    st, echo, payload, _ = t.command(op)
    if st != 0 or echo != op:
        raise RuntimeError(f"0x{op:02X}: status {st}, echo 0x{echo:02X}")
    return bytes(payload)


def main(argv=None):
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("port")
    ap.add_argument("--n", type=int, action="append", help="queries in one write, 1 to 5000 (default 1 10 100 500 2000)")
    ap.add_argument("--wait", type=float, default=0.5)
    a = ap.parse_args(argv)
    if any(not 1 <= n <= 5000 for n in a.n or []) or not (math.isfinite(a.wait) and 0 <= a.wait <= 20):
        ap.error("--n must be 1 to 5000, --wait 0 to 20 s")
    t = SerialTransport(a.port)
    done = stopped = False
    try:
        t.open()
        try:
            must(t, STOP_DISPLAY_CMD)
            v = must(t, GET_FIRMWARE_VERSION_CMD)
            if len(v) + 3 != REPLY_LEN:
                raise RuntimeError(f"a version reply of {len(v) + 3} bytes, not {REPLY_LEN}")
            say(f"build: sha {v[4:12].decode('ascii', 'replace')} flags 0x{v[3]:02X}; one reply is {len(v) + 3} bytes")
            good = True
            for n in a.n or [1, 10, 100, 500, 2000]:
                good = flood(t, n, a.wait)[1] and good
                must(t, STOP_DISPLAY_CMD)        # the boundary: a version reply that came late shows here
            must(t, GET_FIRMWARE_VERSION_CMD)
            say("afterward: one query is answered as itself")
            done = good
        finally:
            st, echo, _, _ = t.command(STOP_DISPLAY_CMD)      # also after a failure, while the port still answers
            stopped = st == 0 and echo == STOP_DISPLAY_CMD
            say(f"Stop -> status {st} echo 0x{echo:02X}")
    except (RuntimeError, OSError, ValueError) as e:
        say("ABORTED:", e)
    finally:
        t.close()
    return 0 if done and stopped else 2


if __name__ == "__main__":
    sys.exit(main())
