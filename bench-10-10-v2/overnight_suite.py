"""Run the hardware pytest files one at a time against ONE bench controller, with a health read
between files. For an unattended run: nobody answers a prompt, visual and AD3 tests stay off.

    pixi run python -u bench-10-10-v2/overnight_suite.py <port> --out <new folder> [--pat FILE]
                    --only test_a.py,test_b.py [--timeout 1500]
                    [--sd] [--full-brightness] [--network]

THIS SCRIPT OPENS THE SERIAL PORT, starts displays and writes to the SD card. It runs the files
you name and no others: READ A TEST FILE BEFORE YOU PUT IT ON THE LIST, above all for a run with
nobody at the bench. `--only all` takes every hardware test file the flags allow. Three kinds of
file run only when their flag is given (bare file names only):
  --sd               files that format the SD card (PURGE_MEMORY, 0x8F); they run last. Back the
                     card up first: the format takes everything on it.
  --full-brightness  files that send all-on with no range. That is the range in the
                     controller's memory: 2 (a quarter of full) after a start, 0 (full) on
                     firmware before 2026-12-30 or after a host asked for it.
  --network          files that open a TCP connection to the controller (no Ethernet: they fail).
The kinds are found by searching the test sources, plus the files listed by hand below: a second
line of defence, not a proof. Tests in DESELECT never run here (see the reason beside each).
Every pytest session uploads --pat to the SD card again (tests/conftest.py), under a new name
when the name is taken: a long list leaves that many test files on the card.

Between files it sends Stop (every output off) and reads the build (0xCB) and the health record
(0xCA). A Stop that is refused ends the run at once (an output may still be on). A restart in a
file that does not reset the controller, a file in which no test ran, and a timeout fail the
run; one file's failed tests do not end it. Stop is sent at the end however the run ends, also
when it is interrupted. G6_* environment variables are not passed to pytest (some switch on
tests that write to panel flash). Writes <out>/suite-summary.txt (one line per file),
<out>/<file>.log (pytest output) and <out>/<file>.xml (junit).

Exit status: 0 every file passed, 1 a file failed or timed out, 2 the controller did not answer,
a Stop was refused, or the arguments name a file this run may not use.
"""
import argparse
import os
import pathlib
import re
import signal
import struct
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

sys.path.insert(0, ".")
from tests.commands import GET_FIRMWARE_VERSION_CMD, GET_HEALTH_CMD, STOP_DISPLAY_CMD  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from tests.test_health import HEALTH_FMT, HEALTH_LEN, Health  # noqa: E402

def _files(pattern):
    return sorted(p.name for p in pathlib.Path("tests").glob("test_*.py") if re.search(pattern, p.read_text()))


# Files whose tests format the SD card: every file that names the command.
SD_FORMAT = _files(r"PURGE_MEMORY_CMD")
# Files that send all-on with no range: the range in memory. After a start that is 2 (a quarter
# of full; 0, full brightness, on firmware before 2026-12-30), and 0 once a host asked for it.
# The gate stays: a quarter of full on every panel is still above what this board ran unattended.
# By hand: a streamed white frame at range 0, trials at range 0, PSRAM frames at range 0.
FULL_BRIGHTNESS = sorted(set(_files(r"\.command\(ALL_ON_CMD(\)|,\s*timeout)"))
                         | {"test_stream_trigger.py", "test_trial_range.py", "test_psram_replay.py"})
# Files that open a TCP connection to the controller.
NETWORK = _files(r"TcpTransport")
# Files that reset the controller on purpose: a restart in them is not a fault.
RESETS = _files(r"\.command\(SYSTEM_RESET_CMD")
GATES = (("--sd", "format the SD card", SD_FORMAT), ("--full-brightness", "send all-on with no range", FULL_BRIGHTNESS),
         ("--network", "need the network", NETWORK))
# Not for this bench: needs a person, another board, or the network.
LEAVE_OUT = ["test_arena_12_18_column_sweep_visual.py", "test_gh6_panel_display_mode_visual.py", "test_tcp_only.py"]
# Single tests left out of an unattended run.
DESELECT = {
    # Resets the controller and sends all-on with no range as the first command: the boot default
    # (range 2, a quarter of full, from 2026-12-30; range 0, full brightness, before) on every
    # panel for about 3 s. This board has restarted when a
    # full load was released, so nobody should start that with no one at the bench.
    "tests/test_panel_inventory.py::test_display_started_before_boot_scan_cancels_it",
}
# No controller needed: run in the offline suite.
OFFLINE = ["test_stage1_host.py", "test_metronome_codec.py", "test_panel_tail_codec.py", "test_panel_reply_codec.py",
           "test_bench_tools.py", "test_pattern_rows_codec.py", "test_telemetry_codec.py",
           "test_build_matrix.py", "test_command_table.py"]


