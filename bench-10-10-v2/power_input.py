"""Bench tool for the arena_10-10 v2 power input (src/PowerInput.h, LAB-365).

  pixi run python bench-10-10-v2/power_input.py <port> status
  ... regs                     raw FUSB302 registers (clears its interrupt flags)
  ... trace                    what happened since the last PD start: its time, the CC lines,
                               messages, states (0x9B form 3)
  ... pd-on [max_mA]           start PD, ask for up to max_mA (default 5000)
  ... pd-off [force]           back to the power-up state; force = also in a PD session
  ... request <position> <mA>  request one source object (fixed 5 V only)
  ... hard-reset               PD hard reset: restarts the arena on USB-C power
  ... watch [seconds] [period] log uptime, PG, IMON and PD state as CSV

Opcodes: set 0x9A, get 0x9B.
"""
import struct
import sys
import time

sys.path.insert(0, ".")
from tests.transport import SerialTransport  # noqa: E402
from tests.test_health import read_health  # noqa: E402

GET, SET = 0x9B, 0x9A
STATES = ["off", "wait_caps", "requested", "accepted", "contract", "no_response", "rejected", "bus_error"]
TYPEC = ["none", "default (0.5-0.9 A)", "1.5 A", "3 A"]
REG_NAMES = ["DEVICE_ID", "SWITCHES0", "SWITCHES1", "MEASURE", "SLICE", "CONTROL0", "CONTROL1", "CONTROL2",
             "CONTROL3", "MASK", "POWER", "RESET", "OCPREG", "MASKA", "MASKB", "CONTROL4",
             "STATUS0A", "STATUS1A", "INTERRUPTA", "INTERRUPTB", "STATUS0", "STATUS1", "INTERRUPT"]


def decode_pdo(pdo):
    kind = pdo >> 30
    if kind == 0:
        return f"fixed {((pdo >> 10) & 0x3FF) * 50} mV, {(pdo & 0x3FF) * 10} mA"
    if kind == 1:
        return f"battery {((pdo >> 10) & 0x3FF) * 50}-{((pdo >> 20) & 0x3FF) * 50} mV"
    if kind == 2:
        return f"variable {((pdo >> 10) & 0x3FF) * 50}-{((pdo >> 20) & 0x3FF) * 50} mV, {(pdo & 0x3FF) * 10} mA"
    return f"augmented 0x{pdo:08X}"


def parse(p):
    p = bytes(p)
    (ver, flags, state, cc, bc, dev, imon_x16, imon_ma, c_mv, c_ma, pos, n,
     rx, tx_fail, hard, i2c_err, pg_drops, last_rx) = struct.unpack_from("<6B4H2BH2BH2B", p, 0)
    pdos = list(struct.unpack_from(f"<{n}I", p, 24)) if n else []
    return dict(ver=ver, flags=flags, state=state, cc=cc, bc=bc, dev=dev, imon_x16=imon_x16, imon_ma=imon_ma,
                contract_mv=c_mv, contract_ma=c_ma, pos=pos, rx=rx, tx_fail=tx_fail, hard=hard,
                i2c_err=i2c_err, pg_drops=pg_drops, last_rx=last_rx, pdos=pdos)


def show(s):
    f = s["flags"]
    print(f"record v{s['ver']}  FUSB302 {'present, id 0x%02X' % s['dev'] if f & 1 else 'ABSENT'}")
    print(f"  PG {'high' if f & 2 else 'LOW'} (drops seen {s['pg_drops']})   "
          f"input voltage at the jack (barrel or USB-C): {'yes' if f & 8 else 'no'}")
    print(f"  IMON {s['imon_x16'] / 16:.1f} counts = {s['imon_ma']} mA nominal"
          f"{'' if f & 4 else '  (STALE: no reading in the last 0.5 s)'}")
    print(f"  CC line {s['cc'] or 'none'}, Type-C current offered: {TYPEC[s['bc']]}")
    print(f"  PD {STATES[s['state']] if s['state'] < len(STATES) else s['state']}"
          f"{'  contract %d mV / %d mA (object %d)' % (s['contract_mv'], s['contract_ma'], s['pos']) if f & 0x10 else ''}")
    print(f"  messages received {s['rx']}, last 0x{s['last_rx']:02X}; failed sends {s['tx_fail']}; "
          f"hard resets {s['hard']}; I2C errors {s['i2c_err']}")
    for i, pdo in enumerate(s["pdos"], 1):
        print(f"  source object {i}: {decode_pdo(pdo)}")


TRACE_KINDS = {1: "I2C error", 2: "interrupts", 3: "received", 4: "sent", 5: "state", 6: "PD start", 7: "CC lines",
               8: "trace full"}


