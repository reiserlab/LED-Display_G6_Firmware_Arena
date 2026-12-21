"""Bench sweep for the panel reply check (src/PanelReply.h): are all replies captured, and are they good?

For every cell of {source} x {SPI clock} x {frame rate} it clears the reply
counters, runs the display for a few seconds, stops it, and reads
GET_PANEL_REPLY_STATS (0xD4) and GET_HEALTH (0xCA). Per cell it reports:

  frames      panel frames the controller sent (GET_HEALTH frames_sent)
  account     checked + unchecked - frames x addressed panels. Must be 0: every
              reply of every frame was received and looked at. Anything else is
              a controller-side defect.
  match/empty/none/mismatch, absent (no reply from a position the panel
  inventory found empty), psram (not a match after a PSRAM block) and the
  bit-shift histogram of the matches
  busy        CPU load (percent, mean of the one-second windows)
  host_fps    stream sources only: frames per second the host got accepted.
              The controller re-sends the last frame at the refresh rate, so
              `frames` can be reached while the host delivers fewer new frames.

How to read a failure (see README, Panel reply check):
  empty rises with the frame rate   the panel had not finished the previous frame
  mismatch / shift 2 rise with MHz  return-path delay beyond the 0-2 bit realign
  none on some panels               nothing drives the return line there

Sources:
  allon    ALL_ON at the refresh rate (no SD, no host traffic)
  stream2  host streams 2-level frames with random pixels at the frame rate
  stream16 the same with 16-level frames
  open     open-loop playback of an SD pattern (--pattern N) at the frame rate
  psram    DISPLAY_PSRAM_INDEX of stored frame 0, re-sent at the refresh rate (5-byte index + range blocks)

With --cost every cell runs twice, check on and check off, to show what the
check costs in CPU load.

Run (never through `pixi run test-serial`, which runs the whole suite):
    python scripts/panel_reply_sweep.py --port /dev/cu.usbmodemXXXX
    python scripts/panel_reply_sweep.py --port ... --sources allon,stream16 --mhz 10,20,25,30 --fps 100,200,300,400,500
With --csv every finished cell is appended to the file at once. The exit
status is 1 when a cell had an accounting error, a controller reset or a
refused stream command or a command without a reply (logged as FAILED; the
sweep recovers the link and goes on with the next cell), 0 otherwise (bad replies are a result, not a failure
of the run).
The display is left stopped, the check on, and the SPI clock and refresh rate
as they were found (the refresh rate then counts as set by the host until the
next reset).
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from tests.commands import (  # noqa: E402
    ALL_ON_CMD, FEATURE_PANEL_REPLY_CHECK, FEATURE_RANGE_BYTE, GET_CONTROLLER_INFO_CMD, GET_FIRMWARE_VERSION_CMD, GET_HEALTH_CMD, GET_PANEL_REPLY_STATS_CMD, GET_REFRESH_RATE_CMD,
    GET_SPI_CLOCK_CMD, DISPLAY_PSRAM_INDEX_CMD, SET_PANEL_REPLY_CHECK_CMD, SET_REFRESH_RATE_CMD, SET_SPI_CLOCK_CMD,
    STOP_DISPLAY_CMD, STREAM_FRAME_CMD, TRIAL_PARAMS_CMD, controller_features,
)
from tests.panel_reply_codec import CLASS_NAMES, SET_FLAG_CHECK, SET_FLAG_CLEAR, parse_summary  # noqa: E402
from tests.test_health import HEALTH_FMT, Health  # noqa: E402
from tests.transport import SerialTransport, parse_response  # noqa: E402


SOURCES = ("allon", "stream2", "stream16", "open", "psram")


def ints(text):
    return [int(x) for x in text.split(",") if x]


def stamp(block: bytearray) -> bytes:
    block[0] &= 0x7F
    ones = bin(block[0]).count("1") + sum(bin(x).count("1") for x in block[1:])
    if ones & 1:
        block[0] |= 0x80
    return bytes(block)


def random_frame(rng, panels, levels16, range_byte):
    n, cmd = (203, 0x30) if levels16 else (53, 0x10)
    out = bytearray(b"FR\x00\x00")
    for _ in range(panels):
        b = bytearray([0x01, cmd]) + bytearray(rng.getrandbits(8) for _ in range(n - 3)) + bytearray([range_byte])
        out += stamp(b)
    return bytes(out)


class Bench:
    def __init__(self, port):
        self.t = SerialTransport(port)
        self.t.open()

    def cmd(self, c, params=b"", timeout=2.0, what=None):
        st, echo, payload, _ = self.t.command(c, params, timeout)
        if st != 0 or echo != c:
            raise RuntimeError(f"{what or hex(c)} failed: status {st} echo {echo:#x} {bytes(payload)[:60]!r}")
        return bytes(payload)

    def health(self):
        return Health._make(struct.unpack(HEALTH_FMT, self.cmd(GET_HEALTH_CMD)))

    def summary(self):
        return parse_summary(self.cmd(GET_PANEL_REPLY_STATS_CMD))

    def stream(self, frame):
        n = len(frame)
        self.t._send(bytes([STREAM_FRAME_CMD, n & 0xFF, (n >> 8) & 0xFF]) + frame)
        return parse_response(self.t._recv_raw(5.0))[0]

    def stop(self):
        self.cmd(STOP_DISPLAY_CMD, what="stop the display")

    def recover(self):
        """After a command failed or got no reply: get the controller answering again. True if it does.

        Sends nothing extra. The firmware drops an incomplete command after 250 ms without
        input (src/SerialManager.h), so waiting and reading away late replies is enough; a
        firmware without that timeout stays stuck and the sweep stops.
        """
        ser = getattr(self.t, "_ser", None)
        time.sleep(1.0)
        for _ in range(3):
            try:
                if ser is not None:
                    ser.reset_input_buffer()
                st, echo, _, _ = self.t.command(GET_HEALTH_CMD, b"", 2.0)
                if st == 0 and echo == GET_HEALTH_CMD:
                    return True
            except Exception as e:  # noqa: BLE001 - try again, a dead port fails all three
                print(f"{'':>9s} recovery: {type(e).__name__} {e}", flush=True)
            time.sleep(0.5)
        return False


class RateRefused(RuntimeError):
    """The controller refused the refresh rate (status 1): not a rate this build can send."""


def run_cell(b, source, mhz, fps, secs, check_on, args, rng):
    b.stop()
    applied = struct.unpack("<H", b.cmd(SET_SPI_CLOCK_CMD, struct.pack("<H", mhz))[:2])[0]
    # A metronome build takes only refresh rates that divide its tick rate with
    # at least one tick per panel pair (8 kHz: 100, 200, 400, 500, not 300).
    st, echo, payload, _ = b.t.command(SET_REFRESH_RATE_CMD, struct.pack("<H", fps), 2.0)
    if echo == SET_REFRESH_RATE_CMD and st == 1:
        raise RateRefused(bytes(payload)[:80].decode("ascii", "replace"))
    if st != 0 or echo != SET_REFRESH_RATE_CMD:
        raise RuntimeError(f"set refresh rate failed: status {st} echo {echo:#x} {bytes(payload)[:60]!r}")
    b.cmd(SET_PANEL_REPLY_CHECK_CMD, bytes([(SET_FLAG_CHECK if check_on else 0) | SET_FLAG_CLEAR]))
    h0 = b.health()
    busy = []
    stream_errors = 0
    host_frames = 0
    t0 = time.monotonic()
    if source == "allon":
        b.cmd(ALL_ON_CMD)
    elif source == "open":
        b.cmd(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", args.pattern, fps, 0, 0, 0), timeout=10.0,
              what="open-loop trial")
    elif source == "psram":
        b.cmd(DISPLAY_PSRAM_INDEX_CMD, struct.pack("<HB", 0, args.range), what="PSRAM index")
    if source.startswith("stream"):
        frames = [random_frame(rng, h0_panels(b), source == "stream16", args.range) for _ in range(16)]
        k = 0
        next_health = 1.05
        while (now := time.monotonic() - t0) < secs:
            due = t0 + k / fps
            if time.monotonic() < due:
                time.sleep(max(0.0, due - time.monotonic()))
            refused = b.stream(frames[k % len(frames)]) != 0
            stream_errors += refused
            host_frames += not refused
            k += 1
            if now > next_health:
                busy.append(b.health().busy_permille / 10)
                next_health += 1.05
    else:
        while time.monotonic() - t0 < secs:
            time.sleep(1.05)
            busy.append(b.health().busy_permille / 10)
    dt = time.monotonic() - t0
    b.stop()
    h1 = b.health()
    s = b.summary()
    frames_sent = h1.frames_sent - h0.frames_sent
    row = {
        "source": source, "mhz": applied, "fps": fps, "check": int(check_on), "seconds": round(dt, 2),
        "frames": frames_sent, "frames_per_s": round(frames_sent / dt, 1), "panels": s.panels,
        "checked": s.checked, "unchecked": s.unchecked,
        "account": (s.checked + s.unchecked - frames_sent * s.panels) if check_on else 0,
        "match": s.match, "empty": s.empty, "none": s.none, "mismatch": s.mismatch, "absent": s.absent,
        "psram": s.psram, "psram_empty": s.psram_empty, "psram_none": s.psram_none,
        "psram_mismatch": s.psram_mismatch,
        "shift0": s.shift[0], "shift1": s.shift[1], "shift2": s.shift[2],
        "busy_pct": round(sum(busy) / len(busy), 1) if busy else "",
        "host_fps": round(host_frames / dt, 1) if source.startswith("stream") else "",
        "stream_errors": stream_errors,
        "reset": int(h1.uptime_ms < h0.uptime_ms),
        "bad_panels": " ".join(f"{i + 1}:{n}" for i, n in enumerate(s.bad_per_panel) if n),
        "last_bad": "" if s.last_bad_panel is None else
                    f"p{s.last_bad_panel + 1} {CLASS_NAMES.get(s.last_bad_class)} got {s.last_bad_raw.hex()} exp {s.last_bad_exp.hex()}",
    }
    return row


_panels = None


def h0_panels(b):
    global _panels
    if _panels is None:
        _panels = b.summary().panels
    return _panels


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True)
    ap.add_argument("--sources", default="allon,stream2,stream16")
    ap.add_argument("--mhz", type=ints, default=[10, 20, 25, 30])
    ap.add_argument("--fps", type=ints, default=[100, 200, 300, 400, 500])
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--pattern", type=int, default=0, help="1-based SD pattern for the 'open' source")
    ap.add_argument("--range", type=int, default=4, choices=range(7), help="brightness range byte (0 full, each step half) of the streamed random frames")
    ap.add_argument("--cost", action="store_true", help="run every cell with the check off as well")
    ap.add_argument("--csv", default="")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    sources = [x for x in args.sources.split(",") if x]
    unknown = [x for x in sources if x not in SOURCES]
    if unknown or not sources:
        ap.error(f"--sources takes a comma-separated list of {', '.join(SOURCES)}; got {args.sources!r}")
    if "open" in sources and args.pattern < 1:
        ap.error("the 'open' source needs --pattern N")

    rng = random.Random(args.seed)
    b = Bench(args.port)
    rows = []
    supported = False
    stalls = 0
    mhz0 = hz0 = None
    cleanup_failed = False
    writer = csv_file = None
    try:
        v = b.cmd(GET_FIRMWARE_VERSION_CMD)
        if not controller_features(b.cmd(GET_CONTROLLER_INFO_CMD)) & (1 << FEATURE_PANEL_REPLY_CHECK):
            raise SystemExit("this firmware has no panel reply check (0xC2 feature bit 3)")
        if not controller_features(b.cmd(GET_CONTROLLER_INFO_CMD)) & (1 << FEATURE_RANGE_BYTE):
            raise SystemExit("this firmware takes a duty, not a range, as the last block byte (0xC2 feature bit 14 is clear)")
        supported = True
        mhz0 = struct.unpack("<H", b.cmd(GET_SPI_CLOCK_CMD)[:2])[0]
        hz0 = struct.unpack("<H", b.cmd(GET_REFRESH_RATE_CMD)[:2])[0]
        b.stop()
        s = b.summary()
        print(f"firmware {v[4:12].decode()} {v[22:46].decode().strip()} | {v[1]} rows x {v[2]} cols = {s.panels} panels "
              f"| SPI {mhz0} MHz, refresh {hz0} Hz at start")
        hdr = ("source", "mhz", "fps", "check", "frames", "frames_per_s", "account", "match", "empty", "none",
               "mismatch", "absent", "psram", "shift0", "shift1", "shift2", "busy_pct", "host_fps")
        print(" ".join(f"{h:>9s}" for h in hdr))
        for source in sources:
            for mhz in args.mhz:
                for fps in args.fps:
                    for check_on in ((True, False) if args.cost else (True,)):
                        try:
                            row = run_cell(b, source, mhz, fps, args.seconds, check_on, args, rng)
                        except RateRefused as e:
                            print(f"{source:>9s} {mhz:>9d} {fps:>9d} {int(check_on):>9d} skipped: the controller "
                                  f"does not take this refresh rate ({e})", flush=True)
                            continue
                        except RuntimeError as e:
                            stalls += 1
                            line = (f"{source:>9s} {mhz:>9d} {fps:>9d} {int(check_on):>9d} FAILED (no reply or "
                                    f"refused) at {time.strftime('%H:%M:%S')}: {e}")
                            print(line, flush=True)
                            if args.csv:  # failed cells are not in the CSV; keep them next to it
                                with open(args.csv + ".failed.txt", "a") as ff:
                                    ff.write(line + "\n")
                            if not b.recover():
                                raise SystemExit("the controller does not answer any more; sweep stopped")
                            print(f"{'':>9s} link recovered, going on with the next cell", flush=True)
                            continue
                        rows.append(row)
                        if args.csv:
                            if writer is None:
                                csv_file = open(args.csv, "w", newline="")
                                writer = csv.DictWriter(csv_file, fieldnames=list(row))
                                writer.writeheader()
                            writer.writerow(row)
                            csv_file.flush()
                        print(" ".join(f"{str(row[h]):>9s}" for h in hdr), flush=True)
                        notes = [row[k] for k in ("bad_panels", "last_bad") if row[k]]
                        if row["account"]:
                            notes.insert(0, "ACCOUNTING ERROR: replies not all looked at")
                        if row["reset"]:
                            notes.insert(0, "CONTROLLER RESET during this cell")
                        if row["stream_errors"]:
                            notes.append(f"{row['stream_errors']} stream commands refused")
                        for n in notes:
                            print(f"{'':>9s} {n}", flush=True)
        bad = sum(r["empty"] + r["none"] + r["mismatch"] for r in rows)
        acct = sum(1 for r in rows if r["account"])
        print(f"\n{len(rows)} cells; failed cells {stalls}; bad replies {bad}; cells with an accounting error {acct}; "
              f"psram non-matches {sum(r['psram'] for r in rows)}")
    finally:
        # Each step on its own: one that fails must not stop the others.
        restore = [("stop the display", lambda: b.stop())]
        if supported:
            restore.append(("switch the check on",
                            lambda: b.cmd(SET_PANEL_REPLY_CHECK_CMD, bytes([SET_FLAG_CHECK]))))
        if mhz0 is not None:
            restore.append(("restore the SPI clock", lambda: b.cmd(SET_SPI_CLOCK_CMD, struct.pack("<H", mhz0))))
        if hz0 is not None:
            restore.append(("restore the refresh rate", lambda: b.cmd(SET_REFRESH_RATE_CMD, struct.pack("<H", hz0))))
        for what, step in restore:
            try:
                step()
            except Exception as e:  # noqa: BLE001 - report and go on with the next step
                cleanup_failed = True
                print(f"could not {what}: {type(e).__name__} {e}")
        try:
            b.t.close()
        finally:
            if csv_file:
                csv_file.close()
                print(f"wrote {args.csv}")
    if not rows:
        print("no cell ran (every refresh rate refused, or every cell failed): nothing was tested")
        return 1
    return 1 if stalls or cleanup_failed or any(r["account"] or r["reset"] or r["stream_errors"] for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