def health(port):
    """(sha, uptime_s, arena_state, stop_ok) or None when the controller does not answer. Stop is
    sent every time (a dark display can still have an output on); stop_ok says it was accepted."""
    for _ in range(3):
        try:
            t = SerialTransport(port)
            t.open()
            try:
                st, _, b, _ = t.command(GET_FIRMWARE_VERSION_CMD)
                sha = bytes(b)[4:12].decode(errors="replace") if st == 0 else "?"
                st, _, h, _ = t.command(GET_HEALTH_CMD)
                h = bytes(h)
                if st != 0 or len(h) != HEALTH_LEN:
                    raise RuntimeError(f"health status {st}, {len(h)} B")
                hh = Health._make(struct.unpack(HEALTH_FMT, h))
                stopped = t.command(STOP_DISPLAY_CMD)[0] == 0
                return sha, hh.uptime_ms / 1000.0, hh.state, stopped
            finally:
                t.close()
        except Exception as e:      # noqa: BLE001 (a port that is gone, a timeout: try again)
            last = e
            time.sleep(3.0)
    print(f"  controller did not answer: {last}", flush=True)
    return None


def counts(xml_path):
    try:
        root = ET.parse(xml_path).getroot()
    except Exception:              # noqa: BLE001
        return None
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    bad = [f"{c.get('name')}" for c in suite.iter("testcase") if c.find("failure") is not None or c.find("error") is not None]
    n = {k: int(suite.get(k, 0)) for k in ("tests", "failures", "errors", "skipped")}
    return n, bad


def choose_files(only, skip, allowed=()):
    """The files of this run, in order, or (None, message). `allowed` holds the flags given
    ("--sd", "--full-brightness", "--network"): a file of a gated kind is never in the list
    without its flag. Names are the bare file names of the hardware test files and nothing else,
    so that no other spelling of a path gets past a gate. SD-formatting files come last."""
    hardware = sorted(p.name for p in pathlib.Path("tests").glob("test_*.py")
                      if "transport" in p.read_text() and p.name not in LEAVE_OUT + OFFLINE)
    closed = {n: (flag, what) for flag, what, files in GATES if flag not in allowed for n in files}
    if not only:
        return None, "name the files to run with --only (read them first); `--only all` takes every file the flags allow"
    if only == "all":
        names = [n for n in hardware if n not in closed]
    else:
        names = [n for n in only.split(",") if n]
        unknown = [n for n in names if n not in hardware]
        if unknown:
            return None, "not a hardware test file (give bare file names): " + ", ".join(unknown)
        shut = [f"{n} ({closed[n][1]}: {closed[n][0]})" for n in names if n in closed]
        if shut:
            return None, "these files need a flag: " + ", ".join(shut)
    names = [n for n in names if n not in skip]
    if not names:
        return None, "no file is left to run"
    return [n for n in names if n not in SD_FORMAT] + [n for n in names if n in SD_FORMAT], None


