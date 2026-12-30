"""Opcode sweep: does the controller answer every command it knows, and refuse a malformed one
without changing anything?

    pixi run python -u bench-10-10-v2/opcode_sweep.py <port> [--rounds 3]

THIS SCRIPT OPENS THE SERIAL PORT. It needs the display stopped (it reads only and ends when a
display runs). What it sends:

  1. every read that takes no argument: status 0, the opcode echoed, the same length each time;
  2. the same reads with one or four extra bytes (0xEE): an answer in time, either way;
  3. reads that need an argument, without one and with an index that does not exist: refused;
  4. setters that need an argument, without one: refused, and the settings read back unchanged
     (a refused display command shows the error glyph, by design: Stop follows); 0xC3 without an
     argument means "on" by design and is put back;
  5. opcodes the firmware does not know, and the reserved ones: refused. The firmware shows its
     error glyph for these by design, so a Stop follows each one.

Not sent at all (they act without an argument, or write to the card, the EEPROM, the panels or
the supply): 0x01 reset, 0x8F format, 0x9A power input, 0xC8/0xC9 panel flash, 0xE0 firmware
upload, 0xD9 panel label, 0xDD/0xDF panel tables, 0xD7 raw panel, 0xDB LED scan, 0x83/0x85/0x86
rename/upload/delete, 0x84/0x8A downloads, 0xD3 active rows, 0xFF all-on, 0xB1 with data.

After every refused command the settings are read again (operating mode, refresh rate, panel
display mode, Analog Out, Digital IO roles, PWM, sampler, active rows, SPI clock, calibration
record, file count, arena state); a difference is a failure. Reply times are kept; the slowest
ones are printed. Ends with Stop. Writes bench-10-10-v2/logs/opcode_sweep_<time>.txt.
Exit status: 0 pass, 1 a check failed, 2 aborted.
"""
import argparse
import re
import sys
import time

sys.path.insert(0, ".")
from bench_session import BenchError, Session  # noqa: E402

READ0 = [0x17, 0x1C, 0x1E, 0x33, 0x80, 0xA1, 0xA4, 0xA5, 0xA7, 0xAB, 0xAD, 0x93, 0xAF, 0xB0, 0x91, 0x95, 0x9B,
         0xC1, 0xC2, 0xC4, 0xC6, 0xCA, 0xCC, 0xCB, 0xCD, 0xD2, 0xD4, 0xD8, 0xDE, 0xD1]
# Reads that may be refused for a good reason on this bench (no file, no pattern open, not this build).
READ0_MAY_REFUSE = [0xE3, 0x72, 0xDA]
# Reads that need an argument: (opcode, an argument that names nothing).
READN = [(0x82, b"\xff\xff"), (0x88, b"\xff\xff"), (0x8C, b"\xff\xff\x00\x00\x00\x00\x10"), (0xDC, b"\xff"), (0xD6, b"\xff")]
# Setters that need at least one argument.
SETTERS = [0x03, 0x08, 0x16, 0x1B, 0x1D, 0x32, 0x3A, 0xA0, 0xA2, 0xA3, 0xA6, 0xA8, 0xAA, 0xAC, 0xAE, 0x92, 0xB1,
           0x90, 0x94, 0xC5, 0xD5, 0xCE, 0xD0, 0x70, 0xA9, 0x97]
# A display command that is refused shows the firmware's error glyph (by design): the arena state
# then reads 7 and the mode record says "display running" until the Stop that follows.
GLYPH_ON_REFUSAL = {0x08, 0x32, 0x3A, 0x70}
STATE_ERROR_DISPLAY = 7
RESERVED = [0x06, 0xC0, 0xC7, 0x71, 0x73]
NEVER = {0x01, 0x8F, 0x9A, 0xC8, 0xC9, 0xE0, 0xD9, 0xDD, 0xDF, 0xD7, 0xDB, 0x83, 0x85, 0x86, 0x84, 0x8A, 0xD3, 0xFF}


def known_opcodes():
    text = open("src/commands.h").read()
    return {int(v, 16): n for n, v in re.findall(r"^\s*([A-Z0-9_]+_CMD)\s*=\s*(0x[0-9A-Fa-f]+)", text, re.M)}


