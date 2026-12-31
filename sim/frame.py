"""The command frame (spec version 1a of 2026-12-31), written from the text of the spec and not
from the firmware or a host library, so that it can disagree with them.

    F5 | length u16 | request number | opcode | body | CRC-16/CCITT-FALSE, all little-endian
"""
import binascii

MARKER = 0xF5
LARGEST_COMMAND, LARGEST_REPLY = 8125, 4110      # of the length: opcode + body
GIVE_UP_MS = 250


def frame(request, opcode, body=b''):
    core = (1 + len(body)).to_bytes(2, 'little') + bytes([request, opcode]) + bytes(body)
    return bytes([MARKER]) + core + binascii.crc_hqx(core, 0xFFFF).to_bytes(2, 'little')


class Reader:
    """Rules 1 to 4 and 6 of section 4. Every byte keeps the time at which it was read, because
    the waiting time of a start counts from its own marker. Rule 5 (a main loop that is held up)
    is not here."""

    def __init__(self, largest=LARGEST_COMMAND, give_up_ms=GIVE_UP_MS):
        self.largest, self.give_up_ms = largest, give_up_ms
        self.buf, self.at = bytearray(), []
        self.dropped = bytearray()               # bytes outside frames
        self.tail = False                        # rule 6: the F5 in front ended a good frame

    def _drop(self, n):
        self.dropped += self.buf[:n]
        del self.buf[:n], self.at[:n]

    def read(self, data=b'', now=0):
        """The frames that are whole now, as (request, opcode, body)."""
        self.buf += data
        self.at += [now] * len(data)
        found = []
        while True:
            if self.tail:
                follows = self.buf[1:2]
                if not follows and now - self.at[0] <= self.give_up_ms:
                    return found
                self.tail = False
                if not follows or follows[0] == MARKER:
                    del self.buf[0], self.at[0]  # it was only the end of that frame
            i = self.buf.find(MARKER)
            if i < 0:
                self._drop(len(self.buf))
                return found
            self._drop(i)
            n = int.from_bytes(self.buf[1:3], 'little') if len(self.buf) >= 3 else None
            if n is not None and not 1 <= n <= self.largest:
                self._drop(1)
            elif n is not None and len(self.buf) >= n + 6:
                whole = bytes(self.buf[:n + 6])
                if frame(whole[3], whole[4], whole[5:-2]) == whole:
                    found.append((whole[3], whole[4], whole[5:-2]))
                    self.tail = whole[-1] == MARKER
                    end = n + 6 - self.tail
                    del self.buf[:end], self.at[:end]
                else:
                    self._drop(1)
            elif now - self.at[0] > self.give_up_ms:
                self._drop(1)
            else:
                return found
