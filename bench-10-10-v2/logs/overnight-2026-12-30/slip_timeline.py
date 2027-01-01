"""Timeline of one open-loop trial from the telemetry: frame records and, with the timing-probe
firmware (-DSLIP_PROBE), the time the main loop spent in each step. Opens the serial port; ends with Stop.

    pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/slip_timeline.py <port> [rate] [ticks] [first] [last] [norange]
"""
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
from bench_session import Session  # noqa: E402
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import SET_TELEMETRY_CMD, TRIAL_PARAMS_CMD  # noqa: E402
from tests.telemetry_codec import REC_FRAME, REC_STATE, SET_FLAG_EVENTS, build_set_telemetry  # noqa: E402

port = sys.argv[1]
rate = int(sys.argv[2]) if len(sys.argv) > 2 else 400
ticks = int(sys.argv[3]) if len(sys.argv) > 3 else 25
first = int(sys.argv[4]) if len(sys.argv) > 4 else 0
last = int(sys.argv[5]) if len(sys.argv) > 5 else 40
norange = "norange" in sys.argv
NAMES = {0: "serviceOpenLoop", 1: "transmitOnRefresh", 2: "longest time outside the two", 3: "  load: SD read", 4: "  load: two patches", 5: "  load: range check", 6: "  load: analog out", 7: "  load: after loadFrame", 8: "  load: before loadFrame", 9: "  hand-over: stall check", 10: "  hand-over: copy", 11: "  hand-over: expected replies", 12: "  hand-over: before", 13: "  hand-over: after", 14: "  PATCH DISPLAY MODE (0.1 us)", 15: "  PATCH RANGE (0.1 us)", 16: "  frame buffer address high (decimal)", 17: "  frame buffer address low (decimal)", 20: "  BENCH sum, frame buffer (0.1 us)", 21: "  BENCH check byte, frame buffer (0.1 us)", 22: "  BENCH bit count, frame buffer (0.1 us)", 23: "  BENCH check byte, stack copy (0.1 us)", 24: "  BENCH check byte, static copy (0.1 us)", 25: "  BENCH check byte, static copy again (0.1 us)", 26: "  BENCH display-mode patch again, later (0.1 us)", 27: "  BENCH display-mode patch, interrupts masked (0.1 us)", 28: "  BENCH bit count right after the SD read (0.1 us)"}
with Session(port, "slip timeline", "slip_timeline") as s:
    s.preflight()
    s.stop()
    s.select(mc.MODE_STANDARD)
    pat, info, name = s.find_pattern(None)
    s.cmd(SET_TELEMETRY_CMD, build_set_telemetry(SET_FLAG_EVENTS, 0))
    ack, hdr0 = s.discard_telemetry()
    s.cmd(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", pat, rate, 0, 0, ticks) + (b"" if norange else bytes([6])), timeout=10.0)
    time.sleep(ticks / 100 + 0.3)
    recs, ack, hdr = s.drain(ack)
    # The ring holds about 6 s of frame records, less with the probe's state records.
    if hdr.dropped != hdr0.dropped:
        s.fail(f"the telemetry ring dropped {hdr.dropped - hdr0.dropped} records; the time line is not complete")
    if any(b.seq != a.seq + 1 for a, b in zip(recs, recs[1:])):
        s.fail("gap in the telemetry sequence numbers")
    t0 = next(r.t_us for r in recs if r.type == REC_FRAME)
    n = 0
    for r in recs:
        dt = (r.t_us - t0) & 0xFFFFFFFF
        if dt > 0x7FFFFFFF:
            dt -= 1 << 32
        if r.type == REC_FRAME:
            f = r.fields
            if first <= n <= last:
                s.say(f"{dt:8d} us  FRAME {f['idx']:3d} on the panels (record {n}); sd read {f['sd_load_us']}, request age {f.get('req_age_us')}, superseded {f.get('superseded')}")
            n += 1
        elif r.type == REC_STATE and r.fields.get("kind") == 250 and first <= n <= last:
            s.say(f"{dt:8d} us      {NAMES.get(r.fields['code'])}: {r.fields['arg']}")   # us, or the unit in the name
        elif r.type == REC_STATE and r.fields.get("kind_name") not in ("panel_temp", "panel_status") and first <= n <= last:
            s.say(f"{dt:8d} us      state {r.fields}")
    s.stop()
    s.finished()
sys.exit(s.exit_code)     # a refused command or a failed check is not a pass
