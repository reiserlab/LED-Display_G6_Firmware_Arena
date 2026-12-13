"""scripts/arena_port.py: candidate ordering and the fail-closed rule (issue #61). No hardware —
`serial.tools.list_ports.comports` is replaced by a fake, and the `transport` fixture is not used."""

import importlib.util
import os
import pathlib
import signal
import subprocess

import pytest

from scripts import arena_port


class _Port:
    def __init__(self, device, product=None, vid=None, pid=None, serial_number=None):
        self.device, self.product, self.vid, self.pid = device, product, vid, pid
        self.serial_number = serial_number


def _ports(monkeypatch, *ports):
    monkeypatch.setattr(arena_port.list_ports, "comports", lambda: list(ports))


ARENA = _Port("/dev/cu.usbmodem1", product="G6_Arena", vid=0x16C0, pid=0x0483, serial_number="12169940")
TEENSY = _Port("/dev/cu.usbmodem2", product="USB Serial", vid=0x16C0, pid=0x0483)
OTHER = _Port("/dev/cu.other", product="Foo", vid=0x1234, pid=0x0001)
TEENSY_HID = _Port("/dev/cu.usbmodem3", product="Teensy", vid=0x16C0, pid=0x0486)  # not CDC serial


def test_no_candidates(monkeypatch):
    _ports(monkeypatch, OTHER, TEENSY_HID)
    assert arena_port.list_arena_ports() == []
    assert arena_port.find_arena_port() is None


def test_single_named_port(monkeypatch):
    _ports(monkeypatch, OTHER, ARENA)
    assert arena_port.find_arena_port() == ARENA.device


def test_single_unnamed_teensy_still_found(monkeypatch):
    # Windows' inbox CDC driver hides the product string: fall back to VID/PID.
    _ports(monkeypatch, TEENSY)
    assert arena_port.find_arena_port() == TEENSY.device


def test_named_listed_before_unnamed(monkeypatch):
    _ports(monkeypatch, TEENSY, ARENA)
    assert arena_port.list_arena_ports() == [ARENA.device, TEENSY.device]


def test_two_candidates_fail_closed(monkeypatch):
    _ports(monkeypatch, ARENA, TEENSY)
    with pytest.raises(arena_port.AmbiguousArenaPort) as ei:
        arena_port.find_arena_port()
    assert ei.value.candidates == [ARENA.device, TEENSY.device]
    assert "pass --port" in str(ei.value)
    assert "G6_Arena" in str(ei.value) and "sn 12169940" in str(ei.value), "name each candidate"


def test_two_named_arenas_fail_closed(monkeypatch):
    second = _Port("/dev/cu.usbmodem9", product="G6_Arena", vid=0x16C0, pid=0x0483)
    _ports(monkeypatch, ARENA, second)
    with pytest.raises(arena_port.AmbiguousArenaPort):
        arena_port.find_arena_port()


SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"


def _load_script(monkeypatch, name):
    """Import scripts/<name>.py the way it runs: with scripts/ on sys.path."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_scripts_conftest_resolves_port_lazily(monkeypatch):
    """scripts/conftest.py must not run port detection while pytest registers options —
    an ambiguous bench would crash startup before an explicit --port could be parsed."""
    mod = _load_script(monkeypatch, "conftest")

    def detect():
        raise AssertionError("port detection ran while registering options")

    monkeypatch.setattr(mod, "find_arena_port", detect)
    added = {}

    class Parser:
        def addoption(self, name, **kw):
            added[name] = kw

    mod.pytest_addoption(Parser())
    assert added["--port"]["default"] is None


class _Proc:
    """A stand-in for the pio subprocess: exits after `exits_after` stop requests."""

    def __init__(self, exits_after, interrupt_wait=False):
        self.exits_after, self.calls, self.interrupt_wait = exits_after, [], interrupt_wait

    def poll(self):
        return 0 if len(self.calls) >= self.exits_after else None

    def send_signal(self, sig):
        assert sig == signal.SIGINT
        self.calls.append("interrupt")

    def terminate(self):
        self.calls.append("terminate")

    def kill(self):
        self.calls.append("kill")

    def communicate(self, timeout=None):
        if self.interrupt_wait and "kill" not in self.calls:
            raise KeyboardInterrupt
        if self.poll() is None:
            raise subprocess.TimeoutExpired("pio", timeout)
        return b"last words", None


posix_only = pytest.mark.skipif(os.name != "posix", reason="the interrupt step is POSIX only")


@posix_only
@pytest.mark.parametrize("exits_after, expected", [
    (0, []),                                   # already gone: nothing is sent
    (1, ["interrupt"]),                        # orderly exit: the terminal is restored by pio
    (2, ["interrupt", "terminate"]),
    (3, ["interrupt", "terminate", "kill"]),
])
def test_monitor_stops_pio_gentlest_first(monkeypatch, exits_after, expected):
    monitor = _load_script(monkeypatch, "monitor")
    proc = _Proc(exits_after)
    tail = monitor.stop_monitor(proc, grace=0)
    assert proc.calls == expected
    assert tail == (b"last words" if expected else b""), "output written during shutdown is returned"


@posix_only
def test_second_interrupt_kills_the_monitor(monkeypatch):
    """Ctrl-C again while waiting: give up waiting, but never leave pio holding the port."""
    monitor = _load_script(monkeypatch, "monitor")
    proc = _Proc(exits_after=9, interrupt_wait=True)
    with pytest.raises(KeyboardInterrupt):
        monitor.stop_monitor(proc, grace=0)
    assert proc.calls == ["interrupt", "kill"]


def test_monitor_gives_up_waiting_only_after_kill(monkeypatch):
    monitor = _load_script(monkeypatch, "monitor")
    proc = _Proc(exits_after=9)
    with pytest.raises(subprocess.TimeoutExpired):
        monitor.stop_monitor(proc, grace=0)
    assert proc.calls[-2:] == ["terminate", "kill"]
