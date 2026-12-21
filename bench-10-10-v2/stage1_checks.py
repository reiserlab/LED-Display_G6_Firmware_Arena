"""Bench request section 6 (parts 1, 2 and 4) without an instrument: range refusals, Stop turns
the outputs off, 2P imaging goes dark on an error. It checks statuses and the controller's own
read-backs; the light and the voltages on the BNCs still need a person or an instrument.

    pixi run python -u bench-10-10-v2/stage1_checks.py <device> [--outputs]

Parts 1 and 4 show all-on at range 6, one streamed frame (range 6, gray level 1) and the error
glyph (Standard). Part 2 runs only with `--outputs`: it sets Analog Out to 2.5 V, makes Digital
IO 1 a programmable output and drives it high, and makes Digital IO 3 and 4 outputs with PWM on
port 3 (duty only: the PWM period stays as found). **Give `--outputs` only when nothing drives the Digital IO 1, 3 and 4 BNCs from
outside** (ports 3 and 4 share one direction line). The role of port 1 and the mode of ports
3/4 are put back, each step by itself, and the result is read back; Analog Out is left at 0 V
(Stop). The script reads the telemetry ring empty and needs the telemetry event records on (the
controller's state after boot).
It ends with Stop and the operating mode as found (bench_session.py).
Writes bench-10-10-v2/logs/stage1_checks_<time>.txt. Exit status: 0 pass, 1 a check failed,
2 aborted.
"""
import argparse
import struct
import sys
import time

from bench_session import BenchError, Session

sys.path.insert(0, ".")
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (ALL_OFF_CMD, ALL_ON_CMD, DISPLAY_PSRAM_INDEX_CMD, FEATURE_DIO34_PWM,  # noqa: E402
                            GET_AO_VOLTAGE_CMD, GET_DIGITAL_OUT_CMD, GET_DIO34_CMD, GET_DIO34_PWM_CMD,
                            GET_DIO_ROLE_CMD, RANGE_MAX, SET_AO_VOLTAGE_CMD, SET_DIGITAL_OUT_CMD, SET_DIO34_CMD,
                            SET_DIO34_PWM_CMD, SET_DIO_ROLE_CMD, STOP_DISPLAY_CMD, STREAM_FRAME_CMD,
                            TRIAL_PARAMS_CMD)
from tests.telemetry_codec import ST_ERROR_GLYPH  # noqa: E402
from tests.test_stream_trigger import GS16_BLOCK_BYTES, PANEL_CMD_GS16_ONESHOT, build_block, make_grid, pack_gray_16  # noqa: E402
from tests.transport import parse_response  # noqa: E402

STATE = {0: "ALL_OFF", 1: "ALL_ON", 2: "STREAMING_FRAME", 3: "OPEN_LOOP", 7: "ERROR_DISPLAY"}
MISSING_PATTERN = 0xFFF0
AO_STEP_MV = 2          # the DAC has 12 bits over 5 V: 2500 mV reads back as 2499
ROLE_TRIGGER_IN, ROLE_OUT_PROGRAMMABLE = 1, 2


def state_name(s):
    st = s.health().state
    return st, STATE.get(st, str(st))


def stream(s, ranges):
    """One streamed frame, gray level 1 on every pixel; `ranges` = the range byte of each panel's block."""
    grid = make_grid("all_on", level=1)
    frame = bytes([ord("F"), ord("R"), 0, 0])
    for r in ranges:
        block = build_block(PANEL_CMD_GS16_ONESHOT, pack_gray_16(grid, r))
        assert len(block) == GS16_BLOCK_BYTES
        frame += block
    n = len(frame)
    s.t._send(bytes([STREAM_FRAME_CMD, n & 0xFF, n >> 8]) + frame)
    st, echo, p, _ = parse_response(s.t._recv_raw(timeout=4.0))
    if echo != STREAM_FRAME_CMD:
        raise BenchError(f"stream frame: got the reply to 0x{echo:02X}")
    return st, bytes(p)


def glyph_records(recs):
    return [(r.fields["code"], r.fields["arg"]) for r in recs if r.fields.get("kind") == ST_ERROR_GLYPH]


