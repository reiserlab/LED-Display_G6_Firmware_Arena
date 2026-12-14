"""Panel reply tail: the 16-bit message in bytes 4-5 of a panel's 5-byte reply.

Python reference of src/PanelTail.h (spec: panel-reply-tail-spec-2026-12-14.md,
draft 2). Used by the offline tests and by tools that read raw panel replies.

    W = (byte4 << 8) | byte5
    bit 15      marker
    marker 1    bits 14-5 = temperature in 0.1 C (1023 is never sent)
    marker 0    bits 14-12 = type (0 nothing, 1 status, 2 error event), bits 11-5 = payload
    bits 4-2    CRC-3 (x^3 + x + 1, init 0) over bits 15-5
    bits 1-0    unused
"""

from typing import NamedTuple

NOTHING, TEMP, STATUS, ERROR, UNKNOWN, REJECTED = range(6)
KIND_NAMES = {NOTHING: "nothing", TEMP: "temp", STATUS: "status", ERROR: "error",
              UNKNOWN: "unknown", REJECTED: "rejected"}

STATUS_FLAG_NAMES = {0x01: "restarted", 0x02: "error_showing", 0x04: "error_event",
                     0x08: "queue_drop", 0x10: "scan_fault", 0x20: "psram_missing"}
USED_BITS_MASK = 0xFFFC
TEMP_NEVER_SENT = 1023


class TailMessage(NamedTuple):
    kind: int
    value: int


def crc3(v11: int) -> int:
    c = 0
    for i in range(10, -1, -1):
        b = ((v11 >> i) & 1) ^ ((c >> 2) & 1)
        c = ((c << 1) & 7) ^ (3 if b else 0)
    return c


def encode_temp(temp: int) -> bytes:
    """Tail bytes of a temperature message (temp in 0.1 C, 0-1022)."""
    return _encode((1 << 10) | (temp & 0x3FF))


def encode_typed(msg_type: int, payload: int) -> bytes:
    """Tail bytes of a status (type 1), error event (type 2) or other typed message."""
    return _encode(((msg_type & 7) << 7) | (payload & 0x7F))


def _encode(v11: int) -> bytes:
    w = (v11 << 5) | (crc3(v11) << 2)
    return bytes([w >> 8, w & 0xFF])


def word(rx: bytes, shift: int = 0) -> int:
    """Tail word of a reply received `shift` bits late (rx = at least 5 received bytes)."""
    return (((rx[3] << 8) | rx[4]) << shift) & USED_BITS_MASK


def decode(w: int) -> TailMessage:
    w &= USED_BITS_MASK
    if w == 0:
        return TailMessage(NOTHING, 0)
    if crc3(w >> 5) != (w >> 2) & 7:
        return TailMessage(REJECTED, 0)
    if w & 0x8000:
        temp = (w >> 5) & 0x3FF
        return TailMessage(REJECTED, 0) if temp == TEMP_NEVER_SENT else TailMessage(TEMP, temp)
    msg_type, payload = (w >> 12) & 7, (w >> 5) & 0x7F
    if msg_type == 1:
        return TailMessage(STATUS, payload)
    if msg_type == 2:
        return TailMessage(ERROR, payload)
    return TailMessage(UNKNOWN, (msg_type << 8) | payload)


def status_flag_names(flags: int) -> list:
    return [name for bit, name in STATUS_FLAG_NAMES.items() if flags & bit]
