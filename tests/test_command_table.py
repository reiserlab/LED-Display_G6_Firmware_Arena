"""The command check (scripts/check_commands.py): the firmware's opcodes and
feature bits against tests/commands.py, by name and by value. No hardware.

Two things are tested: that the tables agree today, and that the check reports
each kind of difference (a check that cannot fail proves nothing; before
2026-12-31 two swapped opcodes went unseen).
"""

import os
import re
import subprocess
import sys
import types

import pytest

from scripts import check_commands as cc
from . import commands
from .conftest import needs_controller

HEADER = cc.HEADER.read_text(encoding="utf-8")
CONSTANTS = cc.CONSTANTS.read_text(encoding="utf-8")
PYTHON = cc.PYTHON.read_text(encoding="utf-8")


def problems(header=HEADER, constants=CONSTANTS, python=PYTHON):
    return cc.compare(header, constants, python)[0]


def sub(text, pattern, repl):
    """Replace exactly one match, so a test cannot pass on text that moved."""
    out, n = re.subn(pattern, repl, text, flags=re.M)
    assert n == 1, f"{pattern!r} matched {n} times"
    return out


def test_the_tables_agree():
    found, n_cmds, n_bits = cc.compare(HEADER, CONSTANTS, PYTHON)
    assert found == []
    assert n_cmds >= 91 and n_bits >= 20      # the reader did not stop early


def test_every_read_runs_during_an_upload():
    """runsDuringUpload() of CommandProcessor.cpp: the GET_ commands that have a handler, Stop and
    the upload commands, nothing else."""
    code = (cc.HEADER.parent / "CommandProcessor.cpp").read_text(encoding="utf-8")
    start = code.index("static bool runsDuringUpload")
    end = code.index("\n}\n", start)
    listed = set(re.findall(r"case (\w+_CMD):", code[start:end]))
    handled = set(re.findall(r"case (GET_\w+_CMD):", code[:start] + code[end:]))
    assert listed == handled | {"STOP_DISPLAY_CMD", "UPLOAD_BEGIN_CMD", "UPLOAD_CHUNK_CMD", "UPLOAD_COMMIT_CMD", "UPLOAD_CANCEL_CMD"}


def test_the_module_holds_what_the_check_read():
    # The check reads tests/commands.py as text; the tests import it. Same values.
    for name, value, _ in cc.python_constants(PYTHON):
        assert getattr(commands, name) == value, name


def test_swapped_opcodes_are_reported():
    swapped = sub(PYTHON, r"^(SET_OPERATING_MODE_CMD\s*=\s*)0x1D", r"\g<1>0x1E")
    swapped = sub(swapped, r"^(GET_OPERATING_MODE_CMD\s*=\s*)0x1E", r"\g<1>0x1D")
    found = problems(python=swapped)
    assert "SET_OPERATING_MODE_CMD is 0x1D in src/commands.h and 0x1E in tests/commands.py" in found
    assert "GET_OPERATING_MODE_CMD is 0x1E in src/commands.h and 0x1D in tests/commands.py" in found
    assert len(found) == 2


def test_swapped_opcodes_in_the_firmware_are_reported():
    swapped = sub(HEADER, r"^(\s*SET_OPERATING_MODE_CMD\s*=\s*)0x1D", r"\g<1>0x1E")
    swapped = sub(swapped, r"^(\s*GET_OPERATING_MODE_CMD\s*=\s*)0x1E", r"\g<1>0x1D")
    assert len(problems(header=swapped)) == 2


def test_an_opcode_missing_on_either_side_is_reported():
    without = sub(PYTHON, r"^LED_SCAN_CMD\s*=.*\n", "")
    assert problems(python=without) == ["LED_SCAN_CMD = 0xDB is in src/commands.h, not in tests/commands.py"]
    without = sub(HEADER, r"^\s*LED_SCAN_CMD\s*=.*\n", "")
    assert problems(header=without) == ["LED_SCAN_CMD = 0xDB is in tests/commands.py, not in src/commands.h"]


