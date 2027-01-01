"""Host-side codec for the panel identity commands: GET_PANEL_BANK_WINDOWS 0xDC pages 1 and 2,
GET_PANEL_IDENTITY 0xDE, SET_PANEL_TRIG_WINDOWS 0xDF, SET_PANEL_INFO 0xD9.

The 20 page bytes belong to the panel firmware (bank_store_logic.h in the panel repository,
formats 2 and 3), as of release g6-panel-v0.9.0. Page 0 (format 1) is read by panel_bank_codec.
"""

import struct
from dataclasses import dataclass
from typing import Optional, Tuple

from . import panel_bank_codec as bank

PAGE_STANDARD, PAGE_TRIG, PAGE_IDENTITY = 0, 1, 2
FORMAT_TRIG, FORMAT_IDENTITY = 2, 3

TRIG_FLAG_APPLIED = 1 << 0        # the scan runs the active table
TRIG_FLAG_STORED_VALID = 1 << 1   # a stored Triggered table exists
TRIG_FLAG_MATCH_STORED = 1 << 2   # a table is set and equals the stored one
TRIG_FLAG_DERIVED = 1 << 3        # no table set: the windows are standard / 3
TRIG_FLAG_STORE_FAILED = 1 << 4

INFO_FLAG_LABEL_VALID = 1 << 1
INFO_FLAG_TYPE_KNOWN = 1 << 2    # the type in the label has a table in this firmware; if not, the panel shows PE06, no frame
INFO_FLAG_TYPE_TABLE = 1 << 3    # always set from g6-panel-v0.9.0 on
INFO_FLAG_STORE_FAILED = 1 << 4

# Type code of the label -> dead times of the four LED types, ns (panel_types.h of the panel repository).
# 103 single-color v0.3, 204 four-color v0.4, 205 four-color v0.5, 900 development.
DEAD_NS = {103: (39, 25, 26, 13), 204: (37, 23, 26, 20), 205: (39, 25, 26, 13), 900: (0, 0, 0, 0)}

# 0xDE record state bits.
STATE_PAGE0, STATE_PAGE1, STATE_PAGE2 = 1, 2, 4
STATE_ALL_PAGES = 7
STATE_ASKED = 1 << 3
STATE_WRONG_FORMAT = 1 << 4      # the panel answered page 0 to another page: firmware without pages
STATE_PANEL_STATUS = 1 << 5

SUMMARY_LEN = 10
RECORD_LEN = 62
SUMMARY_DONE, SUMMARY_ACTIVE = 1, 2


def crc16_ccitt_false(data: bytes) -> int:
    c = 0xFFFF
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def config_checksum(mode: int, std_ns, trig_derived: bool, trig_ns, edge: int, dead_ns) -> int:
    """The panel's configuration checksum: CRC-16/CCITT-FALSE over scan mode, the four standard
    windows, one byte of Triggered state (bit 0: a table is set; from bit 1 on: the trigger flags
    in use), the four Triggered windows, the four dead times."""
    return crc16_ccitt_false(bytes([mode]) + struct.pack("<4H", *std_ns)
                             + bytes([(0 if trig_derived else 1) | edge << 1])
                             + struct.pack("<4H", *trig_ns) + struct.pack("<4H", *dead_ns))


TRIG_EDGE_RISING = 0x01   # trigger flags bit 0: Triggered fires on the rising edge (0 = falling)


@dataclass(frozen=True)
class TrigTable:
    flags: int
    active_ns: Tuple[int, int, int, int]
    stored_ns: Optional[Tuple[int, int, int, int]]   # None = no stored table
    active_edge: int = 0                             # trigger flags in use (bit 0 = rising edge)
    stored_edge: Optional[int] = None                # trigger flags stored with the table, None = no stored table

    @property
    def derived(self) -> bool:
        return bool(self.flags & TRIG_FLAG_DERIVED)

    @property
    def stored_valid(self) -> bool:
        return bool(self.flags & TRIG_FLAG_STORED_VALID)


@dataclass(frozen=True)
class Identity:
    flags: int
    chip_id: bytes
    label: Optional[Tuple[int, int, int]]            # (type, serial, date in days since 2000-01-01) or None
    config: int

    @property
    def type_known(self) -> bool:
        return bool(self.flags & INFO_FLAG_TYPE_KNOWN)

    @property
    def dead_ns(self) -> Tuple[int, int, int, int]:
        """The dead times in use. No page reports them: they follow from the type (0 without a known one)."""
        if not self.flags & INFO_FLAG_TYPE_TABLE:
            raise ValueError("the panel firmware is older than g6-panel-v0.9.0: it has no panel types")
        if not self.type_known:
            return (0, 0, 0, 0)
        if self.label is None or self.label[0] not in DEAD_NS:
            raise ValueError(f"label {self.label}: the panel knows its type, DEAD_NS does not")
        return DEAD_NS[self.label[0]]


