"""Records of the operating-mode, metronome and 1 ms sample commands.

Firmware side: src/OperatingMode.h, src/Metronome.h, src/SpreadSchedule.h and
CommandProcessor (operatingModeReply, metronomeReply, handleGetAnalogSamples).
The byte layouts are the wire contract of stage 1 (feature bit 15).

Pure Python, no hardware: tests/test_metronome_codec.py checks these parsers
offline (tests/test_modes_metronome.py needs a controller), and the bench
scripts use them.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

# Operating modes (0x1D / 0x1E).
# Two modes (decision of 2026-12-21). The brightness range 0 to 6 is the one way
# to dim; Persistent and Gated are reached only with 0x1B and read back custom.
MODE_STANDARD = 0
MODE_TWO_PHOTON = 1
MODE_CUSTOM = 0xFF          # read-back only
# Board id (0x1E byte 15): the board the firmware was built for, not read
# from the hardware. src/constants.h board_id_*.
BOARD_NAMES = {1: "arena_10-10 v1.1.7", 2: "arena_10-10 v2", 3: "arena_10-14", 4: "arena_12-18", 5: "G6_2x10"}
MODE_NAMES = {MODE_STANDARD: "Standard", MODE_TWO_PHOTON: "2P imaging", MODE_CUSTOM: "custom"}
# The metronome rate: one build constant of the firmware (src/constants.h metronome_hz).
METRONOME_HZ = 8000
# (panel display mode, refresh rate, dark on error) of each row: OpMode::table.
MODE_TABLE = {
    MODE_STANDARD: (0, 400, False),
    MODE_TWO_PHOTON: (2, 400, True),
}

OPERATING_MODE_BYTES = 16
# Record version 2 = the two-mode table. Version 1 (never flashed on a controller) had four
# modes, with 1 = Dim and 3 = 2P imaging: its records are refused, not renamed.
OPERATING_MODE_VERSION = 2
METRONOME_BYTES = 52
SAMPLES_HEADER_BYTES = 11
SAMPLE_BYTES = 7
SAMPLES_MAX = 26
SAMPLES_LATEST = 0xFFFFFFFF

# Sample flags.
SAMPLE_HELD_1 = 0x01
SAMPLE_HELD_2 = 0x02
SAMPLE_HELD_SUPPLY = 0x04
SAMPLE_CLIP_1 = 0x08
SAMPLE_CLIP_2 = 0x10


def slot_tick(k: int, ticks_per_frame: int, pairs: int) -> int:
    """Tick, counted from a frame's first slot, at which pair k is due (Spread::slot_tick)."""
    return 0 if pairs == 0 else (k * ticks_per_frame) // pairs


SLOW_PERIOD = 7            # every seventh metronome tick is a slow slot (MsAvg::kSlowPeriod)


def slot_tick_no(sample_no: int, slot: int, slots: int = 8) -> int:
    """Metronome tick (counted from the tick sample 0's millisecond started with) of conversion
    slot `slot` of 1 ms sample `sample_no`. Slot 0 is the last tick of the millisecond before."""
    return slots * sample_no + slot - 1


def slow_slots(sample_no: int, slots: int = 8) -> list[int]:
    """The slow slots of 1 ms sample `sample_no` (MsAvg::is_slow_slot): the conversion slots in
    which the supply current is converted and both analog inputs rest. One, or two (0 and 7) in
    one sample of seven."""
    return [s for s in range(slots) if slot_tick_no(sample_no, s, slots) % SLOW_PERIOD == 0]


