"""Offline tests of the bench tools in bench-10-10-v2: the checks that decide a pass, the
pattern converter, and the session's verdict. No controller and no serial port (the session
tests use a fake transport).

    pixi run pytest tests/test_bench_tools.py
"""
import dataclasses
import importlib
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from . import metronome_codec as mc
from .commands import (GET_ACTIVE_ROWS_CMD, GET_CONTROLLER_INFO_CMD, GET_OPERATING_MODE_CMD, GET_TELEMETRY_BLOCK_CMD,
                       SET_OPERATING_MODE_CMD, STOP_DISPLAY_CMD, TRIAL_PARAMS_CMD)
from .telemetry_codec import NO_ACK, REC_CMD, REC_FRAME, REC_STATE, ST_STATE_CHANGE, build_get_block

BENCH = Path(__file__).resolve().parent.parent / "bench-10-10-v2"
sys.path.insert(0, str(BENCH))
bench_session = importlib.import_module("bench_session")
open_loop_trial = importlib.import_module("open_loop_trial")
pattern_run = importlib.import_module("pattern_run")
pat_to_range = importlib.import_module("pat_to_range")

PAT = Path(__file__).resolve().parent / "data" / "G6_2x10_grating_rotation_20px_50pct.pat"


# ---- pat_to_range -------------------------------------------------------------------------------

def test_convert_sets_the_range_and_keeps_the_pixels():
    d = PAT.read_bytes()
    out, frames, rows, cols, old = pat_to_range.convert(d, 6)
    assert (frames, rows, cols, old) == (20, 2, 10, {128})
    assert out[:18] == d[:18] and len(out) == len(d)
    flen = 4 + 20 * 203 + 2
    for f in range(frames):
        o = 18 + f * flen
        body = out[o:o + flen - 2]
        assert pat_to_range.crc16(body) == struct.unpack_from("<H", out, o + flen - 2)[0]
        for p in range(20):
            b = o + 4 + p * 203
            assert out[b + 202] == 6
            assert (out[b] >> 7) == pat_to_range.parity(out[b:b + 203])
            assert out[b] & 0x7F == d[b] & 0x7F and out[b + 1:b + 202] == d[b + 1:b + 202]   # command and pixels
    assert pat_to_range.convert(out, 6)[0] == out      # sound input for itself


@pytest.mark.parametrize("damage,text", [
    (lambda d: d[:17] + bytes([d[17] ^ 1]) + d[18:], "header CRC"),
    (lambda d: d[:-1] + bytes([d[-1] ^ 1]), "CRC"),
    (lambda d: d[:18 + 4 + 5] + bytes([d[18 + 4 + 5] ^ 1]) + d[18 + 4 + 6:], "CRC"),
    (lambda d: b"XXXX" + d[4:], "G6PT"),
    (lambda d: d[:-3], "file size"),
])
def test_convert_refuses_damaged_input(damage, text):
    with pytest.raises(SystemExit, match=text):
        pat_to_range.convert(damage(PAT.read_bytes()), 6)


def test_convert_refuses_a_bad_range():
    with pytest.raises(SystemExit, match="range"):
        pat_to_range.convert(PAT.read_bytes(), 7)


def test_main_never_overwrites(tmp_path, monkeypatch):
    dst = tmp_path / "out.pat"
    monkeypatch.setattr(sys, "argv", ["pat_to_range.py", str(PAT), str(dst), "6"])
    pat_to_range.main()
    assert dst.exists()
    with pytest.raises(SystemExit, match="exists"):
        pat_to_range.main()
    monkeypatch.setattr(sys, "argv", ["pat_to_range.py", str(PAT), str(PAT), "6"])
    with pytest.raises(SystemExit, match="exists"):
        pat_to_range.main()
    assert [p.name for p in tmp_path.iterdir()] == ["out.pat"]      # no temporary file left


