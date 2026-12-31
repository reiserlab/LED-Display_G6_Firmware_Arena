"""A cut-off pattern upload and the next host: shows a known fault (2026-12-31).

    pixi run python -u bench-10-10-v2/upload_cutoff_check.py <port> --write-card [--gap S ...] [--no-close]

For each gap: the start of a 0x85 upload (index 0, the staging file, 4 bytes
announced, 2 sent) is written, the port is closed, opened again after the gap,
and `01 D2` (active rows) is sent. The fault is seen when that command is
answered `02 00 85` (status 0, echo 0x85): the two command bytes became the
rest of the file (README, "Replies, and what ends a pattern upload"). The
firmware as it is does that, so today this tool is expected to end with FAULT
SEEN. The other result, FAULT NOT SEEN, says only that every first command was
answered as itself: the tool has no proof that the upload was open when the
port closed. Any other first reply (none, an upload that was refused) ends the
run as ABORTED: it shows neither.

--no-close adds a control: the same bytes without closing the port, a wait for
the firmware's own upload timeout and its reply (about 35 s), and a check that
the controller removed the file itself. A control that does not end that way
ends the run as ABORTED.

START IT 40 s OR MORE AFTER THE LAST PROGRAM LEFT THE PORT. The tool's first
command (Stop) is a command like any other: if an upload was left open, it
becomes file data, which is the fault this tool shows.

WRITES THE SD CARD, so it does nothing without --write-card:
- The staging file /patterns/pattern.temp (index 0) is written over and
  deleted at the end. A staging file that was on the card (an upload to index
  0 that was not renamed yet) is LOST, and the tool cannot see beforehand
  whether there is one: the controller lists patterns only.
- The delete of index 0 writes the card's manifest again.
- The tool refuses to start when the card lists a pattern with "pattern.temp"
  anywhere in its name (the card's file system ignores case and some spaces
  and dots, so such a name can be the staging file itself).
- It deletes index 0 only after one of its own writes went out whole. A run
  that stopped before that deletes nothing.
- If power is lost during the delete, the manifest can be damaged.
- No listed pattern is added, changed or deleted. At the end the tool compares
  the list of NAMES with the one it found; it does not read file contents.
  On a card that matters, take a backup first and compare afterward
  (bench-10-10-v2/sd_restore.py).
One program at a time on the port: the tool closes and opens it several times
and takes whatever staging file it finds at the end as its own.
Sends Stop first and last (Stop ends a display and turns the outputs off).
Exit status: 0 the fault was not seen, 1 the fault was seen (both: the names
are as found, no staging file is left, Stop was acknowledged), 2 anything
else: refused, aborted, a failed cleanup or Stop.
"""
import argparse
import math
import os
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.commands import (DELETE_PATTERN_FILE_CMD, GET_ACTIVE_ROWS_CMD, GET_FILE_COUNT_CMD,  # noqa: E402
                            GET_FIRMWARE_VERSION_CMD, GET_PATTERN_FILENAME_CMD, SET_PATTERN_FILE_CMD,
                            STOP_DISPLAY_CMD)
from tests.transport import SerialTransport, parse_response  # noqa: E402

CUT_OFF = bytes([SET_PATTERN_FILE_CMD]) + struct.pack("<HQ", 0, 4) + b"\x01\x02"
CE_BAD_PARAM = 3           # the status of a delete of index 0 with no staging file (src/constants.h)
STAGING_NAME = "pattern.temp"


class Abort(Exception):
    pass


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def must(t, op, args=b"", timeout=5.0):
    st, echo, payload, _ = t.command(op, args, timeout=timeout)
    if st != 0 or echo != op:
        raise Abort(f"0x{op:02X}: status {st}, echo 0x{echo:02X}, {bytes(payload)[:40]!r}")
    return bytes(payload)


def names(t):
    """The names the card lists. Any reply that is not a good one ends the run."""
    count = must(t, GET_FILE_COUNT_CMD)
    if len(count) < 2:
        raise Abort(f"file count: {len(count)} bytes")
    out = []
    for i in range(1, struct.unpack_from("<H", count)[0] + 1):
        p = must(t, GET_PATTERN_FILENAME_CMD, struct.pack("<H", i))   # [length, characters]
        if not p or len(p) < 1 + p[0]:
            raise Abort(f"name of file {i}: short reply {p.hex()}")
        out.append(p[1:1 + p[0]].decode("ascii", "replace"))
    return out


def is_staging_name(name):
    """True for a listed name that may be the staging file on the card.

    FAT names ignore case, and SdFat skips spaces in front of a name and drops dots and spaces
    at its end. The tool does not copy those rules: any name that holds "pattern.temp" is refused.
    """
    return STAGING_NAME in name.lower()


def staging_is_listed(listed):
    return any(is_staging_name(n) for n in listed)


class Probe:
    """The port, and what this run did to index 0.

    tried: a cut-off upload was started. wrote: one went out whole (the write and its flush
    returned). Only then is the staging file this run's to delete.
    """
    def __init__(self, port):
        self.port, self.tried, self.wrote = port, False, False

    def send_cut_off(self, t):
        self.tried = True
        t._send(CUT_OFF)
        self.wrote = True


