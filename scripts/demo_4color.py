#!/usr/bin/env python
"""demo_4color -- short four-color show on row 0 of the 10-14 (v0.5 panels). Duty capped at 50 %."""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from stream_pattern import SerialTransport, send_command, send_frame, SET_PANEL_DISPLAY_MODE_CMD, MODE_PERSIST, STOP_DISPLAY_CMD, ALL_OFF_CMD
B = [bytes.fromhex(v * 10) for v in ("aaaaa00000", "5555500000", "00000aaaaa", "0000055555")]  # violet blue yellow red
ALL = b"\xFF" * 50
def block(pix, duty):
    b = bytearray(53); b[0], b[1] = 0x01, 0x11
    if pix: b[2:52] = pix; b[52] = duty
    ones = bin(b[0] & 0x7F).count("1") + sum(bin(x).count("1") for x in b[1:])
    b[0] = (b[0] & 0x7F) | ((ones & 1) << 7); return bytes(b)
def show(t, pix10, duty=100):
    send_frame(t, b"FR\x00\x00" + b"".join(block(pix10[i] if i < 10 else None, duty) for i in range(40)))
port = sys.argv[1]; loops = int(sys.argv[2]) if len(sys.argv) > 2 else 2
t = SerialTransport(port)
try:
    send_command(t, "panel-mode", [0x02, SET_PANEL_DISPLAY_MODE_CMD, MODE_PERSIST])
    for _ in range(loops):
        for c in range(4):                               # color wipe, left to right
            for n in range(1, 11):
                show(t, [B[c]] * n + [None] * (10 - n)); time.sleep(0.08)
            time.sleep(0.5)
        for k in range(40):                              # rainbow chase
            show(t, [B[(i + k) % 4] for i in range(10)]); time.sleep(0.12)
        for k in range(30):                              # single panel bouncing, color changes each pass
            pos = k % 18; pos = pos if pos < 10 else 18 - pos
            show(t, [B[(k // 9) % 4] if i == pos else None for i in range(10)]); time.sleep(0.07)
        for c in range(4):                               # full-row color flashes
            show(t, [B[c]] * 10, 120); time.sleep(0.6)
        for d in list(range(5, 100, 8)) + list(range(100, 0, -8)):   # all colors breathe (white-ish)
            show(t, [ALL] * 10, d); time.sleep(0.05)
finally:
    show(t, [None] * 10, 0)
    send_command(t, "stop-display", [0x01, STOP_DISPLAY_CMD]); send_command(t, "all-off", [0x01, ALL_OFF_CMD]); t.close()
