"""CPU load, interrupt share and loop rate (0xCA) while an open-loop pattern plays, and idle.
Opens the serial port; ends with Stop.

    pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/load_probe.py <port> [rate]
"""
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
from bench_session import Session  # noqa: E402
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import GET_HEALTH_CMD, TRIAL_PARAMS_CMD  # noqa: E402
from tests.test_health import HEALTH_FMT, Health  # noqa: E402

port = sys.argv[1]
rate = int(sys.argv[2]) if len(sys.argv) > 2 else 400


def health(s, label):
    h = Health._make(struct.unpack(HEALTH_FMT, bytes(s.cmd(GET_HEALTH_CMD))))
    s.say(f"{label}: busy {h.busy_permille / 10:.1f} %, interrupts {h.isr_permille / 10:.1f} %, sections (input, commands, display, "
          f"background, output) {h.load_input / 10:.1f} {h.load_commands / 10:.1f} {h.load_display / 10:.1f} "
          f"{h.load_background / 10:.1f} {h.load_output / 10:.1f} %, {h.loops_per_s} loop passes/s, window {h.load_window_ms} ms, "
          f"loop max in the last second {h.loop_max_1s_us} us, SD read max {h.sd_read_max_us} us")


with Session(port, "load probe", "load_probe") as s:
    s.preflight()
    s.stop()
    s.select(mc.MODE_STANDARD)
    pat, info, name = s.find_pattern(None)
    time.sleep(2.2)
    health(s, "stopped")
    s.cmd(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", pat, rate, 0, 0, 600) + bytes([6]), timeout=10.0)
    for i in range(3):
        time.sleep(1.3)
        health(s, f"pattern at {rate} frames/s, per-trial range 5 (the byte is the range plus 1)")
    s.stop()
    time.sleep(2.2)
    health(s, "stopped")
    s.finished()
sys.exit(s.exit_code)     # a refused command or a failed check is not a pass
