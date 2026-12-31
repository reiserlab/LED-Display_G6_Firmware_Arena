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
from .commands import (GET_ACTIVE_ROWS_CMD, GET_CONTROLLER_INFO_CMD, GET_HEALTH_CMD, GET_OPERATING_MODE_CMD,
                       GET_TELEMETRY_BLOCK_CMD,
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


def test_open_loop_backward_run():
    """--backward: 0, last, last-1, ... is the right order; the forward order is not, and the reverse."""
    def backward(trial):
        return dict(trial, frames=[((-i) % N_FRAMES, t, sup, pat) for i, (_, t, sup, pat) in enumerate(trial["frames"])])
    fwd = _run((100, True, 0), (64, False, 0), (100, True, 1))
    bwd = [backward(t) for t in fwd]
    assert [f[0] for f in bwd[0]["frames"][:4]] == [0, 19, 18, 17]
    assert open_loop_trial.evaluate(bwd, N_FRAMES, PATTERN, 3, step=-1)[0] == []
    assert any("index order breaks at record 1" in p for p in open_loop_trial.evaluate(bwd, N_FRAMES, PATTERN, 3)[0])
    assert any("index order breaks at record 1" in p
               for p in open_loop_trial.evaluate(fwd, N_FRAMES, PATTERN, 3, step=-1)[0])
    # One frame shown a refresh period late (finding 9 of 2026-12-30): the interval check names it.
    late = backward(_run((100, True, 0))[0])
    late["frames"] = [(i, t + (2500 if k >= 4 else 0), sup, pat) for k, (i, t, sup, pat) in enumerate(late["frames"])]
    problems = open_loop_trial.evaluate([late], N_FRAMES, PATTERN, 1, step=-1)[0]
    assert any("1 intervals not 2500 us" in p and "(3, 5000)" in p for p in problems), problems


def _with_read_ahead(trial, flags):
    return dict(trial, frames=[f + (flags[k],) for k, f in enumerate(trial["frames"])])


def test_open_loop_read_ahead_is_checked_per_trial():
    """Every trial by itself: its first frame not read ahead, at least 9 in 10 of the others."""
    def run(per_trial_flags):
        trials = _run(*[(100, True, 0)] * len(per_trial_flags))
        return open_loop_trial.evaluate([_with_read_ahead(t, fl) for t, fl in zip(trials, per_trial_flags)],
                                        N_FRAMES, PATTERN, len(per_trial_flags))[0]
    good = [False] + [True] * 99
    assert run([good, good, good]) == []
    # One whole trial without read-ahead must not hide behind the others.
    problems = run([good, [False] * 100, good])
    assert len(problems) == 1 and problems[0].startswith("trial 1:") and "0 of 99" in problems[0], problems
    # The limit: 90 of 99 passes (0.9 x 99 = 89.1), 89 does not.
    assert run([[False] + [True] * 90 + [False] * 9]) == []
    assert any("89 of 99" in p for p in run([[False] + [True] * 89 + [False] * 10]))
    # A first frame marked read ahead is a fault of its own.
    assert any("first frame is marked read ahead" in p for p in run([[True] * 100]))
    # Records of a build without the flag (field absent): not checked.
    assert run([[None] * 100]) == []
    # The flag on some records and not on others is not evidence: named.
    assert any("without the read-ahead flag" in p for p in run([[True] + [None] + [False] * 98]))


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



# ---- sampler_bench.py -------------------------------------------------------------------------
sampler_bench = importlib.import_module("sampler_bench")


class _Clock:
    """The host's clock of a simulated run: sleeping and every command move it on."""

    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, d):
        self.t += d


class SimArena:
    """A controller for sampler_bench.py: 1 ms samples that follow Analog Out on both inputs (a
    tee), the metronome counters, the supply window, the calibration record. Like the firmware,
    a counter clear leaves the tick counter and the sample numbers running and sets the frame
    counter to 0, and a command it does not know is an error here (on the arena it puts the
    error glyph on the panels). The keyword arguments are the faults a run must not pass."""

    def __init__(self, sample_hz=1000, ai2_gain=1.0, window_per_ms=8 / 7, held_ctr=0, cal_flags=0, running=False,
                 features=(1 << 14) | (1 << 15) | (1 << 16), lose_cal_reply=False, sample_flags=0, window_counts=None,
                 ghost_frames=0, cal_mean_offset=0, lit_extra_ma=270, drop_supply_after=None, tick_offset=0,
                 supply_phase_ma=0, window_weighted=True, bad_next=False, window_sample_flags=0):
        self.clock = _Clock()
        self.sample_hz, self.ai2_gain, self.window_per_ms, self.held_ctr = sample_hz, ai2_gain, window_per_ms, held_ctr
        self.cal_flags, self.running, self.features = cal_flags, running, features
        self.lose_cal_reply, self.sample_flags, self.window_counts = lose_cal_reply, sample_flags, window_counts
        self.ghost_frames, self.cal_mean_offset, self.lit_extra_ma = ghost_frames, cal_mean_offset, lit_extra_ma
        self.drop_supply_after, self.tick_offset = drop_supply_after, tick_offset
        self.supply_phase_ma, self.window_weighted, self.bad_next = supply_phase_ma, window_weighted, bad_next
        self.window_sample_flags, self.in_window, self.op_mode, self.lit_s_clear = window_sample_flags, False, 0, 0.0
        self.sent, self.args, self.ao, self.ao_seen, self.all_on_range, self.state = [], [], 0, [], 0, 0
        self.t_boot = self.t_clear = self.t_win = self.t_last = self.clock.t - 30.0
        self.lit_s, self.ghosts, self.sample_requests = 0.0, 0, 0

    def open(self):
        pass

    def close(self):
        pass

    def _mv(self, gain, n):
        counts = 2078 + self.ao * 1061 / 5000 * gain
        return round((counts / 4095 - 0.5) * 20000) + (n * 7) % 3 - 1

    def _supply_ma(self, n=0):
        # supply_phase_ma: more current in the millisecond that holds two supply conversions.
        return 890 + (self.lit_extra_ma if self.running else 0) + (self.supply_phase_ma if n % 7 == 1 else 0)

    def _mode(self):
        two_p = self.op_mode == mc.MODE_TWO_PHOTON
        return struct.pack("<BBBBHBBHHBBBB", mc.OPERATING_MODE_VERSION, self.op_mode, self.op_mode, 2 if two_p else 0, 400, 0,
                           (1 if self.running else 0) | (2 if two_p else 0), mc.METRONOME_HZ, 20, 20, self.all_on_range, 6, 2)

    def _counters(self, held=0):
        ticks = (int((self.clock.t - self.t_boot) * mc.METRONOME_HZ) + self.tick_offset) & 0xFFFFFFFF
        conversions = int((self.clock.t - self.t_clear) * mc.METRONOME_HZ)
        u32 = (ticks, int((self.lit_s - self.lit_s_clear) * 400) + self.ghosts, 0, 0, 0, conversions, 0, 0,
               int((self.clock.t - self.t_boot) * self.sample_hz), held)
        return (struct.pack("<BBHHBB", 1, (1 if self.running else 0) | 2, mc.METRONOME_HZ, 20, 20, 0)
                + struct.pack("<10I", *u32) + struct.pack("<HH", 1, 0))

    def command(self, op, args=b"", timeout=1.0):
        from .test_health import HEALTH_FMT, HEALTH_VER, Health
        self.clock.t += 0.0005
        if self.running:
            self.lit_s += self.clock.t - self.t_last
        self.t_last = self.clock.t
        args = bytes(args)
        self.sent.append(op)
        self.args.append(args)
        ok = lambda payload=b"": (0, op, payload, [])    # noqa: E731
        if op == GET_CONTROLLER_INFO_CMD:
            return ok(_info(self.features))
        if op == SET_OPERATING_MODE_CMD:
            if self.running:
                return 1, op, b"Stop display first", []
            self.op_mode = args[0]
            return ok(self._mode())
        if op == GET_OPERATING_MODE_CMD:
            return ok(self._mode())
        if op == GET_ACTIVE_ROWS_CMD:
            return ok(bytes([2, 4, 10, 1]))
        if op == STOP_DISPLAY_CMD:
            self.running, self.state, self.ao = False, 0, 0
            return ok()
        if op == sampler_bench.GET_FIRMWARE_VERSION_CMD:
            return ok(bytes([1, 4, 10, 0]) + b"simsha00" + b"2026-12-30" + b"sim".ljust(24, b"\0"))
        if op == sampler_bench.GET_ANALOG_CAL_CMD:
            ch = struct.pack("<BHhHhHI", 0, 0, 0, 0, 0, 20, 0)
            return ok(bytes([2, 12, 0, self.cal_flags]) + ch + ch)
        if op == sampler_bench.SET_ANALOG_CAL_CMD:
            ch, action = args[0], args[1]
            bits = 0x06 if ch == 1 else 0x18
            if action == sampler_bench.ACTION_DISCARD:
                self.cal_flags &= ~bits
                return ok()
            assert action == sampler_bench.ACTION_SAMPLE_A, "the script stores nothing"
            self.cal_flags |= bits & 0x0A
            self.clock.t += 0.2
            if self.lose_cal_reply:
                raise TimeoutError("no reply")
            c = round(2078 + self.ao * 1061 / 5000) + self.cal_mean_offset
            return ok(struct.pack("<BBHHHHH", ch, 0, c * 16, 30, c - 4, c + 4, 1024))
        if op == GET_HEALTH_CMD:
            h = Health._make([0] * len(Health._fields))._replace(
                ver=HEALTH_VER, state=self.state, uptime_ms=int((self.clock.t - self.t_boot) * 1000))
            return ok(struct.pack(HEALTH_FMT, *h))
        if op == sampler_bench.SET_METRONOME_CMD:
            self.t_clear, self.lit_s_clear, self.ghosts = self.clock.t, self.lit_s, 0
            return ok(self._counters())
        if op == sampler_bench.GET_METRONOME_CMD:
            self.ghosts += self.ghost_frames         # a display that came and went since the last read
            return ok(self._counters(self.held_ctr))     # held since the counters were cleared
        if op == sampler_bench.GET_ANALOG_SAMPLES_CMD:
            first, count = struct.unpack("<IB", args)
            now = int((self.clock.t - self.t_boot) * self.sample_hz)
            if first == mc.SAMPLES_LATEST:
                first = max(now - 1, 0)
            n = max(0, min(count, mc.SAMPLES_MAX, now - first))
            flags = self.sample_flags | (self.window_sample_flags if self.in_window else 0)
            body = b"".join(struct.pack("<hhHB", self._mv(1.0, first + i), self._mv(self.ai2_gain, first + i),
                                        self._supply_ma(first + i), flags) for i in range(n))
            self.sample_requests += 1
            present = self.drop_supply_after is None or self.sample_requests <= self.drop_supply_after
            return ok(struct.pack("<BBIIB", 1, 4 if present else 0, first if self.bad_next and n else now, first, n) + body)
        if op == sampler_bench.GET_POWER_INPUT_CMD:
            n = int((self.clock.t - self.t_win) * 1000 * self.window_per_ms)
            self.t_win, self.in_window = self.clock.t, not self.in_window
            # The firmware weighs a 1 ms value by its conversions: of 8 in 7 ms, 2 are of the millisecond with two.
            ma = self._supply_ma() + self.supply_phase_ma * (2 / 8 if self.window_weighted else 1 / 7)
            c = round(ma / sampler_bench.SUPPLY_MA_PER_COUNT) if self.window_counts is None else self.window_counts
            return ok(struct.pack("<IIHH", n, n * c, max(c - 4, 0), c + 5 if c else 0))
        if op == sampler_bench.SET_AO_VOLTAGE_CMD:
            self.ao = struct.unpack("<H", args)[0]
            self.ao_seen.append(self.ao)
            return ok()
        if op == sampler_bench.GET_ANALOG_IN_RAW_CMD:
            c = round(2078 + self.ao * 1061 / 5000)
            return ok(struct.pack("<HH", c, c))
        if op == sampler_bench.GET_ANALOG_IN_CMD:
            return ok(struct.pack("<hhB", self._mv(1.0, 1), self._mv(self.ai2_gain, 1), 4))
        if op == sampler_bench.ALL_ON_CMD:
            self.running, self.state, self.all_on_range = True, 1, args[0]
            return ok()
        raise AssertionError(f"sampler_bench sent 0x{op:02X}: unknown to the firmware (error glyph on the panels)")


