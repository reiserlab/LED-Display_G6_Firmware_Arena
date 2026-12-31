"""Probe for the host-only run (`--host-only`). NOT part of any suite: the file
name does not start with `test_`, so pytest collects it only when it is named.
tests/test_command_table.py runs it in a pytest of its own, with `--host-only`
and a port that does not exist, and reads what happened to each test below.

Never run this file without `--host-only`: three of its tests then look for a
controller.
"""

import subprocess
import sys

from .transport import SerialTransport, TcpTransport

NO_SUCH_PORT = "/dev/null/no-such-port"


def test_plain():
    pass


def test_takes_transport(transport):
    raise AssertionError("ran with a transport")


def test_takes_transport_through_pat(pat):
    raise AssertionError("ran with a transport")


def test_asks_for_transport_at_run_time(request):
    request.getfixturevalue("transport")
    raise AssertionError("got a transport")


def test_opens_a_serial_transport_itself():
    SerialTransport(NO_SUCH_PORT).open()
    raise AssertionError("opened a port")


def test_opens_a_tcp_transport_itself():
    TcpTransport("192.0.2.1").open()      # TEST-NET-1: an address that is never routed
    raise AssertionError("opened a connection")


def test_a_program_started_by_a_test_opens_a_serial_transport():
    # The refusal reaches a child process (a bench tool run by a test). Passes when
    # the child was refused; the port does not exist in any case.
    code = f"from tests.transport import SerialTransport; SerialTransport({NO_SUCH_PORT!r}).open()"
    child = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert child.returncode != 0
    assert "host tests only (--host-only): serial port" in child.stderr, child.stderr
