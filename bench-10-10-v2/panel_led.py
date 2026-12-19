"""Bench tool: one panel's firmware (SPI ISP) and single-LED hold current, arena_10-10 v2.

  pixi run python bench-10-10-v2/panel_led.py <port> inventory [fresh]   presence + firmware fingerprints
  ... fwinfo                    footer of /firmware/panel.bin on the SD card
  ... upload <raw.bin> [name]   add the 32-byte G6PANFW footer and store as /firmware/panel.bin
  ... program <panel>           reflash ONE panel (1-based) from /firmware/panel.bin
  ... verify <panel>            CRC the panel's running flash against /firmware/panel.bin
  ... diag <panel>              panel diagnostics record (0x02 query)

Never sends PURGE_MEMORY. The upload replaces /firmware/panel.bin only.
"""
import struct
import sys
import time
import zlib

sys.path.insert(0, ".")
from tests.transport import SerialTransport, parse_response  # noqa: E402

SCAN, INV, FWINFO, SETFW, PROGRAM, VERIFY, DIAG = 0xD0, 0xD1, 0xE3, 0xE0, 0xC8, 0xC9, 0xD6
STATUS = ["unknown", "absent", "present", "match", "differs", "no reference", "isp failed"]


def footer(image, name):
    return b"G6PANFW\0" + name.encode()[:16].ljust(16, b"\0") + struct.pack("<II", zlib.crc32(image), len(image))


def pages(t):
    """Every page of GET_PANEL_INVENTORY (32 panels a page): [(page bytes), ...], or None on an error."""
    out, first = [], 0
    while True:
        st, echo, p, _ = t.command(INV, bytes([first]), timeout=3.0)
        p = bytes(p)
        if st != 0 or len(p) < 18:
            print("inventory read failed:", st, p); return None
        out.append(p)
        count, n = p[1], p[4]
        first += n
        if n == 0 or first >= count:
            return out


def inventory(t, fresh):
    st, echo, p, _ = t.command(SCAN, bytes([1 if fresh else 0]), timeout=30.0)
    if st != 0:
        print("scan failed:", st, bytes(p)); return False
    got = pages(t)
    if fresh:   # wait until no present panel (status 2) is still waiting for its fingerprint
        for _ in range(90):
            if got is None or all(s != 2 for p in got for s in p[18::5][:p[4]]):
                break
            time.sleep(1.0)
            got = pages(t)
        else:
            print("fingerprint sweep not finished after 90 s"); return False
    if got is None:
        return False
    ver, count, flags, first, n = got[0][:5]
    ref, fp_len, age = struct.unpack_from("<III", got[0], 5)
    print(f"panels {count}, flags 0x{flags:02X}, SD reference CRC 0x{ref:08X}, fingerprint over {fp_len} bytes")
    for p in got:
        for k in range(p[4]):
            s, crc = struct.unpack_from("<BI", p, 18 + 5 * k)
            print(f"  panel {p[3] + k + 1:2d}: {STATUS[s] if s < len(STATUS) else s:12s} 0x{crc:08X}")
    return True


def main():
    port, what, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    t = SerialTransport(port); t.open()
    ok = True   # the exit code: 1 when the controller reported a failure
    try:
        if what == "inventory":
            ok = inventory(t, bool(args))
        elif what == "fwinfo":
            st, echo, p, _ = t.command(FWINFO, timeout=3.0)
            p = bytes(p)
            if st != 0 or len(p) < 32:
                print("no usable image:", st, p); return False
            crc, size = struct.unpack_from("<II", p, 24)
            print(f"magic {p[:8]!r} name {p[8:24].rstrip(bytes(1))!r} image CRC 0x{crc:08X} size {size}")
        elif what == "upload":
            image = open(args[0], "rb").read()
            name = args[1] if len(args) > 1 else args[0].split("/")[-1].replace(".bin", "")
            data = image + footer(image, name)
            print(f"image {len(image)} bytes CRC 0x{zlib.crc32(image):08X}, file {len(data)} bytes")
            t._send(bytes([SETFW]) + struct.pack("<Q", len(data)))
            for i in range(0, len(data), 4096):
                t._send(data[i:i + 4096])
            st, echo, p, _ = parse_response(t._recv_raw(60.0))
            got = struct.unpack("<I", bytes(p)[:4])[0] if st == 0 else None
            ok = got == zlib.crc32(data)
            print("status", st, "file CRC", f"0x{got:08X}" if got is not None else bytes(p), "OK" if ok else "MISMATCH")
        elif what in ("program", "verify"):
            t0 = time.time()
            st, echo, p, _ = t.command(PROGRAM if what == "program" else VERIFY, bytes([int(args[0])]), timeout=120.0)
            print(f"status {st} after {time.time() - t0:.1f} s: {bytes(p).decode(errors='replace')}")
            ok = st == 0
        elif what == "diag":
            st, echo, p, _ = t.command(DIAG, bytes([int(args[0])]), timeout=5.0)
            print("status", st, bytes(p).hex(" ") if st == 0 else bytes(p))
            ok = st == 0
    finally:
        t.close()
    return ok


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