def _sampler(monkeypatch, tmp_path, sim, *argv, raises=SystemExit):
    import time as real_time
    monkeypatch.setattr(bench_session, "LOG_DIR", tmp_path)
    monkeypatch.setattr(bench_session, "SerialTransport", lambda port: sim)
    monkeypatch.setattr(sampler_bench, "LOG_DIR", tmp_path)
    monkeypatch.setattr(sampler_bench, "time", SimpleNamespace(monotonic=sim.clock.monotonic, sleep=sim.clock.sleep,
                                                               strftime=real_time.strftime))
    monkeypatch.setattr(sys, "argv", ["sampler_bench.py", "fake", "--label", "t", *argv])
    with pytest.raises(raises) as e:
        sampler_bench.main()
    log = next(tmp_path.glob("sampler_bench_t_*.txt")).read_text()
    raw = next(tmp_path.glob("sampler_bench_t_*.csv")).read_text().splitlines()
    return (e.value.code if raises is SystemExit else None), log, raw


READS_BEFORE_A_REFUSAL = [GET_CONTROLLER_INFO_CMD, GET_OPERATING_MODE_CMD, GET_ACTIVE_ROWS_CMD]
SAMPLER_WRITES = {STOP_DISPLAY_CMD, SET_OPERATING_MODE_CMD, sampler_bench.SET_AO_VOLTAGE_CMD, sampler_bench.SET_METRONOME_CMD,
                  sampler_bench.SET_ANALOG_CAL_CMD, sampler_bench.ALL_ON_CMD}
QUICK = ("--no-display", "--no-cal-sample")


def _cal_actions(sim):
    return [(a[0], a[1]) for op, a in zip(sim.sent, sim.args) if op == sampler_bench.SET_ANALOG_CAL_CMD]


def _failed(log, what):
    return any(line.lstrip().startswith("FAIL") and what in line for line in log.splitlines())


def test_sampler_bench_passes_on_a_sound_controller(monkeypatch, tmp_path):
    sim = SimArena()
    code, log, raw = _sampler(monkeypatch, tmp_path, sim)
    assert code == 0 and "ALL PASS" in log and "FAIL" not in log, log
    assert "firmware: sha simsha00" in log
    # One sample and one discard per input, in that order; nothing that stores (2, 3, 0xFF).
    assert _cal_actions(sim) == [(1, 0), (1, 4), (2, 0), (2, 4)] and sim.cal_flags == 0
    assert sim.ao_seen == [0, 1000, 2000, 3000, 4000, 5000, 2500]
    assert not sim.running and sim.all_on_range == 4 and sim.sent.count(sampler_bench.ALL_ON_CMD) == 1
    # Raw file: a header and a row per sample of the nine records and the two window seconds, seven fields each.
    assert raw[0] == "condition,sample_no,ai1_mv,ai2_mv,supply_ma,flags,request" and len(raw) > 45000
    assert all(len(r.split(",")) == 7 for r in raw)


def test_sampler_bench_passes_over_a_tick_counter_wrap(monkeypatch, tmp_path):
    # The tick counter runs on over a clear and wraps every 6.2 days at 8 kHz.
    sim = SimArena(tick_offset=2 ** 32 - 30 * 8000 - 100_000)       # wraps 12.5 s into the run
    assert _sampler(monkeypatch, tmp_path, sim, *QUICK)[0] == 0


def test_sampler_bench_refuses_a_running_display_with_reads_only(monkeypatch, tmp_path):
    # A display that runs is another user's: reads, no Stop, no mode write, and it still runs.
    sim = SimArena(running=True)
    code, log, raw = _sampler(monkeypatch, tmp_path, sim)
    assert sim.sent == READS_BEFORE_A_REFUSAL and sim.running
    assert code == 2 and "a display is running" in log and "ALL PASS" not in log
    assert raw == ["condition,sample_no,ai1_mv,ai2_mv,supply_ma,flags,request"]     # written also for an aborted run


def test_sampler_bench_sends_nothing_when_the_reads_fail_midway(monkeypatch, tmp_path):
    # The terminal goes away while preflight prints what it found, with somebody's display
    # running: the session's end must not send Stop (it would, were the session not read-only
    # until the script's own first Stop).
    sim = SimArena(running=True)
    say = bench_session.Session.say

    def broken(self, line):
        if line.startswith("found:"):
            raise BrokenPipeError("terminal closed")
        say(self, line)
    monkeypatch.setattr(bench_session.Session, "say", broken)
    _sampler(monkeypatch, tmp_path, sim, raises=BrokenPipeError)
    assert sim.sent == READS_BEFORE_A_REFUSAL and sim.running


@pytest.mark.parametrize("kw,what", [
    (dict(features=(1 << 14) | (1 << 15)), "no supply current input"),      # not the arena_10-10 v2
    (dict(features=(1 << 15) | (1 << 16)), "no brightness range byte"),
    (dict(cal_flags=0x80 | 0x01), None),                        # other flag bits are no reason to refuse
])
def test_sampler_bench_refusals_send_reads_only(monkeypatch, tmp_path, kw, what):
    sim = SimArena(**kw)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim, *QUICK)
    if what is None:
        assert code == 0
    else:
        assert code == 2 and what in log and "only reads were sent" in log
        assert not SAMPLER_WRITES & set(sim.sent)


@pytest.mark.parametrize("kw,failed", [
    (dict(ai2_gain=0.005), "both inputs follow Analog Out"),            # Analog In 2 nearly disconnected: 5 counts of span
    (dict(ai2_gain=0.8), "both inputs follow Analog Out"),              # a tee gives both inputs the same span
    (dict(sample_hz=800), "1000 samples and 8000 ticks a second"),      # a sampler that is slow, with counters that agree
    (dict(window_per_ms=0.01), "0x9B window has the count"),
    (dict(window_per_ms=1.0), "0x9B window has the count"),             # every tick or one in eight, not one in seven
    (dict(window_counts=0), "0x9B window has the mean"),                # the right count of nothing
    (dict(window_counts=700), "0x9B window has the mean"),              # 1147 mA in the window, 890 mA in the samples
    (dict(supply_phase_ma=400, window_weighted=False), "0x9B window has the mean"),  # a window that weighs every value alike
    (dict(window_sample_flags=mc.SAMPLE_CLIP_2), "0x9B window has the count"),  # clipped only while the window is read
    (dict(held_ctr=3), "no sample held or clipped"),                    # the counter, with no held sample in the replies
    (dict(sample_flags=mc.SAMPLE_HELD_SUPPLY), "no sample held or clipped"),
    (dict(sample_flags=mc.SAMPLE_CLIP_2), "no sample held or clipped"),
])
def test_sampler_bench_does_not_pass_a_fault(monkeypatch, tmp_path, kw, failed):
    code, log, _ = _sampler(monkeypatch, tmp_path, SimArena(**kw), *QUICK)
    assert code in (1, 2) and "ALL PASS" not in log and _failed(log, failed), log


def test_sampler_bench_old_supply_schedule_needs_its_flag(monkeypatch, tmp_path):
    sim = SimArena(window_per_ms=1.0)
    assert _sampler(monkeypatch, tmp_path, sim, *QUICK, "--supply-per-ms", "1")[0] == 0


def test_sampler_bench_stops_at_the_first_record_without_samples(monkeypatch, tmp_path):
    # No measurement: the sweep must not go on to drive higher levels into the inputs.
    sim = SimArena(sample_hz=0)
    code, log, raw = _sampler(monkeypatch, tmp_path, sim)
    assert code == 2 and "the record is not complete" in log and "ALL PASS" not in log
    assert sim.ao_seen == [0] and sampler_bench.ALL_ON_CMD not in sim.sent and not _cal_actions(sim)


def test_sampler_bench_weighs_the_supply_values_like_the_window(monkeypatch, tmp_path):
    # 400 mA more in the millisecond with two supply conversions: the window's mean is 100 mA
    # above the level, the plain mean of the samples 57 mA. Only the weighed mean agrees.
    assert _sampler(monkeypatch, tmp_path, SimArena(supply_phase_ma=400), *QUICK)[0] == 0


@pytest.mark.parametrize("after", [1, 900])      # right after the reads before the run; in the middle of a record
def test_sampler_bench_stops_when_the_supply_flag_goes_away(monkeypatch, tmp_path, after):
    sim = SimArena(drop_supply_after=after)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim)
    assert code == 2 and "are not those found before the run" in log
    assert sampler_bench.ALL_ON_CMD not in sim.sent and not _cal_actions(sim)


def test_sampler_bench_stops_on_a_reply_the_store_cannot_give(monkeypatch, tmp_path):
    sim = SimArena(bad_next=True)       # samples in a reply whose header says none are stored yet
    code, log, _ = _sampler(monkeypatch, tmp_path, sim)
    assert code == 2 and "the next one to be stored is" in log and sim.ao_seen == [0]


@pytest.mark.parametrize("kw,what", [
    (dict(ai2_gain=0.005), "do not follow Analog Out"),
    (dict(sample_flags=mc.SAMPLE_CLIP_1), "a check failed"),       # clipped inputs: the sweep ends at its first level
    (dict(held_ctr=3), "a check failed"),
])
def test_sampler_bench_drives_nothing_more_after_a_failed_check(monkeypatch, tmp_path, kw, what):
    sim = SimArena(**kw)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim)
    assert code == 2 and what in log and "ALL PASS" not in log
    assert sampler_bench.ALL_ON_CMD not in sim.sent and not _cal_actions(sim)
    assert sim.ao_seen == ([0] if what == "a check failed" else [0, 1000, 2000, 3000, 4000, 5000])