def cut_off(p, wait):
    """Write the cut-off upload and close the port without draining: the host "stops"."""
    t = SerialTransport(p.port)
    t.open()
    try:
        p.send_cut_off(t)
        time.sleep(wait)                 # 0.2 s: the controller has read the header and the two bytes
    finally:
        ser, t._ser = t._ser, None
        if ser is not None:
            ser.close()


def answered(reply):
    return reply[0] == 0 and reply[1] == GET_ACTIVE_ROWS_CMD and len(reply[2]) == 4


def in_step(t, tries=3):
    """True when a command is answered as itself: nothing of an open upload takes the next bytes."""
    for _ in range(tries):
        try:
            st, echo, _, _ = t.command(GET_ACTIVE_ROWS_CMD, timeout=2.0)
            if st == 0 and echo == GET_ACTIVE_ROWS_CMD:
                return True
        except (RuntimeError, ValueError):
            pass
        time.sleep(0.3)
    return False


def one_gap(p, gap, wait=0.2):
    cut_off(p, wait)
    time.sleep(gap)
    t = SerialTransport(p.port, settle=0.0)
    t.open()
    try:
        try:
            first = t.command(GET_ACTIVE_ROWS_CMD, timeout=2.0)
            text = f"status {first[0]} echo 0x{first[1]:02X} payload {bytes(first[2]).hex()}"
            ok = answered(first)
            fault = first[0] == 0 and first[1] == SET_PATTERN_FILE_CMD     # 02 00 85: "upload done"
        except RuntimeError as e:
            text, ok, fault = f"no reply ({e})", False, False
        say(f"gap {gap:g} s: first command 01 D2 -> {text}: "
            f"{'answered as itself' if ok else 'FAULT' if fault else 'NEITHER'}")
        if not (ok or fault):
            raise Abort("the first reply is neither the command's own nor 02 00 85: this run shows nothing")
        time.sleep(0.3)
        second = t.command(GET_ACTIVE_ROWS_CMD, timeout=2.0)
        say(f"gap {gap:g} s: second command 01 D2 -> status {second[0]} echo 0x{second[1]:02X} payload {bytes(second[2]).hex()}")
        if not answered(second):
            raise Abort("the second command was not answered as itself either")
        return ok
    finally:
        t.close()


def timeout_reply_ok(raw, took):
    """The controller's own end of a cut-off upload: status 1, echo 0x85, "Upload timeout", after 30 s + up to 5 s."""
    try:
        st, echo, payload, _ = parse_response(raw)       # diagnostic lines before the reply are not part of it
    except ValueError:
        return False
    return st == 1 and echo == SET_PATTERN_FILE_CMD and bytes(payload) == b"Upload timeout" and 29.0 < took < 40.0


def no_close(p):
    """The control: with the port left open, the controller ends the upload itself. True, or Abort."""
    t = SerialTransport(p.port)
    t.open()
    try:
        t0 = time.monotonic()
        p.send_cut_off(t)
        say("no close: cut-off upload sent, waiting for the controller's upload timeout")
        raw = t._recv_raw(timeout=45.0)
        took = time.monotonic() - t0
        say(f"no close: reply after {took:.1f} s: {raw.hex(' ')}")
        if not timeout_reply_ok(raw, took):
            raise Abort("no close: the reply is not status 1 'Upload timeout' after 29 to 40 s"
                        " (an upload that was refused, or another end)")
        nxt = t.command(GET_ACTIVE_ROWS_CMD, timeout=2.0)
        say(f"no close: next command 01 D2 -> status {nxt[0]} echo 0x{nxt[1]:02X} payload {bytes(nxt[2]).hex()}")
        if not answered(nxt):
            raise Abort("no close: the command after the timeout was not answered as itself")
        say("no close: as it must be (status 1 'Upload timeout' after 29 to 40 s, then the command answered)")
        return True
    finally:
        t.close()


def clean_staging_file(t):
    """Delete the staging file (index 0). -> "deleted", "none" (there was none), or None (not clean)."""
    st, echo, _, _ = t.command(DELETE_PATTERN_FILE_CMD, struct.pack("<H", 0), timeout=5.0)
    if echo != DELETE_PATTERN_FILE_CMD:
        say(f"cleanup: delete of the staging file answered as 0x{echo:02X}")
        return None
    if st == 0:
        say("cleanup: the staging file /patterns/pattern.temp is deleted")
        return "deleted"
    if st == CE_BAD_PARAM:
        say("cleanup: no staging file on the card (status 3)")
        return "none"
    say(f"cleanup: delete of the staging file -> status {st}: NOT CLEAN")
    return None


