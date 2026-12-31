"""The command frame (wire format version 2 of 2026-12-31), written from the text of the spec and
not from the firmware or a host library, so that it can disagree with them.

    F5 | length u16 | request number | opcode | body | CRC-16/CCITT-FALSE, all little-endian

Behind the marker F5 is sent as F6 01 and F6 as F6 02; length and check sum are counted before that.
"""
import binascii

MARKER, ESCAPE = 0xF5, 0xF6
LARGEST_COMMAND, LARGEST_REPLY = 8125, 4110      # of the length: opcode + body


def escaped(core):
    out = bytearray()
    for b in core:
        out += bytes([ESCAPE, b - MARKER + 1]) if b in (MARKER, ESCAPE) else bytes([b])
    return bytes(out)


def frame(request, opcode, body=b''):
    core = (1 + len(body)).to_bytes(2, 'little') + bytes([request, opcode]) + bytes(body)
    return bytes([MARKER]) + escaped(core + binascii.crc_hqx(core, 0xFFFF).to_bytes(2, 'little'))


class Reader:
    """Section 4: byte by byte, no time. Counts as section 8 says: `bad` (check sum, length or
    escape wrong), `unfinished` (ended by the next F5), `dropped` (all bytes of no good frame)."""

    def __init__(self, largest=LARGEST_COMMAND):
        self.largest = largest
        self.core = None                         # None: outside a frame
        self.escape, self.raw = False, 0         # raw: bytes of this frame as received
        self.bad = self.unfinished = self.dropped = 0

    def _drop(self):
        self.dropped += self.raw
        self.core, self.escape, self.raw = None, False, 0

    def read(self, data):
        """The frames that these bytes complete, as (request, opcode, body)."""
        found = []
        for b in data:
            if b == MARKER:                      # rule 1, before every other rule
                if self.core is not None:
                    self.unfinished += 1
                    self._drop()
                self.core, self.raw = bytearray(), 1
                continue
            if self.core is None:
                self.dropped += 1
                continue
            self.raw += 1
            if self.escape:                      # rule 2
                if b not in (1, 2):
                    self.bad += 1
                    self._drop()
                    continue
                b, self.escape = MARKER + b - 1, False
            elif b == ESCAPE:
                self.escape = True
                continue
            self.core.append(b)
            if len(self.core) < 2:
                continue
            n = int.from_bytes(self.core[:2], 'little')       # rule 3
            if not 1 <= n <= self.largest:
                self.bad += 1
                self._drop()
            elif len(self.core) == n + 5:
                core, crc = self.core[:-2], self.core[-2:]
                if binascii.crc_hqx(bytes(core), 0xFFFF) == int.from_bytes(crc, 'little'):
                    found.append((core[2], core[3], bytes(core[4:])))
                    self.core, self.raw = None, 0
                else:
                    self.bad += 1
                    self._drop()
        return found
