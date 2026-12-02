#!/usr/bin/env python
"""panel_frames -- light chosen panel positions on a 4x10 arena over USB (STREAM_FRAME, GS2, persist).

Panel index is row-major: index = row * 10 + col (col 0 = silk P1).
    panel_frames.py --port PORT --on all --duty 40          # every position, low duty, stays on
    panel_frames.py --port PORT --on 0,5 --duty 40          # only indices 0 and 5
    panel_frames.py --port PORT --sweep 0-9 --dwell 2       # one position at a time
    panel_frames.py --port PORT --off
"""
import argparse, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from stream_pattern import SerialTransport, send_command, send_frame, SET_PANEL_DISPLAY_MODE_CMD, MODE_PERSIST, STOP_DISPLAY_CMD, ALL_OFF_CMD

N_PANELS, BLOCK = 40, 53
# Per-bank pixel masks, lifted from the 2026-10-06 bank_power_f09..f12 single-panel patterns
# (bench-used on the pilot four-color panels). v0.5: T0 violet, T1 blue, T2 yellow, T3 red.
BANK = {
    "T0": bytes.fromhex("aaaaa00000" * 10), "T1": bytes.fromhex("5555500000" * 10),
    "T2": bytes.fromhex("00000aaaaa" * 10), "T3": bytes.fromhex("0000055555" * 10),
    "all": b"\xFF" * 50,
}


def block(lit, duty, pixels=None):
    b = bytearray(BLOCK)
    b[0], b[1] = 0x01, 0x11                       # v1 header, GS2 persist
    if lit:
        b[2:52] = pixels if pixels is not None else b"\xFF" * 50
        b[52] = duty
    ones = bin(b[0] & 0x7F).count("1") + sum(bin(x).count("1") for x in b[1:])
    b[0] = (b[0] & 0x7F) | ((ones & 1) << 7)
    return bytes(b)


def frame(lit_set, duty, pixels=None):
    return b"FR\x00\x00" + b"".join(block(i in lit_set, duty, pixels) for i in range(N_PANELS))


def parse(s):
    if s == "all":
        return list(range(N_PANELS))
    out = []
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-"); out += range(int(a), int(b) + 1)
        else:
            out.append(int(part))
    return out


ap = argparse.ArgumentParser()
ap.add_argument("--port", required=True)
ap.add_argument("--on"); ap.add_argument("--sweep"); ap.add_argument("--off", action="store_true")
ap.add_argument("--bank", default="all", choices=sorted(BANK))
ap.add_argument("--duty", type=int, default=40); ap.add_argument("--dwell", type=float, default=2.0)
a = ap.parse_args()
t = SerialTransport(a.port)
try:
    if a.off:
        send_command(t, "stop-display", [0x01, STOP_DISPLAY_CMD]); send_command(t, "all-off", [0x01, ALL_OFF_CMD])
    else:
        send_command(t, "panel-mode", [0x02, SET_PANEL_DISPLAY_MODE_CMD, MODE_PERSIST])
        if a.on:
            print("frame status:", send_frame(t, frame(set(parse(a.on)), a.duty, BANK[a.bank])))
        if a.sweep:
            for i in parse(a.sweep):
                st = send_frame(t, frame({i}, a.duty, BANK[a.bank]))
                print(f"index {i:2d} (row {i // 10}, P{i % 10 + 1}) lit, status {st}", flush=True)
                time.sleep(a.dwell)
            send_frame(t, frame(set(), 0))
finally:
    t.close()
