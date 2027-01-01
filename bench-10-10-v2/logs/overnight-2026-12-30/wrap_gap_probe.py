"""Why is one frame interval 5 ms at the first wrap of a 20-frame pattern (open loop, 400 frames/s)?
Plays timed open-loop trials and prints the frame records around every long interval, with the
SD read time of each record, and every state record of the trial. Opens the serial port; ends with Stop.

    pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/wrap_gap_probe.py <port> [rate] [ticks] [init]
"""
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
from bench_session import Session  # noqa: E402
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import GET_METRONOME_CMD, SET_METRONOME_CMD, SET_TELEMETRY_CMD, TRIAL_PARAMS_CMD  # noqa: E402
from tests.telemetry_codec import REC_FRAME, REC_STATE, SET_FLAG_EVENTS, build_set_telemetry  # noqa: E402

port = sys.argv[1]
rate = int(sys.argv[2]) if len(sys.argv) > 2 else 400
ticks = int(sys.argv[3]) if len(sys.argv) > 3 else 25
init = int(sys.argv[4]) if len(sys.argv) > 4 else 0
flags = sys.argv[5:]            # norange: no per-trial range byte; noclear: metronome counters not cleared; nodrain: no telemetry read before the trial
with Session(port, "wrap gap probe", "wrap_gap_probe") as s:
    s.preflight()
    s.stop()
    s.select(mc.MODE_STANDARD)
    pat, info, name = s.find_pattern(None)
    s.say(f"pattern {pat} {name}: {info}; {rate} frames/s, {ticks * 10} ms, first frame {init}")
    s.cmd(SET_TELEMETRY_CMD, build_set_telemetry(SET_FLAG_EVENTS, 0))
    for trial in range(3):
        if trial == 0 or "nodrain" not in flags:
            ack, hdr0 = s.discard_telemetry()
        if "noclear" not in flags:
            s.cmd(SET_METRONOME_CMD, bytes([1]))
        s.cmd(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", pat, rate, init, 0, ticks)
              + (b"" if "norange" in flags else bytes([6])), timeout=10.0)
        time.sleep(ticks / 100 + 0.3)
        recs, ack, hdr = s.drain(ack)
        # The ring holds about 6 s of frame records: a longer trial loses its beginning.
        if hdr.dropped != hdr0.dropped:
            s.fail(f"trial {trial}: the telemetry ring dropped {hdr.dropped - hdr0.dropped} records; the intervals below are not complete")
            hdr0 = hdr
        if any(b.seq != a.seq + 1 for a, b in zip(recs, recs[1:])):
            s.fail(f"trial {trial}: gap in the telemetry sequence numbers")
        c = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
        fr = [r for r in recs if r.type == REC_FRAME]
        iv = [(b.t_us - a.t_us) & 0xFFFFFFFF for a, b in zip(fr, fr[1:])]
        period = 1_000_000 // abs(rate)
        long = [i for i, v in enumerate(iv) if v > period + 100]
        s.say(f"trial {trial}: {len(fr)} frame records; intervals over {period + 100} us at {long}: {[iv[i] for i in long]}; "
              f"frames sent {c.frames}, skipped frames {c.skipped_frames}, late slots {c.late_slots}, skipped slots {c.skipped_slots}")
        for i in long[:3]:
            for j in range(max(0, i - 2), min(len(fr), i + 4)):
                f = fr[j].fields
                s.say(f"    record {j:3d}: frame {f['idx']:3d}, {'+' + str(iv[j - 1]) if j else '':>6s} us, sd read {f['sd_load_us']} us, "
                      f"send {f['spi_us']} us, request age {f.get('req_age_us')} us, superseded {f.get('superseded')}")
        for r in recs:
            if r.type == REC_STATE and r.fields.get("kind_name") not in ("panel_temp", "panel_status"):
                s.say(f"    state record: {r.fields}")
    s.stop()
    s.finished()
sys.exit(s.exit_code)     # a refused command or a failed check is not a pass
