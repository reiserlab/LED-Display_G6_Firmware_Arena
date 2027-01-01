"""Tests of a restart of the simulated controller: the reset command (0x01), the watchdog and the power switch.
What is kept and what is gone, in virtual time; then the port, which goes away and comes back.

    python3 sim/build.py native && pytest sim/test_restart.py
"""
import os
import re
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
from frame import LARGEST_REPLY, Reader, frame  # noqa: E402
from sim_port import PROGRAM, SimPort  # noqa: E402
from test_sim import Host  # noqa: E402
from test_world import PATTERN, START, run, u16  # noqa: E402
from tests.telemetry_codec import parse_block  # noqa: E402
from tests.test_health import HEALTH_FMT, Health  # noqa: E402

POWER_ON, SOFTWARE, WATCHDOG = 0x01, 0x02, 0x80                  # SRC_SRSR
WORLD = 'rows 2\npanel 1-20 present\npanel 1-20 firmware 0b0b0005\nreference 0b0b0005\n'
RESETS = {SOFTWARE: '01 01\n', WATCHDOG: 'set busy 9000\nstep 2100\n', POWER_ON: 'set power-cycle\n'}
TABLE = '10 27 20 4e 30 2a 58 1b'


def health(reply):
    return Health._make(struct.unpack(HEALTH_FMT, reply[3:]))


def trace(reply):
    return parse_block(reply[3:])


@pytest.mark.parametrize('cause', RESETS)
def test_what_a_reset_keeps(tmp_path, cause):
    """Before it: 2.5 V on Analog Out, All On, a stored and an unstored panel table."""
    before = ('02 a8 01\n03 a0 c4 09\n0d dd 02 02 01 01 ' + TABLE + '\nstep 500\n0d dd 03 03 00 01 ' + TABLE + '\n'
              '02 ff 03\nstep 50\n01 16\n')
    after = '01 ca\n08 a9 ff ff ff ff b2 00 00\n01 a1\nstep 9000\n02 dc 02\n02 dc 03\n01 ca\n'
    r = run(tmp_path, WORLD, START + before + RESETS[cause] + after)
    h, late = [health(x) for x in r if x[2:3] == b'\xca']
    assert h.reset_cause == late.reset_cause == cause
    assert 3000 < h.uptime_ms < 6000 and h.loop_count < 3 and h.state == 0          # its clock and its counters start again
    assert late.uptime_ms > h.uptime_ms + 8000
    header, records = trace(next(x for x in r if x[2:3] == b'\xa9'))
    kept = cause != POWER_ON                                      # the trace, and the record of the last step
    assert (header.boot_count, bool(header.flags & 2), bool(h.flags & 8)) == (kept, kept, kept)
    assert u16(next(x for x in r if x[2:3] == b'\xa1'), 3) == 0                     # setup() puts Analog Out to 0 V
    tables = [x[7:15].hex(' ') for x in r if x[2:3] == b'\xdc']
    own = struct.pack('<4H', 7700, 9900, 16100, 11300).hex(' ')
    assert tables == [TABLE, own if cause == POWER_ON else TABLE]                   # not stored: gone with the power


def test_the_trace_goes_on(tmp_path):
    """As tests/test_telemetry.py, test_ring_survives_system_reset: the record of the start has the next number, and the
    reset command itself is not in the trace."""
    block, take = '08 a9 ff ff ff ff b2 00 00\n', ''.join(f'08 a9 {n:02x} 00 00 00 b2 00 00\n' for n in range(100))
    r = run(tmp_path, 'rows 2\n', START + take + '01 17\n' + block + '01 01\n' + block)
    (_, old), (_, new) = [trace(x) for x in r if x[2:3] == b'\xa9'][-2:]
    assert [x.fields.get('cmd') for x in old] == [0x17]
    assert new[0] == old[0] and new[1].seq == old[0].seq + 1
    assert new[1].fields['kind'] == 1 and new[1].fields['code'] == SOFTWARE


