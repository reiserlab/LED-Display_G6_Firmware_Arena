"""Panel diagnostics record (GET_PANEL_DIAG 0xD6): the controller returns
[panel status, 20 payload bytes] from one panel. The payload layout belongs to
the panel firmware (format 1); the controller does not interpret it."""

import struct
from dataclasses import dataclass

REPLY_LEN = 21                 # panel status + payload
PAYLOAD_FMT = "<BhhHIHHHBH"    # 20 bytes
NO_SAMPLE = -32768             # temperature fields before the first sample
FORMAT = 1


@dataclass
class PanelDiag:
    status: int                  # panel status byte, 0 = OK
    format: int
    temp_avg_c: float | None     # average, degrees C (0.1 C steps); None before the first sample
    temp_last_c: float | None
    samples: int
    msg_count: int
    queue_drops: int
    errors_shown: int
    frames_skipped: int
    sample_us_max: int
    scan_faults: int


def _temp(raw: int) -> float | None:
    return None if raw == NO_SAMPLE else raw / 10.0


def parse_diag(payload: bytes) -> PanelDiag:
    payload = bytes(payload)
    if len(payload) != REPLY_LEN:
        raise ValueError(f"panel diagnostics reply is {len(payload)} B, expected {REPLY_LEN}")
    fmt, avg, last, samples, msgs, drops, errors, skipped, us_max, faults = struct.unpack(PAYLOAD_FMT, payload[1:])
    if fmt != FORMAT:
        raise ValueError(f"panel diagnostics format {fmt}, this codec reads {FORMAT}")
    return PanelDiag(payload[0], fmt, _temp(avg), _temp(last), samples, msgs, drops, errors, skipped, us_max, faults)
