"""Rewrite a 16-level G6PT v2 pattern so that every panel block ends in a brightness range.

    python3 bench-10-10-v2/pat_to_range.py <in.pat> <out.pat> <range 0..6>

An old pattern file stores a duty in the last byte of each block (128 in the lab's files); the
controller now refuses such a file unless the trial names a range. This writes the same frames
with that byte set to the range, the parity bit of each block header and the CRC-16 of each
frame recomputed. The file header is not changed (it does not cover the frames). The input is
checked first: the header as the controller checks it (magic, version, CRC-8, one frame or more,
1 to 48 panels, no more panels in the mask than in the grid), 16-level frames, and for every
frame its magic, its CRC and the parity of every block. Every block gets the same range,
whatever it held. The output is a new file (never the input, never an existing file), written
whole or not at all: it is written under a new temporary name in the output's folder and then
given its name with a hard link, which fails when that name exists.
"""
import os
import struct
import sys
import tempfile

HEADER = 18
PANELS_MAX = 48             # arena_panel_count_max in src/constants.h (the 6-byte panel mask)
PREFIX = 4
BLOCK = 203
CRC = 2


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def crc8_autosar(data):
    """The header CRC (poly 0x2F, init 0xFF, xorout 0xFF), as G6::crc8_autosar in src/Crc.h."""
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x2F) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def parity(block):
    """Even parity over header bits 0..6, the command byte and the payload."""
    ones = bin(block[0] & 0x7F).count("1")
    for b in block[1:]:
        ones += bin(b).count("1")
    return ones & 1


def convert(d, rng):
    """The bytes of a pattern file -> (the bytes with range `rng` in every block, frames, rows,
    cols, the set of last bytes found). Raises SystemExit on input that is not a sound 16-level
    G6PT v2 file."""
    if not 0 <= rng <= 6:
        raise SystemExit("range must be 0 to 6")
    if len(d) < HEADER or d[:4] != b"G6PT" or (d[4] >> 4) != 2:
        raise SystemExit("not a G6PT version 2 file")
    if crc8_autosar(d[:HEADER - 1]) != d[HEADER - 1]:
        raise SystemExit("the header CRC is wrong: the controller would refuse this file")
    frames, rows, cols, gs = struct.unpack_from("<H", d, 6)[0], d[8], d[9], d[10]
    if gs != 2:
        raise SystemExit(f"gs value {gs}: only 16-level patterns (2) are handled")
    panels = rows * cols
    if frames == 0:
        raise SystemExit("the header names 0 frames: the controller would refuse this file")
    if not 1 <= panels <= PANELS_MAX:
        raise SystemExit(f"{rows} x {cols} panels: the controller takes 1 to {PANELS_MAX}")
    if sum(bin(b).count("1") for b in d[11:17]) > panels:
        raise SystemExit("the panel mask names more panels than the grid has")
    flen = PREFIX + panels * BLOCK + CRC
    if len(d) != HEADER + frames * flen:
        raise SystemExit(f"file size {len(d)} is not header + {frames} frames of {flen} B")
    out = bytearray(d)
    old = set()
    for f in range(frames):
        o = HEADER + f * flen
        body = bytearray(d[o:o + flen - CRC])
        if body[:2] != b"FR" or crc16(body) != struct.unpack_from("<H", d, o + flen - CRC)[0]:
            raise SystemExit(f"frame {f}: bad magic or CRC in the input")
        for p in range(panels):
            b = PREFIX + p * BLOCK
            block = body[b:b + BLOCK]
            if (block[0] >> 7) != parity(block):
                raise SystemExit(f"frame {f} panel {p}: parity of the input block is wrong")
            old.add(block[-1])
            block[-1] = rng
            block[0] = (block[0] & 0x7F) | (parity(block) << 7)
            body[b:b + BLOCK] = block
        out[o:o + flen - CRC] = body
        struct.pack_into("<H", out, o + flen - CRC, crc16(body))
    return bytes(out), frames, rows, cols, old


def write_new(dst, data):
    """Write `data` as the new file `dst`, whole or not at all, and never over a file that
    exists (also one made while this ran): a temporary file of its own name, then a hard link."""
    fd, tmp = tempfile.mkstemp(prefix=".pat_to_range_", dir=os.path.dirname(os.path.abspath(dst)))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            os.link(tmp, dst)
        except FileExistsError:
            raise SystemExit(f"{dst} exists: give a new file name (nothing was written)") from None
    finally:
        os.unlink(tmp)


def main():
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    src, dst, rng = sys.argv[1], sys.argv[2], int(sys.argv[3])
    if os.path.lexists(dst):
        raise SystemExit(f"{dst} exists: give a new file name (the input is never overwritten)")
    with open(src, "rb") as f:
        out, frames, rows, cols, old = convert(f.read(), rng)
    write_new(dst, out)
    print(f"{dst}: {frames} frames, {rows} x {cols} panels, last byte of every block {sorted(old)} -> {rng}")


if __name__ == "__main__":
    main()