def test_the_last_step_before_the_reset(tmp_path):
    def after(reset):
        return health(run(tmp_path, WORLD, START + reset + '01 ca\n')[-1])
    h = after('01 01\n')                                          # sending its reply was the last step, and that had ended
    assert (h.prev_breadcrumb, h.prev_wdog_pc, h.wdog_flags & 6, h.wdog_cs_boot) == (0, 0, 0, 0x2520) and h.prev_isr_count > 1000
    h = after('set busy 2500\nstep 3000\n')
    assert (h.prev_breadcrumb, h.wdog_flags & 6, h.prev_wdog_pc, h.wdog_cs_boot) == (0, 6, 0x51515151, 0x31E0)


def test_the_watchdog_bites_after_two_seconds(tmp_path):
    def causes(*lines):
        return [health(x).reset_cause for x in run(tmp_path, WORLD, START + ''.join(x + '\n01 ca\n' for x in lines)) if x[2:3] == b'\xca']
    assert causes('set busy 1900\nstep 1950') == [POWER_ON]
    assert causes('set busy 2050\nstep 2100') == [WATCHDOG]
    assert causes('02 a8 31\nstep 1900', 'step 200') == [POWER_ON, WATCHDOG]        # no longer set back (bench switch of 0xA8)
    assert causes('02 a8 51\nset busy 5000\nstep 5100') == [POWER_ON]               # off


def test_a_reset_cuts_off_the_command_that_runs(tmp_path):
    """The watchdog bites while a table is stored in ten panels, one after the other: two have it, and no reply says more."""
    r = run(tmp_path, WORLD, START + '02 a8 31\nstep 1979\n0d dd 01 0a 01 01 ' + TABLE + '\n01 ca\nstep 9000\n' + ''.join(f'02 dc {p:02x}\n' for p in range(1, 11)))
    assert not [x for x in r if x[2:3] == b'\xdd'] and health(next(x for x in r if x[2:3] == b'\xca')).reset_cause == WATCHDOG
    assert [x[7:15].hex(' ') == TABLE for x in r if x[2:3] == b'\xdc'] == [True] * 2 + [False] * 8


def test_a_step_goes_on_after_the_restart(tmp_path):
    """The restart comes in the middle of a step: what came before it is printed with the rest, and the time adds up."""
    ask = frame(200, 0xD2).hex(' ')
    r = subprocess.run([PROGRAM], input=f'step 15000\nput {ask}\nput {frame(201, 0x01).hex(" ")}\nstep 20000\nspi\n'.replace('\n', '\nspi\n', 1), capture_output=True, text=True, timeout=60)
    first, began, both, spi = r.stdout.splitlines()
    began = int(re.search(r'at (\d+) ms', began).group(1))
    assert [x[0] for x in Reader(LARGEST_REPLY).read(bytes.fromhex(both[1:]))] == [200, 201]
    assert int(re.search(r'at (\d+) ms', spi).group(1)) in range(began + 20000, began + 20003) and first == '<'


def test_input_and_settings_are_not_lost(tmp_path):
    """The lines behind a reset, all read before it. Supply, load and the faults of a panel stay; input on the wire does not."""
    (tmp_path / 'w.txt').write_text(WORLD + 'supply 123 0 0\nload 30\n')
    half = frame(9, 0x30).hex(' ')[:8]
    lines = START + f'set fault 2 no-table\n02 dc 02\nset stop-fault 1 1\nput {half}\n01 01\n02 dc 02\n01 30\n01 30\nstep 2100\n01 ca\n02 dc 02\n02 dc 02\n' + 'state\n' + '01 17\n' * 500 + '01 d2'
    r = subprocess.run([PROGRAM, '--world', tmp_path / 'w.txt'], input=lines, capture_output=True, text=True, timeout=60)
    replies = [bytes.fromhex(x[1:]) for x in r.stdout.splitlines() if x[0] == '<']
    assert r.returncode == 0, r.stderr
    assert [x[1] for x in replies if x[2:3] == b'\xdc'] == [1, 1, 1, 1]
    assert [x[1] for x in replies if x[2:3] == b'\x30'] == [0, 1]
    assert '"supply_ma":123,' in r.stdout
    assert [health(x).busy_permille for x in replies if x[2:3] == b'\xca'] == [300]
    assert sum(x[2:3] == b'\x17' for x in replies) == 500 and replies[-1][2] == 0xD2   # also the last line, without its end


