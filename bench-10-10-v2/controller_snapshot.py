"""Read-only snapshot of a controller: what is flashed and how it is set, before a flash and after.

    pixi run python -u bench-10-10-v2/controller_snapshot.py <device> [--label before]

Sends only reads, and only those the controller says it has (firmware shows an error glyph for
a command it does not know): 0xC2 (features), then with capability bit 7 0xCB (build), 0xCA (health), 0x1C and 0x17,
0xD2 (active rows) with build record 2 or later, and by feature
bit 0x1E (operating mode), 0x95 (metronome) and 0x9B (power input). No setting is changed and
the display is not stopped. One known side effect: on a bench build, 0xC2 ends a running LED
scan. Writes bench-10-10-v2/logs/controller_snapshot_<label>_<time>.txt and prints it.
"""
import argparse
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (FEATURE_MODES_METRONOME, FEATURE_POWER_INPUT, GET_ACTIVE_ROWS_CMD, GET_CONTROLLER_INFO_CMD,  # noqa: E402
                            GET_FIRMWARE_VERSION_CMD, GET_HEALTH_CMD, GET_METRONOME_CMD, GET_OPERATING_MODE_CMD,
                            GET_PANEL_DISPLAY_MODE_CMD, GET_POWER_INPUT_CMD, GET_REFRESH_RATE_CMD,
                            controller_features)
from tests.test_health import HEALTH_FMT, HEALTH_LEN, Health  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402

CAP_HEALTH = 0x80   # 0xC2 capability bit 7: the build has 0xCA and 0xCB


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--label", default="snapshot")
    a = ap.parse_args()
    lines = [f"controller snapshot {a.label} {time.strftime('%Y-%m-%d %H:%M:%S')} port {a.port}"]

    t = SerialTransport(a.port)
    t.open()
    try:
        def read(op, args=b"", name=""):
            st, echo, payload, _ = t.command(op, args)
            p = bytes(payload)
            lines.append(f"0x{op:02X} {name}: status {st} echo 0x{echo:02X} {len(p)} B {p.hex()}")
            return (p if st == 0 and echo == op else None)

        info = read(GET_CONTROLLER_INFO_CMD, name="controller info")
        feats = controller_features(info) if info else 0
        lines.append(f"  feature bits set: {[b for b in range(32) if feats >> b & 1]}")
        if not info or len(info) < 2:
            raise SystemExit("\n".join(lines) + "\nno controller info (0xC2): nothing more was sent")
        has_health = bool(info[1] & CAP_HEALTH)
        if not has_health:
            lines.append("  no capability bit 7: 0xCB, 0xCA, 0xD2, 0x1C and 0x17 were not sent")
        fw = read(GET_FIRMWARE_VERSION_CMD, name="build") if has_health else None
        if fw and len(fw) >= 46:
            ver, rows, cols, flags = fw[0], fw[1], fw[2], fw[3]
            sha = fw[4:12].split(b"\0")[0].decode("ascii", "replace")
            date = fw[12:22].split(b"\0")[0].decode("ascii", "replace")
            branch = fw[22:46].split(b"\0")[0].decode("ascii", "replace")
            lines.append(f"  build record v{ver}: {rows} rows x {cols} cols, flags 0x{flags:02X}, sha {sha}, date {date}, branch {branch}")
        rows = read(GET_ACTIVE_ROWS_CMD, name="active rows") if fw and fw[0] >= 2 else None
        if rows and len(rows) >= 4:
            lines.append(f"  active rows {rows[0]} of {rows[1]}, {rows[2]} cols, source {rows[3]} (0 default, 1 stored, 2 damaged)")
        # 0x1C and 0x17 are not in the oldest firmware either: sent only to builds with capability bit 7.
        if has_health:
            read(GET_PANEL_DISPLAY_MODE_CMD, name="panel display mode")
        r = read(GET_REFRESH_RATE_CMD, name="refresh rate") if has_health else None
        if r and len(r) >= 2:
            lines.append(f"  refresh rate {struct.unpack('<H', r[:2])[0]} /s")
        h = read(GET_HEALTH_CMD, name="health") if has_health else None
        if h and len(h) == HEALTH_LEN:
            hh = Health._make(struct.unpack(HEALTH_FMT, h))
            lines.append(f"  health v{hh.ver}: arena state {hh.state}, uptime {hh.uptime_ms / 1000:.1f} s, flags 0x{hh.flags:02X}, "
                         f"reset cause 0x{hh.reset_cause:X}, frames sent {hh.frames_sent}")
        elif h:
            lines.append(f"  health record of {len(h)} B (this script knows the {HEALTH_LEN} B layout); state byte {h[43] if len(h) > 43 else '?'}")
        if feats >> FEATURE_MODES_METRONOME & 1:
            m = read(GET_OPERATING_MODE_CMD, name="operating mode")
            if m:
                try:
                    lines.append(f"  {mc.parse_operating_mode(m)}")
                except ValueError as e:
                    lines.append(f"  not read: {e}")
            c = read(GET_METRONOME_CMD, name="metronome")
            if c:
                try:
                    lines.append(f"  {mc.parse_metronome(c)}")
                except ValueError as e:
                    lines.append(f"  not read: {e}")
        if feats >> FEATURE_POWER_INPUT & 1:
            read(GET_POWER_INPUT_CMD, name="power input")
    finally:
        t.close()

    out = Path(time.strftime(f"bench-10-10-v2/logs/controller_snapshot_{a.label}_%Y%m%d_%H%M%S.txt"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