class Sweep:
    def __init__(self, s):
        self.s = s
        self.times = []         # (seconds, opcode, what)
        self.names = known_opcodes()

    def name(self, op):
        return f"0x{op:02X} {self.names.get(op, 'unknown')}"

    def send(self, op, args=b"", what="", timeout=2.0):
        """(status, payload) or (None, text) when no answer came in time."""
        t0 = time.monotonic()
        try:
            st, p = self.s.ask(op, args, timeout=timeout)
        except BenchError as e:
            return None, str(e)
        except RuntimeError as e:        # the transport's timeout
            return None, str(e)
        self.times.append((time.monotonic() - t0, op, what))
        return st, p

    def state(self):
        """What a refused command must not change."""
        s = self.s
        out = {}
        out["mode"] = s.cmd(0x1E)
        out["refresh"] = s.cmd(0x17)
        out["panel mode"] = s.cmd(0x1C)
        out["analog out"] = s.cmd(0xA1)[:2]
        r = s.cmd(0xAD)
        out["dio roles"] = bytes([r[0], r[2]])
        out["dio34"] = s.cmd(0xAF)[1:3]
        out["pwm"] = s.cmd(0x93)[:6]
        out["sampler"] = s.cmd(0x91)[1:6]
        out["active rows"] = s.cmd(0xD2)
        out["spi clock"] = s.cmd(0xC6)
        out["diag"] = s.cmd(0xC4)
        out["calibration"] = s.cmd(0xA7)
        out["files"] = s.cmd(0x80)
        h = s.health()
        out["arena state"] = bytes([h.state])
        out["uptime"] = h.uptime_ms
        return out

    def same(self, a, b, what):
        diff = [k for k in a if k != "uptime" and a[k] != b[k]]
        if b["uptime"] < a["uptime"]:
            diff.append("RESTART")
        if diff:
            self.s.fail(f"{what}: changed {', '.join(diff)}: " +
                        "; ".join(f"{k} {a[k].hex() if isinstance(a[k], bytes) else a[k]} -> "
                                  f"{b[k].hex() if isinstance(b[k], bytes) else b[k]}" for k in diff if k != "RESTART"))
        return not diff


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("--rounds", type=int, default=3)
    a = ap.parse_args()
    with Session(a.port, "opcode sweep", "opcode_sweep", read_only=True) as s:
        before = s.preflight()
        if before.display_running:
            raise BenchError("a display runs: nothing but reads was sent")
        s.read_only = False
        s.stop()
        w = Sweep(s)
        base = w.state()

        s.say("1. reads without an argument")
        lengths = {}
        not_in_build = set()
        for rnd in range(a.rounds):
            for op in READ0 + READ0_MAY_REFUSE:
                if op in not_in_build:
                    continue
                st, p = w.send(op, what="read")
                if st is None:
                    s.fail(f"{w.name(op)}: no answer ({p})")
                    continue
                if st != 0 and op in READ0_MAY_REFUSE and s.health().state == STATE_ERROR_DISPLAY:
                    # An opcode this build does not have (0xDA outside a bench build) is an unknown
                    # opcode: the error glyph shows. Stop, and do not send it again.
                    s.say(f"  {w.name(op)}: not in this build (error glyph shown, stopped): {p[:50]!r}")
                    s.stop()
                    not_in_build.add(op)
                    continue
                if st != 0 and op not in READ0_MAY_REFUSE:
                    s.fail(f"{w.name(op)}: status {st} {p[:60]!r}")
                    continue
                lengths.setdefault(op, set()).add((st, len(p)))
        for op, seen in sorted(lengths.items()):
            ok = len(seen) == 1 or op in (0xB0, 0xD4, 0xD8, 0xDE, 0xD1, 0x9B)
            s.check(f"{w.name(op)}: {', '.join(f'status {st} {n} B' for st, n in sorted(seen))}", ok,
                    "" if ok else "the length changed between reads")

        s.say("2. the same reads with extra bytes")
        for op in READ0:
            for extra in (b"\xee", b"\xee\xee\xee\xee"):
                st, p = w.send(op, extra, what=f"read + {len(extra)} B")
                if st is None:
                    s.fail(f"{w.name(op)} + {len(extra)} B: no answer ({p})")
        s.check("every read with extra bytes was answered", not any("no answer" in f for f in s.failed))
        w.same(base, w.state(), "after the reads with extra bytes")
        s.stop()
        base = w.state()

        s.say("3. reads that need an argument")
        for op, bad in READN:
            st, p = w.send(op, what="read, no argument")
            s.check(f"{w.name(op)} without its argument is refused", st not in (None, 0),
                    "no answer" if st is None else f"status {st} {p[:50]!r}")
            st, p = w.send(op, bad, what="read, bad index")
            s.check(f"{w.name(op)} with an index that does not exist is refused", st not in (None, 0),
                    "no answer" if st is None else f"status {st} {p[:50]!r}")
        w.same(base, w.state(), "after the reads with a bad argument")

        s.say("4. setters without their argument")
        for op in SETTERS:
            st, p = w.send(op, what="setter, no argument")
            ok = st not in (None, 0)
            s.check(f"{w.name(op)} without an argument is refused", ok,
                    "no answer" if st is None else f"status {st} {p[:50]!r}")
            now = w.state()
            if op in GLYPH_ON_REFUSAL and now["arena state"] == bytes([STATE_ERROR_DISPLAY]):
                s.stop()
                now = w.state()
            if not w.same(base, now, f"after {w.name(op)} without an argument"):
                s.stop()
                base = w.state()

        s.say("4b. 0xC3 (diagnostic text): without an argument it means ON, by design")
        diag = s.cmd(0xC4)
        st, p = w.send(0xC3, what="setter, no argument")
        s.check("0xC3 without an argument turns the diagnostic text on", st == 0 and s.cmd(0xC4) == b"\x01", f"status {st} {p[:30]!r}")
        s.cmd(0xC3, diag[:1])
        s.check("0xC3 put back as found", s.cmd(0xC4) == diag)
        w.same(base, w.state(), "after 0xC3")

        s.say("4c. commands without an argument that only clear something")
        for op in (0x34, 0x00):           # zero the frames-sent counter; display dark (it is dark already)
            st, p = w.send(op, what="no argument")
            s.check(f"{w.name(op)} is accepted", st == 0, "no answer" if st is None else f"status {st} {p[:50]!r}")
        w.same(base, w.state(), "after 0x34 and 0x00")

        s.say("5. opcodes the firmware does not know (it shows its error glyph: Stop follows)")
        unknown = [op for op in (0x02, 0x05, 0x40, 0x7F, 0x8E, 0xB7, 0xEE, 0xFE) if op not in w.names]
        for op in unknown + RESERVED:
            st, p = w.send(op, what="unknown")
            s.check(f"{w.name(op)} is refused", st not in (None, 0),
                    "no answer" if st is None else f"status {st} {p[:50]!r}")
            s.stop()
            h = s.health()
            s.check(f"  stopped after {w.name(op)}", h.state == 0, f"arena state {h.state}")
        end = w.state()
        base["arena state"] = end["arena state"]
        w.same(base, end, "at the end")

        covered = set(READ0 + READ0_MAY_REFUSE + SETTERS + RESERVED) | {op for op, _ in READN} | NEVER | {0x00, 0x30, 0x34, 0xC3}
        left = sorted(set(w.names) - covered)
        s.say("opcodes of src/commands.h this sweep neither sends nor lists as left out: " +
              (", ".join(w.name(op) for op in left) or "none"))
        slow = sorted(w.times, reverse=True)[:8]
        s.say("slowest answers: " + "; ".join(f"{w.name(op)} ({what}) {t * 1000:.0f} ms" for t, op, what in slow))
        n = len(w.times)
        ts = sorted(t for t, _, _ in w.times)
        s.say(f"{n} commands answered; median {ts[n // 2] * 1000:.1f} ms, 99th percentile {ts[int(n * 0.99)] * 1000:.1f} ms")
        s.finished()
    return s.exit_code


if __name__ == "__main__":
    sys.exit(main())