def test_sampler_bench_takes_no_second_calibration_sample_after_a_failed_one(monkeypatch, tmp_path):
    sim = SimArena(cal_mean_offset=40)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim)
    assert code == 2 and _failed(log, "0xA6 sample of Analog In 1 agrees")
    assert _cal_actions(sim) == [(1, 0), (1, 4)] and sampler_bench.ALL_ON_CMD not in sim.sent


@pytest.mark.parametrize("kw,failed", [
    (dict(lit_extra_ma=0), "all-on draws more supply current"),         # frames counted, no panel lit
])
def test_sampler_bench_does_not_pass_a_fault_of_the_later_steps(monkeypatch, tmp_path, kw, failed):
    code, log, _ = _sampler(monkeypatch, tmp_path, SimArena(**kw))
    assert code in (1, 2) and "ALL PASS" not in log and _failed(log, failed), log


def test_sampler_bench_leaves_waiting_calibration_points_alone(monkeypatch, tmp_path):
    # A discard takes every waiting point of the input: with a point waiting, no 0xA6 at all.
    sim = SimArena(cal_flags=0x02)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim, "--no-display")
    assert code == 0 and "left out" in log and not _cal_actions(sim) and sim.cal_flags == 0x02


def test_sampler_bench_discards_after_a_lost_calibration_reply(monkeypatch, tmp_path):
    # The controller keeps the point before it answers: with the answer lost, the discard still goes out.
    sim = SimArena(lose_cal_reply=True)
    _, log, raw = _sampler(monkeypatch, tmp_path, sim, raises=TimeoutError)
    assert _cal_actions(sim) == [(1, 0), (1, 4)] and sim.cal_flags == 0
    assert "ABORTED" in log and "ALL PASS" not in log and len(raw) > 28000      # the records until then are kept


def test_sampler_bench_keeps_the_samples_of_an_interrupted_record(monkeypatch, tmp_path):
    sim = SimArena()
    command, calls = sim.command, [0]

    def dies(op, args=b"", timeout=1.0):
        if op == sampler_bench.GET_ANALOG_SAMPLES_CMD:
            calls[0] += 1
            if calls[0] == 300:
                raise TimeoutError("unplugged")
        return command(op, args, timeout)
    sim.command = dies
    _, log, raw = _sampler(monkeypatch, tmp_path, sim, raises=TimeoutError)
    assert len(raw) > 1000 and "ABORTED" in log


def _with(sim, hook):
    """Let `hook(op, args)` act on the simulated controller before each command: another tool."""
    command = sim.command

    def wrapped(op, args=b"", timeout=1.0):
        r = hook(op, bytes(args))
        return r if r is not None else command(op, args, timeout)
    sim.command = wrapped
    return sim


def _starts_a_display_at_2v(sim):
    def hook(op, args):
        if op == sampler_bench.SET_AO_VOLTAGE_CMD and args == struct.pack("<H", 2000):
            sim.running, sim.state = True, 2
    return _with(sim, hook)


def test_sampler_bench_leaves_another_tools_display_running(monkeypatch, tmp_path):
    # A display that somebody starts while this script has the display stopped is not this
    # script's: the run ends and nothing more is sent. No Stop, and no setting is written back.
    sim = _starts_a_display_at_2v(SimArena())
    code, log, _ = _sampler(monkeypatch, tmp_path, sim)
    assert code == 2 and "frames were sent with the display stopped" in log
    assert sim.running and sim.sent.count(STOP_DISPLAY_CMD) == 1 and SET_OPERATING_MODE_CMD not in sim.sent
    assert sim.ao_seen == [0, 1000, 2000]


def test_sampler_bench_leaves_it_running_also_when_the_next_read_fails(monkeypatch, tmp_path):
    # The counters already show the other display; the health read that would confirm it is lost.
    sim = _starts_a_display_at_2v(SimArena())

    def hook(op, args):
        if op == GET_HEALTH_CMD and sim.running:
            raise TimeoutError("no reply")
    _with(sim, hook)
    _sampler(monkeypatch, tmp_path, sim, raises=TimeoutError)
    assert sim.running and sim.sent.count(STOP_DISPLAY_CMD) == 1 and SET_OPERATING_MODE_CMD not in sim.sent


def test_sampler_bench_leaves_a_display_that_starts_before_the_mode_is_selected(monkeypatch, tmp_path):
    # Started between the last stopped check and 0x1D: the firmware refuses the mode, and the
    # display is not this script's.
    sim = SimArena()

    def hook(op, args):
        if op == SET_OPERATING_MODE_CMD:
            sim.running, sim.state = True, 2
    _with(sim, hook)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim, "--no-cal-sample")
    assert code == 2 and sim.running and sim.sent.count(STOP_DISPLAY_CMD) == 1
    assert sampler_bench.ALL_ON_CMD not in sim.sent


def test_sampler_bench_does_not_write_over_a_mode_another_tool_selected(monkeypatch, tmp_path):
    sim = SimArena()

    def hook(op, args):
        if op == sampler_bench.SET_AO_VOLTAGE_CMD and args == struct.pack("<H", 3000):
            sim.op_mode = mc.MODE_TWO_PHOTON
    _with(sim, hook)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim)
    assert code == 2 and "the settings changed" in log and sim.op_mode == mc.MODE_TWO_PHOTON
    assert sim.sent.count(STOP_DISPLAY_CMD) == 1 and SET_OPERATING_MODE_CMD not in sim.sent


def test_sampler_bench_sees_a_display_that_came_and_went(monkeypatch, tmp_path):
    # Frames in a stopped record, with the display stopped again when the record ends.
    sim = SimArena(ghost_frames=200)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim)
    assert code == 2 and "200 frames" in log and sim.ao_seen == [0] and sim.sent.count(STOP_DISPLAY_CMD) == 1


def test_sampler_bench_stops_its_own_all_on_at_once_when_the_range_is_wrong(monkeypatch, tmp_path):
    # With all-on the light may be this script's: the session's Stop goes out, the mode is not
    # rewritten. A range other than the one asked for is seen before the 15 s record, not after.
    sim = SimArena()
    command = sim.command

    def other_tool(op, args=b"", timeout=1.0):
        r = command(op, args, timeout)
        if op == sampler_bench.ALL_ON_CMD:
            sim.all_on_range = 2
        return r
    sim.command = other_tool
    code, log, _ = _sampler(monkeypatch, tmp_path, sim, "--no-cal-sample")
    assert code == 2 and "all-on range 2, 4 was asked for" in log and "NOT restored" in log
    assert not sim.running and sim.sent[-2:] == [STOP_DISPLAY_CMD, GET_OPERATING_MODE_CMD]
    assert sim.lit_s < 1.0


def test_sampler_bench_fails_when_the_inputs_leave_their_level_under_all_on(monkeypatch, tmp_path):
    sim = SimArena()

    def hook(op, args):
        if sim.running:
            sim.ao = 0
    _with(sim, hook)
    code, log, _ = _sampler(monkeypatch, tmp_path, sim, "--no-cal-sample")
    assert code == 1 and _failed(log, "both inputs stay at the level") and not sim.running


def test_sampler_bench_counts_of_inverts_the_conversion():
    # Not calibrated: the firmware's nominal scale, (counts / 4095 - 0.5) * 20 V.
    none = dict(valid=0)
    for counts in (0, 1000, 2047.5, 4095):
        mv = (counts / 4095 - 0.5) * 20000
        assert abs(sampler_bench.counts_of(mv, none) - counts) < 1e-6
    # Calibrated: the straight line through the two stored points.
    cal = dict(valid=1, raw_a=2000.0, mv_a=-500, raw_b=3000.0, mv_b=4500)
    assert sampler_bench.counts_of(-500, cal) == 2000.0 and sampler_bench.counts_of(4500, cal) == 3000.0
    assert abs(sampler_bench.counts_of(2000, cal) - 2500.0) < 1e-9


def test_sampler_bench_parse_cal():
    ch1 = struct.pack("<BHhHhHI", 1, 2000 * 16, -500, 3000 * 16, 4500, 20, 1700000000)
    ch2 = struct.pack("<BHhHhHI", 0, 0, 0, 0, 0, 35, 0)
    rec = sampler_bench.parse_cal(bytes([2, 12, 1, 0x05]) + ch1 + ch2)
    assert (rec["version"], rec["adc_bits"], rec["flags"]) == (2, 12, 0x05)
    assert rec["ch"][0] == dict(valid=1, raw_a=2000.0, mv_a=-500, raw_b=3000.0, mv_b=4500, deadband=20, time=1700000000)
    assert rec["ch"][1]["valid"] == 0 and rec["ch"][1]["deadband"] == 35
    with pytest.raises(bench_session.BenchError):
        sampler_bench.parse_cal(bytes(33))
    bad = struct.pack("<BHhHhHI", 1, 2000 * 16, 500, 2000 * 16, 4500, 20, 0)
    with pytest.raises(bench_session.BenchError):
        sampler_bench.parse_cal(bytes([2, 12, 1, 0]) + bad + ch2)      # valid with two equal points


# --- scripts/analog_cal.py: the mark "repeat the calibration of Analog In 2" (0xA7 flags bit 6)