def cleanup(p, before):
    """Delete the staging file this run wrote, compare the names, Stop. -> (clean, same names, stopped)

    clean is "deleted", "none" or None, as clean_staging_file() gives it.
    """
    t = SerialTransport(p.port)
    t.open()
    try:
        if not in_step(t):
            raise Abort("the controller does not answer a command as itself. An upload may still be open:"
                        " wait 40 s, then list the card (sd_restore.py) and delete index 0 if a staging file is left")
        clean, same, stopped = None, False, False
        try:
            clean = clean_staging_file(t)
            after = names(t)
            same = after == before
            say(f"listed patterns: {len(after)}, "
                f"{'the names it had' if same else 'NOT the names it had: ' + str(sorted(set(after) ^ set(before)))}")
        finally:                         # Stop goes out whatever the delete and the listing did
            st, echo, _, _ = t.command(STOP_DISPLAY_CMD)
            stopped = st == 0 and echo == STOP_DISPLAY_CMD
            say(f"Stop -> status {st} echo 0x{echo:02X}")
        return clean, same, stopped
    finally:
        t.close()


def run(a):
    gaps = a.gap or [0.5, 0.0]
    p = Probe(a.port)
    t = SerialTransport(a.port)
    t.open()
    try:
        must(t, STOP_DISPLAY_CMD)
        v = must(t, GET_FIRMWARE_VERSION_CMD)
        if len(v) < 12 or v[0] < 2:
            raise Abort(f"firmware-version record version {v[0] if v else '?'}: this build does not answer 0xD2")
        say(f"build: sha {v[4:12].decode('ascii', 'replace')} flags 0x{v[3]:02X}; Stop sent")
        if len(must(t, GET_ACTIVE_ROWS_CMD)) != 4:
            raise Abort("0xD2 (active rows) did not answer with 4 bytes")
        before = names(t)
        say(f"listed patterns: {len(before)}")
    finally:
        t.close()
    if staging_is_listed(before):
        say(f"REFUSED: the card lists a pattern whose name is the staging file's ({STAGING_NAME})."
            " This tool writes over and deletes that file. Nothing was written.")
        return 2

    results, broke, state, control = [], None, None, False
    try:
        for g in gaps:
            for _ in range(a.repeat):
                results.append(one_gap(p, g, a.wait))
        if a.no_close:
            control = no_close(p)        # the last case: after it the controller has removed the file itself
    except (Abort, RuntimeError, OSError, ValueError) as e:
        broke = e
        say("a case did not finish:", e)
    finally:
        if p.wrote:                      # the staging file is this run's: clean up whatever the cases did
            state = cleanup(p, before)

    if state is None and p.tried:
        say("RESULT: ABORTED, the first write did not go out whole, so the tool does not know what the controller"
            " got and deleted nothing. Send nothing for 40 s: the controller removes an unfinished upload itself.")
        return 2
    if state is None:
        say("RESULT: ABORTED before the first write. Nothing was written and nothing was deleted.")
        return 2
    clean, same, stopped = state
    if len(results) > 1:
        say(f"{sum(results)} of {len(results)} cases without the fault")
    if not (clean and same):
        say("RESULT: THE CARD IS NOT AS IT WAS (see above)")
        return 2
    if control and clean == "deleted":
        say("RESULT: ABORTED, after its upload timeout the controller had left the staging file on the card"
            " (deleted now): not the end the control expects")
        return 2
    if not stopped:
        say("RESULT: ABORTED, the last Stop was not acknowledged")
        return 2
    left = "the listed names are as found and no staging file is left"
    if broke is not None:
        say(f"RESULT: ABORTED, a case did not finish (see above); {left}")
        return 2
    if not all(results):
        say(f"RESULT: FAULT SEEN: a case did not end as it must (see above); {left}")
        return 1
    say(f"RESULT: FAULT NOT SEEN: every first command was answered as itself; {left}."
        " This does not prove that the upload was open when the port closed.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("port")
    ap.add_argument("--gap", type=float, action="append", help="seconds between close and open (default 0.5 and 0)")
    ap.add_argument("--no-close", action="store_true", help="also the case without closing the port (about 35 s)")
    ap.add_argument("--wait", type=float, default=0.2, help="seconds between the cut-off write and the close (default 0.2)")
    ap.add_argument("--repeat", type=int, default=1, help="how often each gap is run (1 or more)")
    ap.add_argument("--write-card", action="store_true",
                    help="needed: the tool writes over and deletes the staging file /patterns/pattern.temp")
    a = ap.parse_args(argv)
    if a.repeat < 1:
        ap.error("--repeat must be 1 or more")
    if any(not (math.isfinite(x) and x >= 0 and a.wait + x <= 20) for x in [a.wait] + (a.gap or [0.0])):
        ap.error("--gap and --wait must be 0 or more and --wait plus a gap 20 s at most"
                 " (the controller's own 30 s limit would end the upload before the next command)")
    if not a.write_card:
        say("REFUSED: this tool writes over and deletes the staging file /patterns/pattern.temp (an upload to index 0"
            " that was not renamed yet is lost). Pass --write-card to run it. The port was not opened.")
        return 2
    try:
        return run(a)
    except (Abort, RuntimeError, OSError, ValueError) as e:
        say("ABORTED:", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