def test_main_keeps_an_input_named_like_a_temporary_file(tmp_path, monkeypatch):
    src = tmp_path / "out.pat.tmp"
    src.write_bytes(PAT.read_bytes())
    monkeypatch.setattr(sys, "argv", ["pat_to_range.py", str(src), str(tmp_path / "out.pat"), "6"])
    pat_to_range.main()
    assert src.read_bytes() == PAT.read_bytes() and (tmp_path / "out.pat").read_bytes()[-3] != 0


def test_write_new_refuses_a_file_made_meanwhile(tmp_path):
    dst = tmp_path / "out.pat"
    dst.write_bytes(b"made by someone else")
    with pytest.raises(SystemExit, match="exists"):
        pat_to_range.write_new(str(dst), b"new")
    assert dst.read_bytes() == b"made by someone else" and [p.name for p in tmp_path.iterdir()] == ["out.pat"]


def _header(d, **kw):
    h = bytearray(d[:17])
    if "frames" in kw:
        struct.pack_into("<H", h, 6, kw["frames"])
    if "rows" in kw:
        h[8] = kw["rows"]
    if "mask" in kw:
        h[11:17] = kw["mask"]
    return bytes(h) + bytes([pat_to_range.crc8_autosar(h)]) + d[18:]


@pytest.mark.parametrize("kw,text", [
    (dict(frames=0), "0 frames"),
    (dict(rows=0), "panels"),
    (dict(rows=5), "panels"),                            # 50 panels: more than the mask holds
    (dict(mask=b"\xff" * 6), "panel mask"),
])
def test_convert_refuses_a_header_the_controller_refuses(kw, text):
    with pytest.raises(SystemExit, match=text):
        pat_to_range.convert(_header(PAT.read_bytes(), **kw), 6)


# ---- open_loop_trial.evaluate -------------------------------------------------------------------

PATTERN = 10
N_FRAMES = 20


def _trial(t_cmd, n, ended, first_sup=0, pattern=PATTERN, period=2500):
    t0 = t_cmd + 1000
    frames = [(i % N_FRAMES, t0 + i * period, first_sup if i == 0 else 0, pattern) for i in range(n)]
    return {"t_cmd": t_cmd, "frames": frames, "ended": ended}


def _run(*specs):
    """specs: (frames, ended, first_sup). A replaced trial's successor starts right after its last frame."""
    trials, t = [], 1_000_000
    for n, ended, sup in specs:
        trials.append(_trial(t, n, ended, sup))
        t = t + 1000 + n * 2500 + (200_000 if ended else 500)
    return trials


def test_open_loop_good_run():
    trials = _run((100, True, 0), (64, False, 0), (100, True, 1), (63, False, 0), (100, True, 0))
    problems, rows, handovers = open_loop_trial.evaluate(trials, N_FRAMES, PATTERN, 5)
    assert problems == [] and handovers == [2] and len(rows) == 5


@pytest.mark.parametrize("specs,text", [
    (((100, True, 0), (0, False, 0), (100, True, 1)), "no frame record"),
    (((100, True, 0), (100, True, 1), (100, True, 0)), "superseded"),            # nothing was replaced
    (((100, True, 0), (64, False, 0), (100, True, 2)), "superseded"),            # more than the one unsent frame
    (((99, True, 0), (100, True, 0)), "99 records"),
    (((100, True, 0), (64, False, 0), (100, False, 0)), "did not end by itself"),
])
def test_open_loop_bad_runs(specs, text):
    problems, _, _ = open_loop_trial.evaluate(_run(*specs), N_FRAMES, PATTERN, len(specs))
    assert any(text in p for p in problems), problems


def test_open_loop_replaced_trial_must_fill_its_time():
    trials = _run((100, True, 0), (64, False, 0), (100, True, 0))
    trials[1]["frames"] = trials[1]["frames"][:10]       # the display stalled after 10 frames
    problems, _, _ = open_loop_trial.evaluate(trials, N_FRAMES, PATTERN, 3)
    assert any("fit before the next trial" in p for p in problems), problems