def part1(s):
    s.say("6.1 Range refusals (Standard)")
    st, p = s.ask(ALL_ON_CMD, bytes([RANGE_MAX]))
    code, name = state_name(s)
    s.check("all-on at range 6 accepted", st == 0 and code == 1, f"status {st}, arena state {name}")
    st, p = s.ask(ALL_ON_CMD, bytes([RANGE_MAX + 1]))
    code, name = state_name(s)
    m = s.mode()
    s.check("[02 FF 07] refused, all-on stays at range 6", st == 1 and code == 1 and m.all_on_range == RANGE_MAX,
            f"status {st} {p!r}, arena state {name}, all-on range {m.all_on_range}")
    s.stop()

    st, p = stream(s, [RANGE_MAX] * s.panels)
    code, name = state_name(s)
    s.check("stream frame at range 6 accepted", st == 0 and code == 2, f"status {st} {p!r}, arena state {name}")
    sent_before = s.health().frames_sent
    st, p = stream(s, [RANGE_MAX] * (s.panels - 1) + [RANGE_MAX + 1])
    code, name = state_name(s)
    time.sleep(0.2)
    sent = s.health().frames_sent - sent_before
    s.check("stream frame with one block at range 7 refused, the frame before is still being sent",
            st == 1 and code == 2 and sent > 0,
            f"status {st} {p!r}, arena state {name}, {sent} frames sent in the 0.2 s after the refusal "
            "(which pixels they hold is not checked here)")
    s.stop()

    s.discard_telemetry()
    st, p = s.ask(DISPLAY_PSRAM_INDEX_CMD, struct.pack("<HB", 0, RANGE_MAX + 1))
    code, name = state_name(s)
    g = glyph_records(s.drain()[0])
    s.check("0x3A with range 7 refused with glyph 3", st == 1 and code == 7 and g == [(3, 0)],
            f"status {st} {p!r}, arena state {name}, glyph records (code, arg) {g}")
    time.sleep(1.0)
    s.stop()


def outputs(s, have34):
    ao = s.cmd(GET_AO_VOLTAGE_CMD)
    do = s.cmd(GET_DIGITAL_OUT_CMD)
    role = s.cmd(GET_DIO_ROLE_CMD)
    out = {"ao_mv": struct.unpack_from("<H", ao)[0], "do1": do[0], "role1": role[0], "level1": role[1],
           "role": role.hex(), "pwm_running": False, "mode34": None, "edges34": None, "level3": None,
           "pwm_period_us": None}
    if have34:
        d34 = s.cmd(GET_DIO34_CMD)
        pwm = s.cmd(GET_DIO34_PWM_CMD)
        out.update({"mode34": d34[1], "edges34": d34[2], "level3": d34[3], "pwm_running": bool(pwm[1] & 4),
                    "pwm_period_us": struct.unpack_from("<I", pwm, 6)[0], "dio34": d34.hex(), "pwm": pwm.hex()})
    return out


