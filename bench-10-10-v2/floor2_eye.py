"""floor2 eye check (O7): a drifting square grating on one panel, One-shot at 200 frames a second, at each
(range, level) for --seconds. All four LED colors light together (no per-color table in One-shot on this image).

  pixi run python -u bench-10-10-v2/floor2_eye.py <port> --panel 3 --seconds 25
"""
import argparse
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from light_tests import cmd, SET_DISPLAY_MODE, GET_DISPLAY_MODE, GET_ACTIVE_ROWS  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from dim_arena import NORMAL, SET_REFRESH, GET_REFRESH, uniform  # noqa: E402

n = lt.N


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("--panel", type=int, default=3)
    ap.add_argument("--seconds", type=float, default=25.0)
    ap.add_argument("--points", default="5:15,5:1,6:15,6:1", help="range:level list")
    ap.add_argument("--period", type=int, default=8)
    ap.add_argument("--color", type=int, default=-1, help="-1 all; 0..3 = pixels (row %% 2, col %% 2) = (0,0) (0,1) (1,0) (1,1): "
                    "2 x 2 color cell, bank T0 violet at even row, even column")
    ap.add_argument("--step-frames", type=int, default=10, help="frames per 1 pixel step (200 /s: 10 = 20 pixels a second)")
    a = ap.parse_args()
    t = SerialTransport(a.port)
    t.open()
    rows, _, cols = cmd(t, GET_ACTIVE_ROWS)[:3]
    count = rows * cols
    mode_before, rate_before = cmd(t, GET_DISPLAY_MODE)[0], cmd(t, GET_REFRESH)[:2]
    dark_block = lt.build_block(NORMAL, lt.pack_gray_16(uniform(0), 255))
    off = b"FR\x00\x00" + dark_block * count

    def send(fr):
        t._send(bytes([lt.STREAM_FRAME, len(fr) & 0xFF, len(fr) >> 8]) + fr)
        st, _, payload, _ = lt.parse_response(t._recv_raw(timeout=4.0))
        if st != 0:
            raise SystemExit(f"STREAM_FRAME refused: {bytes(payload).decode(errors='replace')}")

    def frames(level, rg):
        out = []
        for s in range(a.period):
            grid = [[level if ((col + s) % a.period) < a.period // 2 and (a.color < 0 or (row % 2, col % 2) == divmod(a.color, 2)) else 0
                     for col in range(n)] for row in range(n)]
            lit = lt.build_block(NORMAL, lt.pack_gray_16(grid, rg))
            out.append(b"FR\x00\x00" + b"".join(lit if p == a.panel else dark_block for p in range(1, count + 1)))
        return out

    try:
        cmd(t, SET_REFRESH, [200, 0])
        cmd(t, SET_DISPLAY_MODE, [0])
        for pt in a.points.split(","):
            rg, level = (int(x) for x in pt.split(":"))
            fr = frames(level, rg)
            print(f"{time.strftime('%H:%M:%S')}  range {rg} level {level}, drifting grating, One-shot 200 /s, {a.seconds:.0f} s", flush=True)
            t0, k = time.monotonic(), 0
            while time.monotonic() - t0 < a.seconds:
                send(fr[(k // a.step_frames) % a.period])
                k += 1
                wait = t0 + k / 200.0 - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            send(off)
            time.sleep(1.5)
    finally:
        problems = []
        for what, f in (("persistent mode", lambda: cmd(t, SET_DISPLAY_MODE, [1])), ("dark frame", lambda: send(off)),
                        ("all-off", lambda: cmd(t, lt.ALL_OFF)), ("refresh rate", lambda: cmd(t, SET_REFRESH, rate_before)),
                        ("display mode", lambda: cmd(t, SET_DISPLAY_MODE, [mode_before])), ("port", t.close)):
            try:
                f()
            except (SystemExit, Exception) as e:   # noqa: BLE001  (each step is tried whatever the one before did)
                problems.append(f"{what}: {e}")
        print(f"{time.strftime('%H:%M:%S')}  " + ("done, dark" if not problems else "CLEANUP PROBLEMS: " + "; ".join(problems)), flush=True)


if __name__ == "__main__":
    main()