def test_open_loop_sees_order_interval_pattern_and_old_format():
    trials = _run((100, True, 0), (100, True, 0))
    fr = trials[0]["frames"]
    fr[5] = (7, fr[5][1], 0, PATTERN)
    fr[50] = (fr[50][0], fr[50][1] + 300, 0, PATTERN)
    trials[1]["frames"][3] = (3, trials[1]["frames"][3][1], None, 99)
    problems, _, _ = open_loop_trial.evaluate(trials, N_FRAMES, PATTERN, 2)
    text = " ".join(problems)
    assert "index order" in text and "intervals not 2500" in text and "another pattern" in text and "no superseded field" in text


def _records(n_trials, last_ends, stop_after=False):
    """Telemetry of `n_trials` whole trials; the last one's own ALL_OFF only with `last_ends`."""
    recs, t = [], 1_000_000
    for k in range(n_trials):
        recs.append(SimpleNamespace(type=REC_CMD, t_us=t, fields={"cmd": TRIAL_PARAMS_CMD}))
        for i in range(100):
            recs.append(SimpleNamespace(type=REC_FRAME, t_us=t + 1000 + i * 2500,
                                        fields={"idx": i % N_FRAMES, "superseded": 0, "pattern": PATTERN}))
        if last_ends or k < n_trials - 1:
            recs.append(SimpleNamespace(type=REC_STATE, t_us=t + 251_000, fields={"kind": ST_STATE_CHANGE, "code": 0}))
        t += 350_000
    if stop_after:
        recs.append(SimpleNamespace(type=REC_STATE, t_us=t, fields={"kind": ST_STATE_CHANGE, "code": 0}))
    return recs


def test_open_loop_last_trial_must_end_by_itself():
    good = open_loop_trial.split_trials(_records(3, last_ends=True), PATTERN)
    assert open_loop_trial.evaluate(good, N_FRAMES, PATTERN, 3)[0] == []
    hung = open_loop_trial.split_trials(_records(3, last_ends=False), PATTERN)
    assert any("did not end by itself" in p for p in open_loop_trial.evaluate(hung, N_FRAMES, PATTERN, 3)[0])
    # Why main() reads the records before it sends Stop: Stop's record would look like the trial's end.
    hidden = open_loop_trial.split_trials(_records(3, last_ends=False, stop_after=True), PATTERN)
    assert open_loop_trial.evaluate(hidden, N_FRAMES, PATTERN, 3)[0] == []


def test_open_loop_main_reads_the_records_before_stop():
    src = (BENCH / "open_loop_trial.py").read_text()
    body = src[src.index("def main()"):]
    assert "s.stop()" in body[:body.index("for k in range(a.trials)")]       # the Stop before the trials
    assert "s.stop()" not in body[body.index("for k in range(a.trials)"):]   # none after them: the session's cleanup stops


def test_open_loop_counts_the_trial_commands():
    problems, _, _ = open_loop_trial.evaluate(_run((100, True, 0)), N_FRAMES, PATTERN, 2)
    assert any("trial command records" in p for p in problems)


# ---- pattern_run.evaluate -----------------------------------------------------------------------

def _counters(**kw):
    base = dict(version=1, sending=True, supply_sampled=True, analog_paused=False, metronome_hz=8000,
                ticks_per_frame=20, pairs=10, ticks_lost=0, ticks=0, frames=0, late_slots=0, skipped_slots=0,
                skipped_frames=0, conversions=0, conv_skipped=0, conv_missed=0, samples=0, samples_held=0,
                isr_max_us=4, last_frame_us=2340)
    base.update(kw)
    return mc.MetronomeCounters(**base)


