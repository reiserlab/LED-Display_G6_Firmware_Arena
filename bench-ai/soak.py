"""Bench soak: analog-in sampler and Mode 4, PSRAM replay duty, panel diagnostics, every display mode.

Usage (pixi python):  soak.py <port> <pattern id> <log dir> [--first-block-only] [--hours H] [--no-ad3]
Needs AD3 W1 -> Analog In 1 and W2 -> Analog In 2 (driven by ad3_server.py under /opt/homebrew/bin/python3.14).

First block: every part once, short. Then rounds of interleaved short trials, a 10-minute closed-loop
block each hour, and a checkpoint line every 15 minutes. One JSON line per trial in <log dir>/soak_*.jsonl.

STOP CONDITIONS (the run ends; counters and the crash report are saved to the log, then the display goes dark):
  controller reset (uptime runs backward or boot count changes), a command error or timeout, a missed
  analog sample or a lost log record, a telemetry gap, a bad panel reply, a panel that answered the
  diagnostics query before and no longer does.
"""
import json, math, os, select, statistics as st, struct, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.environ.get("SOAK_TESTS", os.path.join(HERE, "..")))   # SOAK_TESTS: another checkout's codecs
from tests.transport import SerialTransport, parse_response
from tests.telemetry_codec import NO_ACK, REC_STATE, ST_AIN_SAMPLE, SET_FLAG_EVENTS, build_get_block, build_set_telemetry, parse_block
from tests.panel_reply_codec import SET_FLAG_CHECK, SET_FLAG_CLEAR, parse_summary
from tests.panel_diag_codec import parse_diag
from tests.test_health import Health, HEALTH_FMT
from tests.test_stream_trigger import PANEL_CMD_GS16_ONESHOT, build_block, make_grid, pack_gray_16

args = [a for a in sys.argv[1:] if not a.startswith("--")]
port, pat, logdir = args[0], int(args[1]), args[2]
FIRST_ONLY = "--first-block-only" in sys.argv
NO_AD3 = "--no-ad3" in sys.argv
HOURS = float(sys.argv[sys.argv.index("--hours") + 1]) if "--hours" in sys.argv else 10.0
os.makedirs(logdir, exist_ok=True)
logpath = os.path.join(logdir, time.strftime("soak_%Y%m%d_%H%M%S.jsonl"))
logf = open(logpath, "a")


class Stop(Exception):
    pass


def log(**k):
    k["t"] = time.strftime("%H:%M:%S")
    line = json.dumps(k)
    print(line, flush=True)
    logf.write(line + "\n"); logf.flush()