def _analog_cal():
    scripts = str(Path(__file__).resolve().parent.parent / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    return importlib.import_module("analog_cal")


def _cal_record(flags, ch2_valid=1):
    # Counts of a real board: about 4.84 mV per count, inside the firmware's limits for a pair.
    ch1 = struct.pack("<BHhHhHI", 1, 1034 * 16, -5000, 3102 * 16, 5000, 20, 1700000000)
    ch2 = struct.pack("<BHhHhHI", ch2_valid, 1034 * 16, -5000, 3102 * 16, 5000, 20, 0)
    return bytes([2, 12, 1, flags]) + ch1 + ch2


def test_analog_cal_repeat_mark(capsys):
    ac = _analog_cal()
    rec = ac.parse_record(_cal_record(0x40))
    assert ac.repeat_calibration(rec, 2) and not ac.repeat_calibration(rec, 1)
    ac.show(rec)
    out = capsys.readouterr().out
    assert "REPEAT ITS CALIBRATION" in out and out.count("CALIBRATED (driven points)") == 2

    # With the other flags: one EEPROM copy, SD mirror, held points of both inputs.
    rec = ac.parse_record(_cal_record(0x40 | 0x20 | 0x01 | 0x1E))
    ac.show(rec)
    out = capsys.readouterr().out
    assert "REPEAT ITS CALIBRATION" in out and "only one good EEPROM copy" in out and out.count("held in RAM: AB") == 2

    # Every other flag set, the mark not: no hint.
    rec = ac.parse_record(_cal_record(0x3F))
    assert not ac.repeat_calibration(rec, 2)
    ac.show(rec)
    assert "REPEAT" not in capsys.readouterr().out


def test_analog_cal_verify_logs_the_mark(tmp_path, monkeypatch, capsys):
    """A residual within the limits passes, and the log still says the calibration is to be repeated."""
    ac = _analog_cal()
    sent = []

    class FakePort:
        def __init__(self, port):
            pass

        def open(self):
            pass

        def close(self):
            pass

        def command(self, op, data=b""):
            sent.append(op)
            if op == ac.GET_FW:
                return 0, op, bytes(4) + b"abcdef12" + bytes(4), None
            if op == ac.GET_CAL:
                return 0, op, _cal_record(0x40), None
            if op == ac.GET_AIN:
                return 0, op, struct.pack("<hhB", 3, 5, 0x03), None       # 5 mV on Analog In 2, both calibrated
            if op == ac.GET_RAW:
                return 0, op, struct.pack("<HH", 2048, 2049), None
            raise AssertionError(f"unexpected opcode 0x{op:02X}")

    monkeypatch.setattr(ac, "SerialTransport", FakePort)
    log = tmp_path / "verify.jsonl"
    for ch, want in ((2, True), (1, False)):
        monkeypatch.setattr(sys, "argv", ["analog_cal.py", "PORT", "verify", str(ch), "0", "--log", str(log)])
        ac.main()
        row = __import__("json").loads(log.read_text().splitlines()[-1])
        assert row["pass"] is True and row["calibrated"] is True and row["repeat_calibration"] is want
        assert ("REPEAT ITS CALIBRATION" in capsys.readouterr().out) is want
    assert ac.SET_CAL not in sent


# ---- the unattended-night tools (overnight_suite, overnight_soak, cal_keep_mark, opcode_sweep) ---

overnight_suite = importlib.import_module("overnight_suite")
overnight_soak = importlib.import_module("overnight_soak")
cal_keep_mark = importlib.import_module("cal_keep_mark")
opcode_sweep = importlib.import_module("opcode_sweep")


def test_suite_never_formats_the_sd_card_without_being_told():
    sd = overnight_suite.SD_FORMAT
    assert "test_sd_files.py" in sd and len(sd) >= 2          # every file that names the format command
    files, problem = overnight_suite.choose_files(None, set())
    assert files is None and "--only" in problem               # no list, no run
    files, problem = overnight_suite.choose_files("all", set())
    assert problem is None and files and not set(files) & set(sd)
    # naming such a file is no way around it, however the path is spelled
    for name in (sd[0], f"./{sd[0]}", f"../tests/{sd[0]}", f"tests/{sd[0]}", str(Path("tests").resolve() / sd[0])):
        files, problem = overnight_suite.choose_files(f"test_health.py,{name}", set())
        assert files is None and name in problem, name
    files, problem = overnight_suite.choose_files(sd[0], set(), ["--full-brightness", "--network"])
    assert files is None and "--sd" in problem


def test_suite_gates_full_brightness_and_network_files():
    o = overnight_suite
    for name in ("test_panel_reply.py", "test_panel_tail.py", "test_active_rows.py", "test_commands.py", "test_panel_inventory.py",
                 "test_stream_trigger.py", "test_trial_range.py", "test_psram_replay.py"):
        assert name in o.FULL_BRIGHTNESS, name
        assert (Path("tests") / name).is_file(), name
    for name in ("test_pr27_upload_consume.py", "test_gh16_bulk_download.py"):
        assert name in o.NETWORK, name
    assert "test_panel_inventory.py" in o.RESETS and "test_telemetry.py" in o.RESETS
    plain, _ = o.choose_files("all", set())
    assert plain and not set(plain) & set(o.SD_FORMAT + o.FULL_BRIGHTNESS + o.NETWORK)
    assert "test_gh4_trial_params_gain_duration.py" in plain and "test_health.py" in plain
    files, problem = o.choose_files("test_panel_reply.py", set())
    assert files is None and "--full-brightness" in problem
    files, problem = o.choose_files("test_pr27_upload_consume.py", set(), ["--sd", "--full-brightness"])
    assert files is None and "--network" in problem
    bright, _ = o.choose_files("all", set(), ["--full-brightness"])
    assert "test_panel_reply.py" in bright and not set(bright) & set(o.SD_FORMAT + o.NETWORK)
    # every plain file is free of an all-on with no range (what the gate is for)
    for name in plain:
        text = (Path("tests") / name).read_text()
        assert ".command(ALL_ON_CMD)" not in text, name


def test_suite_runs_the_formatting_files_last_and_knows_its_files():
    o = overnight_suite
    sd = o.SD_FORMAT
    everything = ["--sd", "--full-brightness", "--network"]
    files, _ = o.choose_files("all", set(), everything)
    assert sorted(files[-len(sd):]) == sd and not set(files[:-len(sd)]) & set(sd)
    only_sd = [n for n in sd if n not in o.FULL_BRIGHTNESS + o.NETWORK][0]
    files, _ = o.choose_files(f"{only_sd},test_health.py", set(), ["--sd"])
    assert files == ["test_health.py", only_sd]
    files, problem = o.choose_files("test_no_such_file.py", set(), everything)
    assert files is None and "test_no_such_file.py" in problem
    files, _ = o.choose_files("all", {"test_health.py"})
    assert "test_health.py" not in files
    assert o.choose_files("test_health.py", {"test_health.py"})[0] is None      # nothing left to run
    assert "test_build_matrix.py" in o.OFFLINE and "test_command_table.py" in o.OFFLINE     # host tests that name the fixture in text
    for name in o.OFFLINE + o.LEAVE_OUT:
        assert (Path("tests") / name).is_file(), name
        assert name not in files
        assert o.choose_files(name, set(), everything)[0] is None      # not a hardware test file


def test_suite_leaves_out_the_full_brightness_test():
    # all-on with no range after a reset is the boot default (range 2; range 0, full brightness,
    # on firmware before 2026-12-30): not for an unattended run
    assert any("test_display_started_before_boot_scan_cancels_it" in t for t in overnight_suite.DESELECT)
    for t in overnight_suite.DESELECT:
        path, name = t.split("::")
        assert f"def {name}(" in Path(path).read_text(), f"{t} does not exist any more"


def test_suite_timeout_ends_the_whole_process_group(tmp_path):
    # a parent that starts two children which would write a marker after the timeout; one of them
    # ignores SIGTERM (it would keep the serial port)
    time = __import__("time")
    markers = [tmp_path / "child-alive", tmp_path / "stubborn-child-alive"]
    child = tmp_path / "child.py"
    child.write_text("import signal, sys, time\n"
                     "if sys.argv[2] == 'stubborn':\n    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                     "time.sleep(8)\nopen(sys.argv[1], 'w').close()\n")
    parent = tmp_path / "parent.py"
    parent.write_text("import subprocess, sys, time\n"
                      f"subprocess.Popen([sys.executable, {str(child)!r}, {str(markers[0])!r}, 'plain'])\n"
                      f"subprocess.Popen([sys.executable, {str(child)!r}, {str(markers[1])!r}, 'stubborn'])\n"
                      "time.sleep(30)\n")
    t0 = time.monotonic()
    assert overnight_suite.run_pytest([sys.executable, str(parent)], tmp_path / "log", timeout=1.0) == -1
    assert time.monotonic() - t0 < 8.0
    time.sleep(8.5 - (time.monotonic() - t0))
    for m in markers:
        assert not m.exists(), f"{m.name}: a child of the timed-out run lived on (it would still hold the serial port)"
    assert overnight_suite.run_pytest([sys.executable, "-c", "raise SystemExit(3)"], tmp_path / "log2", timeout=20) == 3


def test_soak_closed_loop_expectation_knows_the_deadband():
    f = overnight_soak.closed_loop_fps
    assert f(2.0, 100, 20) == 20.0 and f(-1.5, -250, 20) == 37.5
    assert f(0.004, 250, 20) == 0.0 and f(-0.010, 250, 20) == 0.0       # inside the deadband: the pattern stands
    assert f(0.018, 250, 20) is None and f(-0.025, 250, 20) is None     # at its edge: not checked
    assert f(0.004, 250, 0) == pytest.approx(0.1)                        # deadband 0: nothing is cut


def test_soak_panel_reply_faults():
    clean = dict(checked=1000, match=500, empty=0, none=0, mismatch=0, absent=500)
    assert overnight_soak.reply_faults(clean) == ""
    assert "3 none" in overnight_soak.reply_faults({**clean, "none": 3})
    assert "1 mismatch" in overnight_soak.reply_faults({**clean, "mismatch": 1})
    assert "2 empty" in overnight_soak.reply_faults({**clean, "empty": 2})
    assert "no reply was checked" in overnight_soak.reply_faults({**clean, "checked": 0})
    # every position absent: checks are counted, nothing answered
    assert "no panel reply matched" in overnight_soak.reply_faults({**clean, "match": 0, "absent": 1000})


def _cal_rec(valid1, valid2):
    return {"flags": 0, "ch": [{"valid": valid1}, {"valid": valid2}]}


def test_cal_keep_mark_never_replaces_a_real_calibration():
    r = cal_keep_mark.refusal
    assert r(["status", "levels", "expect-marked", "deadband", "reset"], _cal_rec(1, 2), False) is None   # nothing written
    for steps in (["calibrate"], ["status", "clear2"], ["calibrate1"], ["clear"]):
        for rec in (_cal_rec(1, 0), _cal_rec(0, 2), _cal_rec(3, 1)):
            why = r(steps, rec, False)
            assert why and "no undo" in why
            assert r(steps, rec, True) is None
    assert r(["calibrate", "clear"], _cal_rec(0, 0), False) is None
    assert r(["calibrate", "clear"], _cal_rec(3, 3), False) is None      # the test's own approximate calibration
    assert "unknown step" in r(["calibrate", "celar"], _cal_rec(0, 0), False)
    # points held by a calibration in progress are not discarded
    held = {**_cal_rec(0, 0), "flags": 0x02}
    assert "not committed" in r(["calibrate"], held, False) and r(["status", "levels"], held, False) is None
    assert cal_keep_mark.real_calibration(_cal_rec(1, 3)) == [1] and cal_keep_mark.real_calibration(_cal_rec(3, 2)) == [2]


def test_opcode_sweep_lists_every_opcode_once():
    o = opcode_sweep
    names = o.known_opcodes()
    sent = set(o.READ0) | set(o.READ0_MAY_REFUSE) | set(o.SETTERS) | {op for op, _ in o.READN} | set(o.RESERVED)
    assert not sent & o.NEVER, "an opcode is both sent and on the never-send list"
    assert not set(names) - sent - o.NEVER - {0x00, 0x30, 0x34, 0xC3}, "an opcode of commands.h is in no list"
    for op in (0x01, 0x8F, 0x9A, 0xC8, 0xC9, 0xE0, 0xD9, 0xDD, 0xDF):   # reset, format, power input, panel programming
        assert op in o.NEVER
    assert o.GLYPH_ON_REFUSAL <= set(o.SETTERS)
    lists = [o.READ0, o.READ0_MAY_REFUSE, o.SETTERS, [op for op, _ in o.READN], o.RESERVED]
    flat = [op for lst in lists for op in lst]
    assert len(flat) == len(set(flat)), "an opcode is in two of the lists, or twice in one"


def test_cal_keep_mark_refusal_sends_reads_only(monkeypatch, capsys):
    sent = []

    class FakePort:
        def __init__(self, port):
            pass

        def open(self):
            pass

        def close(self):
            pass

        def command(self, op, data=b"", timeout=None):
            sent.append(op)
            if op == cal_keep_mark.ac.GET_FW:
                return 0, op, bytes(4) + b"abcdef12" + bytes(4), None
            if op == cal_keep_mark.ac.GET_CAL:
                return 0, op, _cal_record(0), None            # both inputs: driven points (a real calibration)
            raise AssertionError(f"0x{op:02X} was sent to a board whose calibration the run refuses to touch")

    monkeypatch.setattr(cal_keep_mark, "SerialTransport", FakePort)
    monkeypatch.setattr(sys, "argv", ["cal_keep_mark.py", "PORT", "calibrate", "clear"])
    assert cal_keep_mark.main() == 2
    assert "no undo" in capsys.readouterr().out
    assert sent == [cal_keep_mark.ac.GET_FW, cal_keep_mark.ac.GET_CAL]


@pytest.mark.parametrize("reply", [
    lambda op: (1, op, b"busy", None),                   # the read is refused
    lambda op: (0, 0x30, b"", None),                     # the reply belongs to another command
    lambda op: (0, op, bytes([1]) + bytes(24), None),    # a record of protocol version 1
])
def test_cal_keep_mark_sends_nothing_after_a_bad_preflight_read(monkeypatch, reply):
    sent = []

    class FakePort:
        def __init__(self, port):
            pass

        def open(self):
            pass

        def close(self):
            pass

        def command(self, op, data=b"", timeout=None):
            sent.append(op)
            if op == cal_keep_mark.ac.GET_FW:
                return 0, op, bytes(4) + b"abcdef12" + bytes(4), None
            return reply(op)

    monkeypatch.setattr(cal_keep_mark, "SerialTransport", FakePort)
    monkeypatch.setattr(cal_keep_mark, "IN_CONTROL", [False])
    monkeypatch.setattr(sys, "argv", ["cal_keep_mark.py", "PORT", "calibrate", "clear"])
    with pytest.raises(SystemExit) as e:
        cal_keep_mark.main()
    assert e.value.code == 2
    assert sent == [cal_keep_mark.ac.GET_FW, cal_keep_mark.ac.GET_CAL]


def test_suite_stops_and_reports_when_stop_is_refused(monkeypatch, tmp_path):
    o = overnight_suite
    ran = []
    answers = iter([("sha", 10.0, 0, True), ("sha", 11.0, 0, True), ("sha", 20.0, 0, False), ("sha", 21.0, 0, True)])
    monkeypatch.setattr(o, "health", lambda port: next(answers))
    monkeypatch.setattr(o, "run_pytest", lambda cmd, log, timeout: ran.append(cmd[3]) or 0)
    monkeypatch.setattr(o, "counts", lambda xml: ({"tests": 3, "failures": 0, "errors": 0, "skipped": 0}, []))
    monkeypatch.setattr(o.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["overnight_suite.py", "PORT", "--out", str(tmp_path / "run"),
                                      "--only", "test_health.py,test_firmware_version.py"])
    assert o.main() == 2
    assert ran == ["tests/test_health.py"]                 # the second file is not started
    text = (tmp_path / "run" / "suite-summary.txt").read_text()
    assert "STOP REFUSED" in text and "Stop accepted" in text.splitlines()[-1]
    # the same folder is not written over
    assert o.main() == 2 and ran == ["tests/test_health.py"]


def test_suite_fails_a_file_in_which_nothing_ran_and_stops_at_the_end_of_an_interrupt(monkeypatch, tmp_path):
    o = overnight_suite
    stops = []
    monkeypatch.setattr(o, "health", lambda port: stops.append(1) or ("sha", 10.0 * len(stops), 0, True))
    monkeypatch.setattr(o, "run_pytest", lambda cmd, log, timeout: 0)
    monkeypatch.setattr(o, "counts", lambda xml: ({"tests": 3, "failures": 0, "errors": 0, "skipped": 3}, []))
    monkeypatch.setattr(o.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["overnight_suite.py", "PORT", "--out", str(tmp_path / "a"), "--only", "test_health.py"])
    assert o.main() == 1
    assert "NO TEST RAN" in (tmp_path / "a" / "suite-summary.txt").read_text()

    def interrupted(cmd, log, timeout):
        raise KeyboardInterrupt
    monkeypatch.setattr(o, "run_pytest", interrupted)
    monkeypatch.setattr(sys, "argv", ["overnight_suite.py", "PORT", "--out", str(tmp_path / "b"), "--only", "test_health.py"])
    n = len(stops)
    with pytest.raises(KeyboardInterrupt):
        o.main()
    assert len(stops) == n + 3                             # at the start, before the file, and at the end
    assert "Stop accepted" in (tmp_path / "b" / "suite-summary.txt").read_text()


# ---- sd_restore ---------------------------------------------------------------------------------

sd_restore = importlib.import_module("sd_restore")


class FakeCard:
    """The pattern files of a card, numbered by sorted name as the firmware does."""

    def __init__(self, files, fail_write=None):
        self.files, self.temp, self.ops, self.fail_write = dict(files), None, [], fail_write

    def open(self): pass
    def close(self): pass
    def _names(self): return sorted(self.files)

    def command(self, op, args=b"", timeout=1.0):
        from .commands import DELETE_PATTERN_FILE_CMD, GET_FILE_COUNT_CMD, GET_PATTERN_FILENAME_CMD
        if op == GET_FILE_COUNT_CMD:
            return 0, op, struct.pack("<H", len(self.files)), []
        if op == GET_PATTERN_FILENAME_CMD:
            name = self._names()[struct.unpack("<H", args)[0] - 1].encode()
            return 0, op, bytes([len(name)]) + name, []
        if op == DELETE_PATTERN_FILE_CMD:
            name = self._names()[struct.unpack("<H", args)[0] - 1]
            self.ops.append(("delete", name))
            del self.files[name]
        return 0, op, b"", []

    def upload_file(self, idx, data, timeout=30.0):
        name = "(new)" if idx == 0 else self._names()[idx - 1]
        self.ops.append(("write", name))
        if self.fail_write == name or (idx == 0 and self.fail_write == "(new)"):
            if idx:
                del self.files[name]            # the firmware removes the old file first
            return 3, 0x85, b"", []
        if idx == 0:
            self.temp = bytes(data)
        else:
            self.files[name] = bytes(data)
        return 0, 0x85, b"", []

    def rename_file(self, idx, name, timeout=5.0):
        self.files[name], self.temp = self.temp, None
        return 0, 0x83, struct.pack("<H", self._names().index(name) + 1), []

    def download_file(self, idx, timeout=30.0):
        return 0, 0x84, self.files[self._names()[idx - 1]], []


def _backup_folder(tmp_path, files):
    import hashlib
    d = tmp_path / "backup"
    d.mkdir()
    lines = []
    for i, (name, data) in enumerate(sorted(files.items()), 1):
        (d / name).write_bytes(data)
        lines.append(f"{i:2d} {name:24s} status 0 {len(data):8d} B sha1 {hashlib.sha1(data).hexdigest()[:12]} 0.0 s")
    (d / "INDEX.txt").write_text("\n".join(lines) + "\n")
    return d


WANT = {"a.pat": b"AAAA", "b.pat": b"BBBBBB", "c.pat": b"C"}


@pytest.mark.parametrize("damage", ["drop a line", "junk line", "failed download", "name twice", "file missing",
                                    "file changed", "empty", "name with a space"])
def test_sd_restore_sends_nothing_for_an_index_that_is_not_whole(tmp_path, monkeypatch, capsys, damage):
    d = _backup_folder(tmp_path, WANT)
    lines = (d / "INDEX.txt").read_text().splitlines()
    if damage == "drop a line":
        lines = [lines[0], lines[2]]
    elif damage == "junk line":
        lines.insert(1, "download of b.pat timed out")
    elif damage == "failed download":
        lines[1] = lines[1].replace("status 0", "status 3")
    elif damage == "name twice":
        lines[2] = lines[2].replace("c.pat", "a.pat")
    elif damage == "file missing":
        (d / "b.pat").unlink()
    elif damage == "file changed":
        (d / "b.pat").write_bytes(b"BBBBBx")
    elif damage == "empty":
        lines = []
    elif damage == "name with a space":
        lines[1] = lines[1].replace("b.pat", "b b.pat")
    (d / "INDEX.txt").write_text("\n".join(lines) + ("\n" if lines else ""))

    def no_port(port):
        raise AssertionError("the port was opened")
    monkeypatch.setattr(sd_restore, "SerialTransport", no_port)
    assert sd_restore.main(["PORT", "restore", str(d), "--prune"]) == 2
    assert "nothing sent" in capsys.readouterr().out


def test_sd_restore_writes_first_and_deletes_only_when_told(tmp_path, monkeypatch, capsys):
    d = _backup_folder(tmp_path, WANT)
    card = FakeCard({"a.pat": b"AAAA", "b.pat": b"other", "x.pat": b"X", "y.pat": b"Y"})
    monkeypatch.setattr(sd_restore, "SerialTransport", lambda port: card)
    # Without --prune: the files of the index are put back, the others stay, and it is not a pass.
    assert sd_restore.main(["PORT", "restore", str(d)]) == 1
    assert card.ops == [("write", "b.pat"), ("write", "(new)")]
    assert card.files == {**WANT, "x.pat": b"X", "y.pat": b"Y"}
    assert "--prune deletes them" in capsys.readouterr().out
    # With --prune and one name kept: one deletion, after the writes.
    card.ops.clear()
    assert sd_restore.main(["PORT", "restore", str(d), "--prune", "--keep", "y.pat"]) == 0
    assert card.ops == [("delete", "x.pat")]
    assert card.files == {**WANT, "y.pat": b"Y"}
    assert "RESTORED" in capsys.readouterr().out


@pytest.mark.parametrize("fails", ["b.pat", "(new)"])
def test_sd_restore_deletes_nothing_after_a_write_that_failed(tmp_path, monkeypatch, capsys, fails):
    d = _backup_folder(tmp_path, WANT)
    card = FakeCard({"a.pat": b"AAAA", "b.pat": b"other", "x.pat": b"X"}, fail_write=fails)
    monkeypatch.setattr(sd_restore, "SerialTransport", lambda port: card)
    assert sd_restore.main(["PORT", "restore", str(d), "--prune"]) == 2
    assert not [op for op in card.ops if op[0] == "delete"]
    assert "x.pat" in card.files and "ABORTED" in capsys.readouterr().out


def test_sd_restore_backup_round_trip(tmp_path, monkeypatch, capsys):
    card = FakeCard(WANT)
    monkeypatch.setattr(sd_restore, "SerialTransport", lambda port: card)
    d = tmp_path / "new"
    assert sd_restore.main(["PORT", "backup", str(d)]) == 0
    assert sd_restore.read_index(str(d)) == {n: (len(v), __import__("hashlib").sha1(v).hexdigest()[:12]) for n, v in WANT.items()}
    assert sd_restore.main(["PORT", "backup", str(d)]) == 2          # never into a folder that holds something
    card.files = {"b.pat": b"zz", "q.pat": b"Q"}
    assert sd_restore.main(["PORT", "restore", str(d), "--prune"]) == 0
    assert card.files == WANT
    # the index tonight's backup wrote reads as a whole index
    real = BENCH / "logs" / "overnight-2026-12-30" / "sd-backup"
    if real.is_dir():
        assert len(sd_restore.read_index(str(real))) == 20


@pytest.mark.parametrize("damage", ["last line lost", "last line and its file lost", "path in a name", "long name", "empty file"])
def test_sd_restore_sees_an_index_that_lost_its_end(tmp_path, monkeypatch, capsys, damage):
    card = FakeCard(WANT)
    monkeypatch.setattr(sd_restore, "SerialTransport", lambda port: card)
    d = tmp_path / "made"
    assert sd_restore.main(["PORT", "backup", str(d)]) == 0
    lines = (d / "INDEX.txt").read_text().splitlines()
    assert lines[-1] == "# end: 3 files"
    if damage == "last line lost":                 # cut short: no end line, c.pat's line gone, its file still there
        lines = lines[:2]
    elif damage == "last line and its file lost":  # the count of the end line says what is missing
        lines = lines[:2] + lines[3:]
        (d / "c.pat").unlink()
    elif damage == "path in a name":
        lines[1] = lines[1].replace("b.pat", "../b.pat")
    elif damage == "long name":
        lines[1] = lines[1].replace("b.pat", "b" * 64)
    elif damage == "empty file":
        lines[1] = lines[1].replace("       6 B", "       0 B")
    (d / "INDEX.txt").write_text("\n".join(lines) + "\n")
    card.ops.clear()

    def no_port(port):
        raise AssertionError("the port was opened")
    monkeypatch.setattr(sd_restore, "SerialTransport", no_port)
    assert sd_restore.main(["PORT", "restore", str(d), "--prune"]) == 2
    assert "nothing sent" in capsys.readouterr().out and card.files == WANT


def test_sd_restore_keeps_every_name_given_and_makes_no_backup_of_nothing(tmp_path, monkeypatch, capsys):
    d = _backup_folder(tmp_path, WANT)
    card = FakeCard({**WANT, "x.pat": b"X", "y.pat": b"Y", "z.pat": b"Z"})
    monkeypatch.setattr(sd_restore, "SerialTransport", lambda port: card)
    assert sd_restore.main(["PORT", "restore", str(d), "--prune", "--keep", "x.pat", "--keep", "y.pat"]) == 0
    assert card.ops == [("delete", "z.pat")] and card.files == {**WANT, "x.pat": b"X", "y.pat": b"Y"}
    # a card that lists nothing (not mounted, or empty) is not a backup, and leaves no index behind
    card.files = {}
    e = tmp_path / "nothing"
    assert sd_restore.main(["PORT", "backup", str(e)]) == 1
    assert not (e / "INDEX.txt").exists() and "NOT A BACKUP" in capsys.readouterr().out


def test_suite_timeout_does_not_take_a_refused_signal_for_an_ended_group(monkeypatch, tmp_path):
    o = overnight_suite
    real = o.os.killpg

    def refused(pid, sig):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(o.os, "killpg", refused)
    cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
    try:
        with pytest.raises(PermissionError):       # the child still runs: not "gone"
            o.run_pytest(cmd, tmp_path / "a.log", 0.5)
    finally:
        monkeypatch.setattr(o.os, "killpg", real)
        import subprocess
        subprocess.run(["pkill", "-f", "import time; time.sleep(30)"], check=False)


# ---- archive_check ------------------------------------------------------------------------------

archive_check = importlib.import_module("archive_check")


def _zip(entries):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name, content in entries:
            z.writestr(name, content)
    return buf.getvalue()


def test_archive_check_good_and_bad_archives():
    card = {"a.pat": b"AAAA", "b.pat": b"BB"}
    good = _zip([("MANIFEST.bin", b"m"), ("patterns/a.pat", b"AAAA"), ("patterns/b.pat", b"BB")])
    assert archive_check.check_archive(good, card, dict(card)) == []
    assert "not a ZIP" in archive_check.check_archive(good[:40], card, None)[0]
    # an entry with other bytes, a file the archive lacks, an entry the list lacks, a backup file not in it
    wrong = _zip([("patterns/a.pat", b"AAAB"), ("patterns/b.pat", b"BB")])
    assert any("a.pat: archive entry differs from the single-file" in f
               for f in archive_check.check_archive(wrong, card, None))
    short = _zip([("patterns/a.pat", b"AAAA")])
    assert any("only on the list ['b.pat']" in f for f in archive_check.check_archive(short, card, None))
    extra = _zip([("patterns/a.pat", b"AAAA"), ("patterns/b.pat", b"BB"), ("patterns/c.pat", b"C")])
    assert any("only in archive ['c.pat']" in f for f in archive_check.check_archive(extra, card, None))
    assert any("z.pat: in the backup, not in the archive" in f
               for f in archive_check.check_archive(good, card, {"z.pat": b"Z"}))
    # a damaged byte inside a stored file is a CRC fault
    bad = bytearray(good)
    bad[good.index(b"AAAA")] ^= 1
    assert any("CRC wrong" in f for f in archive_check.check_archive(bytes(bad), card, None))


# ---- led_scan_check -----------------------------------------------------------------------------

led_scan_check = importlib.import_module("led_scan_check")


def _led_status(state=2, mode=1, first=3, last=4, done=800, ms=29600, no_answer=0, err=0):
    return struct.pack("<BBBBBBHIIQHHBBBBHBB", 1, state, mode, first, last, last, 399, done, ms, no_answer,
                       178, 181, 2, 15, 12, 3, 9030, err, 5)


def test_led_scan_check_reads_the_status_record_and_sums_a_panel():
    s = led_scan_check.parse_status(_led_status(no_answer=8))
    assert (s["state"], s["first"], s["last"], s["done"], s["ms"]) == (2, 3, 4, 800, 29600)
    assert (s["no_answer"], s["n_min"], s["n_max"], s["dark_ma"], s["late"]) == (8, 178, 181, 903.0, 5)
    with pytest.raises(RuntimeError):
        led_scan_check.parse_status(_led_status()[:-1])
    values = [2600] * 400
    assert led_scan_check.panel_summary(values) == (
        "400 of 400 LEDs measured, 26.00 / 26.00 / 26.00 mA (lowest / median / highest), 0 under half the median",
        True, True)
    values[21], values[45] = 900, led_scan_check.INVALID          # a weak LED and one not measured
    text, whole, cur = led_scan_check.panel_summary(values)
    assert not whole and not cur and "399 of 400" in text and "1 under half the median: r1 c1 9.00" in text
    assert led_scan_check.panel_summary([led_scan_check.INVALID] * 400) == ("no LED measured", False, False)
    # a panel that shows no current at all is measured, and is not a pass
    text, whole, cur = led_scan_check.panel_summary([0] * 400)
    assert whole and not cur and "no LED current seen" in text


@pytest.mark.parametrize("kw, text", [
    ({}, None),
    ({"state": 3}, "state stopped"),
    ({"err": 2}, "error code 2"),
    ({"first": 2}, "another scan"),
    ({"mode": 2}, "another scan"),
    ({"done": 799}, "799 values, not 800"),
    ({"no_answer": 4}, "without an answer 0x4"),
])
def test_led_scan_check_takes_only_the_whole_scan_it_asked_for(kw, text):
    faults = led_scan_check.scan_faults(led_scan_check.parse_status(_led_status(**kw)), 1, 3, 4)
    assert (faults == []) if text is None else any(text in f for f in faults)


class FakeScan:
    """An arena that answers the LED scan: one panel, 400 LEDs of `ma`."""

    def __init__(self, ma=26.0, row_echo=0xDA, stop_status=0, done=400, features=1 << 18):
        self.ma, self.row_echo, self.stop_status, self.done, self.sent = ma, row_echo, stop_status, done, []
        self.features = features

    def open(self): pass
    def close(self): pass

    def command(self, op, args=b"", timeout=5.0):
        self.sent.append((op, bytes(args)))
        if op == STOP_DISPLAY_CMD:
            return self.stop_status, op, b"", []
        if op == GET_CONTROLLER_INFO_CMD:
            return 0, op, bytes(8) + b"\x04" + self.features.to_bytes(4, "little"), []
        if op == 0xDB:
            state = 3 if bytes(args) == b"\0" else 1
            return 0, op, _led_status(state=state, first=1, last=1, done=0), []
        if len(args) == 2:
            return 0, self.row_echo, struct.pack("<20h", *[round(self.ma * 100)] * 20), []
        return 0, op, _led_status(first=1, last=1, done=self.done), []


@pytest.mark.parametrize("kw, rc, text", [
    ({}, 0, "scan: PASS; current: PASS"),
    ({"ma": 0.0}, 1, "scan: PASS; current: FAIL"),
    ({"done": 399}, 1, "scan: FAIL; current: PASS"),
    ({"row_echo": 0x30}, 2, "ABORTED"),
    ({"stop_status": 1}, 2, "ABORTED"),
])
def test_led_scan_check_main(tmp_path, monkeypatch, capsys, kw, rc, text):
    fake = FakeScan(**kw)
    monkeypatch.setattr(led_scan_check, "SerialTransport", lambda port: fake)
    monkeypatch.setattr(led_scan_check.time, "sleep", lambda s: None)
    assert led_scan_check.main(["PORT", "1", "--csv", str(tmp_path / "v.csv")]) == rc
    out = capsys.readouterr().out
    assert text in out and ("ALL PASS" in out) == (rc == 0)
    assert fake.sent[0] == (GET_CONTROLLER_INFO_CMD, b"")                  # the feature bits are asked first
    assert fake.sent[-2:] == [(0xDB, b"\0"), (STOP_DISPLAY_CMD, b"")]      # the scan's stop and Stop end every run
    if rc == 0:
        assert (tmp_path / "v.csv").read_text().splitlines()[1] == "1,0,0,26.00"


def test_led_scan_check_does_not_send_the_scan_to_a_build_without_it(tmp_path, monkeypatch, capsys):
    # every older bit and not the scan; the arena-10-14 build (raw message, bit 19, and no scan)
    for features in ((1 << 18) - 1, 0x000AFFFF, 0):
        fake = FakeScan(features=features)
        monkeypatch.setattr(led_scan_check, "SerialTransport", lambda port: fake)
        assert led_scan_check.main(["PORT", "1", "--csv", str(tmp_path / "v.csv")]) == 2
        assert "feature bit 18" in capsys.readouterr().out
        assert fake.sent == [(GET_CONTROLLER_INFO_CMD, b"")]               # not even Stop
    # a reply too short to hold the feature list is "no scan" as well
    fake = FakeScan()
    short = fake.command
    fake.command = lambda op, args=b"", timeout=5.0: ((0, op, bytes(8), []) if op == GET_CONTROLLER_INFO_CMD
                                                       else short(op, args, timeout))
    monkeypatch.setattr(led_scan_check, "SerialTransport", lambda port: fake)
    assert led_scan_check.main(["PORT", "1", "--csv", str(tmp_path / "v.csv")]) == 2
    assert not (tmp_path / "v.csv").exists()


def test_led_scan_check_sends_nothing_for_a_bad_panel_range(monkeypatch, capsys):
    def no_port(port):
        raise AssertionError("the port must not be opened")
    monkeypatch.setattr(led_scan_check, "SerialTransport", no_port)
    for args in (["0"], ["41"], ["5", "4"], ["1", "300"]):
        assert led_scan_check.main(["PORT"] + args) == 2
    assert "nothing sent" in capsys.readouterr().out


def test_archive_check_refuses_to_pass_without_an_archive(monkeypatch, capsys):
    def no_port(port):
        raise AssertionError("the port must not be opened")
    monkeypatch.setattr(archive_check, "SerialTransport", no_port)
    assert archive_check.main(["PORT", "--times", "0"]) == 2 and archive_check.main(["PORT", "--times", "-1"]) == 2
    assert "ALL PASS" not in capsys.readouterr().out


def test_reply_flood_counts_whole_replies_only():
    rf = importlib.import_module("reply_flood_check")
    one = bytes([48, 0, 0xCB]) + bytes(46)
    diag = b"\xff[cmd] firmware-version\n"
    assert len(one) == rf.REPLY_LEN == 49
    assert rf.count_replies(b"") == (0, 0, 0, 0)
    assert rf.count_replies(one * 3) == (3, 0, 0, 0)
    assert rf.count_replies(one * 2 + one[:20]) == (2, 0, 0, 20)             # a reply cut short is not counted
    assert rf.count_replies(one + bytes([2, 0, 0x30]) + one) == (2, 1, 0, 0)     # a reply to another command is counted apart
    assert rf.count_replies(bytes([48, 1, 0xCB]) + bytes(46)) == (0, 1, 0, 0)    # an error status is not a reply to count
    assert rf.count_replies(bytes([2, 0, 0xCB]) + one) == (1, 1, 0, 0)           # a version reply of another length is not one
    # diagnostic lines (a DEBUG_SERIAL build prints one per version query) do not end the count
    assert rf.count_replies(diag + one * 100) == (100, 0, 1, 0)
    assert rf.count_replies((one + diag) * 5) == (5, 0, 5, 0)
    assert rf.count_replies(one + b"\xff[cmd] firmw") == (1, 0, 0, 12)       # a line cut short is left over


class _FloodPort:
    """A controller for reply_flood_check.py: answers every `01 CB` of a write, minus `lose`."""
    def __init__(self, lose=0, stop_status=0, version_len=46):
        self.lose, self.stop_status, self.version_len = lose, stop_status, version_len
        self.buf, self.ops, self._ser, self.closed, self.write_timeout = b"", [], self, False, None
        self.cannot_open, self.tail, self.late = False, b"", False

    def open(self):
        if self.cannot_open:
            raise OSError("port busy")

    def close(self):
        self.closed = True

    def command(self, op, params=b"", timeout=1.0):
        self.ops.append(op)
        if op == 0x30 and self.late and len(self.ops) > 2:
            return 0, 0xCB, bytes(46), []        # a version reply that came after the read is what Stop gets
        if op == 0x30:
            return self.stop_status, op, b"", []
        return 0, op, bytes([2, 0, 0, 0xFC]) + b"4e666984" + bytes(self.version_len - 12), []

    def reset_input_buffer(self):
        self.buf = b""

    def write(self, data):
        n = len(data) // 2
        assert data == b"\x01\xcb" * n           # version queries and nothing else
        self.buf = (bytes([48, 0, 0xCB]) + bytes(46)) * (n - (self.lose if n == 500 else 0)) + self.tail

    def flush(self):
        pass

    @property
    def in_waiting(self):
        return len(self.buf)

    def read(self, n):
        out, self.buf = self.buf[:n], self.buf[n:]
        return out


def _flood(monkeypatch, port):
    rf = importlib.import_module("reply_flood_check")
    clock = [0.0]
    monkeypatch.setattr(rf, "SerialTransport", lambda p: port)
    monkeypatch.setattr(rf.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(rf.time, "monotonic", lambda: clock.__setitem__(0, clock[0] + 0.4) or clock[0])
    return rf


def test_reply_flood_tool_reports_and_stops(monkeypatch, capsys):
    port = _FloodPort(lose=2)
    rf = _flood(monkeypatch, port)
    assert rf.main(["PORT"]) == 0                # lost replies are the measurement, not a failure
    out = capsys.readouterr().out
    assert "500 queries" in out and "498 replies" in out and "not received 2" in out
    assert "2000 replies" in out and "not received 0" in out
    assert port.ops[0] == 0x30 and port.ops[-1] == 0x30 and port.closed and port.write_timeout == 10.0

    port = _FloodPort(stop_status=1)             # Stop refused at the start: no flood, a last Stop all the same
    rf = _flood(monkeypatch, port)
    assert rf.main(["PORT", "--n", "10"]) == 2 and port.ops == [0x30, 0x30] and port.closed
    assert "queries in one write" not in capsys.readouterr().out

    port = _FloodPort(version_len=40)            # a version reply of another length: the count would mean nothing
    rf = _flood(monkeypatch, port)
    assert rf.main(["PORT", "--n", "10"]) == 2 and port.ops[-1] == 0x30

    port = _FloodPort()                          # the port cannot be opened: exit 2, no traceback, no command
    port.cannot_open = True
    rf = _flood(monkeypatch, port)
    assert rf.main(["PORT"]) == 2 and port.ops == []
    assert "ABORTED" in capsys.readouterr().out

    port = _FloodPort()                          # a reply that comes late shows at the Stop after the write
    port.late = True
    rf = _flood(monkeypatch, port)
    assert rf.main(["PORT", "--n", "10", "--n", "100"]) == 2
    out = capsys.readouterr().out
    assert "10 queries" in out and "100 queries" not in out and "ABORTED" in out

    port = _FloodPort()                          # three bytes of no whole frame: the count means nothing
    port.tail = bytes([48, 0, 0xCB])
    rf = _flood(monkeypatch, port)
    assert rf.main(["PORT", "--n", "10"]) == 2 and port.ops[-1] == 0x30
    assert "NOT A COUNT" in capsys.readouterr().out

    for bad in (["PORT", "--n", "0"], ["PORT", "--n", "5001"], ["PORT", "--wait", "-1"], ["PORT", "--wait", "nan"],
                ["PORT", "--wait", "inf"]):
        with pytest.raises(SystemExit) as e:
            rf.main(bad)
        assert e.value.code == 2


class _CutoffCard:
    """A controller as upload_cutoff_check.py sees it: the card, and what was written to the port."""
    def __init__(self, names, staging=False, delete_status=None, eats=0, version=2, stop_status=0):
        self.names, self.staging, self.delete_status = list(names), staging, delete_status
        self.deleted, self.sent, self.ops, self.eats, self._ser = [], [], [], eats, self
        self.version, self.stop_status, self.opens = version, stop_status, 0

    def open(self):
        self.opens += 1

    def close(self):
        self._ser = self

    def _send(self, data):
        self.sent.append(bytes(data))
        self.staging = True                      # the cut-off upload opens the staging file

    def command(self, op, params=b"", timeout=1.0):
        self.ops.append(op)
        if self.eats:                            # an open upload takes the command and answers as itself
            self.eats -= 1
            return 0, 0x85, b"", []
        if op == 0x80:
            return 0, op, len(self.names).to_bytes(2, "little"), []
        if op == 0x86:
            i = int.from_bytes(params, "little")
            self.deleted.append(i)
            if self.delete_status is not None:
                return self.delete_status, op, b"", []
            if i == 0 and self.staging:
                self.staging = False
                return 0, op, b"", []
            return 3, op, b"", []
        if op == 0x82:
            name = self.names[int.from_bytes(params, "little") - 1].encode()
            return 0, op, bytes([len(name)]) + name, []
        if op == 0xCB:
            return 0, op, bytes([self.version, 0, 0, 0xFC]) + b"4e666984" + bytes(34), []
        if op == 0x30:
            return self.stop_status if self.sent else 0, op, b"", []
        return 0, op, bytes([4, 4, 10, 1]) if op == 0xD2 else b"", []


def _cutoff(monkeypatch, card):
    uc = importlib.import_module("upload_cutoff_check")
    monkeypatch.setattr(uc, "SerialTransport", lambda port, settle=0.3: card)
    monkeypatch.setattr(uc.time, "sleep", lambda s: None)
    return uc


RUN = ["PORT", "--write-card"]


def test_upload_cutoff_tool_cleans_only_the_staging_file():
    uc = importlib.import_module("upload_cutoff_check")
    assert uc.CUT_OFF == bytes([0x85, 0, 0, 4, 0, 0, 0, 0, 0, 0, 0, 1, 2])
    assert uc.GET_PATTERN_FILENAME_CMD == 0x82 and uc.GET_FILE_COUNT_CMD == 0x80
    card = _CutoffCard(["a.pat", "zz_cutoff_probe.pat"], staging=True)
    assert uc.names(card) == ["a.pat", "zz_cutoff_probe.pat"]         # the length byte is not part of a name
    assert uc.clean_staging_file(card) == "deleted" and card.deleted == [0]    # index 0 and nothing else
    assert uc.names(card) == ["a.pat", "zz_cutoff_probe.pat"]         # a file of any name stays
    assert uc.clean_staging_file(card) == "none" and card.deleted == [0, 0]    # none left: status 3 is clean too
    assert uc.clean_staging_file(_CutoffCard([], delete_status=5)) is None       # an SD error is not clean
    assert uc.CE_BAD_PARAM == 3


def test_upload_cutoff_tool_reads_names_strictly():
    uc = importlib.import_module("upload_cutoff_check")

    class Bad(_CutoffCard):
        def command(self, op, params=b"", timeout=1.0):
            if op == 0x82:
                return self.reply
            return super().command(op, params, timeout)

    card = Bad(["a.pat"])
    for card.reply in ((1, 0x82, b"", []), (0, 0x80, b"\x05a.pat", []), (0, 0x82, b"", []), (0, 0x82, b"\x09a.pat", [])):
        with pytest.raises(uc.Abort):
            uc.names(card)                       # an error, another command's reply, no name, a short name
    # names the card's file system may resolve to the staging file (case, spaces in front, dots and spaces at
    # the end, a folder in front or a separator behind), and every other name that holds it: all refused
    for alias in ("pattern.temp", "Pattern.TEMP", "pattern.temp.", "pattern.temp ", "PATTERN.TEMP. .",
                  " pattern.temp", "  PATTERN.TEMP.", "pattern.temp/", "/patterns/pattern.temp", "x\\pattern.temp",
                  "pattern.temp2", "pattern.temp.pat", "xpattern.temp"):
        assert uc.is_staging_name(alias) and uc.staging_is_listed(["a.pat", alias]), alias
    for other in ("pattern.tem", "a.pat", "pattern_temp", "pattern.pat"):
        assert not uc.is_staging_name(other), other


def test_upload_cutoff_tool_refuses_before_it_writes(monkeypatch, capsys):
    uc = importlib.import_module("upload_cutoff_check")
    for bad in (RUN + ["--repeat", "0"], RUN + ["--repeat", "-2"], RUN + ["--gap", "-1"], RUN + ["--wait", "-0.1"],
                RUN + ["--gap", "nan"], RUN + ["--wait", "inf"], RUN + ["--gap", "25"],
                RUN + ["--wait", "12", "--gap", "12"], RUN + ["--wait", "20.5"],     # the upload would time out first
                ["PORT", "--wr"], ["PORT", "--write"]):                             # the whole word, or nothing
        with pytest.raises(SystemExit) as e:     # before any port is opened: SerialTransport is the real one here
            uc.main(bad)
        assert e.value.code == 2
    card = _CutoffCard(["a.pat"])
    uc = _cutoff(monkeypatch, card)
    assert uc.main(["PORT"]) == 2 and card.opens == 0        # without --write-card the port is not opened
    assert "--write-card" in capsys.readouterr().out

    for listed in (["a.pat", "PATTERN.temp"], ["pattern.temp."], [" pattern.temp"], ["a.pat", "pattern.temp/"]):
        card = _CutoffCard(listed)
        uc = _cutoff(monkeypatch, card)
        assert uc.main(RUN) == 2                 # a listed pattern has the staging file's name
        assert card.sent == [] and card.deleted == []
        out = capsys.readouterr().out
        assert "REFUSED" in out and "NOT SEEN" not in out

    card = _CutoffCard(["a.pat"], version=1)     # a build that does not answer 0xD2: the opcode is not sent
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN) == 2 and card.sent == [] and 0xD2 not in card.ops and card.deleted == []


def test_upload_cutoff_tool_deletes_nothing_it_did_not_write(monkeypatch, capsys):
    class NoPort(_CutoffCard):
        def open(self):
            super().open()
            if self.opens == 2:                  # the first case cannot open the port
                raise OSError("port busy")

    card = NoPort(["a.pat"], staging=True)       # somebody's upload to index 0 waits on the card
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN + ["--gap", "0"]) == 2
    assert card.sent == [] and card.deleted == [] and card.staging is True and card.opens == 2
    out = capsys.readouterr().out
    assert "before the first write" in out and "as found" not in out

    class NoWrite(_CutoffCard):
        def _send(self, data):
            raise OSError("write failed")        # before a byte went out

    card = NoWrite(["a.pat"], staging=True)
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN + ["--gap", "0"]) == 2
    assert card.sent == [] and card.deleted == [] and card.staging is True
    out = capsys.readouterr().out
    assert "did not go out whole" in out and "deleted nothing" in out and "as found" not in out

    class SecondWriteFails(_CutoffCard):
        def _send(self, data):
            if self.sent:
                raise OSError("write failed")
            super()._send(data)

    card = SecondWriteFails(["a.pat"])           # one write went out whole: the staging file is this run's
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN) == 2 and len(card.sent) == 1 and card.deleted == [0] and card.ops[-1] == 0x30