def _name(names, i):
    return names[i] if i < len(names) else f"unknown ({i})"


def _cc(level):
    return "not read" if level == 0xFF else _name(TYPEC, level)


def trace_lines(d):
    """The trace of 0x9B form 3 as text, one line per entry (time since the PD start)."""
    if not d or len(d) != 1 + 6 * d[0]:
        raise ValueError(f"not a trace: {len(d)} bytes, count {d[0] if d else 'missing'}")
    out = []
    for i in range(d[0]):
        lo, hi, kind, a, b, c = d[1 + 6 * i: 7 + 6 * i]
        ms = lo | hi << 8
        if kind == 1:
            txt = f"reg 0x{a:02X} {'write' if b else 'read'}"
        elif kind == 2:
            txt = f"INTERRUPTA 0x{a:02X} INTERRUPTB 0x{b:02X} INTERRUPT 0x{c:02X}"
        elif kind == 3:
            hdr = a | b << 8
            txt = f"hdr 0x{hdr:04X} type {hdr & 31} objs {(hdr >> 12) & 7} id {(hdr >> 9) & 7} in state {_name(STATES, c)}"
        elif kind == 4:
            txt = f"type {a} objs {b} id {c}"
        elif kind == 5:
            txt = _name(STATES, a)
        elif kind == 6:
            up = a | b << 8 | c << 16
            txt = f"{'at least ' if up == 0xFFFFFF else ''}{up / 1000:.3f} s after the controller started"
        elif kind == 7:
            lines = ", ".join(f"CC{n} {_cc(v)}" for n, v in ((1, a), (2, b)) if v != 0xFE)   # 0xFE: not this line's turn
            txt = f"{lines}, input voltage {'not read' if c == 0xFF else 'yes' if c else 'no'}"
        elif kind == 8:
            lost = a | b << 8
            txt = f"{'at least ' if lost == 0xFFFF else ''}{lost} later events not kept; state at the last one: {_name(STATES, c)}"
        else:
            txt = f"{a:02X} {b:02X} {c:02X}"
        out.append(f"{'>=' if ms == 0xFFFF else '  '}{ms:6d} ms  {TRACE_KINDS.get(kind, str(kind)):10s} {txt}")
    return out


def cmd(t, op, payload=b""):
    st, echo, data, _ = t.command(op, payload)
    if st != 0:
        raise SystemExit(f"command 0x{op:02X} status {st}: {bytes(data).decode(errors='replace')}")
    return data


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    t = SerialTransport(sys.argv[1])
    t.open()
    what, args = sys.argv[2], sys.argv[3:]
    try:
        if what == "status":
            show(parse(cmd(t, GET)))
        elif what == "regs":
            for name, v in zip(REG_NAMES, bytes(cmd(t, GET, b"\x01"))):
                print(f"  {name:<11} 0x{v:02X}  {v:08b}")
        elif what == "pd-on":
            payload = b"\x01" + (struct.pack("<H", int(args[0])) if args else b"")
            show(parse(cmd(t, SET, payload)))
            time.sleep(2.0)
            print("after 2 s:")
            show(parse(cmd(t, GET)))
        elif what == "pd-off":
            show(parse(cmd(t, SET, b"\x00\xA5" if args[:1] == ["force"] else b"\x00")))
        elif what == "request":
            show(parse(cmd(t, SET, b"\x02" + struct.pack("<BH", int(args[0]), int(args[1])))))
            time.sleep(1.0)
            print("after 1 s:")
            show(parse(cmd(t, GET)))
        elif what == "hard-reset":
            cmd(t, SET, b"\x03\xA5")
            print("hard reset sent")
        elif what == "trace":
            print("\n".join(trace_lines(bytes(cmd(t, GET, b"\x03")))))
        elif what == "watch":
            total = float(args[0]) if args else 60
            period = float(args[1]) if len(args) > 1 else 1.0
            print("t_s,uptime_s,pg,imon_counts,imon_ma,pd_state,contract_ma,rx,hard_resets,i2c_err", flush=True)
            t0 = time.time()
            while time.time() - t0 < total:
                s = parse(cmd(t, GET))
                h = read_health(t)
                print(f"{time.time() - t0:.1f},{h.uptime_ms / 1000:.1f},{(s['flags'] >> 1) & 1},"
                      f"{s['imon_x16'] / 16:.1f},{s['imon_ma']},{STATES[s['state']]},{s['contract_ma']},"
                      f"{s['rx']},{s['hard']},{s['i2c_err']}", flush=True)
                time.sleep(period)
        else:
            raise SystemExit(__doc__)
    finally:
        t.close()


if __name__ == "__main__":
    main()
