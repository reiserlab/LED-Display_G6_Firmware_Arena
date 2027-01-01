"""Tests of the simulator itself, with expected replies. It opens no serial port but its own.

    python3 sim/build.py native && pytest sim/test_sim.py
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from frame import LARGEST_REPLY, Reader, frame  # noqa: E402
from sim_port import PROGRAM, SimPort  # noqa: E402

HERE = Path(__file__).parent


class Host:
    """A host on the simulator's port, without a serial library. A command is written as length,
    opcode, arguments and a reply comes back as length (low byte), status, opcode, payload; the
    frame around them is made here."""

    request = 0

    def __init__(self, port):
        assert port.startswith('/dev/ttys') or port.startswith('/dev/pts/')
        self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)

    def ask(self, text, wait=2.0):
        _, opcode, *args = bytes.fromhex(text)
        self.request = self.request % 255 + 1
        os.write(self.fd, frame(self.request, opcode, args))
        replies, end = Reader(LARGEST_REPLY), time.monotonic() + wait
        while time.monotonic() < end:
            try:
                got = replies.read(os.read(self.fd, 4096))
            except BlockingIOError:
                time.sleep(0.001)
                continue
            for request, echo, body in got:
                if (request, echo) == (self.request, opcode):
                    return (bytes([len(body) + 1 & 255, body[0], echo]) + body[1:]).hex(' ')
        return ''


@pytest.fixture
def host():
    with SimPort('--rows', 2) as port:
        h = Host(port)
        yield h
        os.close(h.fd)


def test_rows_come_from_the_option(host):
    assert host.ask('01 d2').startswith('06 00 d2 02 04 0a')     # 2 of 4 rows, 10 columns


@pytest.mark.parametrize('rows', ['0', '5', '258', '2junk', ''])
def test_wrong_rows_are_refused(rows):
    r = subprocess.run([PROGRAM, '--rows', rows], input='', capture_output=True, text=True, timeout=10)
    assert r.returncode == 1 and '--rows' in r.stderr


def test_dio_mode_is_checked_by_the_firmware(host):
    assert host.ask('03 ae 02 00')[3:5] == '01'                  # refused
    assert host.ask('03 ae 01 00')[3:5] == '00'


def test_an_input_does_not_keep_the_output_level(host):
    host.ask('03 ae 01 00')
    assert host.ask('03 aa 03 01')[3:5] == '00'
    assert host.ask('01 af') == '09 00 af 03 01 00 01 00 00 00'  # output, port 3 high
    host.ask('03 ae 00 00')
    assert host.ask('01 af') == '09 00 af 03 00 00 00 00 00 00'


def test_all_on_and_stop(host):
    def frames():
        a = host.ask('01 33')
        time.sleep(0.2)
        return a, host.ask('01 33')
    assert host.ask('02 ff 06')[3:5] == '00'
    a, b = frames()
    assert a != b
    assert host.ask('01 30')[3:5] == '00'
    a, b = frames()
    assert a == b


def test_clock_follows_the_computer(host):
    def uptime():
        return int.from_bytes(bytes.fromhex(host.ask('01 ca'))[5:9], 'little') / 1000
    off = []
    for _ in range(3):                                           # on a busy computer it stands still at times
        a, t = uptime(), time.monotonic()
        time.sleep(1.5)
        off.append(uptime() - a - (time.monotonic() - t))
        assert off[-1] < 0.1                                     # it never runs ahead
        if off[-1] > -0.1:
            return
    pytest.fail(f'the clock is off by {off} s')


def test_after_a_reset_it_is_silent_and_idle():
    with SimPort() as port:
        h = Host(port)
        assert 'rebooting'.encode().hex(' ') in h.ask('01 01')
        assert h.ask('01 d2', wait=0.3) == ''
        os.close(h.fd)


def test_the_command_cannot_reach_a_real_port():
    """Reads only the details (stat) of the ports that exist: no port is opened."""
    ports = [str(p) for p in Path('/dev').glob('cu.*')]
    if sys.platform != 'darwin' or not ports:
        pytest.skip('needs macOS and a serial device')
    for p in ports:
        os.stat(p)                                               # allowed outside
    code = ("import os\nfor p in %r:\n try: os.stat(p); print('reached', p)\n except PermissionError: print('blocked')\n"
            "os.close(os.open('{port}', os.O_RDWR | os.O_NOCTTY)); print('sim ok')" % ports)
    r = subprocess.run([sys.executable, HERE / 'sim_port.py', '--', sys.executable, '-c', code], capture_output=True, text=True)
    assert r.stdout.split() == ['blocked'] * len(ports) + ['sim', 'ok'], r.stdout + r.stderr


def test_a_command_without_port_never_starts(tmp_path):
    mark = tmp_path / 'started'
    r = subprocess.run([sys.executable, HERE / 'sim_port.py', '--', 'touch', mark], capture_output=True, text=True)
    assert r.returncode != 0 and 'refused' in r.stderr
    assert not mark.exists()