def test_upload_cutoff_tool_verdicts(monkeypatch, capsys):
    card = _CutoffCard(["a.pat"])
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN + ["--gap", "0.5"]) == 0              # every first command answered as itself
    assert card.sent == [uc.CUT_OFF] and card.deleted == [0] and card.staging is False and card.ops[-1] == 0x30
    out = capsys.readouterr().out
    assert "RESULT: FAULT NOT SEEN" in out and "does not prove" in out and "PASS" not in out

    class Faulty(_CutoffCard):
        def _send(self, data):
            super()._send(data)
            self.eats = self.take                # the next commands become the rest of the file

    card = Faulty(["a.pat"])
    card.take = 1
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN + ["--gap", "0.5", "--repeat", "2"]) == 1
    assert len(card.sent) == 2 and card.deleted == [0] and card.staging is False
    out = capsys.readouterr().out
    assert "RESULT: FAULT SEEN" in out and "0 of 2 cases without the fault" in out and "NOT SEEN" not in out

    card = Faulty(["a.pat"])
    card.take = 2                                # the second command is not answered as itself either
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN + ["--gap", "0.5"]) == 2 and card.deleted == [0]
    out = capsys.readouterr().out
    assert "RESULT: ABORTED" in out and "FAULT SEEN" not in out and "NOT SEEN" not in out

    for kw in ({"stop_status": 1}, {"delete_status": 5}):    # a last Stop or a delete that failed is never a result
        card = _CutoffCard(["a.pat"], **kw)
        uc = _cutoff(monkeypatch, card)
        assert uc.main(RUN + ["--gap", "0.5"]) == 2
        out = capsys.readouterr().out
        assert "FAULT NOT SEEN" not in out and "RESULT: FAULT SEEN" not in out