def _good(uptime_samples=3_600_000, seconds=600.0, **end):
    c0 = _counters(samples=uptime_samples, frames=1)
    c1 = _counters(samples=uptime_samples + int(seconds * 1000), frames=1 + int(seconds * 400), **end)
    return c0, c1


def _positions(seconds, period=None, frames=20):
    """What 0x72 gives at 400 frames/s when it is read every `period` seconds."""
    period = pattern_run.POS_S if period is None else period
    return [int(k * period * 400) % frames for k in range(1, int(seconds / period) + 1)]


def _eval(c0, c1, seconds=600.0, n_held=0, lost=0, positions=None, playing=True, n_samples=None):
    positions = _positions(seconds) if positions is None else positions
    n = int(seconds * 1000) if n_samples is None else n_samples
    return pattern_run.evaluate(c0, c1, n, n_held, lost, seconds, positions, playing, 20)


def test_pattern_run_good():
    assert _eval(*_good()) == []


def test_pattern_run_held_counts_this_run_only():
    # 2 % held in this run, after an hour of uptime: the lifetime sample count must not hide it.
    c0, c1 = _good(samples_held=12_000)
    assert any("held" in b for b in _eval(c0, c1))
    assert any("held input" in b for b in _eval(*_good(), n_held=12_000))


@pytest.mark.parametrize("isr,fails", [(39, False), (40, True)])
def test_pattern_run_tick_interrupt_limit(isr, fails):
    c0, c1 = _good(isr_max_us=isr)
    assert any("tick interrupt" in b for b in _eval(c0, c1)) == fails


def test_pattern_run_other_metronome_rate():
    # The rate is one build constant, 8 kHz: a counter record with another one, at either end, fails.
    c0, c1 = _good(metronome_hz=12000)
    assert any("metronome at 12000 Hz at the end" in b for b in _eval(c0, c1))
    c0, c1 = _good()
    c0 = dataclasses.replace(c0, metronome_hz=12000)
    assert any("metronome at 12000 Hz at the start" in b for b in _eval(c0, c1))
    c0, c1 = _good(ticks_per_frame=30)
    assert any("30 ticks per frame at the end" in b for b in _eval(c0, c1))
    c0, c1 = _good()
    c0 = dataclasses.replace(c0, ticks_per_frame=30)
    assert any("30 ticks per frame at the start" in b for b in _eval(c0, c1))


@pytest.mark.parametrize("end,text", [
    (dict(late_slots=1), "late"), (dict(skipped_frames=1), "skipped"), (dict(ticks_lost=1), "ticks lost"),
    (dict(conv_missed=1), "conversions missed"),
])
def test_pattern_run_counters(end, text):
    assert any(text in b for b in _eval(*_good(**end)))