def run_pytest(cmd, log, timeout):
    """Return code of one pytest run, -1 after a timeout. The run is its own process group, so a
    timeout ends pixi AND the pytest under it (which holds the serial port)."""
    with log.open("w") as f:
        env = {k: v for k, v in os.environ.items() if not k.startswith("G6_")}
        p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, start_new_session=True, env=env)

        def end_group():
            # SIGTERM, a moment to close the port, then SIGKILL to the whole group whether or not
            # its leader has gone: a child that ignores SIGTERM would keep the serial port.
            def gone(sig):
                """Signal the group; True when there is nobody left in it. macOS answers EPERM,
                not ESRCH, for a group that holds only processes that have ended and are not
                yet reaped. With the leader still running EPERM means what it says: the
                group could not be ended, and the caller must not go on as if it had been."""
                try:
                    os.killpg(p.pid, sig)
                except ProcessLookupError:
                    return True
                except PermissionError:
                    if p.poll() is None:
                        raise
                    return True
                return False

            for sig, wait in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 5.0)):
                if gone(sig):
                    return
                t_end = time.time() + wait
                while time.time() < t_end:
                    p.poll()
                    if gone(0):
                        return
                    time.sleep(0.1)

        try:
            return p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            end_group()
            return -1
        except BaseException:          # the runner itself is being stopped: the child is in its own group
            end_group()
            raise


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("--out", required=True)
    ap.add_argument("--pat")
    ap.add_argument("--only")
    ap.add_argument("--skip", default="")
    ap.add_argument("--sd", action="store_true")
    ap.add_argument("--full-brightness", action="store_true")
    ap.add_argument("--network", action="store_true")
    ap.add_argument("--timeout", type=float, default=1500.0)
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    skip = set(filter(None, a.skip.split(",")))
    allowed = [flag for flag, on in (("--sd", a.sd), ("--full-brightness", a.full_brightness), ("--network", a.network)) if on]
    files, problem = choose_files(a.only, skip, allowed)
    if files is None:
        print(problem, flush=True)
        return 2
    summary = out / "suite-summary.txt"
    if summary.exists():
        print(f"{summary} exists: give a new folder (the logs of that run would be written over)", flush=True)
        return 2

    def on_term(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)

    def note(s):
        print(s, flush=True)
        with summary.open("a") as f:
            f.write(s + "\n")

    h = health(a.port)
    if h is None:
        return 2
    note(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} build {h[0]} uptime {h[1]:.0f} s state {h[2]}; {len(files)} files")
    if not h[3]:
        note("Stop was refused before the first file: nothing run")
        return 2
    try:
        return run_files(a, files, out, note)
    finally:
        # However the run ended (a file list done, an error, an interrupt): outputs off.
        last = health(a.port)
        note(f"# end {time.strftime('%H:%M:%S')}: " + ("the controller does not answer, STOP NOT SENT" if last is None
                                                      else "Stop accepted" if last[3] else "STOP REFUSED"))


def run_files(a, files, out, note):
    worst = 0
    for name in files:
        before = health(a.port)
        if before is None:
            note(f"{name}: NOT RUN, the controller does not answer")
            return 2
        if not before[3]:
            note(f"{name}: NOT RUN, Stop was refused (an output may still be on): the run ends here")
            return 2
        t0 = time.time()
        xml = out / (name + ".xml")
        xml.unlink(missing_ok=True)          # an old result must not stand in for this run
        cmd = ["pixi", "run", "pytest", f"tests/{name}", "--transport=serial", f"--port={a.port}", "-q", "-m", "not visual",
               "-p", "no:cacheprovider", f"--junitxml={xml}"]
        for test in sorted(DESELECT):
            if test.startswith(f"tests/{name}::"):
                cmd.append(f"--deselect={test}")
        if a.pat:
            cmd.append(f"--pat={a.pat}")
        rc = run_pytest(cmd, out / (name + ".log"), a.timeout)
        took = time.time() - t0
        time.sleep(1.0)
        after = health(a.port)
        c = counts(xml) if rc != -1 else None
        line = f"{name}: rc {rc}, {took:.0f} s"
        if c:
            n, bad = c
            line += f", {n['tests']} tests, {n['failures']} failed, {n['errors']} errors, {n['skipped']} skipped"
            if bad:
                line += "; FAILED: " + ", ".join(bad)
        elif rc == -1:
            line += ", TIMEOUT"
        if after is None:
            note(line + "; CONTROLLER GONE after this file")
            return 2
        if after[1] < before[1] + took - 5.0:
            expected = name in RESETS
            line += f"; {'restart (the file resets the controller)' if expected else 'RESTART'} (uptime {before[1]:.0f} -> {after[1]:.0f} s)"
            if not expected:
                worst = 1
        if after[2] != 0:
            line += f"; display left running (state {after[2]})"
        ran = c[0]["tests"] - c[0]["skipped"] if c else 0
        if rc in (0, 5) and ran == 0:
            line += "; NO TEST RAN (all skipped or none collected)"
            worst = 1
        if not after[3]:
            note(line + "; STOP REFUSED (an output may still be on): the run ends here")
            return 2
        note(line)
        if rc != 0:
            worst = 1
    return worst


if __name__ == "__main__":
    sys.exit(main())
