"""Make test pattern files with another number of panel rows or columns from a G6PT v2 file
(16 levels). No controller, no serial port.

A pattern file holds its frames row by row, panel row 1 first: 18-byte header (rows at byte 8,
columns at 9, panel mask in 11..16, CRC-8/AUTOSAR in 17), then per frame "FR" + frame index
(4 bytes), rows x cols blocks of 203 bytes, CRC-16/CCITT-FALSE. The last byte of a block is the
brightness range; bit 7 of its first byte is the even parity of the rest.

`reshape(data, rows, cols)` keeps the blocks of the panels that are in both sizes and fills the
new ones with a copy of row 1 (same column, or column 1). `last_byte` sets the last byte of
every block in the rows `last_byte_rows` (0-based), to tell on a controller which rows it looked
at: a byte above 6 in a row that is sent makes the controller refuse the file as an old one.
"""
import struct

HEADER, PREFIX, BLOCK, CRC = 18, 4, 203, 2


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def crc8_autosar(data: bytes) -> int:
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x2F) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def _parity(block: bytes) -> int:
    ones = bin(block[0] & 0x7F).count("1") + sum(bin(b).count("1") for b in block[1:])
    return ones & 1


def geometry(data: bytes):
    """(frames, rows, cols) of a pattern file."""
    return struct.unpack_from("<H", data, 6)[0], data[8], data[9]


def frame_blocks(data: bytes, frame: int):
    """The blocks of one frame, in file order."""
    frames, rows, cols = geometry(data)
    flen = PREFIX + rows * cols * BLOCK + CRC
    o = HEADER + frame * flen + PREFIX
    return [data[o + p * BLOCK:o + (p + 1) * BLOCK] for p in range(rows * cols)]


def reshape(data: bytes, rows: int, cols: int, last_byte: int | None = None, last_byte_rows=()) -> bytes:
    if data[:4] != b"G6PT" or data[10] != 2:
        raise ValueError("not a 16-level G6PT file")
    frames, rows0, cols0 = geometry(data)
    if not 1 <= rows * cols <= 48:
        raise ValueError("1 to 48 panels")
    hdr = bytearray(data[:HEADER - 1])
    hdr[8], hdr[9] = rows, cols
    hdr[11:17] = ((1 << (rows * cols)) - 1).to_bytes(6, "little")
    out = bytearray(hdr) + bytes([crc8_autosar(hdr)])
    for f in range(frames):
        old = frame_blocks(data, f)
        body = bytearray(b"FR" + struct.pack("<H", f))
        for r in range(rows):
            for c in range(cols):
                src = old[(r if r < rows0 else 0) * cols0 + (c if c < cols0 else 0)]
                block = bytearray(src)
                if last_byte is not None and r in last_byte_rows:
                    block[-1] = last_byte
                    block[0] = (block[0] & 0x7F) | (_parity(block) << 7)
                body += block
        out += body + struct.pack("<H", crc16(body))
    return bytes(out)