def parse_trig_page(page) -> TrigTable:
    """`page` = the 20 page bytes, starting at the format byte."""
    p = bytes(page)
    if len(p) != 20 or p[0] != FORMAT_TRIG:
        raise ValueError(f"not a Triggered-table page: {p.hex()}")
    has = bool(p[1] & TRIG_FLAG_STORED_VALID)
    # Byte 11: the stored trigger flags (00 or 01), FF when nothing is stored.
    # Byte 2: the trigger flags in use. Panel firmware without the edge sends 00 for both.
    if (p[11] != 0xFF) != has or (has and p[11] & ~TRIG_EDGE_RISING) or (p[2] & ~TRIG_EDGE_RISING):
        raise ValueError(f"trigger flags {p[2]:02X}, stored {p[11]:02X} against flags {p[1]:02X}")
    return TrigTable(p[1], struct.unpack_from("<4H", p, 3), struct.unpack_from("<4H", p, 12) if has else None,
                     p[2], p[11] if has else None)


def parse_identity_page(page) -> Identity:
    p = bytes(page)
    if len(p) != 20 or p[0] != FORMAT_IDENTITY:
        raise ValueError(f"not an identity page: {p.hex()}")
    typ, serial, date, cfg = struct.unpack_from("<HIHH", p, 10)
    return Identity(p[1], p[2:10], (typ, serial, date) if p[1] & INFO_FLAG_LABEL_VALID else None, cfg)


def parse_get(payload):
    """A 0xDC reply for page 1 or 2: (panel status, TrigTable or Identity)."""
    p = bytes(payload)
    if len(p) != bank.GET_REPLY_LEN:
        raise ValueError(f"0xDC reply is {len(p)} bytes, expected {bank.GET_REPLY_LEN}")
    if p[1] == FORMAT_TRIG:
        return p[0], parse_trig_page(p[1:])
    if p[1] == FORMAT_IDENTITY:
        return p[0], parse_identity_page(p[1:])
    raise ValueError(f"0xDC reply has format {p[1]}: the panel firmware has no pages")


@dataclass(frozen=True)
class Summary:
    version: int
    done: bool
    active: bool
    count: int        # panels the sweep covers
    full: int         # panels with all three pages
    sweep_id: int
    in_progress: int  # panel being read, 0 = none
    age_ms: int


def parse_summary(payload) -> Summary:
    p = bytes(payload)
    if len(p) != SUMMARY_LEN:
        raise ValueError(f"0xDE summary is {len(p)} bytes, expected {SUMMARY_LEN}")
    return Summary(p[0], bool(p[1] & SUMMARY_DONE), bool(p[1] & SUMMARY_ACTIVE), p[2], p[3], p[4], p[5],
                   struct.unpack_from("<I", p, 6)[0])


@dataclass(frozen=True)
class Record:
    state: int
    sweep_id: int
    pages: Tuple[bytes, bytes, bytes]

    @property
    def complete(self) -> bool:
        return self.state & STATE_ALL_PAGES == STATE_ALL_PAGES


def parse_record(payload) -> Record:
    p = bytes(payload)
    if len(p) != RECORD_LEN:
        raise ValueError(f"0xDE record is {len(p)} bytes, expected {RECORD_LEN}")
    return Record(p[0], p[1], (p[2:22], p[22:42], p[42:62]))


def build_set_trig(first: int, last: int, action: int, windows_ns=(0, 0, 0, 0), edge=None) -> bytes:
    """The argument bytes of [0C DF first last action 4 x u16 ns], or with `edge`
    (0 = falling, 1 = rising) of [0D DF first last action 4 x u16 ns flags]."""
    if len(windows_ns) != 4:
        raise ValueError("four windows")
    args = bytes([first, last, action]) + struct.pack("<4H", *windows_ns)
    if edge is None:
        return args
    if edge & ~TRIG_EDGE_RISING:
        raise ValueError("edge: 0 = falling, 1 = rising")
    return args + bytes([edge])


def build_set_info(first: int, last: int, action: int, label=(0, 0, 0)) -> bytes:
    """The 11 argument bytes of [0C D9 first last action type u16 serial u32 date u16]."""
    typ, serial, date = label
    return bytes([first, last, action]) + struct.pack("<HIH", typ, serial, date)
