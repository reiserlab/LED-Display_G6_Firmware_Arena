"""Read, or store and apply, how many panel rows the controller drives (0xD2 / 0xD3).

    pixi run python -u bench-10-10-v2/active_rows.py <device>          # read only
    pixi run python -u bench-10-10-v2/active_rows.py <device> 2        # store 2 rows (EEPROM) and apply

A write is refused by the controller unless the display is stopped; this script does not send
Stop. A write that changes the number of panels driven discards the controller's panel
inventory (scan again before the panel reply tests). With feature bit 15 it also prints the panel pairs per frame from 0x1E.
"""
import argparse
import sys

sys.path.insert(0, ".")
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (FEATURE_MODES_METRONOME, GET_ACTIVE_ROWS_CMD, GET_CONTROLLER_INFO_CMD,  # noqa: E402
                            GET_OPERATING_MODE_CMD, SET_ACTIVE_ROWS_CMD, controller_features)
from tests.transport import SerialTransport  # noqa: E402

SOURCE = {0: "default", 1: "stored", 2: "damaged record"}


def show(t, what):
    st, echo, p, _ = t.command(GET_ACTIVE_ROWS_CMD)
    p = bytes(p)
    if st != 0 or echo != GET_ACTIVE_ROWS_CMD or len(p) < 4:
        raise SystemExit(f"0xD2 failed: status {st} echo 0x{echo:02X} {p.hex()}")
    print(f"{what}: active rows {p[0]} of {p[1]}, {p[2]} cols, source {SOURCE.get(p[3], p[3])}")
    return p


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("rows", nargs="?", type=int)
    a = ap.parse_args()
    t = SerialTransport(a.port)
    t.open()
    try:
        st, echo, info, _ = t.command(GET_CONTROLLER_INFO_CMD)
        if st != 0 or echo != GET_CONTROLLER_INFO_CMD:
            raise SystemExit(f"0xC2 not answered (status {st}, echo 0x{echo:02X}): nothing else was sent")
        feats = controller_features(bytes(info))
        before = show(t, "before" if a.rows is not None else "now")
        if a.rows is not None:
            if not 0 <= a.rows <= before[1]:
                raise SystemExit(f"rows must be 0 (erase) to {before[1]}")
            if (a.rows, 1) == (before[0], before[3]):
                print("already stored: nothing written")
                return
            st, echo, p, _ = t.command(SET_ACTIVE_ROWS_CMD, bytes([a.rows]))
            if st != 0 or echo != SET_ACTIVE_ROWS_CMD:
                raise SystemExit(f"0xD3 refused: status {st} echo 0x{echo:02X} {bytes(p)!r} (is the display stopped?)")
            after = show(t, "after")
            # 0 erases the setting: all rows of the build, source "default". A count is stored.
            want = (before[1], 0) if a.rows == 0 else (a.rows, 1)
            if (after[0], after[3]) != want:
                raise SystemExit(f"the controller did not take the row count (rows {after[0]}, source {after[3]}; wanted {want})")
        if feats & (1 << FEATURE_MODES_METRONOME):
            st, echo, p, _ = t.command(GET_OPERATING_MODE_CMD)
            if st == 0 and echo == GET_OPERATING_MODE_CMD:
                m = mc.parse_operating_mode(bytes(p))
                print(f"0x1E: {m.pairs} panel pairs per frame, {m.ticks_per_frame} ticks per frame, "
                      f"mode {m.mode}, display running {m.display_running}")
    finally:
        t.close()


if __name__ == "__main__":
    main()
