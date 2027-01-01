"""Panel identity, Triggered table and panel label through the arena (src/PanelIdentity.h, LAB-286).

  pixi run python bench-10-10-v2/panel_identity.py <port> sweep            presence scan + identity sweep, table + CSV in logs/
  ... show                                   the stored sweep, no panel traffic
  ... get <panel> [page]                     live read of one page (0 standard, 1 Triggered, 2 identity)
  ... trig <first> <last> session|store|erase [w0 w1 w2 w3]     Triggered table, ns
  ... std  <first> <last> session|store|erase [mode w0 w1 w2 w3] standard table (0xDD), ns
  ... label <panel> store <type> <serial> [days] | label <first> <last> erase

The type of a label says which LEDs the panel has: 103, 204, 205, 900 (tests/panel_identity_codec.py, DEAD_NS). With
another type, or without a label, a panel shows PE06 and no frame. Needs panel firmware g6-panel-v0.9.0 or later.

Display must be stopped. Opcodes: 0xD0 action 2, 0xDC, 0xDD, 0xDE, 0xDF, 0xD9.
"""
import os
import struct
import sys
import time

sys.path.insert(0, ".")
from tests.panel_identity_codec import config_checksum, parse_identity_page  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402

SCAN, GET_PAGE, SET_STD, GET_ID, SET_TRIG, SET_INFO = 0xD0, 0xDC, 0xDD, 0xDE, 0xDF, 0xD9
ACTIONS = {"session": 0, "store": 1, "erase": 2}
RESULT = ["ok", "no valid reply", "not as requested", "store/erase failed", "bad status or old firmware", "not applied"]


def cmd(t, op, payload=b"", timeout=5.0):
    st, echo, data, _ = t.command(op, bytes(payload), timeout=timeout)
    if st != 0:
        raise SystemExit(f"0x{op:02X} failed: status {st} {bytes(data)!r}")
    if echo != op:
        raise SystemExit(f"0x{op:02X}: the reply is for 0x{echo:02X}")
    return bytes(data)


def decode(state, p0, p1, p2):
    d = dict(state=state)
    if state & 1:
        d.update(mode=p0[2], std=struct.unpack_from("<4H", p0, 3), std_flags=p0[1],
                 std_stored=None if p0[11] == 0xFF else struct.unpack_from("<4H", p0, 12))
    if state & 2:
        d.update(trig=struct.unpack_from("<4H", p1, 3), trig_flags=p1[1],
                 trig_kind="derived" if p1[1] & 8 else "stored" if p1[1] & 4 else "session")
    if state & 4:
        typ, serial, date, cfg = struct.unpack_from("<HIHH", p2, 10)
        d.update(chip=p2[2:10].hex().upper(), label=(typ, serial, date) if p2[1] & 2 else None, cfg=cfg)
    if state & 7 == 7:   # the host's own checksum of what the panel reported
        info = parse_identity_page(p2)
        d["note"] = "" if info.type_known else "  NO KNOWN TYPE: shows PE06, no frame"
        try:
            d["cfg_host"] = config_checksum(d["mode"], d["std"], bool(p1[1] & 8), d["trig"], p1[2], info.dead_ns)
        except ValueError as e:
            d["note"] = f"  no host checksum: {e}"
    return d


def read_all(t):
    """All records of one sweep: read again if the sweep id moved while reading (a new sweep, a rows change)."""
    for _ in range(3):
        s = cmd(t, GET_ID)
        out, same = [], True
        for panel in range(1, s[2] + 1):
            r = cmd(t, GET_ID, [panel])
            if len(r) != 62:
                raise SystemExit(f"panel {panel}: identity record of {len(r)} bytes, expected 62")
            same = same and r[1] == s[4]
            if r[0] & 8:
                out.append((panel, decode(r[0], r[2:22], r[22:42], r[42:62])))
        if same and cmd(t, GET_ID)[4] == s[4]:
            return s, out
        time.sleep(0.5)
    raise SystemExit("the identity sweep kept changing while it was read")