def test_a_renamed_opcode_is_reported_on_both_sides():
    renamed = sub(PYTHON, r"^STOP_DISPLAY_CMD(\s*=)", r"STOP_CMD\1")
    assert sorted(problems(python=renamed)) == [
        "STOP_CMD = 0x30 is in tests/commands.py, not in src/commands.h",
        "STOP_DISPLAY_CMD = 0x30 is in src/commands.h, not in tests/commands.py"]


def test_a_value_used_twice_is_reported():
    twice = sub(HEADER, r"^(\s*GET_REFRESH_RATE_CMD\s*=\s*)0x17", r"\g<1>0x16")
    found = problems(header=twice)
    assert "src/commands.h: opcode 0x16 is used by SET_REFRESH_RATE_CMD and GET_REFRESH_RATE_CMD" in found
    twice = sub(PYTHON, r"^(GET_REFRESH_RATE_CMD\s*=\s*)0x17", r"\g<1>0x16")
    found = problems(python=twice)
    assert "tests/commands.py: opcode 0x16 is used by SET_REFRESH_RATE_CMD and GET_REFRESH_RATE_CMD" in found


def test_a_name_assigned_twice_is_reported():
    # Python takes the last assignment without a word: here the same value, so
    # only the repeat itself can be reported.
    twice = PYTHON + "\nALL_ON_CMD = 0xFF\n"
    found = problems(python=twice)
    assert len(found) == 1 and found[0].startswith("tests/commands.py: ALL_ON_CMD is defined twice")


def test_the_retired_value_is_not_free():
    assert set(cc.RETIRED.values()) == {0x3B, 0x84, 0x85, 0x8A, 0xE0}
    reused = sub(HEADER, r"^(\s*)(STOP_DISPLAY_CMD\s*=)", r"\1NEW_THING_CMD = 0x3B,\n\1\2")
    found = problems(header=reused)
    assert "0x3B is retired (PSRAM_PLAY_REMOVED_CMD) and src/commands.h uses it again for NEW_THING_CMD" in found
    moved = sub(PYTHON, r"^(PSRAM_PLAY_REMOVED_CMD\s*=\s*)0x3B", r"\g<1>0x3C")
    assert problems(python=moved) == ["PSRAM_PLAY_REMOVED_CMD is 0x3C in tests/commands.py; the retired value is 0x3B"]


def test_feature_bits_are_compared():
    moved = sub(PYTHON, r"^(FEATURE_LED_SCAN\s*=\s*)18", r"\g<1>31")
    assert problems(python=moved) == ["feature bit LED_SCAN is 18 in src/constants.h and 31 in tests/commands.py"]
    without = sub(PYTHON, r"^FEATURE_PANEL_RAW\s*=.*\n", "")
    assert problems(python=without) == [
        "feature_bit_panel_raw = 19 is in src/constants.h, FEATURE_PANEL_RAW is not in tests/commands.py"]
    extra = PYTHON + "\nFEATURE_NEW_THING = 31\n"
    assert problems(python=extra) == [
        "FEATURE_NEW_THING = 31 is in tests/commands.py, feature_bit_new_thing is not in src/constants.h"]
    twice = sub(CONSTANTS, r"^(constexpr uint8_t feature_bit_panel_raw\s*=\s*)19", r"\g<1>18")
    assert "src/constants.h: feature bit 18 is used by LED_SCAN and PANEL_RAW" in problems(constants=twice)


def test_an_entry_the_reader_cannot_read_stops_the_check():
    # An opcode written in a new way must not pass as "not an opcode".
    odd = sub(HEADER, r"^(\s*STOP_DISPLAY_CMD\s*=\s*)0x30", r"\g<1>0x2F + 1")
    with pytest.raises(cc.ParseError, match="cannot read"):
        problems(header=odd)
    with pytest.raises(cc.ParseError, match="not found"):
        problems(header="enum Other { A = 1 };")
    with pytest.raises(cc.ParseError, match="no `feature_bit"):
        problems(constants="")
    # a decimal with a leading zero is octal in C; a value above the opcode byte
    with pytest.raises(cc.ParseError, match="cannot read"):
        problems(header=sub(HEADER, r"^(\s*STOP_DISPLAY_CMD\s*=\s*)0x30", r"\g<1>048"))
    with pytest.raises(cc.ParseError, match="does not fit"):
        problems(header=sub(HEADER, r"^(\s*STOP_DISPLAY_CMD\s*=\s*)0x30", r"\g<1>0x130"))