def test_the_card_is_kept(tmp_path):
    got = []
    for reset in ('', '01 01\n', '01 01\nset power-cycle\n01 01\n'):
        r = subprocess.run([PROGRAM, PATTERN], input=START + reset + '01 80\n09 8c 01 00 00 00 00 00 00 10\n', capture_output=True, text=True, timeout=60)
        got.append(r.stdout.splitlines()[-2:])
    assert got[0] == got[1] == got[2] and len(got[0][1]) > 10000
    (tmp_path / 'w.txt').write_text('card none\n')
    assert not health(run(tmp_path, 'card none\n', START + '01 01\n01 ca\n')[-1]).flags & 1   # and a card that is not there


def test_the_power_supply_over_a_restart(tmp_path):
    def state(setting, reset):
        return run(tmp_path, '', START + f'set power {setting}\nstep 3000\n{reset}step 3000\n01 9b\n')[-1][5]
    for reset in RESETS.values():
        assert [state(s, reset) for s in ('contract 3000', 'off', 'no-source')] == [4, 0, 0]
    # These two faults begin after a start with power-on. A reset finds them there: setup() waits 1.5 s, then turns PD off.
    resets = ('', 'set power-cycle\n', '01 01\n')
    assert [[state(s, r) for r in resets] for s in ('no-contract', 'no-answer')] == [[5, 5, 0], [7, 7, 0]]