def show(t, save):
    s, rows = read_all(t)
    print(f"sweep {s[4]}: {'complete' if s[1] & 1 else 'not complete'}, {len(rows)} panels asked, {s[3]} read in full")
    lines = ["panel,chip_id,label_type,label_serial,label_date,cfg,cfg_host,mode,std_ns,std_stored_ns,trig_ns,trig_kind,state"]
    for panel, d in rows:
        lab = d.get("label") or ("", "", "")
        fmt = lambda w: "" if w is None else " ".join(map(str, w))
        cfg = "%04X" % d["cfg"] if "cfg" in d else ""
        cfg_host = "%04X" % d["cfg_host"] if "cfg_host" in d else ""
        print(f"  panel {panel:2d}: id {d.get('chip', '-'):16s} cfg {cfg or '-':4s}"
              f"{'' if cfg == cfg_host or not cfg_host else ' (host computes %s)' % cfg_host}"
              f" mode {d.get('mode', '-')} std {fmt(d.get('std'))} trig {fmt(d.get('trig'))} ({d.get('trig_kind', '-')})"
              f"{'' if d['state'] & 7 == 7 else '  INCOMPLETE state 0x%02X' % d['state']}{d.get('note', '')}")
        lines.append(f"{panel},{d.get('chip', '')},{lab[0]},{lab[1]},{lab[2]},{cfg},{cfg_host},"
                     f"{d.get('mode', '')},{fmt(d.get('std'))},{fmt(d.get('std_stored'))},{fmt(d.get('trig'))},"
                     f"{d.get('trig_kind', '')},0x{d['state']:02X}")
    if save:
        os.makedirs("bench-10-10-v2/logs", exist_ok=True)
        fn = time.strftime("bench-10-10-v2/logs/panel_identity_%Y%m%d_%H%M%S.csv")
        open(fn, "w").write("\n".join(lines) + "\n")
        print("->", fn)
    return rows


def set_range(t, op, first, last, action, data8, extra=b""):
    r = cmd(t, op, bytes([first, last, action]) + extra + data8, timeout=10.0)
    if len(r) != 3 + last - first + 1 or (r[0], r[1]) != (first, last):
        raise SystemExit(f"0x{op:02X}: reply {r.hex(' ')} is not for panels {first}..{last}")
    print(f"panels {r[0]}..{r[1]}: {r[2]} of {r[1] - r[0] + 1} ok")
    for i, code in enumerate(r[3:]):
        if code:
            print(f"  panel {r[0] + i}: {RESULT[code] if code < len(RESULT) else code}")
    return r[2] == r[1] - r[0] + 1


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    port, what, a = sys.argv[1], sys.argv[2], sys.argv[3:]
    # Check the whole command line before the port is opened: a slip must not become a flash write.
    try:
        nums = [int(v) for v in a if v not in ACTIONS]
    except ValueError:
        raise SystemExit(f"not a number or an action (session, store, erase) in {a}\n" + __doc__)
    if what in ("trig", "std"):
        need = 4 if what == "trig" else 5
        ok_form = len(a) >= 3 and a[2] in ACTIONS and all(v not in ACTIONS for v in a[:2] + a[3:]) and \
            len(a) == 3 + (0 if a[2] == "erase" else need)
        if not ok_form or any(not 0 <= v <= 65535 for v in nums):
            raise SystemExit(f"{what}: give <first> <last> session|store with all {need} values, or <first> <last> erase\n" + __doc__)
    elif what == "label":
        erase = len(a) == 3 and a[2] == "erase"
        store = len(a) in (4, 5) and a[1] == "store" and all(v not in ACTIONS for v in a[:1] + a[2:])
        if not (erase or store):
            raise SystemExit("label: give <panel> store <type> <serial> [days], or <first> <last> erase\n" + __doc__)
    elif what == "get":
        if len(a) not in (1, 2) or len(nums) != len(a):
            raise SystemExit("get: give <panel> [page]\n" + __doc__)
    elif what not in ("sweep", "show") or a:
        raise SystemExit(__doc__)
    t = SerialTransport(port)
    t.open()
    ok = True
    if what == "sweep":
        cmd(t, SCAN, [2], timeout=10.0)
        t0 = time.time()
        while cmd(t, GET_ID)[1] & 2:
            if time.time() - t0 > 60:
                raise SystemExit("identity sweep did not finish in 60 s")
            time.sleep(0.1)
        show(t, save=True)
    elif what == "show":
        show(t, save=False)
    elif what == "get":
        r = cmd(t, GET_PAGE, [int(a[0])] + ([int(a[1])] if len(a) > 1 else []))
        print(f"panel {a[0]}: status {r[0]:02X} format {r[1]} flags {r[2]:02X} rest {r[3:].hex(' ')}")
    elif what in ("trig", "std"):
        first, last, action = int(a[0]), int(a[1]), ACTIONS[a[2]]
        vals = [int(v) for v in a[3:]]
        if what == "trig":
            ok = set_range(t, SET_TRIG, first, last, action, struct.pack("<4H", *(vals or [0] * 4)))   # no values: erase
        else:
            mode, w = (vals[0], vals[1:]) if vals else (0, [0] * 4)   # no values: erase
            ok = set_range(t, SET_STD, first, last, action, struct.pack("<4H", *w), extra=bytes([mode]))
    elif what == "label":
        if a[-1] == "erase":
            ok = set_range(t, SET_INFO, int(a[0]), int(a[1]), 2, bytes(8))
        else:
            days = int(a[4]) if len(a) > 4 else (int(time.time()) - 946684800) // 86400
            ok = set_range(t, SET_INFO, int(a[0]), int(a[0]), 1, struct.pack("<HIH", int(a[2]), int(a[3]), days))
    t.close()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