def rate_valid(metronome_hz: int, refresh_hz: int, pairs: int) -> bool:
    """A refresh rate the metronome can produce for `pairs` panel pairs (Spread::rate_valid)."""
    return (refresh_hz != 0 and metronome_hz % refresh_hz == 0
            and pairs <= metronome_hz // refresh_hz <= 0xFFFF)


@dataclass
class OperatingMode:
    version: int
    mode: int               # 0 or 1, or MODE_CUSTOM
    selected: int           # the mode last selected
    panel_disp_mode: int
    refresh_hz: int
    tick_source: int
    display_running: bool
    dark_on_error: bool
    metronome_hz: int
    ticks_per_frame: int
    pairs: int
    all_on_range: int
    range_max: int
    board_id: int           # the board this build is for (BOARD_NAMES); 0 = not reported

    @property
    def name(self) -> str:
        return MODE_NAMES.get(self.mode, f"mode {self.mode}")

    @property
    def board(self) -> str:
        if self.board_id == 0:
            return "board not reported"
        return BOARD_NAMES.get(self.board_id, f"board {self.board_id}")


def parse_operating_mode(payload) -> OperatingMode:
    p = bytes(payload)
    if len(p) != OPERATING_MODE_BYTES:
        raise ValueError(f"operating mode record: {len(p)} bytes, expected {OPERATING_MODE_BYTES}")
    ver, mode, sel, disp, refresh, tick, flags, hz, tpf, pairs, all_on, rmax, board = struct.unpack("<BBBBHBBHHBBBB", p)
    if ver != OPERATING_MODE_VERSION:
        raise ValueError(f"operating mode record version {ver}, expected {OPERATING_MODE_VERSION}"
                         + (" (version 1 is the four-mode table: mode 1 was Dim)" if ver == 1 else ""))
    return OperatingMode(ver, mode, sel, disp, refresh, tick, bool(flags & 1), bool(flags & 2), hz, tpf, pairs,
                         all_on, rmax, board)


def mode_row_mismatch(m: OperatingMode, mode: int) -> list[str]:
    """What in record `m` is not the row of `mode` in MODE_TABLE; empty when the controller is in
    that mode. Check this before lighting the arena and again after a run: 0x1B and 0x16 from any
    other tool change the row while the display runs."""
    if mode not in MODE_TABLE:
        return [f"mode {mode} is not in the table"]
    disp, refresh, dark = MODE_TABLE[mode]
    out = []
    if m.selected != mode:
        out.append(f"selected mode {m.selected}, wanted {mode}")
    if m.mode != mode:
        out.append(f"mode reads {m.name}, wanted {MODE_NAMES[mode]}")
    if m.panel_disp_mode != disp:
        out.append(f"panel display mode {m.panel_disp_mode}, wanted {disp}")
    if m.refresh_hz != refresh:
        out.append(f"refresh {m.refresh_hz} /s, wanted {refresh}")
    if m.dark_on_error != dark:
        out.append(f"dark on error {m.dark_on_error}, wanted {dark}")
    if m.tick_source != 0:
        out.append(f"tick source {m.tick_source}, wanted 0")
    return out


@dataclass
class MetronomeCounters:
    version: int
    sending: bool           # frames are being sent
    supply_sampled: bool
    analog_paused: bool
    metronome_hz: int
    ticks_per_frame: int
    pairs: int
    ticks_lost: int         # ticks the timer made and the interrupt never served (0 to 255, 255 = or more)
    ticks: int
    frames: int
    late_slots: int
    skipped_slots: int
    skipped_frames: int
    conversions: int
    conv_skipped: int
    conv_missed: int
    samples: int
    samples_held: int
    isr_max_us: int
    last_frame_us: int


def parse_metronome(payload) -> MetronomeCounters:
    p = bytes(payload)
    if len(p) != METRONOME_BYTES:
        raise ValueError(f"metronome record: {len(p)} bytes, expected {METRONOME_BYTES}")
    ver, flags, hz, tpf, pairs, lost = struct.unpack_from("<BBHHBB", p, 0)
    if ver != 1:
        raise ValueError(f"metronome record version {ver}")
    u32 = struct.unpack_from("<10I", p, 8)
    isr_max, last_frame = struct.unpack_from("<HH", p, 48)
    return MetronomeCounters(ver, bool(flags & 1), bool(flags & 2), bool(flags & 4), hz, tpf, pairs, lost,
                             *u32, isr_max, last_frame)


@dataclass
class AnalogSample:
    ai1_mv: int
    ai2_mv: int
    supply_ma: int
    flags: int


@dataclass
class AnalogSamples:
    version: int
    ai1_calibrated: bool
    ai2_calibrated: bool
    supply_present: bool
    next: int               # number the next stored sample gets
    first: int              # number of the first sample in this reply
    samples: list


def build_get_analog_samples(first: int = SAMPLES_LATEST, count: int = SAMPLES_MAX) -> bytes:
    """Argument bytes of [06 97 first u32 max u8]."""
    if not 0 <= first <= 0xFFFFFFFF or not 0 <= count <= 255:
        raise ValueError("first is a u32, count a u8")
    return struct.pack("<IB", first, count)


def parse_analog_samples(payload) -> AnalogSamples:
    p = bytes(payload)
    if len(p) < SAMPLES_HEADER_BYTES:
        raise ValueError(f"analog samples reply: {len(p)} bytes, shorter than the header")
    ver, flags, nxt, first, count = struct.unpack_from("<BBIIB", p, 0)
    if ver != 1:
        raise ValueError(f"analog samples reply version {ver}")
    if count > SAMPLES_MAX or len(p) != SAMPLES_HEADER_BYTES + count * SAMPLE_BYTES:
        raise ValueError(f"analog samples reply: count {count} does not match {len(p)} bytes")
    samples = [AnalogSample(*struct.unpack_from("<hhHB", p, SAMPLES_HEADER_BYTES + i * SAMPLE_BYTES))
               for i in range(count)]
    return AnalogSamples(ver, bool(flags & 1), bool(flags & 2), bool(flags & 4), nxt, first, samples)


def summarize_samples(samples) -> dict:
    """Noise figures of a run of 1 ms samples (a list of AnalogSample), for the bench scripts.

    Per analog input: mean, standard deviation and peak-to-peak in mV over the samples that were
    measured (not held), and the fractions held and clipped. Supply current: mean and SD in mA.
    """
    out = {"n": len(samples)}
    for name, value, held, clip in (("ai1", lambda s: s.ai1_mv, SAMPLE_HELD_1, SAMPLE_CLIP_1),
                                    ("ai2", lambda s: s.ai2_mv, SAMPLE_HELD_2, SAMPLE_CLIP_2)):
        vals = [value(s) for s in samples if not s.flags & held]
        out[name] = _stats(vals)
        out[name]["held"] = (len(samples) - len(vals)) / len(samples) if samples else 0.0
        out[name]["clipped"] = sum(1 for s in samples if s.flags & clip) / len(samples) if samples else 0.0
    vals = [s.supply_ma for s in samples if not s.flags & SAMPLE_HELD_SUPPLY]
    out["supply"] = _stats(vals)
    out["supply"]["held"] = (len(samples) - len(vals)) / len(samples) if samples else 0.0
    return out


def _stats(vals) -> dict:
    if not vals:
        return {"n": 0, "mean": float("nan"), "sd": float("nan"), "pp": float("nan")}
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / len(vals)
    return {"n": len(vals), "mean": mean, "sd": var ** 0.5, "pp": max(vals) - min(vals)}