# ---- AD3 ---------------------------------------------------------------------------------------
ad3 = None
if not NO_AD3:
    ad3 = subprocess.Popen(["/opt/homebrew/bin/python3.14", os.path.join(HERE, "ad3_server.py")],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def ad3_reply(timeout=10.0):
    """One reply line from the AD3 server, or "" when it does not answer in time (a hung driver call)."""
    if not select.select([ad3.stdout], [], [], timeout)[0]:
        return ""
    return ad3.stdout.readline().strip()


if ad3 and ad3_reply() != "ok":
    ad3.kill()
    sys.exit("AD3 not found or busy")


def ad3_cmd(line):
    if ad3 is None:
        return
    ad3.stdin.write(line + "\n"); ad3.stdin.flush()
    r = ad3_reply()
    if r != "ok":
        raise Stop(f"AD3: {line!r} -> {r!r}")


def dc(v1, v2):
    ad3_cmd(f"dc 1 {v1}"); ad3_cmd(f"dc 2 {v2}"); time.sleep(0.3)


# ---- controller --------------------------------------------------------------------------------
t = SerialTransport(port); t.open()


def cmd(op, payload=b"", timeout=2.0, ok=True):
    try:
        s, echo, data, _ = t.command(op, payload, timeout=timeout)
    except Exception as e:
        raise Stop(f"command 0x{op:02X} failed: {type(e).__name__}: {e}")
    if echo != op:
        raise Stop(f"command 0x{op:02X}: reply echoes 0x{echo:02X}")
    if ok and s != 0:
        raise Stop(f"command 0x{op:02X} refused: status {s} {bytes(data)[:60]!r}")
    return s, bytes(data)


def health():
    _, p = cmd(0xCA)
    return Health._make(struct.unpack(HEALTH_FMT, p))


def sampler(mask=None, hz=0):
    _, p = cmd(0x91) if mask is None else cmd(0x90, bytes([mask]) + struct.pack("<H", hz))
    k = ("ver", "mask", "sample_hz", "log_hz", "flags", "samples", "missed", "log_lost", "isr_max_us")
    return dict(zip(k, struct.unpack("<BBHHBIIIH", p)))


def replies(flags=None):
    _, p = cmd(0xD4) if flags is None else cmd(0xD5, bytes([flags]))
    return parse_summary(p)


def trial(mode, rate=0, gain=0, loop_input=None):
    p = bytes([mode]) + struct.pack("<HhHhH", pat, rate, 0, gain, 0)
    if loop_input is not None:
        p += bytes([0, loop_input])
    cmd(0x08, p)


def position():
    return struct.unpack("<HH", cmd(0x72)[1])


def frames_sent():
    return struct.unpack("<I", cmd(0x33)[1][:4])[0]


def ain(n=300):
    v = [struct.unpack_from("<hh", cmd(0xA4)[1]) for _ in range(n)]
    return [(st.mean(x), st.pstdev(x)) for x in zip(*v)]


class Tel:
    """Telemetry reader with one acknowledgement cursor; records are unique by sequence number."""
    def __init__(self):
        self.ack, self.last_seq, self.dropped0, self.boot = NO_ACK, None, None, None

    def read(self):
        _, p = cmd(0xA9, build_get_block(self.ack))
        try:
            hdr, recs = parse_block(p)
        except Exception as e:
            raise Stop(f"telemetry block does not decode: {e}")
        if self.boot is None:
            self.boot, self.dropped0 = hdr.boot_count, hdr.dropped
        if hdr.boot_count != self.boot:
            raise Stop(f"controller reset: boot count {self.boot} -> {hdr.boot_count}")
        if hdr.dropped != self.dropped0:
            raise Stop(f"telemetry ring dropped records: {self.dropped0} -> {hdr.dropped}")
        new = [r for r in recs if self.last_seq is None or r.seq > self.last_seq]
        if new:
            prev = self.last_seq
            for r in new:                 # every record, not just the first of the block
                if prev is not None and r.seq != prev + 1:
                    raise Stop(f"telemetry sequence gap: {prev} -> {r.seq}")
                prev = r.seq
            self.last_seq = prev
        if recs:
            self.ack = recs[-1].seq
        return new, hdr.more

    def drain(self):
        out = []
        for _ in range(8192):
            new, more = self.read()
            out += new
            if not more and not new:
                return out
        raise Stop("telemetry drain did not end")


tel = Tel()
state = {"uptime": 0, "trials": 0, "samp": None, "fps_err_max": 0.0, "ain_err_max": 0.0, "d6_ok": None,
         "temps": [], "logged": 0}


def check(where):
    """Stop conditions that hold after every trial."""
    tel.drain()                           # also checks boot count, ring drops and sequence gaps
    h = health()
    if h.uptime_ms < state["uptime"]:
        raise Stop(f"{where}: controller reset (uptime {state['uptime']} -> {h.uptime_ms} ms, cause {h.reset_cause:#x})")
    state["uptime"] = h.uptime_ms
    s = sampler()
    if state["samp"] and (s["missed"] != state["samp"]["missed"] or s["log_lost"] != state["samp"]["log_lost"]):
        raise Stop(f"{where}: sampler missed {s['missed']} (was {state['samp']['missed']}), "
                   f"log lost {s['log_lost']} (was {state['samp']['log_lost']})")
    state["samp"] = s
    r = replies()
    state["checked_now"] = r.checked
    if r.bad or r.psram:
        raise Stop(f"{where}: bad panel replies: empty={r.empty} none={r.none} mismatch={r.mismatch} "
                   f"psram={r.psram} last panel={r.last_bad_panel} raw={r.last_bad_raw.hex() if r.last_bad_raw else ''} "
                   f"per panel={[ (i + 1, n) for i, n in enumerate(r.bad_per_panel) if n ]}")
    return h, s, r


def run_logged(seconds, poll=None, begin=None):
    """Log both inputs at 500 Hz for `seconds`, draining the ring all the time. `poll` runs between blocks.
    Returns the analog records per channel after checking rate and spacing."""
    tel.drain()
    s_pre = sampler()                     # starting the log restarts the counters: check them first
    if state["samp"] and (s_pre["missed"] != state["samp"]["missed"] or s_pre["log_lost"] != state["samp"]["log_lost"]):
        raise Stop(f"sampler between trials: missed {state['samp']['missed']} -> {s_pre['missed']}, "
                   f"log lost {state['samp']['log_lost']} -> {s_pre['log_lost']}")
    s_on = sampler(3, 500)
    t0 = time.monotonic(); recs = []; loops = 0
    if begin:
        begin()                           # start the trial; 0x90 is refused while a closed-loop trial runs
    while time.monotonic() - t0 < seconds:
        new, _ = tel.read(); recs += new
        loops += 1
        if poll and loops % 4 == 0:       # the ring fills at 14 kB/s: most round trips must be block reads
            poll()
    cmd(0x30)                             # stop the display before the sampler setting changes
    s_off = sampler()                     # read before the setting changes: a change may restart the counters
    if s_off["missed"] != s_on["missed"] or s_off["log_lost"] != s_on["log_lost"]:
        raise Stop(f"sampler during a logged trial: missed {s_on['missed']} -> {s_off['missed']}, "
                   f"log lost {s_on['log_lost']} -> {s_off['log_lost']}")
    state["samples"] = state.get("samples", 0) + (s_off["samples"] - s_on["samples"])
    state["isr_max"] = max(state.get("isr_max", 0), s_off["isr_max_us"])
    state["samp"] = sampler(3, 0)
    elapsed = time.monotonic() - t0
    recs += tel.drain()
    out = {}
    for ch in (1, 2):
        mine = [x for x in recs if x.type == REC_STATE and x.fields.get("kind") == ST_AIN_SAMPLE and x.fields["channel"] == ch]
        steps = [(b.t_us - a.t_us) & 0xFFFFFFFF for a, b in zip(mine, mine[1:])]
        if not (0.99 * 500 * elapsed - 5 <= len(mine) <= 500 * elapsed + 5):
            raise Stop(f"Analog In {ch}: {len(mine)} logged samples in {elapsed:.2f} s at 500 Hz")
        if steps and (max(steps) > 4000 or min(steps) < 1000):
            raise Stop(f"Analog In {ch}: log interval {min(steps)}..{max(steps)} us, expected 2000")
        out[ch] = [x.fields["mv"] for x in mine]
        state["logged"] += len(mine)
    return out


def measure_fps(seconds, begin, sample=None):
    """Start a trial with `begin`, log both inputs, and return (net frames per second, logged mV per channel).
    The display is stopped when this returns."""
    acc = {"moved": 0, "idx": None, "n": 1, "t0": None, "t1": None, "lo": 0, "hi": 0}

    def poll():
        nxt, n = position()
        if acc["idx"] is None:
            acc.update(idx=nxt, n=n, t0=time.monotonic()); return
        s = (nxt - acc["idx"]) % n
        if s > n // 2:
            s -= n
        acc["moved"] += s; acc["idx"] = nxt; acc["t1"] = time.monotonic()
        acc["lo"] = min(acc["lo"], acc["moved"]); acc["hi"] = max(acc["hi"], acc["moved"])
        if sample:
            sample()

    mv = run_logged(seconds, poll, begin)
    if acc["t1"] is None:
        raise Stop("frame position was never polled")
    state["travel"] = acc["hi"] - acc["lo"]   # frames between the two extreme positions of the trial
    return acc["moved"] / (acc["t1"] - acc["t0"]), mv


# ---- trials ------------------------------------------------------------------------------------
def t_closed_loop(seconds, v1, v2, gain, inp):
    dc(v1, v2)
    got, mv = measure_fps(seconds, lambda: trial(4, 0, gain, inp))
    v = (v1 - v2) if inp else v1
    want = v * gain / 10.0
    err = abs(got - want)
    lim = max(0.5, 0.06 * abs(want)) + 1.0 / seconds
    state["fps_err_max"] = max(state["fps_err_max"], err)
    log(trial="closed_loop", loop_input=inp, v1=v1, v2=v2, gain=gain, want_fps=want, got_fps=round(got, 2),
        ai1_mv=round(st.mean(mv[1]), 1), ai2_mv=round(st.mean(mv[2]), 1), n_logged=len(mv[1]))
    if ad3 and err > lim:
        raise Stop(f"closed loop input {inp}: {got:.2f} fps, expected {want:.2f} (v1={v1} v2={v2} gain={gain})")


def t_closed_loop_sine(seconds):
    ad3_cmd("sine 1 0.05 4 0"); ad3_cmd("dc 2 0")
    got, mv = measure_fps(seconds, lambda: trial(4, 0, 20, 0))
    lo, hi = min(mv[1]), max(mv[1])
    # fps = 2 x V, so a 4 V sine at 0.05 Hz swings the pattern 2 x 8 / (2 pi 0.05) = 51 frames end to end.
    want_travel = 2 * 8 / (2 * math.pi * 0.05)
    log(trial="closed_loop_sine", seconds=seconds, net_fps=round(got, 2), travel_frames=state["travel"],
        want_travel=round(want_travel, 1), ai1_min_mv=lo, ai1_max_mv=hi, n_logged=len(mv[1]))
    if ad3 and seconds >= 20 and not (0.8 * want_travel <= state["travel"] <= 1.2 * want_travel):
        raise Stop(f"closed loop on the sine: the pattern traveled {state['travel']} frames end to end, "
                   f"expected about {want_travel:.0f} (a frozen display reads 0)")
    if ad3 and seconds >= 20 and not (-4150 <= lo <= -3700 and 3700 <= hi <= 4150):
        raise Stop(f"sine on Analog In 1: logged range {lo}..{hi} mV, expected about -4000..+4000")


def t_open_loop(seconds, rate=30):
    fs = {}

    def begin():
        trial(2, rate, 0); fs["a"], fs["ta"] = frames_sent(), time.monotonic()

    got, _ = measure_fps(seconds, begin, lambda: fs.update(b=frames_sent(), tb=time.monotonic()))
    refresh = (fs["b"] - fs["a"]) / (fs["tb"] - fs["ta"])
    log(trial="open_loop", rate=rate, got_fps=round(got, 2), refresh_hz=round(refresh, 1))
    if abs(got - rate) > max(1.0, 0.05 * rate):
        raise Stop(f"open loop: {got:.2f} fps, expected {rate}")
    if abs(refresh - 400) > 4:
        raise Stop(f"open loop: refresh {refresh:.1f} Hz, expected 400")


def t_position(seconds):
    cmd(0x03, struct.pack("<H", pat))
    _, n = position()
    t0, k = time.monotonic(), 0
    while time.monotonic() - t0 < seconds:
        cmd(0x70, struct.pack("<H", k % n)); k += 1
        time.sleep(0.02)
    idx, _ = position()
    cmd(0x30)
    log(trial="position", commands=k, last_index=idx)
    if idx != (k - 1) % n:
        raise Stop(f"frame position: at {idx}, last set {(k - 1) % n}")


_rows = None


def t_stream(seconds):
    global _rows
    if _rows is None:
        r = cmd(0xD2)[1]; _rows = r[0] * r[2]
    n = 0; t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        level = 3 + (n % 12)
        block = build_block(PANEL_CMD_GS16_ONESHOT, pack_gray_16(make_grid("all_on", level), 64))
        frame = bytes([ord("F"), ord("R"), 0, 0]) + block * _rows
        try:
            t._send(bytes([0x32, len(frame) & 0xFF, len(frame) >> 8]) + frame)
            s, echo, data = parse_response(t._recv_raw(timeout=4.0))[:3]
        except Exception as e:
            raise Stop(f"stream frame {n}: {type(e).__name__}: {e}")
        if s != 0 or echo != 0x32:
            raise Stop(f"stream frame {n} refused: status {s} {bytes(data)[:60]!r}")
        n += 1
    cmd(0x30)
    log(trial="stream", frames=n, fps=round(n / seconds, 1))


def t_all_on(seconds):
    cmd(0xFF); time.sleep(seconds); cmd(0x30)
    log(trial="all_on", seconds=seconds)


def t_psram(seconds):
    n = 0; t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        cmd(0x3A, struct.pack("<HB", n % 8, (32, 64, 128, 255)[n % 4])); n += 1
        time.sleep(0.1)
    cmd(0x30)
    log(trial="psram_replay", indices=n)


def t_diag():
    """Panel diagnostics query on every present panel. The first round decides which panels answer."""
    cmd(0x00); time.sleep(0.3)
    s0, scanned = sampler(), False
    if not cmd(0xD1)[1][2] & 0x01:        # no valid presence scan since boot: the reply check needs one too
        cmd(0xD0, bytes([1]), timeout=15.0)
        scanned = True
    deadline = time.monotonic() + 120
    while cmd(0xD1)[1][2] & 0x04:
        if time.monotonic() > deadline:
            raise Stop("panel inventory fingerprint sweep did not end")
        time.sleep(0.5)
    if scanned:
        # Known (bench 2026-12-13): the fingerprint sweep can delay a sampler tick and drop 1 to 3 sample
        # pairs. It is a maintenance command with the display stopped: note it, do not stop for it.
        s1 = sampler()
        log(note="panel inventory scan (presence + fingerprints)", missed_during_scan=s1["missed"] - s0["missed"])
        if s1["missed"] - s0["missed"] > 5 or s1["log_lost"] != s0["log_lost"]:
            raise Stop(f"panel inventory scan: sampler missed {s0['missed']} -> {s1['missed']}, "
                       f"log lost {s0['log_lost']} -> {s1['log_lost']} (up to 5 missed are known)")
        state["samp"] = s1
    present = []
    first = 0
    while True:
        p = cmd(0xD1, bytes([first]))[1]
        count, n = p[1], p[4]
        present += [first + k + 1 for k in range(n) if p[18 + 5 * k] >= 2]
        first += n
        if first >= count or n == 0:
            break
    ok, bad, temps = [], [], {}
    for panel in present:
        s, data = cmd(0xD6, bytes([panel]), timeout=3.0, ok=False)
        try:
            d = parse_diag(data) if s == 0 else None
        except ValueError:
            d = None
        if d is not None and d.status == 0 and (d.temp_last_c is None or -20 < d.temp_last_c < 120):
            ok.append(panel); temps[panel] = d.temp_last_c
            if d.errors_shown or d.scan_faults:
                log(note="panel reports errors", panel=panel, errors_shown=d.errors_shown, scan_faults=d.scan_faults,
                    queue_drops=d.queue_drops, frames_skipped=d.frames_skipped)
        else:
            bad.append((panel, s, data[:24].hex()))
    known = [x for x in temps.values() if x is not None]
    log(trial="panel_diag", present=len(present), answered=len(ok), failed=bad,
        temp_min_c=min(known) if known else None, temp_max_c=max(known) if known else None)
    state["temps"] = known
    if state["d6_ok"] is None:
        state["d6_ok"] = set(ok)
    else:
        lost = state["d6_ok"] - set(ok)
        if lost:
            raise Stop(f"panel diagnostics: panels {sorted(lost)} answered before and do not now: {bad}")
    time.sleep(1.2)                       # past a possible error glyph on a panel without the query
    r = replies()
    if r.bad or r.psram:
        raise Stop(f"bad panel replies after the diagnostics round: bad={r.bad} psram={r.psram} last panel={r.last_bad_panel}")
    state["checked_total"] = state.get("checked_total", 0) + r.checked
    replies(SET_FLAG_CHECK | SET_FLAG_CLEAR)


def t_readback():
    for v1, v2 in ((-4, 3), (0, 0), (3, -4)):
        dc(v1, v2)
        (m1, s1), (m2, s2) = ain()
        e1, e2 = m1 - 1000 * v1, m2 - 1000 * v2
        state["ain_err_max"] = max(state["ain_err_max"], abs(e1), abs(e2))
        log(trial="readback", v1=v1, v2=v2, err1_mv=round(e1, 1), err2_mv=round(e2, 1), sd1=round(s1, 1), sd2=round(s2, 1))
        if ad3 and max(abs(e1), abs(e2)) > 40:
            raise Stop(f"read-back: Analog In errors {e1:.1f} / {e2:.1f} mV at {v1} / {v2} V (limit 40)")


CL = [(2, 0, 20, 0), (-3, 0, 20, 0), (4, 0, -20, 0), (0, 0, 20, 0), (1, 0, 50, 0),
      (3, 1, 20, 1), (1, 3, 20, 1), (2, 2, 20, 1), (-3, 2, 20, 1)]


def round_of_trials(k, s):
    """One interleaved round: about 9 trials of `s` seconds."""
    steps = [lambda: t_closed_loop(s, *CL[k % len(CL)]), lambda: t_open_loop(s, (30, 60, 100)[k % 3]),
             lambda: t_closed_loop(s, *CL[(k + 5) % len(CL)]), lambda: t_stream(s / 2), lambda: t_psram(s),
             lambda: t_closed_loop_sine(s), lambda: t_all_on(s / 2), lambda: t_position(s / 2), t_readback]
    for i, f in enumerate(steps):
        f(); state["trials"] += 1
        check(f"round {k} step {i}")


def checkpoint(name, t_start):
    h, s, r = check(name)
    log(checkpoint=name, minutes=round((time.monotonic() - t_start) / 60, 1), trials=state["trials"],
        uptime_s=h.uptime_ms // 1000, samples_in_logged_trials=state.get("samples", 0), missed=s["missed"], log_lost=s["log_lost"],
        isr_max_us=state.get("isr_max", 0), logged_samples=state["logged"],
        replies_checked=state.get("checked_total", 0) + r.checked, replies_bad=r.bad + r.psram,
        fps_err_max=round(state["fps_err_max"], 2), ain_err_max_mv=round(state["ain_err_max"], 1),
        panels_answering_diag=len(state["d6_ok"] or []), temp_max_c=max(state["temps"]) if state["temps"] else None,
        loop_max_1s_us=h.loop_max_1s_us, loop_max_since_boot_us=h.loop_max_us)


# ---- run ---------------------------------------------------------------------------------------
t_start = time.monotonic()
result = "pass"
try:
    fw = cmd(0xCB)[1][4:].decode(errors="replace").strip()
    cmd(0x30)
    cmd(0xA8, build_set_telemetry(SET_FLAG_EVENTS, 0))
    tel.drain()
    state["uptime"] = health().uptime_ms
    sampler(3, 0); state["samp"] = sampler()
    replies(SET_FLAG_CHECK | SET_FLAG_CLEAR)
    log(start=fw, log=logpath, ad3=bool(ad3), hours=HOURS, first_block_only=FIRST_ONLY, uptime_s=state["uptime"] // 1000)

    # First block: every part once.
    t_diag(); check("first diag")
    for k in range(len(CL)):
        t_closed_loop(8, *CL[k]); state["trials"] += 1; check(f"first closed loop {k}")
    for f in (lambda: t_open_loop(10, 30), lambda: t_open_loop(10, 100), lambda: t_position(8), lambda: t_stream(8),
              lambda: t_all_on(8), lambda: t_psram(20), lambda: t_closed_loop_sine(45), t_readback, t_diag):
        f(); state["trials"] += 1; check("first block")
    checkpoint("first_block", t_start)

    if not FIRST_ONLY:
        k, next_cp, next_long, next_diag = 0, time.monotonic() + 900, time.monotonic() + 3000, time.monotonic() + 600
        while time.monotonic() - t_start < HOURS * 3600:
            round_of_trials(k, 20); k += 1
            if time.monotonic() > next_diag:
                t_diag(); check("diag"); next_diag = time.monotonic() + 600
            if time.monotonic() > next_long:
                t_closed_loop_sine(600); check("long closed loop"); next_long = time.monotonic() + 3600
            if time.monotonic() > next_cp:
                checkpoint(f"round_{k}", t_start); next_cp = time.monotonic() + 900
        checkpoint("end", t_start)
        cmd(0x30); sampler(0, 0)
except Stop as e:
    result = "STOPPED"
    log(STOP=str(e), minutes=round((time.monotonic() - t_start) / 60, 1), trials=state["trials"])
    # Save what the controller knows, then go dark: nobody is at the bench overnight. Nothing here
    # clears a counter, and every step is best effort (the controller may not answer).
    for name, op, payload in (("health", 0xCA, b""), ("sampler", 0x91, b""), ("panel_replies", 0xD4, b""),
                              ("crash_report", 0xCC, b""), ("version", 0xCB, b""), ("analog_in", 0xA4, b"")):
        try:
            s_, _, d_, _ = t.command(op, payload, timeout=2.0)
            log(snapshot=name, status=s_, hex=bytes(d_).hex())
        except Exception as e2:
            log(snapshot=name, error=f"{type(e2).__name__}: {e2}")
except KeyboardInterrupt:
    result = "interrupted"
except BaseException as e:               # a bug in this script must not leave the display running
    result = f"error: {type(e).__name__}: {e}"
finally:
    # Always go dark, whatever ended the run, and before anything that can fail (logging, the AD3).
    dark = "all off sent (dark)"
    try:
        t.command(0x00, b"", timeout=2.0)
    except Exception as e2:
        dark = f"display stop failed: {type(e2).__name__}: {e2}"
    try:
        log(snapshot=dark)
    except Exception:
        pass
    try:
        t.close()
    except Exception:
        pass
    if ad3:
        try:
            ad3.stdin.write("quit\n"); ad3.stdin.flush(); ad3.wait(timeout=5)
        except Exception:
            ad3.kill()
if result == "pass" and not ad3:
    result = "pass (no AD3: voltage and closed-loop accuracy not checked)"
log(result=result, minutes=round((time.monotonic() - t_start) / 60, 1), trials=state["trials"])
sys.exit(0 if result.startswith("pass") else 1)
