"""What the bench scripts for the two-mode firmware share: a checked command, the preflight
that sends nothing but reads to firmware it does not know, a log with a verdict, and the
cleanup (Stop, confirm, put the mode back).

A script uses it like this:

    with Session(port, "title", "log_stem") as s:
        s.preflight()          # 0xC2, then 0x1E only with feature bit 15; aborts on other firmware
        ...                    # s.cmd / s.ask / s.check / s.say
        s.finished()           # the checks ran to their end
    sys.exit(s.exit_code)

The verdict in the log is ALL PASS only when `finished()` was reached, no check failed and the
cleanup worked. Anything else is FAILED or ABORTED, with the reason. Cleanup after preflight:
Stop (up to three times, until Stop answers status 0 and 0x1E shows the display stopped), then
the operating mode as found, with the panel display mode and refresh rate when the mode read
`custom`. Nothing is restored when the display cannot be confirmed stopped or `lost_control` is
set (a script sets it; a restart seen in telemetry sets it too). A display that runs at the last
read is a failure. `Session(..., read_only=True)` is for a
script that changes nothing: its cleanup sends nothing.
"""
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (FEATURE_MODES_METRONOME, GET_ACTIVE_ROWS_CMD, GET_CONTROLLER_INFO_CMD,  # noqa: E402
                            GET_FILE_COUNT_CMD, GET_HEALTH_CMD, GET_OPERATING_MODE_CMD, GET_PATTERN_FILENAME_CMD,
                            GET_PATTERN_INFO_CMD, GET_TELEMETRY_BLOCK_CMD, PATTERN_INFO_FLAG_OLD_FILE,
                            SET_OPERATING_MODE_CMD, SET_PANEL_DISPLAY_MODE_CMD, SET_REFRESH_RATE_CMD,
                            STOP_DISPLAY_CMD, controller_features)
from tests.telemetry_codec import NO_ACK, build_get_block, parse_block  # noqa: E402
from tests.test_health import HEALTH_FMT, HEALTH_LEN, Health  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402

LOG_DIR = Path("bench-10-10-v2/logs")
MIN_STORED_RANGE = 4   # brightest stored range a script plays by itself (the 10-10 v2 board has restarted when a full load was released)


class BenchError(Exception):
    """The run cannot go on (a refused command, a reply to another command, other firmware)."""


