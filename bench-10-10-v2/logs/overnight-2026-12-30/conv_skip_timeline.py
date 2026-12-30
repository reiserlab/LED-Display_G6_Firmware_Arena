"""When, and behind what, is an analog conversion skipped? Needs the CONV_PROBE build
(conv-probe.patch, a temporary probe that is not in any commit).

Plays one timed open-loop trial (pattern, 400 frames/s) or lights all panels (--allon, range 4),
with host traffic as chosen, and reads the probe's STATE records:

  251  one skipped conversion, or a pair that ended 96 us or more after its tick (reason 4, not skipped):
       code = reason, arg = the pair's end, us after the tick was due
       reason 0 a blocking transfer has the bus, 1 a pair longer than a tick,
              2 the pair ended with less than the budget (26 us) left, 3 it ended after the next tick was due
  252  how late that tick's interrupt started (us); code = the main-loop step that was running
  253  the last four interrupts before it (code = position << 4 | id): start, us after the tick BEFORE was due
  254  their length (us; 65535 = still running)
  250 / 249 / 248  every 5 s: histogram of pair ends (70 + code us), of tick starts (code us late), reason counts

Host traffic: --poll samples (0x97), health (0xCA) or position (0x72), each forty times a second, or none;
the telemetry ring is read every --drain seconds either way (that is traffic too).
Limits of the probe: its event list holds 32 events and drops the rest (they are still counted
by reason); the histograms are cleared every 5 s, not with the metronome counters, so their
sums are not those of `0x95`; an SD interrupt that comes inside another interrupt gets a wrong
end time; with --ao an error before the end leaves Analog Out in frame-number mode.
Opens the serial port; ends with Stop.

    pixi run python -u bench-10-10-v2/logs/overnight-2026-12-30/conv_skip_timeline.py <port> --pattern 21 [--seconds 60]
"""
import argparse
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
from bench_session import Session  # noqa: E402
from tests import metronome_codec as mc  # noqa: E402
from tests.commands import (ALL_ON_CMD, GET_ANALOG_SAMPLES_CMD, GET_FRAME_POSITION_CMD, GET_HEALTH_CMD, GET_METRONOME_CMD,  # noqa: E402
                            SET_AO_MODE_CMD, SET_METRONOME_CMD, SET_TELEMETRY_CMD, TRIAL_PARAMS_CMD)
from tests.telemetry_codec import REC_CMD, REC_STATE, SET_FLAG_EVENTS, build_set_telemetry  # noqa: E402

WHERE = ["?", "USB receive", "command", "display service", "analog-in service", "power input service", "DIO service", "panel reply service",
         "telemetry service", "download", "upload", "archive", "I2C bridge", "late boot blank", "LED scan", "inventory", "identity", "reply flush"]
ISR = {0: "none", 2: "DMA", 4: "USB", 5: "SD", 7: "tick"}
REASON = {0: "blocking transfer", 1: "pair longer than a tick", 2: "under budget", 3: "past the tick",
          4: "late pair end, conversion started"}

p = argparse.ArgumentParser()
p.add_argument("port")
p.add_argument("--seconds", type=float, default=60.0)
p.add_argument("--pattern", type=int)
p.add_argument("--allon", action="store_true")
p.add_argument("--poll", choices=["samples", "health", "position", "none"], default="samples")
p.add_argument("--drain", type=float, default=0.25)
p.add_argument("--ao", action="store_true", help="Analog Out follows the frame number (one DAC write a frame)")
a = p.parse_args()

