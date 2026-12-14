"""Cut a G6PT v2 pattern down to its first N rows (row-major panel blocks). Usage: in.pat out.pat rows"""
import sys
def crc8(d):
    c = 0xFF
    for b in d:
        c ^= b
        for _ in range(8): c = ((c << 1) ^ 0x2F) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c ^ 0xFF
def crc16(d):
    c = 0xFFFF
    for b in d:
        c ^= b << 8
        for _ in range(8): c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c
src, dst, rows = sys.argv[1], sys.argv[2], int(sys.argv[3])
d = open(src, "rb").read(); h = bytearray(d[:18])
assert h[:4] == b"G6PT" and crc8(h[:17]) == h[17]
n, r, c = h[6] | h[7] << 8, h[8], h[9]
fsize = (len(d) - 18) // n; block = (fsize - 6) // (r * c)
assert 18 + n * fsize == len(d) and 6 + r * c * block == fsize and 1 <= rows <= r
keep = rows * c
h[8] = rows
m = int.from_bytes(h[11:17], "little") & ((1 << keep) - 1)   # keep the source's mask for the rows that stay
h[11:17] = m.to_bytes(6, "little")
h[17] = crc8(h[:17])
out = bytes(h)
for i in range(n):
    f = d[18 + i * fsize: 18 + (i + 1) * fsize]
    assert f[:2] == b"FR" and crc16(f[:-2]) == f[-2] | f[-1] << 8
    body = f[:4 + keep * block]
    out += body + crc16(body).to_bytes(2, "little")
open(dst, "wb").write(out); print(f"{n} frames {r}x{c} -> {rows}x{c}, block {block} B, {len(out)} B")