def test_upload_cutoff_tool_cleans_up_after_a_case_that_broke(monkeypatch, capsys):
    class Silent(_CutoffCard):
        def command(self, op, params=b"", timeout=1.0):
            if op == 0xD2 and self.sent and not self.broke:
                self.broke = True
                raise RuntimeError("serial response timeout (2.0s)")
            return super().command(op, params, timeout)

    card = Silent(["a.pat"])
    card.broke = False
    uc = _cutoff(monkeypatch, card)
    # no reply to the first command is neither result: aborted, and cleaned
    assert uc.main(RUN + ["--gap", "0"]) == 2 and card.deleted == [0] and card.ops[-1] == 0x30
    out = capsys.readouterr().out
    assert "NEITHER" in out and "RESULT: ABORTED" in out and "FAULT SEEN" not in out and "NOT SEEN" not in out

    class Refused(_CutoffCard):
        def command(self, op, params=b"", timeout=1.0):
            if op == 0xD2 and self.sent and not self.told:
                self.told = True
                return 1, 0x85, b"SD open failed", []
            return super().command(op, params, timeout)

    card = Refused(["a.pat"])                    # the upload was refused: not the fault this tool shows
    card.told = False
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN + ["--gap", "0"]) == 2
    out = capsys.readouterr().out
    assert "NEITHER" in out and "FAULT SEEN" not in out and "NOT SEEN" not in out

    class DeleteBreaks(_CutoffCard):
        def command(self, op, params=b"", timeout=1.0):
            if op == 0x86:
                self.ops.append(op)
                raise RuntimeError("serial response timeout (5.0s)")
            return super().command(op, params, timeout)

    card = DeleteBreaks(["a.pat"])               # the delete gets no reply: Stop is sent all the same
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN + ["--gap", "0"]) == 2 and card.ops[-2:] == [0x86, 0x30]
    assert "RESULT" not in capsys.readouterr().out.replace("ABORTED:", "")

    class Dies(_CutoffCard):
        def open(self):
            super().open()
            if self.opens == 3:                  # the reopen after the gap, after the write
                raise OSError("port gone")

    card = Dies(["a.pat"])
    uc = _cutoff(monkeypatch, card)
    capsys.readouterr()
    assert uc.main(RUN + ["--gap", "0"]) == 2                # aborted, and still cleaned
    assert card.sent == [uc.CUT_OFF] and card.deleted == [0] and card.staging is False and card.ops[-1] == 0x30
    out = capsys.readouterr().out
    assert "a case did not finish" in out and "RESULT: ABORTED" in out and "NOT SEEN" not in out

    class Stuck(_CutoffCard):
        def _send(self, data):
            super()._send(data)
            self.eats = 99                       # never answers a command as itself again

    card = Stuck(["a.pat"])
    uc = _cutoff(monkeypatch, card)
    assert uc.main(RUN + ["--gap", "0"]) == 2 and card.deleted == []     # no delete is sent into an open upload
    assert "does not answer a command as itself" in capsys.readouterr().out


