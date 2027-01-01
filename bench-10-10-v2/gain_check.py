"""Does the AS7343 stay linear at high gain when the display is dim? Same dim light read at gain 32 to 2048.

  pixi run python bench-10-10-v2/gain_check.py <port> [panel]

At full brightness, gain 128 and above mis-reads the display's pulses (light_tests.py). Dim states have shorter
pulses of the same height, so this checks each gain against gain 32 at three dim states.
"""
import csv
import sys
import time

sys.path.insert(0, "."); sys.path.insert(0, "bench-10-10-v2")
from tests.transport import SerialTransport  # noqa: E402
import light_tests as L  # noqa: E402

t = SerialTransport(sys.argv[1]); t.open()
panel = int(sys.argv[2]) if len(sys.argv) > 2 else 3
rig = L.Rig(t, [panel])
rig.all_off()
L.cmd(t, L.SET_DISPLAY_MODE, [L.MODE_PERSIST])
mode, table = rig.std_table(panel)
log = open(time.strftime("bench-10-10-v2/logs/gain-check_%Y%m%d_%H%M%S.csv"), "w", newline="")
out = csv.writer(log)
out.writerow(["state", "gain", "tint_ms", "lit_raw", "dark_raw", "frac", "vis_per_ms_gain1", "ratio_to_gain32"])
states = [("window 1/16, level 15", 1 / 16, 15), ("window 1/16, level 1", 1 / 16, 1), ("window 1/128, level 15", 1 / 128, 15),
          ("full table, level 1", 1.0, 1)]
try:
    for name, s, level in states:
        w = L.scaled(table, s)
        ref = None
        print(f"{name}  (windows {w})")
        for gain in (32, 128, 512, 2048):
            rig.s.configure(gain=gain, atime=255, astep=999)   # 712 ms a cycle
            ex = gain * rig.s.tint_ms
            rig.all_off(); time.sleep(0.05)
            dark = rig.read()
            rig.set_table(L.SET_STD, w); rig.stream(L.CMD_PERSIST, level, 255); time.sleep(0.05)
            lit = rig.read()
            rig.all_off()
            v = (lit["vis"] - dark["vis"]) / ex
            ref = ref or v
            sat = "  SATURATED" if lit["frac"] >= 0.98 else ""
            print(f"  gain {gain:5d}: lit {lit['vis']:8.0f} dark {dark['vis']:7.0f} counts ({lit['frac'] * 100:5.1f} % FS)"
                  f"  VIS {v:.5g}  = {v / ref:.3f} of gain 32{sat}")
            out.writerow([name, gain, f"{rig.s.tint_ms:.1f}", f"{lit['vis']:.0f}", f"{dark['vis']:.0f}",
                          f"{lit['frac']:.4f}", f"{v:.6g}", f"{v / ref:.4f}"])
finally:
    rig.all_off()
    rig.set_table(L.SET_STD, table, mode)
    rig.s.power_off()
    log.close(); t.close()
    print("standard table back to", table)