class Session:
    def __init__(self, port, title, log_stem, read_only=False):
        self.port, self.log_stem = port, log_stem
        self.read_only = read_only  # the script changes nothing: the cleanup sends nothing either
        self.lines, self.failed = [], []
        self.before = None          # the mode record as found; None until preflight passed
        self.features = 0
        self.rows = self.cols = self.panels = 0
        self.lost_control = False   # set by a script when another tool changed the display
        self.boot_count = None
        self._done = False
        self.exit_code = 2
        self.t = None
        self.say(f"{title} {time.strftime('%Y-%m-%d %H:%M:%S')} port {port}")

    # ---- log ---------------------------------------------------------------------------------
    def say(self, s):
        print(s, flush=True)
        self.lines.append(s)

    def check(self, name, ok, detail=""):
        self.say(f"  {'pass' if ok else 'FAIL'}  {name}{': ' + detail if detail else ''}")
        if not ok:
            self.failed.append(name)
        return ok

    def fail(self, msg):
        self.say(f"  FAIL  {msg}")
        self.failed.append(msg)

    def finished(self):
        self._done = True

    # ---- commands ----------------------------------------------------------------------------
    def ask(self, op, args=b"", timeout=1.0):
        """(status, payload). A reply that echoes another opcode is not this command's answer."""
        st, echo, p, _ = self.t.command(op, args, timeout=timeout)
        if echo != op:
            raise BenchError(f"0x{op:02X}: got the reply to 0x{echo:02X}")
        return st, bytes(p)

    def cmd(self, op, args=b"", timeout=1.0):
        st, p = self.ask(op, args, timeout)
        if st != 0:
            raise BenchError(f"0x{op:02X} refused (status {st}): {p[:80]!r}")
        return p

    def mode(self):
        return mc.parse_operating_mode(self.cmd(GET_OPERATING_MODE_CMD))

    def health(self):
        p = self.cmd(GET_HEALTH_CMD)
        if len(p) != HEALTH_LEN:
            raise BenchError(f"health record is {len(p)} B, expected {HEALTH_LEN}")
        return Health._make(struct.unpack(HEALTH_FMT, p))

    def stop(self):
        return self.cmd(STOP_DISPLAY_CMD)

    def select(self, mode_id):
        """Select an operating mode (display stopped) and check the whole row."""
        m = mc.parse_operating_mode(self.cmd(SET_OPERATING_MODE_CMD, bytes([mode_id])))
        wrong = mc.mode_row_mismatch(m, mode_id)
        if wrong:
            raise BenchError(f"mode {mode_id} was not set: " + "; ".join(wrong))
        return m

    def preflight(self, expect_hz=None):
        """Reads only (0xC2, 0x1E, 0xD2). Raises BenchError before a display is stopped or a
        setting is changed on firmware without the operating modes, with another mode record
        version or, when `expect_hz` is given (a script whose limits are for that metronome
        rate), with another rate. Until it returns, `before` is unset and the cleanup sends
        nothing. One thing these reads do change: on a bench build, 0xC2 ends a running LED scan
        (it is not in the firmware's list of reads a scan allows)."""
        self.features = controller_features(self.cmd(GET_CONTROLLER_INFO_CMD))
        if not self.features & (1 << FEATURE_MODES_METRONOME):
            raise BenchError("this firmware has no operating modes (feature bit 15): only 0xC2 was sent")
        try:
            before = self.mode()
        except ValueError as e:
            raise BenchError(f"{e}: only 0xC2 and 0x1E were sent") from None
        if expect_hz is not None and before.metronome_hz != expect_hz:
            raise BenchError(f"metronome at {before.metronome_hz} Hz: the rate is fixed at {expect_hz} Hz and the "
                             "limits of this script are for that rate: only 0xC2 and 0x1E were sent")
        rows = self.cmd(GET_ACTIVE_ROWS_CMD)
        self.rows, self.cols = rows[0], rows[2]
        self.panels = self.rows * self.cols
        self.before = before
        self.say(f"found: mode {before.mode} (selected {before.selected}), panel display mode {before.panel_disp_mode}, "
                 f"{before.refresh_hz} frames/s, display running {before.display_running}, {self.rows} active rows, "
                 f"{self.panels} panels, {before.pairs} pairs, metronome {before.metronome_hz} Hz, board id {before.board_id}")
        return before

    def has(self, bit):
        return bool(self.features & (1 << bit))

    # ---- telemetry ---------------------------------------------------------------------------
    def drain(self, ack=NO_ACK):
        """Every record in the ring from `ack` on: (records, ack, last header). The records are
        acknowledged, so the ring no longer holds them. A changed boot count is a restart."""
        recs, hdr = [], None
        for _ in range(4096):
            hdr, r = parse_block(self.cmd(GET_TELEMETRY_BLOCK_CMD, build_get_block(ack)))
            if self.boot_count is None:
                self.boot_count = hdr.boot_count
            elif hdr.boot_count != self.boot_count:
                self.lost_control = True     # the settings found belong to the session before the restart
                raise BenchError(f"the controller restarted (boot count {self.boot_count} -> {hdr.boot_count})")
            recs.extend(r)
            if r:
                ack = r[-1].seq
            if not hdr.more:
                return recs, ack, hdr
        raise BenchError("the telemetry ring never emptied")

    def discard_telemetry(self):
        """Empty the ring before a measurement and say what was thrown away. The last block
        read is acknowledged too (a block is freed only by the next request that names it), so a
        later `drain()` without an ack starts at the first new record."""
        recs, ack, hdr = self.drain()
        if ack != NO_ACK:
            self.cmd(GET_TELEMETRY_BLOCK_CMD, build_get_block(ack, 0))
        if recs:
            kinds = {}
            for r in recs:
                k = r.fields.get("kind_name", r.name)
                kinds[k] = kinds.get(k, 0) + 1
            self.say(f"       telemetry: {len(recs)} earlier records read and discarded {kinds}")
        return ack, hdr

    # ---- patterns ----------------------------------------------------------------------------
    def pattern_info(self, idx):
        st, p = self.ask(GET_PATTERN_INFO_CMD, struct.pack("<H", idx))
        if st != 0:
            return None
        f = struct.unpack("<HBBBBBIBB", p)
        return {"frames": f[0], "rows": f[2], "cols": f[3], "stored": f[7], "flags": f[8]}

    def find_pattern(self, wanted=None, min_frames=3):
        """`wanted`, or the first pattern on the card with the controller's geometry that stores
        a range of MIN_STORED_RANGE or dimmer. Returns (index, info, file name). The stored range
        is the one 0x88 reports: frame 0, panel 0. Other blocks of the file are not looked at."""
        if wanted is None:
            n = struct.unpack_from("<H", self.cmd(GET_FILE_COUNT_CMD))[0]
            for i in range(1, n + 1):
                info = self.pattern_info(i)
                if info and (info["rows"], info["cols"]) == (self.rows, self.cols) and info["frames"] >= min_frames \
                        and not info["flags"] & PATTERN_INFO_FLAG_OLD_FILE and info["stored"] >= MIN_STORED_RANGE:
                    wanted = i
                    break
            if wanted is None:
                raise BenchError(f"no pattern on the SD card has this geometry and stores a range of {MIN_STORED_RANGE} to 6")
        info = self.pattern_info(wanted)
        if info is None:
            raise BenchError(f"pattern {wanted} is not on the card")
        if (info["rows"], info["cols"]) != (self.rows, self.cols):
            raise BenchError(f"pattern {wanted} is {info['rows']} x {info['cols']} panels, the controller drives {self.rows} x {self.cols}")
        if info["flags"] & PATTERN_INFO_FLAG_OLD_FILE:
            raise BenchError(f"pattern {wanted} is an old file that stores a duty, not a range (pat_to_range.py converts it)")
        if info["frames"] < min_frames:
            raise BenchError(f"pattern {wanted} has {info['frames']} frames, {min_frames} or more are needed")
        if info["stored"] < MIN_STORED_RANGE:
            raise BenchError(f"pattern {wanted} stores range {info['stored']}: brighter than {MIN_STORED_RANGE}, the brightest "
                             "these scripts play (MIN_STORED_RANGE in bench_session.py)")
        name = self.cmd(GET_PATTERN_FILENAME_CMD, struct.pack("<H", wanted))[1:].decode("ascii", "replace")
        return wanted, info, name

    # ---- open, cleanup, verdict --------------------------------------------------------------
    def __enter__(self):
        self.t = SerialTransport(self.port)
        self.t.open()
        return self

    def _attempt(self, what, op, args=b""):
        try:
            st, p = self.ask(op, args)
        except Exception as e:  # noqa: BLE001 - reported, and the cleanup goes on
            st, p = -1, repr(e).encode()
        if st != 0:
            self.fail(f"cleanup: could not {what} (status {st}): {bytes(p)[:60]!r}")
        return st, bytes(p)

    def _cleanup(self):
        b = self.before
        if b is None or self.read_only:
            return      # preflight did not pass, or a script that only reads: nothing is sent
        stopped = stop_ok = False
        for _ in range(3):
            # Stop answers status 1 when an output did not go off (Analog Out silent): send it again.
            stop_ok = self._attempt("stop the display", STOP_DISPLAY_CMD)[0] == 0
            st, p = self._attempt("read the mode after Stop", GET_OPERATING_MODE_CMD)
            try:
                stopped = st == 0 and not mc.parse_operating_mode(p).display_running
            except ValueError:
                stopped = False
            if stopped and stop_ok:
                break
        if not stopped:
            self.fail("cleanup: the display could not be confirmed stopped; the settings were NOT restored - THE DISPLAY MAY STILL BE ON")
            return
        if not stop_ok:
            self.fail("cleanup: Stop answered with an error three times - AN OUTPUT MAY STILL BE ON")
        if self.lost_control:
            self.fail("cleanup: stopped; the settings were NOT restored (another tool changed them during the run)")
            return
        st, _ = self._attempt("restore the operating mode", SET_OPERATING_MODE_CMD, bytes([b.selected]))
        if st != 0:
            return      # refused: 0x1B and 0x16 act on a running display, so nothing more is sent
        if b.mode == mc.MODE_CUSTOM:
            self._attempt("restore the panel display mode", SET_PANEL_DISPLAY_MODE_CMD, bytes([b.panel_disp_mode]))
            self._attempt("restore the refresh rate", SET_REFRESH_RATE_CMD, struct.pack("<H", b.refresh_hz))
        st, p = self._attempt("read the mode at the end", GET_OPERATING_MODE_CMD)
        if st == 0:
            try:
                m = mc.parse_operating_mode(p)
                self.say(f"left: Stop sent, mode {m.mode} (selected {m.selected}), panel display mode {m.panel_disp_mode}, "
                         f"{m.refresh_hz} frames/s, display running {m.display_running}, all-on range {m.all_on_range}")
                if (m.mode, m.selected, m.panel_disp_mode, m.refresh_hz) != (b.mode, b.selected, b.panel_disp_mode, b.refresh_hz):
                    self.fail("cleanup: the mode settings are not as found")
                if m.display_running:
                    self.fail("cleanup: THE DISPLAY RUNS at the last read (something started it after Stop)")
            except ValueError as e:
                self.fail(f"cleanup: mode record at the end: {e}")

    def __exit__(self, exc_type, exc, tb):
        try:
            try:
                self._cleanup()
            finally:
                self.t.close()
        except Exception as e:  # noqa: BLE001
            self.fail(f"cleanup: {e!r}")
        if exc is not None:
            verdict = f"ABORTED: {exc if isinstance(exc, (BenchError, SystemExit)) else repr(exc)}"
            if self.failed:
                verdict += " | also failed: " + "; ".join(self.failed[:12])
            self.exit_code = 2
        elif not self._done:
            verdict, self.exit_code = "ABORTED: the script did not reach its end", 2
        elif self.failed:
            verdict, self.exit_code = "FAILED: " + "; ".join(self.failed[:12]), 1
        else:
            verdict, self.exit_code = "ALL PASS", 0
        self.say(verdict)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        out = LOG_DIR / f"{self.log_stem}_{time.strftime('%Y%m%d_%H%M%S')}.txt"
        out.write_text("\n".join(self.lines) + "\n")
        print(f"wrote {out}")
        return isinstance(exc, BenchError)   # reported in the log and the exit status (2)