@pytest.mark.parametrize("line", [
    "constexpr uint8_t feature_bit_new_thing = 20u;",
    "constexpr uint8_t feature_bit_new_thing = 19 + 1;",
    "constexpr uint8_t feature_bit_new_thing = 020;",
    "constexpr uint16_t feature_bit_new_thing = 20;",
    "static const uint8_t feature_bit_new_thing = 20;",
    "constexpr uint8_t feature_bit_new_thing = 20, feature_bit_other = 21;",
    "constexpr uint8_t feature_bit_new_thing = 32;",            # outside the 4-byte list
    "constexpr uint8_t feature_bit_new_thing{20};",
    "constexpr uint8_t feature_bit_new_thing(19);",
    "constexpr uint8_t feature_bit_new_thing\n    = 20;",
    "constexpr uint8_t\n    feature_bit_new_thing = 20;",
    "#define feature_bit_new_thing 20",
    "enum { feature_bit_new_thing = 20 };",
])
def test_a_feature_bit_the_reader_cannot_read_stops_the_check(line):
    # Each of these was read as "no feature bit here" before 2026-12-31, and the check passed.
    with pytest.raises(cc.ParseError):
        problems(constants=CONSTANTS + "\n" + line + "\n")


def test_a_new_feature_bit_in_the_firmware_is_reported():
    more = CONSTANTS + "\nconstexpr uint8_t feature_bit_new_thing = 0x1F;  // hex is read\n"
    assert problems(constants=more) == [
        "feature_bit_new_thing = 31 is in src/constants.h, FEATURE_NEW_THING is not in tests/commands.py"]
    # the octal trap on an existing bit: 010 is 8 in C, the bit of the panel tail
    with pytest.raises(cc.ParseError, match="cannot read"):
        problems(constants=sub(CONSTANTS, r"^(constexpr uint8_t feature_bit_panel_bank_windows\s*=\s*)10", r"\g<1>010"))
    with pytest.raises(cc.ParseError, match="controller_feature_byte_count"):
        problems(constants="constexpr uint8_t feature_bit_a = 0;\n")


@pytest.mark.parametrize("extra", [
    "if True:\n    NEW_CMD = 0x10\n",
    "try:\n    NEW_CMD = 0x10\nexcept Exception:\n    pass\n",
    "def f():\n    global NEW_CMD\n    NEW_CMD = 0x10\n",
    "A_CMD, B_CMD = 0x10, 0x11\n",
    "NEW_CMD = 0x10 + 1\n",
    "ALL_ON_CMD += 1\n",
    "del ALL_ON_CMD\n",
    "from os import sep as NEW_CMD\n",
    "def NEW_CMD():\n    pass\n",
    "FEATURE_NEW = (20)[0] if False else 20\n",
    "for FEATURE_NEW in (20,):\n    pass\n",
])
def test_a_watched_name_set_in_any_other_way_stops_the_check(extra):
    with pytest.raises(cc.ParseError, match="not a plain"):
        problems(python=PYTHON + "\n" + extra)


def test_every_watched_name_of_the_module_was_read():
    # The other direction of test_the_module_holds_what_the_check_read: nothing
    # reaches the module's namespace that the text reader did not see.
    read = {name for name, _, _ in cc.python_constants(PYTHON)}
    for name, value in vars(commands).items():
        if name.endswith("_CMD") or name.startswith("FEATURE_"):
            assert name in read and type(value) is int, name


def test_comments_do_not_count_as_entries():
    commented = sub(HEADER, r"^(\s*)(STOP_DISPLAY_CMD\s*=)", r"\1// OLD_CMD = 0x2F,\n\1/* OLDER_CMD = 0x2E, */\n\1\2")
    assert problems(header=commented) == []


