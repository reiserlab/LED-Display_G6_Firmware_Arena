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

import struct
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


# --- GET_PANEL_TAIL (0xD8) replies -----------------------------------------

SNAPSHOT_VER = 1
TEMP_NONE = 0xFFFF
STATUS_NONE = 0xFF
ERROR_NONE = 0xFF
AGE_NONE = 0xFFFFFFFF
TABLE_AGE_NONE = 0xFF
TABLE_AGE_MAX = 254          # 25.4 s or more
TABLE_HEADER_LEN = 4
TABLE_RECORD_LEN = 4
ONE_PANEL_LEN = 41
TABLE_FLAG_CHECK_ON = 0x01
TABLE_FLAG_LOGGING = 0x02
PANEL_FLAG_ADDRESSED = 0x01
PANEL_FLAG_ABSENT = 0x02


def error_name(code):
    """Glyph a panel shows for an error event code (None = no event)."""
    if code is None:
        return None
    if code == 0:
        return "ERR"
    return f"PE{code:02d}" if code < 100 else "CE"


def parse_table(payload: bytes) -> dict:
    """Reply to [01 D8]: the latest temperature, status flags and age of every panel.

    A panel's `temp_c`, `flags` and `temp_age_s` are None while it has not
    sent that value. `temp_age_s` of 25.4 means 25.4 s or more.
    """
    payload = bytes(payload)
    if len(payload) < TABLE_HEADER_LEN:
        raise ValueError(f"panel tail table: {len(payload)} bytes, expected at least {TABLE_HEADER_LEN}")
    ver, flags, period, panels = payload[:TABLE_HEADER_LEN]
    if ver != SNAPSHOT_VER:
        raise ValueError(f"panel tail table: version {ver}, expected {SNAPSHOT_VER}")
    panels_max, rest = divmod(len(payload) - TABLE_HEADER_LEN, TABLE_RECORD_LEN)
    if rest:
        raise ValueError(f"panel tail table: {len(payload)} bytes is not {TABLE_HEADER_LEN} + {TABLE_RECORD_LEN} per panel")
    if panels > panels_max:
        raise ValueError(f"panel tail table: {panels} panels addressed, {panels_max} records")
    rows = []
    for i in range(panels_max):
        temp, status, age = struct.unpack_from("<HBB", payload, TABLE_HEADER_LEN + TABLE_RECORD_LEN * i)
        if (temp == TEMP_NONE) != (age == TABLE_AGE_NONE):
            raise ValueError(f"panel tail table: panel {i + 1} has temperature {temp:#06x} with age {age:#04x}")
        rows.append({
            "panel": i + 1,
            "temp_c": None if temp == TEMP_NONE else temp / 10.0,
            "flags": None if status == STATUS_NONE else status,
            "flag_names": [] if status == STATUS_NONE else status_flag_names(status),
            "temp_age_s": None if age == TABLE_AGE_NONE else age / 10.0,
        })
    return {
        "ver": ver,
        "check_on": bool(flags & TABLE_FLAG_CHECK_ON),
        "logging": bool(flags & TABLE_FLAG_LOGGING),
        "temp_period": period,
        "panels": panels,
        "panels_max": panels_max,
        "rows": rows,
    }


def parse_one(payload: bytes) -> dict:
    """Reply to [02 D8 panel]: one panel's latest values, their ages (ms) and counts."""
    payload = bytes(payload)
    if len(payload) != ONE_PANEL_LEN:
        raise ValueError(f"panel tail record: {len(payload)} bytes, expected {ONE_PANEL_LEN}")
    (ver, panel, flags, temp, status, err, temp_age, status_age, err_age,
     accepted, rejected, stale, unknown, error_events, match) = struct.unpack("<BBBHBBIIIIIIIHI", payload)
    if ver != SNAPSHOT_VER:
        raise ValueError(f"panel tail record: version {ver}, expected {SNAPSHOT_VER}")
    error_code = None if err == ERROR_NONE else err
    return {
        "ver": ver,
        "panel": panel,
        "addressed": bool(flags & PANEL_FLAG_ADDRESSED),
        "absent": bool(flags & PANEL_FLAG_ABSENT),
        "temp_c": None if temp == TEMP_NONE else temp / 10.0,
        "flags": None if status == STATUS_NONE else status,
        "flag_names": [] if status == STATUS_NONE else status_flag_names(status),
        "error_code": error_code,
        "error_name": error_name(error_code),
        "temp_age_ms": None if temp_age == AGE_NONE else temp_age,
        "status_age_ms": None if status_age == AGE_NONE else status_age,
        "error_age_ms": None if err_age == AGE_NONE else err_age,
        "accepted": accepted,
        "rejected": rejected,
        "stale": stale,
        "unknown": unknown,
        "error_events": error_events,
        "match": match,
    }