def test_upload_cutoff_tool_no_close_case(monkeypatch, capsys):
    uc = importlib.import_module("upload_cutoff_check")
    good = bytes([16, 1, 0x85]) + b"Upload timeout"
    assert uc.timeout_reply_ok(good, 35.1)
    assert uc.timeout_reply_ok(b"\xff[up] idle\n" + good, 35.1)       # a diagnostic line in front is not the reply
    assert not uc.timeout_reply_ok(bytes([2, 0, 0x85]), 35.1)         # an upload that "succeeded" is the fault
    assert not uc.timeout_reply_ok(good, 0.4)                         # at once is not the 30 s limit
    assert not uc.timeout_reply_ok(good, 44.0)
    assert not uc.timeout_reply_ok(bytes([16, 1, 0xD2]) + b"Upload timeout", 35.1)
    assert not uc.timeout_reply_ok(bytes([14, 1, 0x85]) + b"SD write err", 35.1)
    assert not uc.timeout_reply_ok(b"", 35.1) and not uc.timeout_reply_ok(good[:9], 35.1)

    class Timed(_CutoffCard):
        reply, keeps = good, False

        def _recv_raw(self, timeout=1.0):
            self.clock[0] += self.after
            self.staging = self.keeps            # the controller removes the file itself
            return self.reply

    # (seconds to the reply, the reply, the file stays) -> exit status, what the output must hold
    cases = (((35.1, good, False), 0, "no close: as it must be"),
             ((3.0, good, False), 2, "RESULT: ABORTED"),                             # at once is not the 30 s limit
             ((0.4, bytes([16, 1, 0x85]) + b"SD open failed", False), 2, "RESULT: ABORTED"),   # a refused upload
             ((35.1, bytes([29, 1, 0x85]) + b"SD write error (card full?)", False), 2, "RESULT: ABORTED"),
             ((35.1, good, True), 2, "had left the staging file"))                   # timed out, file not removed
    for (after, reply, keeps), want, text in cases:
        card = Timed(["a.pat"])
        card.clock, card.after, card.reply, card.keeps = [100.0], after, reply, keeps
        uc = _cutoff(monkeypatch, card)
        monkeypatch.setattr(uc.time, "monotonic", lambda: card.clock[0])
        assert uc.main(RUN + ["--gap", "0.5", "--no-close"]) == want, text
        assert len(card.sent) == 2 and card.deleted == [0] and card.ops[-1] == 0x30
        out = capsys.readouterr().out
        assert text in out and ("FAULT NOT SEEN" in out) == (want == 0) and "RESULT: FAULT SEEN" not in out