def test_main_reports_by_exit_code(monkeypatch, capsys, tmp_path):
    assert cc.main() == 0
    assert "OK, " in capsys.readouterr().out
    bad = tmp_path / "commands.py"
    bad.write_text(sub(PYTHON, r"^(ALL_ON_CMD\s*=\s*)0xFF", r"\g<1>0xFE"), encoding="utf-8")
    monkeypatch.setattr(cc, "PYTHON", bad)
    assert cc.main() == 1
    assert "ALL_ON_CMD is 0xFF in src/commands.h and 0xFE in tests/commands.py" in capsys.readouterr().out
    monkeypatch.setattr(cc, "PYTHON", tmp_path / "absent.py")
    assert cc.main() == 2


def test_needs_controller_reads_the_fixture_closure():
    # `pat` reaches `transport`, and pytest lists it in fixturenames.
    item = lambda *names: types.SimpleNamespace(fixturenames=names)
    assert needs_controller(item("transport"))
    assert needs_controller(item("pat", "transport", "pat_data"))
    assert not needs_controller(item("monkeypatch", "tmp_path"))
    assert not needs_controller(types.SimpleNamespace())      # a doctest or other item without fixtures


def _probe(*args, code=1):
    """A pytest of its own on tests/host_only_probe.py. The port does not exist, so a
    guard that fails cannot reach an arena. The child takes no pytest options from this
    run's environment (`-x` would stop it at the first refusal, which is a failure)."""
    from .host_only_probe import NO_SUCH_PORT
    cmd = [sys.executable, "-m", "pytest", "tests/host_only_probe.py", "-p", "no:cacheprovider",
           "-q", "-rA", "--port", NO_SUCH_PORT, *args]
    env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_ADDOPTS", "ARENA_HOST_ONLY")}
    run = subprocess.run(cmd, cwd=cc.ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == code, f"exit code {run.returncode}\n{run.stdout}\n{run.stderr}"
    return run.stdout


def test_host_only_run_opens_nothing():
    # What `pixi run test-host` and CI rely on, through a real pytest run: with
    # --host-only a test that takes `transport` (by itself or through `pat`) is not
    # run, one that asks for it at run time is refused, and a transport that a test
    # constructs for itself does not open, nor one in a program the test starts. A
    # --transport after the flag changes nothing.
    for extra in ([], ["--transport=serial"]):
        out = _probe("--host-only", *extra)
        assert "2 passed" in out and "2 failed" in out and "2 deselected" in out, out
        assert "PASSED tests/host_only_probe.py::test_plain" in out, out
        assert "PASSED tests/host_only_probe.py::test_a_program_started_by_a_test_opens_a_serial_transport" in out, out
        assert "test_takes_transport" not in out, out                 # neither of the two ran
        assert "host tests only (--host-only): this test needs a controller" in out, out
        assert "host tests only (--host-only): serial port" in out, out
        for ran in ("ran with a transport", "got a transport", "opened a port",
                    "could not open port", "No G6 arena"):
            assert ran not in out, out


def test_the_refusal_is_put_back_after_the_session():
    # The run above set ARENA_HOST_ONLY in a pytest of its own; this process has it
    # only when this run is itself host-only.
    from .transport import HOST_ONLY_ENV, _refuse_in_host_only_run
    assert HOST_ONLY_ENV == "ARENA_HOST_ONLY"
    saved = os.environ.pop(HOST_ONLY_ENV, None)
    try:
        _refuse_in_host_only_run("nothing")              # no refusal without the variable
        os.environ[HOST_ONLY_ENV] = "1"
        with pytest.raises(RuntimeError, match="host tests only"):
            _refuse_in_host_only_run("serial port X")
    finally:
        os.environ.pop(HOST_ONLY_ENV, None)
        if saved is not None:
            os.environ[HOST_ONLY_ENV] = saved


def test_without_the_flag_the_probe_would_look_for_a_controller():
    # The control: the same file without --host-only keeps all its tests (collection
    # only, nothing runs), so the result above is the flag's doing.
    out = _probe("--collect-only", code=0)
    assert "6 tests collected" in out and "deselected" not in out, out
