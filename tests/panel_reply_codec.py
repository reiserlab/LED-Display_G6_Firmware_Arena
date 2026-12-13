"""Panel reply check: wire codec and reference model — mirrors src/PanelReply.h.

Shared by tests/test_panel_reply.py (HIL) and bench scripts. Pure functions,
no transport dependency.

A panel answers every SPI transaction with 3 bytes that confirm the PREVIOUS
message it received: {header, cmd, chk}. chk is CRC-8/AUTOSAR over that
message with the header's parity bit cleared; the reply header carries the
message's protocol version plus even parity over {version, cmd, chk}. The
empty reply is 81 00 00.

GET_PANEL_REPLY_STATS (0xD4):  [01 D4] summary, [02 D4 panel] one panel (1-based)
SET_PANEL_REPLY_CHECK (0xD5):  [02 D5 flags] bit0 check on, bit1 clear counters; reply = summary
Both are gated on GET_CONTROLLER_INFO (0xC2) feature bit 3 (tests/commands.py FEATURE_PANEL_REPLY_CHECK).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

CL_MATCH, CL_EMPTY, CL_NONE, CL_MISMATCH = range(4)
CLASS_AFTER_PSRAM = 0x04   # added to the class when the previous block was a 4- or 5-byte PSRAM index block
CL_NEVER = 0xFF
CLASS_NAMES = {CL_MATCH: "match", CL_EMPTY: "empty", CL_NONE: "none", CL_MISMATCH: "mismatch",
               CL_EMPTY | CLASS_AFTER_PSRAM: "psram_empty", CL_NONE | CLASS_AFTER_PSRAM: "psram_none",
               CL_MISMATCH | CLASS_AFTER_PSRAM: "psram_mismatch", CL_NEVER: "never"}
EMPTY_REPLY = bytes([0x81, 0x00, 0x00])
PSRAM_BLOCK_LENGTHS = (4, 5)

SET_FLAG_CHECK = 0x01
SET_FLAG_CLEAR = 0x02

SUMMARY_VER = 1
SUMMARY_FIXED_FMT = "<BBBB10I3IBB4s3sI"
SUMMARY_FIXED_LEN = struct.calcsize(SUMMARY_FIXED_FMT)   # 69
PANEL_VER = 1
PANEL_FMT = "<BBBB8I4s3s"
PANEL_LEN = struct.calcsize(PANEL_FMT)                   # 43
PANEL_FLAG_ADDRESSED = 0x01
PANEL_FLAG_KNOWN = 0x02
PANEL_FLAG_ABSENT = 0x04


def crc8_autosar(data: bytes) -> int:
    """CRC-8/AUTOSAR: poly 0x2F, init 0xFF, xorout 0xFF (check value 0xDF over b"123456789")."""
    crc = 0xFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x2F) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def expected_reply(block: bytes) -> bytes:
    """The 3 bytes a panel returns in its next transaction after it accepted `block`."""
    version = block[0] & 0x7F
    chk = crc8_autosar(bytes([version]) + bytes(block[1:]))
    ones = bin(version).count("1") + bin(block[1]).count("1") + bin(chk).count("1")
    return bytes([version | ((ones & 1) << 7), block[1], chk])


def shift_left(raw: bytes, bits: int) -> bytes:
    """The first 3 bytes of `raw` (>= 4 bytes) shifted left by `bits` (0..7)."""
    if bits == 0:
        return bytes(raw[:3])
    return bytes((((raw[k] << bits) | (raw[k + 1] >> (8 - bits))) & 0xFF) for k in range(3))


def classify(raw: bytes, previous_block: bytes) -> tuple[int, int | None]:
    """(class, bit shift of the match or None) for the first 4 received bytes of a reply.

    Same rules, in the same order, as PanelReply::check().
    """
    exp = expected_reply(previous_block)
    for bits in range(3):
        if shift_left(raw, bits) == exp:
            return CL_MATCH, bits
    after = CLASS_AFTER_PSRAM if len(previous_block) in PSRAM_BLOCK_LENGTHS else 0
    if bytes(raw[:4]) in (b"\x00" * 4, b"\xff" * 4):
        return CL_NONE | after, None
    if any(shift_left(raw, bits) == EMPTY_REPLY for bits in range(3)):
        return CL_EMPTY | after, None
    return CL_MISMATCH | after, None


@dataclass
class Summary:
    ver: int
    check_on: bool
    panels: int
    panels_max: int
    checked: int
    match: int
    empty: int
    none: int
    mismatch: int
    psram_empty: int
    psram_none: int
    psram_mismatch: int
    absent: int                    # "none" from a panel the inventory found absent (not an error)
    unchecked: int
    shift: tuple[int, int, int]
    last_bad_panel: int | None     # 0-based
    last_bad_class: int
    last_bad_raw: bytes
    last_bad_exp: bytes
    last_bad_ms: int
    bad_per_panel: tuple[int, ...]  # empty + none + mismatch, saturating at 65535

    @property
    def bad(self) -> int:
        return self.empty + self.none + self.mismatch

    @property
    def psram(self) -> int:
        """Replies that were not a match after a PSRAM index block (kept apart; not errors yet)."""
        return self.psram_empty + self.psram_none + self.psram_mismatch


def parse_summary(payload: bytes) -> Summary:
    payload = bytes(payload)
    if len(payload) < SUMMARY_FIXED_LEN:
        raise ValueError(f"summary too short: {len(payload)} < {SUMMARY_FIXED_LEN}")
    (ver, flags, panels, panels_max, checked, match, empty, none, mismatch, ps_empty, ps_none, ps_mismatch,
     absent, unchecked, s0, s1, s2, lb_panel, lb_class, lb_raw, lb_exp, lb_ms) = struct.unpack_from(
         SUMMARY_FIXED_FMT, payload, 0)
    if ver != SUMMARY_VER:
        raise ValueError(f"summary version {ver}, this codec reads {SUMMARY_VER}")
    if len(payload) != SUMMARY_FIXED_LEN + 2 * panels_max:
        raise ValueError(f"summary is {len(payload)} B, expected {SUMMARY_FIXED_LEN + 2 * panels_max}")
    per_panel = struct.unpack_from(f"<{panels_max}H", payload, SUMMARY_FIXED_LEN)
    return Summary(ver, bool(flags & 1), panels, panels_max, checked, match, empty, none, mismatch,
                   ps_empty, ps_none, ps_mismatch, absent, unchecked, (s0, s1, s2), None if lb_panel == 0xFF else lb_panel, lb_class, lb_raw, lb_exp,
                   lb_ms, per_panel)


@dataclass
class PanelDetail:
    ver: int
    panel: int          # 1-based, as requested
    addressed: bool
    known: bool
    inventory_absent: bool
    last_class: int
    match: int
    empty: int
    none: int
    mismatch: int
    psram_empty: int
    psram_none: int
    psram_mismatch: int
    absent: int
    last_raw: bytes
    last_exp: bytes

    @property
    def checked(self) -> int:
        return (self.match + self.empty + self.none + self.mismatch
                + self.psram_empty + self.psram_none + self.psram_mismatch + self.absent)


def parse_panel(payload: bytes) -> PanelDetail:
    payload = bytes(payload)
    if len(payload) != PANEL_LEN:
        raise ValueError(f"panel detail is {len(payload)} B, expected {PANEL_LEN}")
    (ver, panel, flags, last_class, match, empty, none, mismatch, ps_empty, ps_none, ps_mismatch, absent,
     raw, exp) = struct.unpack(PANEL_FMT, payload)
    if ver != PANEL_VER:
        raise ValueError(f"panel detail version {ver}, this codec reads {PANEL_VER}")
    return PanelDetail(ver, panel, bool(flags & PANEL_FLAG_ADDRESSED), bool(flags & PANEL_FLAG_KNOWN),
                       bool(flags & PANEL_FLAG_ABSENT), last_class,
                       match, empty, none, mismatch, ps_empty, ps_none, ps_mismatch, absent, raw, exp)