def part2(s):
    s.say("6.2 Stop turns the outputs off; 0x00 leaves them (--outputs)")
    have34 = s.has(FEATURE_DIO34_PWM) and bool(s.cmd(GET_DIO34_CMD)[0] & 1)
    found = outputs(s, have34)       # every read-back is checked (a refused read aborts) before a pin is driven
    s.say(f"       as found: {found}")
    if found["role1"] == ROLE_TRIGGER_IN or (have34 and found["mode34"] == 0 and found["edges34"] != 0):
        s.fail(f"ports not free for the Stop check: Digital IO 1 role {found['role1']} (1 = trigger input), "
               f"Digital IO 3/4 mode {found['mode34']} edges {found['edges34']}: nothing was changed")
        return
    try:
        s.cmd(SET_AO_VOLTAGE_CMD, struct.pack("<H", 2500))
        s.cmd(SET_DIO_ROLE_CMD, bytes([1, ROLE_OUT_PROGRAMMABLE]))
        s.cmd(SET_DIGITAL_OUT_CMD, bytes([1, 1]))
        if have34:
            s.cmd(SET_DIO34_CMD, bytes([1, 0]))
            s.cmd(SET_DIO34_PWM_CMD, bytes([3]) + struct.pack("<H", 500))    # duty only: the period stays as found
        on = outputs(s, have34)
        s.say(f"       set: {on}")
        s.check("read-backs show the outputs on",
                abs(on["ao_mv"] - 2500) <= AO_STEP_MV and on["do1"] == 1 and on["level1"] == 1 and (on["pwm_running"] or not have34),
                f"Analog Out {on['ao_mv']} mV, Digital IO 1 {on['do1']} (pin level {on['level1']}), PWM timer running {on['pwm_running']}"
                + ("" if have34 else " (no Digital IO 3/4 PWM on this controller: not checked)"))
        st, p = s.ask(ALL_OFF_CMD)
        a0 = outputs(s, have34)
        s.check("0x00 leaves the outputs", st == 0 and a0["ao_mv"] == on["ao_mv"] and a0["do1"] == 1
                and a0["pwm_running"] == on["pwm_running"],
                f"Analog Out {a0['ao_mv']} mV, Digital IO 1 {a0['do1']}, PWM timer running {a0['pwm_running']}")
        st, p = s.ask(STOP_DISPLAY_CMD)
        off = outputs(s, have34)
        s.say(f"       after Stop: {off}")
        s.check("Stop: Analog Out 0 V, Digital IO 1 low, PWM off, Digital IO 3 low",
                st == 0 and off["ao_mv"] == 0 and off["do1"] == 0 and off["level1"] == 0 and not off["pwm_running"]
                and (off["level3"] == 0 or not have34),
                f"status {st} {p!r}, Analog Out {off['ao_mv']} mV, Digital IO 1 {off['do1']} (pin level {off['level1']}), "
                f"PWM timer running {off['pwm_running']}, Digital IO 3 level {off['level3']}")
    finally:
        # Each step by itself: one that fails must not keep the next from being sent.
        steps = [("Stop", STOP_DISPLAY_CMD, b""), ("the role of Digital IO 1", SET_DIO_ROLE_CMD, bytes([1, found["role1"]]))]
        if have34:
            steps.append(("the mode of Digital IO 3/4", SET_DIO34_CMD, bytes([found["mode34"], found["edges34"]])))
        for what, op, args in steps:
            try:
                st, p = s.ask(op, args)
                if st != 0:
                    s.fail(f"put back: {what} refused (status {st}): {p[:60]!r}")
            except Exception as e:  # noqa: BLE001 - reported; the other steps are still sent
                s.fail(f"put back: {what}: {e!r}")
        back = outputs(s, have34)
        s.say(f"       put back: {back}")
        keys = ("role1", "mode34", "edges34", "pwm_period_us")
        s.check("Digital IO 1 role, Digital IO 3/4 mode and PWM period as found; Analog Out 0 V, Digital IO 1 low, PWM off",
                all(back[k] == found[k] for k in keys) and back["ao_mv"] == 0 and back["do1"] == 0 and not back["pwm_running"],
                ", ".join(f"{k} {back[k]} (found {found[k]})" for k in keys)
                + f", Analog Out {back['ao_mv']} mV, Digital IO 1 {back['do1']}, PWM timer running {back['pwm_running']}")


def part4(s):
    s.say("6.4 An error in 2P imaging leaves the arena dark; in Standard it shows the glyph")
    for m_id, name, dark in ((mc.MODE_STANDARD, "Standard", False), (mc.MODE_TWO_PHOTON, "2P imaging", True)):
        s.stop()
        s.select(m_id)
        s.discard_telemetry()
        st, p = s.ask(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", MISSING_PATTERN, 100, 0, 0, 0))
        code, sname = state_name(s)
        g = glyph_records(s.drain()[0])
        s.check(f"{name}: trial with a pattern that does not exist",
                st == 1 and b"load failed" in p and code == (0 if dark else 7) and len(g) == 1 and g[0][1] == (1 if dark else 0),
                f"status {st} {p!r}, arena state {sname}, glyph records (code, arg) {g}")
        time.sleep(1.0)
    s.stop()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("--outputs", action="store_true",
                    help="also run part 2: drives the Digital IO 1, 3 and 4 BNCs (nothing may drive them from outside)")
    a = ap.parse_args()
    with Session(a.port, "stage 1 checks", "stage1_checks") as s:
        s.preflight()
        s.stop()
        s.select(mc.MODE_STANDARD)      # the glyph of part 1 needs a mode that shows it
        part1(s)
        if a.outputs:
            part2(s)
        else:
            s.say("6.2 not run (no --outputs)")
        part4(s)
        s.finished()
    sys.exit(s.exit_code)


if __name__ == "__main__":
    main()
