"""Bench request steps 0.2 and 6.3 as far as they change nothing on a panel.

    pixi run python -u bench-10-10-v2/trig_edge_read.py <device> [--pages-only]

Reads the Triggered page of every panel (`[03 DC panel 01]`, 21 bytes) and writes them down, so
a later change can be put back. Every panel must answer with status 0 and a Triggered page, or
the record is not usable and the script fails. Then it sends 0xDF to panel 1 with a flags byte
the controller must refuse (bit 1 set): the reply must be status 1 with the text about the
trigger flags (not a refusal for the length), and the panel's page must read the same as before
(a refused request sends nothing to the panel). `--pages-only` leaves that request out: then
the script sends reads only. It does not set an edge: on a panel whose
Triggered table is derived, an action 0 write sets a table for the session and only a power
cycle of the panel puts it back.

The display must be stopped already: the script does not send Stop (Stop turns the outputs
off) and aborts when a display runs. Needs feature bits 11 (panel pages), 14 (the flags
byte) and 15 (the session's preflight): it does not run on firmware from before this branch. Writes bench-10-10-v2/logs/trig_pages_<time>.txt. Exit status: 0 pass, 1 failed,
2 aborted.
"""
import sys

from bench_session import BenchError, Session

sys.path.insert(0, ".")
from tests import panel_identity_codec as pic  # noqa: E402
from tests.commands import (FEATURE_PANEL_IDENTITY, FEATURE_RANGE_BYTE, GET_PANEL_BANK_WINDOWS_CMD,  # noqa: E402
                            SET_PANEL_TRIG_WINDOWS_CMD)


def page(s, panel):
    """(status of the command, raw reply, panel status, TrigTable or None, why not)."""
    st, p = s.ask(GET_PANEL_BANK_WINDOWS_CMD, bytes([panel, 1]), timeout=5.0)
    if st != 0:
        return st, p, None, None, f"command status {st}"
    try:
        pst, table = pic.parse_get(p)
    except ValueError as e:
        return st, p, None, None, str(e)
    if not isinstance(table, pic.TrigTable):
        return st, p, pst, None, "not a Triggered page"
    if pst != 0:
        return st, p, pst, None, f"panel status {pst}"
    return st, p, pst, table, ""


def main():
    args = [x for x in sys.argv[1:] if x != "--pages-only"]
    pages_only = len(args) != len(sys.argv) - 1
    if len(args) != 1:
        raise SystemExit(__doc__)
    with Session(args[0], "Triggered pages", "trig_pages", read_only=True) as s:
        before = s.preflight()
        if before.display_running:
            raise BenchError("a display runs: stop it first (this script does not send Stop)")
        if not (s.has(FEATURE_PANEL_IDENTITY) and s.has(FEATURE_RANGE_BYTE)):
            raise BenchError("this firmware has no panel pages (bit 11) or no trigger flags byte (bit 14)")
        pages = {}
        for n in range(1, s.panels + 1):
            st, raw, pst, table, why = page(s, n)
            pages[n] = (raw, table)
            if table is None:
                s.fail(f"panel {n:2d}: no usable Triggered page ({why}): {raw.hex()}")
            else:
                s.say(f"panel {n:2d}: {raw.hex()}  {'derived' if table.derived else 'table set'}, edge in use "
                      f"{table.active_edge}, windows in use {list(table.active_ns)} ns, stored edge {table.stored_edge}, "
                      f"stored windows {list(table.stored_ns) if table.stored_ns else None}")
        raw1, table1 = pages[1]
        if pages_only:
            s.say("--pages-only: the refused 0xDF request was not sent")
        elif table1 is None:
            s.fail("panel 1 gave no page: the refusal check was not run")
        else:
            st, p = s.ask(SET_PANEL_TRIG_WINDOWS_CMD, bytes([1, 1, 0]) + raw1[4:12] + bytes([0x02]), timeout=5.0)
            st1, after, _, table_after, why = page(s, 1)
            s.check("0xDF with flags 0x02 refused for the flags, panel 1 unchanged",
                    st == 1 and b"Trigger flags" in p and table_after is not None and after == raw1,
                    f"status {st} {p!r}, page after {after.hex()} {why}")
        s.finished()
    sys.exit(s.exit_code)


if __name__ == "__main__":
    main()
