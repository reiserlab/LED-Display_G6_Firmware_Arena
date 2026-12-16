"""Host-side codec for the bank-window commands (GET 0xDC, SET 0xDD).

The 20 payload bytes of the 0xDC reply belong to the panel firmware
(bank_store_logic.h in the panel repository, format 1).
"""

import struct
from dataclasses import dataclass
from typing import Optional, Tuple

ACTION_APPLY = 0   # RAM only, lost at the panel's next reboot
ACTION_STORE = 1   # apply and store in the panel's flash
ACTION_ERASE = 2   # erase the stored record, back to the build default

MODE_LEGACY = 0
MODE_BANK_WINDOWS = 1

WINDOW_MAX_NS = 45000
WINDOW_TOTAL_MAX_NS = 48000

FLAG_APPLIED = 1 << 0        # the scan runs the active table
FLAG_STORED_VALID = 1 << 1   # a stored record exists
FLAG_MATCH_STORED = 1 << 2   # active == stored
FLAG_MATCH_DEFAULT = 1 << 3  # active == build default
FLAG_STORE_FAILED = 1 << 4   # the last store or erase failed

NO_STORED_MODE = 0xFF
GET_REPLY_LEN = 21

# 0xDD per-panel result bytes.
RESULT_OK = 0
RESULT_NO_REPLY = 1
RESULT_MISMATCH = 2
RESULT_STORE_FAILED = 3
RESULT_PANEL_STATUS = 4
RESULT_NOT_APPLIED = 5
RESULT_NAMES = {0: "ok", 1: "no valid reply", 2: "not as requested",
                3: "store failed", 4: "panel status", 5: "scan has not applied it"}


@dataclass(frozen=True)
class BankWindows:
    status: int
    format: int
    flags: int
    active_mode: int
    active_ns: Tuple[int, int, int, int]
    stored_mode: Optional[int]                        # None = no stored record
    stored_ns: Optional[Tuple[int, int, int, int]]

    @property
    def stored_valid(self) -> bool:
        return bool(self.flags & FLAG_STORED_VALID)


def parse_get(payload) -> BankWindows:
    p = bytes(payload)
    if len(p) != GET_REPLY_LEN:
        raise ValueError(f"0xDC reply is {len(p)} bytes, expected {GET_REPLY_LEN}")
    status, fmt, flags, amode = p[0], p[1], p[2], p[3]
    active = struct.unpack_from("<4H", p, 4)
    smode = p[12]
    stored = struct.unpack_from("<4H", p, 13)
    has = bool(flags & FLAG_STORED_VALID)
    if status == 0 and fmt != 1:
        raise ValueError(f"0xDC reply has format {fmt}, this codec reads format 1")
    return BankWindows(status, fmt, flags, amode, tuple(active),
                       smode if has else None, tuple(stored) if has else None)


def build_set(first: int, last: int, action: int, mode: int = 0, windows_ns=(0, 0, 0, 0)) -> bytes:
    """The 12 argument bytes of [0D DD first last action mode 4 x u16 ns]."""
    if len(windows_ns) != 4:
        raise ValueError("four windows")
    return bytes([first, last, action, mode]) + struct.pack("<4H", *windows_ns)


@dataclass(frozen=True)
class SetReply:
    first: int
    last: int
    ok: int
    results: Tuple[int, ...]   # one per panel first..last

    @property
    def all_ok(self) -> bool:
        return all(r == RESULT_OK for r in self.results)

    def failed(self):
        """{panel number: result name} of the panels that are not OK."""
        return {self.first + i: RESULT_NAMES.get(r, str(r))
                for i, r in enumerate(self.results) if r != RESULT_OK}


def parse_set_reply(payload) -> SetReply:
    p = bytes(payload)
    if len(p) < 4:
        raise ValueError(f"0xDD reply is {len(p)} bytes")
    first, last, ok = p[0], p[1], p[2]
    if len(p) != 3 + (last - first + 1):
        raise ValueError(f"0xDD reply is {len(p)} bytes for panels {first}..{last}")
    if ok != sum(1 for r in p[3:] if r == RESULT_OK):
        raise ValueError(f"0xDD reply counts {ok} panels OK, its result bytes say otherwise: {p[3:].hex()}")
    return SetReply(first, last, ok, tuple(p[3:]))
