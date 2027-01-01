"""Wire codec for the controller telemetry ring (0xA8 / 0xA9) — mirrors src/Telemetry.h.

Shared by tests/test_telemetry.py (HIL) and scripts/telemetry_drain.py (bench
drainer). Pure functions, no transport dependency.

SET_TELEMETRY (0xA8) request:        [04 A8 flags, rate u16 LE]  or  [02 A8 flags]
    flags bit0 = record events (default ON at boot), bit7 = synthetic producer
    (dummy CMD records, cmd 0xFE, at `rate` records/s; off at boot)
GET_TELEMETRY_BLOCK (0xA9) request:  [08 A9 ack_seq u32 LE, max_bytes u16 LE, flags u8]
GET_TELEMETRY_BLOCK reply payload:   18-byte header, then records verbatim
    off  0  u32 t_now_us     controller micros() at reply time
    off  4  u32 first_seq    seq of the first returned record; 0 if none
    off  8  u16 n_records
    off 10  u32 dropped      records evicted (overwrite-oldest) since the ring was initialised
    off 14  u8  more         1 if unread records remain after this block
    off 15  u8  flags        bit0 events_enabled, bit1 survived a reboot,
                             bit2 ring disabled (heap collision), bit3 synthetic producer on
    off 16  u16 boot_count

Record: len u8, type u8, seq u32, t_us u32, payload
    type 1 CMD   : cmd u8, status u8, plen u8, payload[plen <= 8]         (13..21 B)
    type 2 FRAME : idx u16, pattern u16, sd_load_us u32, spi_us u16        (20 B, ring v1)
                   + req_age_us u32, superseded u8, flags u8              (26 B, ring v2, fw sd_fastpath)
    type 3 STATE : kind u8, code u8, arg u16                               (14 B)
PAD records (type 0) are internal to the ring and never returned.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

NO_ACK = 0xFFFFFFFF
BLOCK_HEADER_LEN = 18
BLOCK_HEADER_FMT = "<IIHIBBH"
RECORD_HEADER_LEN = 10
RECORD_BYTES_MAX = 178  # firmware cap: 196-byte max framed payload minus the 18-byte header

FRAME_RECORD_LEN = 26          # ring v2 (fw 0xCB flags bit 5); v1 records were 20 B
FRAME_RECORD_LEN_V1 = 20
FRAME_MIN_BODY = FRAME_RECORD_LEN_V1 - RECORD_HEADER_LEN   # 10: idx, pattern, sd_load_us, spi_us
STATE_RECORD_LEN = 14

REC_PAD, REC_CMD, REC_FRAME, REC_STATE = 0, 1, 2, 3
REC_NAMES = {REC_CMD: "cmd", REC_FRAME: "frame", REC_STATE: "state"}

(ST_BOOT, ST_STATE_CHANGE, ST_ERROR_GLYPH, ST_SD_SLOW, ST_RING_OVERRUN, ST_TELEMETRY, ST_SD_OPEN,
 ST_WDOG_CONTEXT, ST_PREV_ISR_COUNT, ST_TIMER_FAIL, ST_SD_LAYOUT, ST_SD_SLOW_CTX, ST_SD_READS,
 ST_SD_READS_CKPT, ST_DIO_EDGE, ST_PANEL_REPLY, ST_PANEL_REPLY_RAW, ST_AIN_SAMPLE, ST_LOOP_CONFIG,
 ST_PANEL_TEMP, ST_PANEL_STATUS, ST_PANEL_ERROR, ST_PWM_TIMEOUT) = range(1, 24)
PANEL_STATUS_FLAG_NAMES = {0x01: "restarted", 0x02: "error_showing", 0x04: "error_event",   # src/PanelTail.h
                           0x08: "queue_drop", 0x10: "scan_fault", 0x20: "psram_missing"}
PANEL_REPLY_CLASS_NAMES = {0: "match", 1: "empty", 2: "none", 3: "mismatch",             # src/PanelReply.h
                           5: "psram_empty", 6: "psram_none", 7: "psram_mismatch"}       # the same after a PSRAM block
SD_SLOW_PHASE_NAMES = {0: "unknown", 1: "seek", 2: "body", 3: "tail"}   # sd_slow code bits 0-1 (ring v2)
SD_SLOW_ERROR_FLAG = 0x80
FRAME_FLAG_SD_READ = 0x01
FRAME_FLAG_CONTIGUOUS = 0x02
FRAME_FLAG_READ_AHEAD = 0x04   # open-loop playback read the frame ahead of time: sd_load_us is not part of req_age_us
STATE_KIND_NAMES = {
    ST_BOOT: "boot",
    ST_STATE_CHANGE: "state_change",
    ST_ERROR_GLYPH: "error_glyph",
    ST_SD_SLOW: "sd_slow",
    ST_RING_OVERRUN: "ring_overrun",
    ST_TELEMETRY: "telemetry",
    ST_SD_OPEN: "sd_open",
    ST_WDOG_CONTEXT: "wdog_context",
    ST_PREV_ISR_COUNT: "prev_isr_count",
    ST_TIMER_FAIL: "timer_fail",
    ST_SD_LAYOUT: "sd_layout",
    ST_SD_SLOW_CTX: "sd_slow_ctx",
    ST_SD_READS: "sd_reads",
    ST_SD_READS_CKPT: "sd_reads_ckpt",
    ST_DIO_EDGE: "dio_edge",
    ST_PANEL_REPLY: "panel_reply",
    ST_PANEL_REPLY_RAW: "panel_reply_raw",
    ST_AIN_SAMPLE: "ain_sample",
    ST_LOOP_CONFIG: "loop_config",
    ST_PANEL_TEMP: "panel_temp",
    ST_PANEL_STATUS: "panel_status",
    ST_PANEL_ERROR: "panel_error",
    ST_PWM_TIMEOUT: "pwm_timeout",
}


def classify_exc_return(low_byte: int) -> str:
    """Cortex-M EXC_RETURN low byte -> 'thread' | 'handler' | 'unknown'.

    Valid encodings are 0xFFFFFFxx with xx in {F1, F9, FD, E1, E9, ED} (bit 4 clear =
    FP state stacked, so 0xE1/0xE9/0xED occur on this floating-point firmware). Bit 3
    set = return to THREAD mode (the main loop was preempted); clear = return to a
    HANDLER (another ISR was running).
    """
    lo = low_byte & 0xFF
    if lo not in (0xF1, 0xF9, 0xFD, 0xE1, 0xE9, 0xED):
        return "unknown"
    return "thread" if lo & 0x08 else "handler"
ISR_NAMES = ["none", "refresh", "dma", "wdog", "usb", "sdhc", "lpspi", "pit"]
OVERRUN_CODE_EVICTED = 0x00
OVERRUN_CODE_HEAP_COLLISION = 0xFF
SYNTHETIC_CMD = 0xFE

ARENA_STATE_NAMES = ["ALL_OFF", "ALL_ON", "STREAMING_FRAME", "OPEN_LOOP", "SHOW_FRAME",
                     "CLOSED_LOOP", "PSRAM_PLAY", "ERROR_DISPLAY"]

# SET_TELEMETRY request flags
SET_FLAG_EVENTS = 0x01
SET_FLAG_WDOG_CTRL = 0x10     # watchdog bits (5/6) present in this command; without it they are ignored
SET_FLAG_WDOG_STARVE = 0x20   # bench test: stop kicking the 2 s watchdog -> reset with crash dump
SET_FLAG_WDOG_OFF = 0x40      # runtime-disable the hardware watchdog (Health.h)
SET_FLAG_SYNTHETIC = 0x80

# GET_TELEMETRY_BLOCK header flags
FLAG_EVENTS_ENABLED = 0x01
FLAG_SURVIVED_REBOOT = 0x02
FLAG_HEAP_COLLISION = 0x04
FLAG_SYNTHETIC_ON = 0x08


def build_set_telemetry(flags: int, rate_hz: int | None = 0) -> bytes:
    """Params for SET_TELEMETRY (0xA8).

    rate_hz=None → the 2-byte form [02 A8 flags] (rate unchanged on the
    controller); otherwise the 4-byte form [04 A8 flags rate_lo rate_hi].
    """
    if rate_hz is None:
        return bytes([flags & 0xFF])
    return struct.pack("<BH", flags & 0xFF, rate_hz & 0xFFFF)


def build_get_block(ack_seq: int = NO_ACK, max_bytes: int = RECORD_BYTES_MAX, flags: int = 0) -> bytes:
    """Params for GET_TELEMETRY_BLOCK (0xA9): [ack_seq u32, max_bytes u16, flags u8]."""
    return struct.pack("<IHB", ack_seq & 0xFFFFFFFF, max_bytes & 0xFFFF, flags & 0xFF)


@dataclass
class BlockHeader:
    t_now_us: int
    first_seq: int
    n_records: int
    dropped: int
    more: int
    flags: int
    boot_count: int


@dataclass
class Record:
    type: int
    seq: int
    t_us: int
    raw: bytes                       # the whole record, verbatim
    fields: dict[str, Any] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return REC_NAMES.get(self.type, f"type{self.type}")

    def as_dict(self) -> dict[str, Any]:
        d = {"rec": self.name, "seq": self.seq, "t_us": self.t_us}
        d.update(self.fields)
        return d


def parse_block_header(payload: bytes) -> BlockHeader:
    if len(payload) < BLOCK_HEADER_LEN:
        raise ValueError(f"block payload too short: {len(payload)} < {BLOCK_HEADER_LEN}")
    return BlockHeader(*struct.unpack_from(BLOCK_HEADER_FMT, payload, 0))


def _decode_payload(rtype: int, body: bytes) -> dict[str, Any]:
    if rtype == REC_CMD:
        if len(body) < 3:
            raise ValueError("CMD record payload too short")
        cmd, status, plen = body[0], body[1], body[2]
        if len(body) != 3 + plen:
            raise ValueError(f"CMD record plen={plen} but {len(body) - 3} payload bytes present")
        d = {"cmd": cmd, "status": status, "params": body[3:3 + plen].hex()}
        if cmd == SYNTHETIC_CMD and plen == 4:
            d["counter"] = struct.unpack("<I", body[3:7])[0]
        return d
    if rtype == REC_FRAME:
        # Tolerant both ways: a v1 (10 B body) record decodes without the extras, a
        # v2 (16 B) record decodes them, anything longer is accepted and the tail kept raw.
        if len(body) < FRAME_MIN_BODY:
            raise ValueError(f"FRAME record payload is {len(body)} B, expected >= {FRAME_MIN_BODY}")
        idx, pattern, sd_load_us, spi_us = struct.unpack_from("<HHIH", body, 0)
        d = {"idx": idx, "pattern": pattern, "sd_load_us": sd_load_us, "spi_us": spi_us}
        if len(body) >= 16:
            req_age_us, superseded, flags = struct.unpack_from("<IBB", body, 10)
            d.update({"req_age_us": req_age_us, "superseded": superseded, "flags": flags,
                      "sd_read": bool(flags & FRAME_FLAG_SD_READ),
                      "contiguous": bool(flags & FRAME_FLAG_CONTIGUOUS),
                      "read_ahead": bool(flags & FRAME_FLAG_READ_AHEAD)})
        if len(body) > 16:
            d["extra"] = body[16:].hex()
        return d
    if rtype == REC_STATE:
        if len(body) != STATE_RECORD_LEN - RECORD_HEADER_LEN:
            raise ValueError(f"STATE record payload is {len(body)} B, expected 4")
        kind, code, arg = struct.unpack("<BBH", body)
        d = {"kind": kind, "kind_name": STATE_KIND_NAMES.get(kind, f"kind{kind}"), "code": code, "arg": arg}
        if kind == ST_STATE_CHANGE and code < len(ARENA_STATE_NAMES):
            d["state_name"] = ARENA_STATE_NAMES[code]
        if kind == ST_BOOT:
            d["prev_breadcrumb_op"] = arg >> 8
            d["prev_wdog_fired"] = bool(arg & 2)
            d["prev_breadcrumb_valid"] = arg & 1
        if kind == ST_RING_OVERRUN:
            d["heap_collision"] = code == OVERRUN_CODE_HEAP_COLLISION
        if kind == ST_WDOG_CONTEXT:
            d["exc_return_lo"] = code
            d["preempted"] = classify_exc_return(code)
            d["fp_stacked"] = not (code & 0x10)
            ipsr = arg & 0x1FF
            prior = (arg >> 9) & 0x7F
            d["ipsr"] = ipsr
            d["ipsr_irq"] = (ipsr - 16) if ipsr >= 16 else None   # 138 -> IRQ 122 = PIT
            d["prior_isr"] = prior
            d["prior_isr_name"] = ISR_NAMES[prior] if prior < len(ISR_NAMES) else f"isr{prior}"
        if kind == ST_PREV_ISR_COUNT:
            d["isr_name"] = ISR_NAMES[code] if code < len(ISR_NAMES) else f"isr{code}"
            d["entries_approx"] = arg << 12
        if kind == ST_TIMER_FAIL:
            d["requested_hz"] = arg
        if kind == ST_SD_SLOW:
            d["read_us"] = arg * 100
            d["phase"] = SD_SLOW_PHASE_NAMES.get(code & 0x03, "unknown")   # 0 on ring-v1 firmware
            d["read_error"] = bool(code & SD_SLOW_ERROR_FLAG)
        if kind == ST_SD_LAYOUT:
            d["contiguous"] = bool(code & 1)
            d["exfat"] = bool(code & 2)
            d["legacy_seek"] = bool(code & 4)       # SET_SD_DIAG bit0 was in force at this open (A/B arm)
            d["no_same_index_skip"] = bool(code & 8)  # SET_SD_DIAG bit1 in force
            d["rows_skipped"] = bool(code & 16)       # the file has more panel rows than the controller sends (feature bit 17)
            d["sectors_per_cluster"] = arg
        if kind == ST_SD_SLOW_CTX:
            d["card_error_code"] = code
            d["irqstat_hi"] = arg          # USDHC IRQSTAT bits 16-31 at the driver's last error (sticky)
            d["driver_saw_error"] = code != 0
        if kind == ST_SD_READS:
            # code bits 0-6 = binary shift. Bit 7 = the LEGACY checkpoint encoding of the (never flashed)
            # f6c11d2 build; ring v2 is unchanged, so decode it rather than let it read as arg << 128.
            d["reads"] = arg << (code & 0x7F)
            d["checkpoint"] = bool(code & 0x80)
        if kind == ST_DIO_EDGE:
            # Record t_us is the time of the edge itself (captured in the pin interrupt).
            if code & 0x40:
                d["overflow"] = True
                d["overflow_episodes"] = arg
            else:
                d["port"] = code & 0x07
                d["level"] = 1 if code & 0x80 else 0
                d["edge_count"] = arg
        if kind == ST_PANEL_REPLY:
            # Rate-limited (src/PanelReply.h): the first reply since the last record that was not a match.
            cls = arg >> 12
            d["panel"] = code                       # 0-based
            d["reply_class"] = cls
            d["reply_class_name"] = PANEL_REPLY_CLASS_NAMES.get(cls, f"class{cls}")
            d["after_psram"] = bool(cls & 4)
            d["count"] = arg & 0x0FFF               # such replies since the last record, all panels; 4095 = that many or more
            d["count_saturated"] = (arg & 0x0FFF) == 0x0FFF
        if kind == ST_PANEL_REPLY_RAW:
            d["raw"] = bytes([code, arg & 0xFF, arg >> 8]).hex()   # first 3 bytes as received, not realigned
        if kind == ST_AIN_SAMPLE:
            # Logged analog input (src/AinSampler.h): mean of one log interval; t_us = start of the interval.
            d["channel"] = code & 0x03
            d["calibrated"] = bool(code & 0x80)
            d["clipped"] = bool(code & 0x40)
            d["mv"] = arg - 0x10000 if arg & 0x8000 else arg   # int16
        if kind == ST_LOOP_CONFIG:
            d["loop_input"] = code                                # 0 Analog In 1, 1 Analog In 1 - Analog In 2
            d["gain"] = arg - 0x10000 if arg & 0x8000 else arg    # int16, tenths of fps per volt
        if kind == ST_PANEL_TEMP:
            # Panel reply tail (src/PanelTail.h): one per panel each second by default (period set with 0xD5).
            d["panel"] = code                       # 0-based
            d["temp_c"] = arg / 10.0                # 0.0 = 0 C or below, 102.2 = that or above
        if kind == ST_PANEL_STATUS:
            d["panel"] = code
            d["flags"] = arg & 0x7F
            d["flags_seen"] = (arg >> 8) & 0x7F     # every flag seen since the panel's previous status record
            d["flag_names"] = [n for b, n in PANEL_STATUS_FLAG_NAMES.items() if arg & b]
            d["flags_seen_names"] = [n for b, n in PANEL_STATUS_FLAG_NAMES.items() if (arg >> 8) & b]
        if kind == ST_PANEL_ERROR:
            d["panel"] = code
            d["error_code"] = arg & 0xFF            # 0 = ERR, 1-99 = PE01-PE99, 100-127 = CE (clamped)
            d["lost_before"] = arg >> 8             # error events (any panel) dropped between the previous panel_error record and this one; 255 = that many or more
        if kind == ST_PWM_TIMEOUT:
            d["ports"] = [port for bit, port in ((1, 3), (2, 4)) if code & bit]   # Digital IO ports whose duty was dropped to 0
            d["timeout_s"] = arg
        if kind == ST_SD_READS_CKPT:
            d["reads"] = arg << code            # cumulative so far (lower bound if the run dies before sd_reads)
            d["checkpoint"] = True
        if kind == ST_TELEMETRY and code == 0xCE:
            d["sd_diag_flags"] = arg                 # timeline marker: SET_SD_DIAG arm switch
        elif kind == ST_TELEMETRY and code == 0xED:
            d["usb_dropped_bytes"] = arg             # USB serial input that was no frame (before the frames: its first byte)
        elif kind == ST_TELEMETRY:
            d["events"] = bool(code & SET_FLAG_EVENTS)
            d["synthetic"] = bool(code & SET_FLAG_SYNTHETIC)
            d["rate_hz"] = arg
        return d
    raise ValueError(f"unknown record type {rtype}")


def parse_records(buf: bytes) -> list[Record]:
    """Split a block's record bytes (after the 18-byte header) into Records.

    Strict: raises ValueError on a zero length, a record running past the end
    of the buffer (i.e. a split record — the firmware must never emit one), or
    a PAD (the firmware must never return one).
    """
    out: list[Record] = []
    i = 0
    while i < len(buf):
        rlen = buf[i]
        if rlen < RECORD_HEADER_LEN:
            raise ValueError(f"record at {i} has len {rlen} < {RECORD_HEADER_LEN} (PAD or corrupt)")
        if i + rlen > len(buf):
            raise ValueError(f"record at {i} (len {rlen}) runs past block end ({len(buf)}) — split record")
        raw = bytes(buf[i:i + rlen])
        rtype = raw[1]
        if rtype == REC_PAD:
            raise ValueError(f"PAD record returned at {i}")
        seq, t_us = struct.unpack_from("<II", raw, 2)
        out.append(Record(rtype, seq, t_us, raw, _decode_payload(rtype, raw[RECORD_HEADER_LEN:])))
        i += rlen
    return out


def parse_block(payload: bytes) -> tuple[BlockHeader, list[Record]]:
    hdr = parse_block_header(payload)
    recs = parse_records(payload[BLOCK_HEADER_LEN:])
    if len(recs) != hdr.n_records:
        raise ValueError(f"header says {hdr.n_records} records, decoded {len(recs)}")
    if recs and recs[0].seq != hdr.first_seq:
        raise ValueError(f"header first_seq={hdr.first_seq} but first record seq={recs[0].seq}")
    if not recs and hdr.first_seq != 0:
        raise ValueError(f"empty block but first_seq={hdr.first_seq}")
    return hdr, recs


class SeqTracker:
    """Tracks record sequence continuity across blocks and reboots."""

    def __init__(self):
        self.last_seq: int | None = None
        self.gaps: list[tuple[int, int]] = []   # (expected, got)
        self.records = 0
        self.by_type = {"cmd": 0, "frame": 0, "state": 0}

    def feed(self, recs: list[Record]) -> None:
        for r in recs:
            if self.last_seq is not None and r.seq != self.last_seq + 1:
                self.gaps.append((self.last_seq + 1, r.seq))
            self.last_seq = r.seq
            self.records += 1
            self.by_type[r.name] = self.by_type.get(r.name, 0) + 1