@pytest.mark.parametrize('line', ['power-cycle now', 'power-cycles'])
def test_a_wrong_line_restarts_nothing(tmp_path, line):
    r = subprocess.run([PROGRAM], input=START + f'set {line}\n01 ca\n', capture_output=True, text=True, timeout=60)
    assert health(bytes.fromhex(r.stdout.splitlines()[-1][1:])).uptime_ms > 15000
    (tmp_path / 'w.txt').write_text('power-cycle\n')
    r = subprocess.run([PROGRAM, '--world', tmp_path / 'w.txt'], input='', capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and 'only while' in r.stderr


# ---- the port ----------------------------------------------------------------------

def lost(h):
    """Reads until the port is gone; what came before."""
    got, end = b'', time.monotonic() + 5
    while time.monotonic() < end:
        try:
            b = os.read(h.fd, 4096)
        except BlockingIOError:
            time.sleep(0.001)
            continue
        except OSError:
            b = b''
        if not b:
            os.close(h.fd)
            return got
        got += b
    pytest.fail('the port is still there')


def back(h):
    end = time.monotonic() + 5
    while not os.path.exists(h.port):
        assert time.monotonic() < end, 'the port does not come back'
        time.sleep(0.005)
    h.open()


def answers(h, text='01 ca'):
    end = time.monotonic() + 10
    while not (r := h.ask(text, wait=0.3)):
        assert time.monotonic() < end, 'no answer'
    return bytes.fromhex(r)


def test_a_host_that_reads_late_gets_the_last_replies():
    """More than the port holds at a time, and the reset behind it."""
    with SimPort('--rows', 2, PATTERN) as port:
        h = Host(port)
        os.write(h.fd, b''.join(frame(n, 0xCA) for n in range(1, 61)) + frame(61, 0x01))
        time.sleep(0.05)
        assert [x[0] for x in Reader(LARGEST_REPLY).read(lost(h))] == list(range(1, 62))


def test_the_port_goes_and_comes_back():
    """Times of the computer's clock: 0.3 s without a port, then no answer until setup() is over."""
    sim = SimPort('--rows', 2, PATTERN)
    with sim as port:
        h = Host(port)
        os.write(h.fd, frame(77, 0xD2) + frame(78, 0x01))
        began = time.monotonic()
        assert [x[0] for x in Reader(LARGEST_REPLY).read(lost(h))] == [77, 78]      # the replies before it are not lost
        gone = time.monotonic() - began
        assert not os.path.exists(port)
        back(h)
        there = time.monotonic() - began
        assert gone < 0.25 and 0.29 < there < 1, (gone, there)
        os.write(h.fd, frame(99, 0xD2))                           # taken, and answered later
        sim.set('panel 5 present')                                # settings work meanwhile
        assert sim.state()['panels'][4]['present']
        replies, got = Reader(LARGEST_REPLY), []
        while not got and time.monotonic() - began < 8:
            try:
                got = replies.read(os.read(h.fd, 4096))
            except BlockingIOError:
                time.sleep(0.001)
        took = time.monotonic() - began
        assert [x[0] for x in got] == [99]
        r = health(answers(h))
        assert 2.9 < took < 7 and r.reset_cause == SOFTWARE
        assert abs(took * 1000 - r.uptime_ms) < 500               # the two clocks agree again
        # Again, before the start-up is over: it begins anew.
        sim.set('power-cycle')
        assert lost(h) == b''
        back(h)
        began = time.monotonic()
        sim.set('power-cycle')
        lost(h)
        back(h)
        assert health(answers(h)).reset_cause == POWER_ON
        assert 2.9 < time.monotonic() - began < 5.5                # not its 3.5 s and the rest of the one before
        os.close(h.fd)
    assert not os.path.exists(os.path.dirname(port))


def test_lines_after_a_restart_and_the_end_of_the_input():
    """All of them in one piece, and the input ends at once."""
    p = subprocess.Popen([PROGRAM, '--port'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    port = p.stdout.readline().strip()
    out, _ = p.communicate('power-cycle\npanel 7 present\nstate\n', timeout=20)
    assert out.startswith('ok\nok\n{') and p.returncode == 0 and not os.path.exists(os.path.dirname(port))


def test_a_file_of_someone_else_in_the_place_of_the_port_stays():
    p = subprocess.Popen([PROGRAM, '--port'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    port = Path(p.stdout.readline().strip())
    h = Host(port)
    os.write(h.fd, frame(1, 0xD2))                                # its reply is not read: the port waits 0.1 s for that
    time.sleep(0.2)
    p.stdin.write('power-cycle\n')
    p.stdin.flush()
    assert p.stdout.readline() == 'ok\n' and not os.path.lexists(port)   # gone when the answer comes
    port.write_text('mine')
    assert p.wait(10) == 1 and port.read_text() == 'mine'
    os.close(h.fd)
    p.communicate()
    port.unlink()
    port.parent.rmdir()


def test_a_cold_start():
    with SimPort('--rows', 2, '--cold') as port:
        began = time.monotonic()
        h = Host(port)
        assert h.ask('01 d2', wait=1) == ''
        r = health(answers(h))
        assert 2 < time.monotonic() - began < 7 and r.reset_cause == POWER_ON and r.uptime_ms < 9000
        os.close(h.fd)


@pytest.mark.parametrize('by', [signal.SIGSTOP, signal.SIGKILL])
def test_a_simulator_that_hangs_or_is_killed_leaves_no_port_behind(by):
    sim = SimPort()
    with pytest.raises(RuntimeError, match='exit -9'), sim as port:
        sim._p.send_signal(by)
    assert not os.path.lexists(port) and not os.path.exists(os.path.dirname(port))


def test_a_killed_simulator_leaves_no_port_behind():
    p = subprocess.Popen([PROGRAM, '--port'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    port = p.stdout.readline().strip()
    assert os.path.exists(port)
    p.send_signal(signal.SIGTERM)
    assert p.wait(5) == 128 + signal.SIGTERM and not os.path.exists(os.path.dirname(port))
    p.stdin.close()
    p.stdout.close()
