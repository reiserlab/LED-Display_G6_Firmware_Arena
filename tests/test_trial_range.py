"""Per-trial brightness range tests: trial_params (0x08) param[11].

The byte is optional. 0 (or no byte) plays the range byte stored in the
pattern; 1 to 7 play range 0 to 6 for this trial; a larger value is refused
and nothing is sent to the panels.

  T1  range_omitted_defaults_to_stored : 11-param message accepted
  T2  explicit_zero_is_stored          : 12-param message with 0 accepted
  T3  range_trial_accepted             : every value 1-7 starts Modes 2 and 3
  T4  stored_pattern_unmodified        : 0x88 reports the STORED byte before,
                                         during, and after a range trial
  T5  set_pattern_id_clears_range      : 0x03 after a range trial plays the
                                         stored byte
  T6  bad_range_refused                : 8 and 255 are refused with status 1

Observing the range byte on the SPI bus needs a logic analyzer; these cover
the protocol layer and the SD-data invariant. All tests need --pat, and a
pattern whose stored range byte is 0 to 6 (an old file with a duty byte is
refused unless the trial names a range: tested in T7).

Run this file alone against a bench controller:
    pixi run pytest tests/test_trial_range.py --transport=serial --port <device> --pat <file>
"""

import struct
import time

import pytest

from .commands import (
    ALL_OFF_CMD,
    ALL_ON_CMD,
    SET_FRAME_POSITION_CMD,
    GET_PATTERN_INFO_CMD,
    PATTERN_INFO_FLAG_OLD_FILE,
    RANGE_MAX,
    SET_PATTERN_ID_CMD,
    TRIAL_PARAMS_CMD,
)

ERROR_HOLD_S = 1.0       # longer than the 750 ms error glyph hold


def _trial_params(transport, mode: int, pat_id: int, frame_rate_hz: int = 0,
                  init_pos: int = 0, gain: int = 0, duration_ticks: int = 0,
                  range_param: int | None = None):
    """Send trial_params in post-relayout wire order: mode, pattern_id,
    frame_rate, init_pos, gain (int16), duration (uint16 ticks), and an
    optional trailing range byte (param[11]; omitted or 0 means the stored byte)."""
    params = (bytes([mode]) + struct.pack("<H", pat_id)
              + struct.pack("<h", frame_rate_hz) + struct.pack("<H", init_pos)
              + struct.pack("<h", gain) + struct.pack("<H", duration_ticks))
    if range_param is not None:
        params += bytes([range_param])
    return transport.command(TRIAL_PARAMS_CMD, params)


def _get_pattern_range(transport, pat_id: int):
    """(stored frame-0 range byte, flags) from GET_PATTERN_INFO (0x88)."""
    st, _, payload, _ = transport.command(GET_PATTERN_INFO_CMD,
                                          struct.pack("<H", pat_id))
    assert st == 0, f"GET_PATTERN_INFO failed: status={st}"
    fields = struct.unpack("<HBBBBBIBB", bytes(payload))
    return fields[-2], fields[-1]


@pytest.fixture(autouse=True)
def all_off_after(transport):
    """Park the arena dark after each test (the error glyph hold included)."""
    yield
    time.sleep(ERROR_HOLD_S)
    transport.command(ALL_OFF_CMD)


@pytest.fixture
def new_pat(transport, pat):
    """The --pat pattern, when its stored range byte is valid (0 to 6)."""
    stored, flags = _get_pattern_range(transport, pat)
    if flags & PATTERN_INFO_FLAG_OLD_FILE:
        pytest.skip(f"--pat is an old file (stored byte {stored}): it plays only with a per-trial range")
    return pat


def test_range_omitted_defaults_to_stored(transport, new_pat):
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=new_pat)
    assert st == 0, f"11-param trial_params (no range byte) rejected: status={st}"


def test_explicit_zero_is_stored(transport, new_pat):
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=new_pat, range_param=0)
    assert st == 0, f"trial_params with range byte 0 rejected: status={st}"