with Session(a.port, "conversion skip timeline", "conv_skip_timeline") as s:
    s.preflight()
    s.stop()
    s.select(mc.MODE_STANDARD)
    s.cmd(SET_TELEMETRY_CMD, build_set_telemetry(SET_FLAG_EVENTS, 0))
    ack, hdr0 = s.discard_telemetry()
    if a.ao:
        s.cmd(SET_AO_MODE_CMD, bytes([1]))
        s.say("Analog Out: frame number")
    s.cmd(SET_METRONOME_CMD, bytes([1]))
    if a.allon:
        s.cmd(ALL_ON_CMD, bytes([4]))
        s.say(f"all panels on, range 4, {a.seconds:.0f} s; poll {a.poll}, ring read every {a.drain} s")
    else:
        pat, info, name = s.find_pattern(a.pattern)
        s.say(f"pattern {pat} {name}, 400 frames/s, {a.seconds:.0f} s; poll {a.poll}, ring read every {a.drain} s")
        s.cmd(TRIAL_PARAMS_CMD, bytes([2]) + struct.pack("<HhHhH", pat, 400, 0, 0, int(a.seconds * 100)), timeout=10.0)
    nxt = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(count=1))).next
    recs, t0, t_drain = [], time.perf_counter(), time.perf_counter()
    while time.perf_counter() - t0 < a.seconds:
        if a.poll == "samples":
            nxt = mc.parse_analog_samples(s.cmd(GET_ANALOG_SAMPLES_CMD, mc.build_get_analog_samples(first=nxt))).next
        elif a.poll == "health":
            s.cmd(GET_HEALTH_CMD)
        elif a.poll == "position":
            s.cmd(GET_FRAME_POSITION_CMD)
        if time.perf_counter() - t_drain > a.drain:
            t_drain = time.perf_counter()
            r, ack, hdr = s.drain(ack)
            recs += [x for x in r if x.type in (REC_STATE, REC_CMD)]
        time.sleep(0.02)
    time.sleep(5.2)                       # the last histogram
    r, ack, hdr = s.drain(ack)
    recs += [x for x in r if x.type in (REC_STATE, REC_CMD)]
    c = mc.parse_metronome(s.cmd(GET_METRONOME_CMD))
    s.stop()
    if a.ao:
        s.cmd(SET_AO_MODE_CMD, bytes([0]))
    if hdr.dropped != hdr0.dropped:
        s.fail(f"the telemetry ring dropped {hdr.dropped - hdr0.dropped} records")
    if not any(x.type == REC_STATE and x.fields["kind"] == 250 for x in recs):
        s.fail("no histogram record: this is not the CONV_PROBE build")

    st = [x for x in recs if x.type == REC_STATE]
    cmds = [(x.t_us, x.fields["cmd"]) for x in recs if x.type == REC_CMD]
    done, late, reasons, conv = {}, {}, {}, {}
    for x in st:
        k, code, arg = x.fields["kind"], x.fields["code"], x.fields["arg"]
        if k == 250:
            done[70 + code] = done.get(70 + code, 0) + arg
        elif k == 249:
            late[code] = late.get(code, 0) + arg
        elif k == 248:
            reasons[code] = reasons.get(code, 0) + arg
        elif k == 247:
            conv[code] = arg
    events, cur = [], None
    for x in st:
        k, code, arg = x.fields["kind"], x.fields["code"], x.fields["arg"]
        if k == 251:
            cur = {"t": x.t_us, "reason": code, "end": arg, "late": None, "isr": {}}
            events.append(cur)
        elif cur is not None and k == 252:
            cur["late"] = arg
            cur["where"] = code
        elif cur is not None and k in (253, 254):
            e = cur["isr"].setdefault(code >> 4, {"id": code & 15})
            e["start" if k == 253 else "len"] = arg

    s.say(f"metronome: conversions {c.conversions}, skipped {c.conv_skipped}, missed {c.conv_missed}, ticks lost {c.ticks_lost}, "
          f"frames {c.frames}, late slots {c.late_slots}")
    n_done = sum(done.values())
    s.say(f"pair ends counted: {n_done}; us after the tick was due: count")
    s.say("  " + ", ".join(f"{k}{'+' if k == 133 else ''}: {done[k]}" for k in sorted(done)))
    if n_done:
        acc, marks = 0, {}
        for k in sorted(done):
            acc += done[k]
            for q in (0.5, 0.99, 0.999, 0.9999):
                if q not in marks and acc >= q * n_done:
                    marks[q] = k
        s.say("  " + ", ".join(f"{q * 100:g} %: {v} us" for q, v in marks.items()) + f"; with the 26 us budget of the probed build a conversion still starts up to {125 - 26} us")
    s.say("tick interrupt start, us late: " + ", ".join(f"{k}{'+' if k == 31 else ''}: {late[k]}" for k in sorted(late)))
    s.say("events by reason (the last one is not a skip): " + (", ".join(f"{REASON.get(k, k)}: {v}" for k, v in sorted(reasons.items())) or "none"))
    if conv:
        s.say(f"one conversion of both inputs (32 at start-up): {conv.get(0, 0) / 10:.1f} to {conv.get(1, 0) / 10:.1f} us")
    s.say(f"events recorded: {len(events)}")
    blocking = [e for e in events if e["reason"] == 0]
    events = [e for e in events if e["reason"] != 0]
    s.say(f"  behind a blocking transfer (the dark frames of a Stop or a trial end): {len(blocking)}; others, listed below: {len(events)}")

    def before(t):
        """The last host command received before controller time t: (age us, opcode)."""
        best = None
        for tc, op in cmds:
            d = (t - tc) & 0xFFFFFFFF
            if d < 0x80000000 and (best is None or d < best[0]):
                best = (d, op)
        return best

    classes, by_sec, ages = {}, {}, []
    for i, e in enumerate(events):
        # an interrupt other than this tick's own that ran inside this tick, before the pair ended
        blame = []
        for pos in sorted(e["isr"]):
            q = e["isr"][pos]
            if "start" not in q or "len" not in q:
                continue
            start = q["start"] - 125              # us after this tick was due (negative: in the tick before)
            end = start + q["len"] if q["len"] != 0xFFFF else None
            blame.append((pos, ISR.get(q["id"], str(q["id"])), start, q["len"], end))
        usb = [b for b in blame if b[1] == "USB" and (b[4] is None or b[4] > -5) and b[2] < e["end"]]
        sd = [b for b in blame if b[1] == "SD" and (b[4] is None or b[4] > -5) and b[2] < e["end"]]
        cls = REASON.get(e["reason"], "?") + " / main loop in " + WHERE[e.get("where", 0)] + " / " + ("USB interrupt" if usb else "SD interrupt" if sd else "tick late" if (e["late"] or 0) > 3 else "no interrupt seen")
        classes[cls] = classes.get(cls, 0) + 1
        sec = ((e["t"] - events[0]["t"]) & 0xFFFFFFFF) // 1_000_000
        by_sec[sec] = by_sec.get(sec, 0) + 1
        b = before(e["t"])
        if b:
            ages.append(b)
        if i < 30:
            hist = "; ".join(f"{name} at {start} for {'?' if ln == 0xFFFF else ln}" for _, name, start, ln, _ in blame)
            s.say(f"  +{((e['t'] - events[0]['t']) & 0xFFFFFFFF) / 1000:9.1f} ms  {REASON.get(e['reason'], e['reason'])}: pair end {e['end']} us, "
                  f"tick {e['late']} us late; interrupts (us after this tick was due, length): {hist}"
                  + (f"; last command 0x{b[1]:02X} {b[0]} us before" if b else ""))
    s.say("events by what ran in that tick: " + (", ".join(f"{k}: {v}" for k, v in sorted(classes.items())) or "none"))
    if ages:
        near = sum(1 for d, _ in ages if d < 2000)
        ops = {}
        for d, op in ages:
            if d < 2000:
                ops[op] = ops.get(op, 0) + 1
        s.say(f"events within 2 ms after a host command with a CMD record (0x97 and telemetry reads have none): {near} of {len(ages)} "
              + ", ".join(f"0x{op:02X}: {n}" for op, n in sorted(ops.items())))
    if by_sec:
        secs = sorted(by_sec)
        s.say(f"seconds with an event: {len(secs)} of {int(a.seconds)}; most in one second: {max(by_sec.values())}")
    s.finished()
sys.exit(s.exit_code)