def test_pattern_run_coverage_frames_position_and_state():
    c0, c1 = _good()
    assert any("lost by the poller" in b for b in _eval(c0, c1, lost=3))
    assert any("samples read" in b for b in _eval(c0, c1, n_samples=500_000))
    n = len(_positions(600.0))
    assert any("did not move" in b for b in _eval(c0, c1, positions=[5] * n))
    assert any("read only" in b for b in _eval(c0, c1, positions=[]))
    assert any("read only" in b for b in _eval(c0, c1, positions=_positions(600.0, period=1.0)))
    # Moved at first, then stood still for the rest of the run.
    assert any("did not move" in b for b in _eval(c0, c1, positions=[0, 5, 10] + [10] * (n - 3)))
    # Stood still for 12 s in the middle of a run that moved otherwise.
    p = _positions(600.0)
    p[1000:1046] = [p[1000]] * 46
    assert any("did not move" in b for b in _eval(c0, c1, positions=p))
    assert any("outside the pattern" in b for b in _eval(c0, c1, positions=[65533, 65534, 65535] * (n // 3)))
    assert any("not playing" in b for b in _eval(c0, c1, playing=False))
    stalled = dataclasses.replace(c1, samples=c0.samples)            # the sample store stopped
    assert any("stored no sample" in b for b in _eval(c0, stalled))
    slow = dataclasses.replace(c1, frames=c0.frames + 200_000)
    assert any("frames in" in b for b in _eval(c0, slow))


def test_pattern_run_position_period_moves_on_the_lab_patterns():
    # Why the position has its own timer: read at the 25 ms poll or once a second, a 20-frame
    # pattern at 400 frames/s shows the same one or two frames for the whole run.
    assert len(set(_positions(600.0, period=1.0))) == 1
    assert len(set(_positions(600.0, period=0.275))) == 2
    for frames in (3, 16, 20, 40, 96, 100, 200):
        p = _positions(60.0, frames=frames)
        run = longest = 0
        for a, b in zip([None] + p, p):
            run = run + 1 if a == b else 1
            longest = max(longest, run)
        assert len(set(p)) >= 3 and longest < 4, (frames, longest)


# ---- Session: the verdict ------------------------------------------------------------------------

def _info(features):
    return bytes([1, 0x80]) + bytes(6) + bytes([4]) + features.to_bytes(4, "little")


def _mode(running=False, version=mc.OPERATING_MODE_VERSION, hz=mc.METRONOME_HZ):
    return struct.pack("<BBBBHBBHHBBBB", version, 0, 0, 0, 400, 0, 1 if running else 0, hz, hz // 400, 10, 6, 6, 2)


class FakeTransport:
    def __init__(self, features=1 << 15, version=mc.OPERATING_MODE_VERSION, stop_works=True, stop_status=0,
                 hz=mc.METRONOME_HZ, running=False):
        self.sent, self.features, self.version, self.stop_works = [], features, version, stop_works
        self.running, self.stop_status, self.args, self.hz = running, stop_status, [], hz
        self.restart_after_restore = False

    def open(self):
        pass

    def close(self):
        pass

    def command(self, op, args=b"", timeout=1.0):
        self.sent.append(op)
        self.args.append(bytes(args))
        if op == GET_CONTROLLER_INFO_CMD:
            return 0, op, _info(self.features), []
        if op in (GET_OPERATING_MODE_CMD, SET_OPERATING_MODE_CMD):
            if op == SET_OPERATING_MODE_CMD and self.restart_after_restore:
                self.running = True                  # another client starts the display again
            return 0, op, _mode(self.running, self.version, self.hz), []
        if op == GET_ACTIVE_ROWS_CMD:
            return 0, op, bytes([2, 4, 10, 1]), []
        if op == STOP_DISPLAY_CMD:
            if self.stop_works:
                self.running = False
            return self.stop_status, op, b"", []
        return 0, op, b"", []


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(bench_session, "LOG_DIR", tmp_path)

    def make(**kw):
        fake = FakeTransport(**kw)
        monkeypatch.setattr(bench_session, "SerialTransport", lambda port: fake)
        return bench_session.Session("fake", "test", "t"), fake, tmp_path
    return make


def _log(tmp_path):
    return next(tmp_path.glob("t_*.txt")).read_text()


def test_session_pass_needs_finished(session):
    s, fake, tmp = session()
    with s:
        s.preflight()
        s.finished()
    assert s.exit_code == 0 and "ALL PASS" in _log(tmp)
    assert fake.sent[-4:] == [STOP_DISPLAY_CMD, GET_OPERATING_MODE_CMD, SET_OPERATING_MODE_CMD, GET_OPERATING_MODE_CMD]


def test_session_not_finished_is_aborted(session):
    s, fake, tmp = session()
    with s:
        s.preflight()
    assert s.exit_code == 2 and "ABORTED" in _log(tmp) and "ALL PASS" not in _log(tmp)


def test_session_error_is_aborted_not_pass(session):
    s, fake, tmp = session()
    with s:
        s.preflight()
        raise bench_session.BenchError("no pattern on the card")
    assert s.exit_code == 2 and "ABORTED: no pattern on the card" in _log(tmp) and "ALL PASS" not in _log(tmp)


def test_session_other_exception_propagates_and_is_logged(session):
    s, fake, tmp = session()
    with pytest.raises(KeyError):
        with s:
            s.preflight()
            raise KeyError("x")
    assert s.exit_code == 2 and "ABORTED" in _log(tmp)


def test_session_failed_check(session):
    s, fake, tmp = session()
    with s:
        s.preflight()
        s.check("a limit", False, "over")
        s.finished()
    assert s.exit_code == 1 and "FAILED: a limit" in _log(tmp)


@pytest.mark.parametrize("kw,sent", [
    (dict(features=0x0FFF), [GET_CONTROLLER_INFO_CMD]),                              # no operating modes
    (dict(version=1), [GET_CONTROLLER_INFO_CMD, GET_OPERATING_MODE_CMD]),            # the four-mode record
    (dict(hz=12000, running=True), [GET_CONTROLLER_INFO_CMD, GET_OPERATING_MODE_CMD]),   # an old 12 kHz build, display on
])
def test_session_other_firmware_gets_reads_only(session, kw, sent):
    s, fake, tmp = session(**kw)
    with s:
        s.preflight(expect_hz=mc.METRONOME_HZ)
        s.finished()
    assert fake.sent == sent and s.exit_code == 2 and "ABORTED" in _log(tmp)
    assert fake.running == kw.get("running", False)          # a display that ran still runs


def test_session_read_only_script_takes_another_rate(session):
    # A script with no rate-dependent limit (trig_edge_read.py --pages-only) still reads an old 12 kHz build.
    s, fake, tmp = session(hz=12000, running=True)
    s.read_only = True
    with s:
        assert s.preflight().metronome_hz == 12000
        s.finished()
    assert s.exit_code == 0 and fake.running
    assert fake.sent == [GET_CONTROLLER_INFO_CMD, GET_OPERATING_MODE_CMD, GET_ACTIVE_ROWS_CMD]


def test_pattern_run_other_rate_gets_reads_only(session, monkeypatch):
    # The whole script, on a 12 kHz controller with a display running: two reads, nothing stopped.
    s, fake, tmp = session(hz=12000, running=True)
    monkeypatch.setattr(pattern_run, "Session", lambda *a, **k: s)
    monkeypatch.setattr(sys, "argv", ["pattern_run.py", "fake", "--label", "t", "--seconds", "2"])
    with pytest.raises(SystemExit) as e:
        pattern_run.main()
    assert fake.sent == [GET_CONTROLLER_INFO_CMD, GET_OPERATING_MODE_CMD] and fake.running
    assert e.value.code == 2 and "12000 Hz" in _log(tmp)


def test_metronome_bench_other_rate_gets_reads_only(tmp_path, monkeypatch):
    metronome_bench = importlib.import_module("metronome_bench")
    for kw, text in ((dict(hz=12000, running=True), "12000 Hz"), (dict(version=1, running=True), "0xC2 and 0x1E")):
        fake = FakeTransport(**kw)
        monkeypatch.setattr(metronome_bench, "SerialTransport", lambda port: fake)
        monkeypatch.setattr(sys, "argv", ["metronome_bench.py", "fake", "--label", "t", "--out", str(tmp_path / "m.csv")])
        with pytest.raises(SystemExit) as e:
            metronome_bench.main()
        assert text in str(e.value)
        assert fake.sent == [GET_CONTROLLER_INFO_CMD, GET_OPERATING_MODE_CMD] and fake.running


def test_session_read_only_sends_nothing_at_the_end(session):
    fake = FakeTransport()
    s, _, tmp = session()
    s.read_only = True
    with s:
        s.preflight()
        s.finished()
    assert STOP_DISPLAY_CMD not in s.t.sent and s.exit_code == 0


def test_session_reply_to_another_command_aborts(session):
    s, fake, tmp = session()
    with s:
        s.preflight()
        fake.command = lambda op, args=b"", timeout=1.0: (0, 0x17, b"", [])
        s.cmd(STOP_DISPLAY_CMD)
        s.finished()
    assert s.exit_code == 2 and "got the reply to 0x17" in _log(tmp)


def test_session_display_not_confirmed_stopped(session):
    s, fake, tmp = session(stop_works=False)
    with s:
        s.preflight()
        fake.running = True
        s.finished()
    assert s.exit_code == 1 and "could not be confirmed stopped" in _log(tmp)
    assert SET_OPERATING_MODE_CMD not in fake.sent


def test_session_display_running_at_the_end_is_not_a_pass(session):
    s, fake, tmp = session()
    with s:
        s.preflight()
        fake.restart_after_restore = True
        s.finished()
    assert s.exit_code == 1 and "THE DISPLAY RUNS" in _log(tmp) and "ALL PASS" not in _log(tmp)


def test_session_stop_with_an_error_is_sent_again_and_fails(session):
    s, fake, tmp = session(stop_status=1)
    with s:
        s.preflight()
        s.finished()
    assert fake.sent.count(STOP_DISPLAY_CMD) == 3 and s.exit_code == 1
    assert "AN OUTPUT MAY STILL BE ON" in _log(tmp)


def _blocks(monkeypatch, blocks):
    """parse_block gives these (boot count, record sequence numbers, more) one after the other."""
    it = iter(blocks)

    def fake_parse(_payload):
        boot, seqs, more = next(it)
        return (SimpleNamespace(boot_count=boot, more=more, dropped=0),
                [SimpleNamespace(seq=q, name="frame", fields={}) for q in seqs])
    monkeypatch.setattr(bench_session, "parse_block", fake_parse)


def test_discard_telemetry_acknowledges_the_last_block(session, monkeypatch):
    s, fake, tmp = session()
    _blocks(monkeypatch, [(7, [1, 2, 3], 1), (7, [4, 5], 0)])
    with s:
        s.preflight()
        ack, _ = s.discard_telemetry()
        sent = [a for op, a in zip(fake.sent, fake.args) if op == GET_TELEMETRY_BLOCK_CMD]
        s.finished()
    assert ack == 5
    assert sent == [build_get_block(NO_ACK), build_get_block(3), build_get_block(5, 0)]


def test_discard_telemetry_of_an_empty_ring_sends_no_ack(session, monkeypatch):
    s, fake, tmp = session()
    _blocks(monkeypatch, [(7, [], 0)])
    with s:
        s.preflight()
        s.discard_telemetry()
        s.finished()
    assert fake.sent.count(GET_TELEMETRY_BLOCK_CMD) == 1


def test_a_restart_seen_in_telemetry_keeps_the_old_settings_from_being_written(session, monkeypatch):
    s, fake, tmp = session()
    _blocks(monkeypatch, [(7, [1], 0), (8, [1], 0)])
    with s:
        s.preflight()
        s.drain()
        s.drain()
        s.finished()
    assert s.exit_code == 2 and "restarted" in _log(tmp)
    assert SET_OPERATING_MODE_CMD not in fake.sent and STOP_DISPLAY_CMD in fake.sent


def test_find_pattern_checks_a_named_pattern_too(session):
    s, fake, tmp = session()
    info = {"frames": 20, "rows": 2, "cols": 10, "stored": 6, "flags": 0}
    with s:
        s.preflight()
        s.pattern_info = lambda idx: dict(info)
        assert s.find_pattern(3)[0] == 3
        for change, text in ((dict(rows=4), "panels"), (dict(flags=1), "old file"), (dict(frames=2), "frames"),
                             (dict(stored=0), "brighter")):
            s.pattern_info = lambda idx, c=change: dict(info, **c)
            with pytest.raises(bench_session.BenchError, match=text):
                s.find_pattern(3)
        s.finished()