@pytest.mark.parametrize("range_param", range(1, RANGE_MAX + 2))
def test_range_trial_accepted(transport, pat, range_param):
    """Each of 1-7 (range 0-6) starts show-frame and open-loop, old file or not."""
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=pat, range_param=range_param)
    assert st == 0, f"mode 3 range trial rejected: status={st}"
    st, _, _, _ = _trial_params(transport, mode=2, pat_id=pat,
                                frame_rate_hz=2, range_param=range_param)
    assert st == 0, f"mode 2 range trial rejected: status={st}"


def test_stored_pattern_unmodified(transport, pat):
    """0x88 must report the STORED byte before, during, and after a range trial."""
    transport.command(ALL_OFF_CMD)
    stored = _get_pattern_range(transport, pat)

    override = 3 if stored[0] != 2 else 4      # range 2, or range 3
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=pat, range_param=override)
    assert st == 0, f"range trial failed to start: status={st}"
    assert _get_pattern_range(transport, pat) == stored, (
        "stored range byte changed while a range trial was displaying")

    transport.command(ALL_OFF_CMD)
    assert _get_pattern_range(transport, pat) == stored, (
        "stored range byte changed after the range trial ended")


def test_set_pattern_id_clears_range(transport, new_pat):
    """0x03 carries no range field, so an earlier trial's range must not leak into it."""
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=new_pat, range_param=4)
    assert st == 0
    st, _, payload, _ = transport.command(SET_PATTERN_ID_CMD,
                                          struct.pack("<H", new_pat))
    assert st == 0, f"SET_PATTERN_ID after a range trial rejected: status={st}"
    assert struct.unpack("<H", bytes(payload[:2]))[0] == new_pat


@pytest.mark.parametrize("range_param", [RANGE_MAX + 2, 64, 255])
def test_bad_range_refused(transport, pat, range_param):
    """A byte above 7 is refused: status 1, and no trial starts."""
    transport.command(ALL_OFF_CMD)
    st, echo, _, _ = _trial_params(transport, mode=3, pat_id=pat, range_param=range_param)
    assert (st, echo) == (1, TRIAL_PARAMS_CMD)


def test_old_file_needs_a_trial_range(transport, pat):
    """A pattern whose stored byte is above 6 plays only when the trial names a range."""
    stored, flags = _get_pattern_range(transport, pat)
    if not flags & PATTERN_INFO_FLAG_OLD_FILE:
        pytest.skip("--pat stores a valid range byte; pass an old (duty) pattern to run this test")
    assert stored > RANGE_MAX
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=pat)
    assert st == 1, "an old file must be refused when the trial names no range"
    time.sleep(ERROR_HOLD_S)
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=pat, range_param=1)
    assert st == 0, "an old file must play when the trial names a range"
    # 0x03 carries no range, so it must fall back to the stored byte and be
    # refused: a range that leaked from the trial above would let it play.
    st, _, _, _ = transport.command(SET_PATTERN_ID_CMD, struct.pack("<H", pat))
    assert st == 1, "the trial's range leaked into SET_PATTERN_ID"


def test_range_ends_when_another_display_replaces_the_trial(transport, pat):
    """The per-trial range belongs to the trial. All-on replaces the trial; a frame of the still
    open pattern shown afterwards (0x70) gets the pattern's stored byte, and for an old file that
    is a duty: refused. Before 2026-12-30 the replaced trial's range stayed in force."""
    stored, flags = _get_pattern_range(transport, pat)
    if not flags & PATTERN_INFO_FLAG_OLD_FILE:
        pytest.skip("--pat stores a valid range byte; pass an old (duty) pattern to run this test")
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=pat, range_param=RANGE_MAX)
    assert st == 0, "an old file must play when the trial names a range"
    st, _, _, _ = transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", 0))
    assert st == 0, "0x70 inside the trial uses the trial's range"
    st, _, _, _ = transport.command(ALL_ON_CMD, bytes([RANGE_MAX]))
    assert st == 0
    st, _, text, _ = transport.command(SET_FRAME_POSITION_CMD, struct.pack("<H", 0))
    assert st == 1, "the replaced trial's range was still in force for a later 0x70"
    assert b"no pattern" not in bytes(text), "the pattern was closed: that is another reason for the refusal"
    # the pattern is still open, and it still plays when a trial names a range again
    time.sleep(ERROR_HOLD_S)
    st, _, _, _ = _trial_params(transport, mode=3, pat_id=pat, range_param=RANGE_MAX)
    assert st == 0
