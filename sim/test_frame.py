"""The command frame on the firmware's own parser, against the spec of 2026-12-31 (version 1a).

    python3 sim/build.py native && pytest sim/test_frame.py

Time is virtual here, so "after 251 ms" is exact and a run gives the same result each time.
The expected behavior comes from frame.py, which was written from the text of the spec.
Firmware without the frame fails every test here but the check of the vectors' replies.
"""
import json
import os
import random
import select
import subprocess
import sys
import time
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from frame import LARGEST_COMMAND, LARGEST_REPLY, Reader, frame  # noqa: E402
from sim_port import PROGRAM, SimPort                            # noqa: E402

HERE = Path(__file__).parent
VECTORS = json.loads((HERE.parent / 'tests/data/host_link_vectors.json').read_text())
PATTERN = HERE.parent / 'tests/data/G6_2x10_grating_rotation_20px_range6.pat'
STOP, ALL_ON, SET_RATE, GET_RATE, INFO = 0x30, 0xFF, 0x16, 0x17, 0xC2
BEGIN, CHUNK, COMMIT, CANCEL, BLOCK, COUNTERS = 0x87, 0x89, 0x8B, 0x8D, 0x8C, 0x9C


def u16(v): return v.to_bytes(2, 'little')
def u32(v): return v.to_bytes(4, 'little')
def num(b): return int.from_bytes(b, 'little')


class Arena:
    """The simulated controller in virtual time."""

    def __init__(self, *args):
        self.p = subprocess.Popen([str(PROGRAM), '--rows', '2', *map(str, args)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.t, self.replies, self.request = 0, Reader(LARGEST_REPLY, give_up_ms=1e9), 0
        self.wait(15000)                         # past the panel checks after power-on, which hold the main loop up

    def silent(self, ms):
        """True when the controller sends not one byte in this time."""
        self._line(f'step {ms}')
        return self.p.stdout.readline().strip() == '<'

    def _line(self, text):
        self.p.stdin.write(text + '\n')
        self.p.stdin.flush()

    def write(self, data):
        for i in range(0, len(data), 1000):
            self._line('put ' + data[i:i + 1000].hex(' '))

    def wait(self, ms):
        """One step; the replies that came in it."""
        self._line(f'step {ms}')
        self.t += ms
        if not select.select([self.p.stdout], [], [], 60)[0]:
            self.p.kill()
            raise RuntimeError('the simulator hangs')
        got = self.replies.read(bytes.fromhex(self.p.stdout.readline()[1:]))
        assert not self.replies.dropped          # the controller sends frames and nothing else
        return got

    def run(self, writes, tail=600):
        """writes: [(ms, bytes)]. Returns [(ms, request, opcode, body)] of the replies. `written`
        then has the writes with the controller's time: a command can take some ms of its own."""
        got, t, self.written = [], 0, []
        for at, data in [*writes, (writes[-1][0] + tail, b'')]:
            while t < at:
                got += [(t, *f) for f in self.wait(1)]
                t += 1
            self.written.append((self.uptime(), data))
            self.write(data)
        return got

    def uptime(self):
        """ms of the controller's clock; no command is sent."""
        self._line('spi')
        return int(self.p.stdout.readline().split()[-2])

    def ask(self, opcode, body=b'', wait=3000):
        """(status, payload) of one command; every other frame is an error."""
        self.request = self.request % 255 + 1
        self.write(frame(self.request, opcode, body))
        for _ in range(wait):
            got = self.wait(1)
            if got:
                assert [(r, o) for r, o, _ in got] == [(self.request, opcode)]
                return got[0][2][0], got[0][2][1:]
        raise AssertionError(f'no reply to {opcode:02X}')

    def counters(self):
        status, p = self.ask(COUNTERS)
        assert (status, len(p), p[0]) == (0, 25, 1)
        return dict(zip(('run', 'bad', 'given_up', 'refused', 'outside', 'sent'),
                        (num(p[i:i + 4]) for i in range(1, 25, 4))))

    def upload(self, data, target=0, size=4096):
        assert self.ask(BEGIN, u16(target) + u32(len(data)) + u32(zlib.crc32(data))) == (0, u16(4096))
        for at in range(0, len(data), size):
            part = data[at:at + size]
            assert self.ask(CHUNK, u32(at) + part) == (0, u32(at + len(part)))
        return self.ask(COMMIT)

    def download(self, index, size=4096):
        out, total = b'', 1
        while len(out) < total:
            status, p = self.ask(BLOCK, u16(index) + u32(len(out)) + u16(size))
            assert status == 0, p
            total = num(p[:4])
            assert (num(p[4:8]), num(p[10:12])) == (len(out), index) and len(p) > 12
            out += p[12:]
        return out

    def close(self):
        self.p.stdin.close()
        assert self.p.wait(10) == 0


@pytest.fixture
def arena():
    a = Arena(PATTERN)
    yield a
    a.close()


# ---- the frame ---------------------------------------------------------------------

@pytest.mark.parametrize('v', VECTORS['frames'], ids=lambda v: v['name'])
def test_frame_vectors(v, arena):
    raw = bytes.fromhex(v['frame'])
    assert frame(v['request'], v['opcode'], bytes.fromhex(v['body'])) == raw
    if v['direction'] == 'host to controller':
        got = arena.run([(0, raw)], tail=300)
        assert [f[1:3] for f in got] == [(v['request'], v['opcode'])]
        want = [w for w in VECTORS['frames'] if w['direction'] != v['direction']
                and (w['request'], w['opcode']) == (v['request'], v['opcode'])]
        if want and v['opcode'] in (STOP, ALL_ON, BEGIN):        # the others depend on what is set
            assert got[0][3].hex() == want[0]['body']


def test_the_upload_of_the_vectors(arena):
    """Begin and chunk with their replies, byte for byte; the vectors have no reply to the commit."""
    f = {(v['direction'][0], v['request'], v['opcode']): bytes.fromhex(v['frame']) for v in VECTORS['frames']}
    for number, opcode in ((11, BEGIN), (12, CHUNK)):
        arena.write(f['h', number, opcode])
        arena._line('step 50')
        assert bytes.fromhex(arena.p.stdout.readline()[1:]) == f['c', number, opcode]
    assert [g[1:] for g in arena.run([(0, f['h', 13, COMMIT])])] == [(13, COMMIT, b'\0' + u32(zlib.crc32(b'hello')))]


@pytest.mark.parametrize('s', VECTORS['sequences'], ids=lambda s: s['name'])
def test_sequence_vectors(s, arena):
    got = arena.run([(t, bytes.fromhex(h)) for t, h in s['writes']])
    assert [list(f[1:3]) for f in got] == [e[:2] for e in s['expect']]
    assert got[-1][0] <= s['last_by_ms'] + 1
    if got[0][2] == ALL_ON:
        assert got[0][3] == b'\0All-On Received'


def expected(writes, give_up_ms):
    r, out, t = Reader(give_up_ms=give_up_ms), [], writes[0][0]
    for at, data in writes:
        while t < at:
            t += 1
            out += r.read(b'', t)
        out += r.read(data, t)
    return out


def broken_traffic(rnd):
    """Whole, split, cut and damaged frames and noise. Every frame has its own request number."""
    t, writes, k = 0, [], rnd.randint(0, 254)
    for _ in range(rnd.randint(2, 9)):
        k = k % 255 + 1
        opcode = rnd.choice([STOP, GET_RATE, SET_RATE, ALL_ON, 0x32])
        body = {SET_RATE: u16(rnd.choice([100, 200, 250, 400, 0xF5F5])), ALL_ON: bytes([rnd.randint(0, 6)]),
                0x32: b'FR\0\0' + rnd.choice([bytes(1060), rnd.randbytes(1060), b'\xF5\x05\x00\xF5' * 265])}.get(opcode, b'')
        f = bytearray(frame(k, opcode, body))
        if rnd.random() < .15:                                   # a frame that ends in F5
            f = bytearray(next(x for x in (frame(k, ALL_ON, bytes([a, b])) for a in range(256) for b in range(256)) if x[-1] == 0xF5))
        kind = rnd.random()
        if kind < .25:
            del f[rnd.choice([rnd.randint(1, len(f) - 1), len(f) - 1]):]
        elif kind < .35:
            f[rnd.randrange(len(f))] ^= 1 << rnd.randrange(8)
        elif kind < .45:
            f = bytearray(rnd.choice([0xF5, 0, 1, 5, 40, 0x30]) for _ in range(rnd.randint(1, 12)))
        elif kind < .6:
            cut = rnd.randint(1, len(f) - 1)
            writes.append((t, bytes(f[:cut])))
            del f[:cut]
            t += rnd.choice([1, 40, 120, 200, 240])
        writes.append((t, bytes(f)))
        t += rnd.choice([0, 1, 20, 100, 200, 245, 300])
    return writes


@pytest.mark.parametrize('seed', range(int(os.environ.get('FRAME_SEEDS', 8))))   # 40 sequences each
def test_broken_traffic_runs_what_the_spec_says(seed, arena):
    rnd = random.Random(seed)
    for _ in range(40):
        writes = broken_traffic(rnd)
        got = [f[1:3] for f in arena.run(writes)]
        # An edge within 2 ms of the 250 ms may fall on either side.
        want = [[f[:2] for f in expected(arena.written, g)] for g in (250, 248, 249, 251, 252)]
        assert got in want, [(t, d.hex()) for t, d in writes]


def test_the_time_a_command_takes_does_not_count():
    """Rule 5. A frame that was begun behind a slow command is still completed after it."""
    a = Arena('--world', HERE / 'world.txt')
    store = bytes.fromhex('02 02 01 01 10 27 20 4e 30 2a 58 1b')  # panel 2 stores a table
    for later, runs in ((200, True), (300, False)):
        before = a.uptime()
        a.write(frame(1, 0xDD, store) + frame(2, STOP)[:4])
        got = next(filter(None, (a.wait(1) for _ in range(3000))), None)
        assert got and got[0][:2] == (1, 0xDD) and a.uptime() - before > 260   # it held the main loop up
        a.wait(later)
        a.write(frame(2, STOP)[4:])
        assert [f[:2] for f in a.wait(5)] == ([(2, STOP)] if runs else [])
        a.wait(600)
    a.close()


def test_arguments_arrive(arena):
    for hz in (100, 250, 400):
        assert arena.ask(SET_RATE, u16(hz))[0] == 0
        assert arena.ask(GET_RATE) == (0, u16(hz))


def test_limits(arena):
    before = arena.counters()
    assert arena.ask(STOP, bytes(67))[0] == 1                    # N = 68
    got = arena.run([(0, frame(5, 0x32, bytes(LARGEST_COMMAND - 1)))])
    assert [f[1:3] for f in got] == [(5, 0x32)]                  # a frame; what the status says is not the parser's
    assert arena.run([(0, frame(6, 0x32, bytes(LARGEST_COMMAND)))]) == []
    after = arena.counters()
    assert after['refused'] - before['refused'] == 1
    assert after['bad'] == before['bad']                         # too long is no frame, so no check sum was compared


def test_request_number_0_does_not_run(arena):
    arena.ask(ALL_ON, b'\x03')
    before = arena.counters()
    arena.write(frame(0, STOP))
    assert arena.silent(600)
    after = arena.counters()
    assert (after['refused'] - before['refused'], after['run'] - before['run']) == (1, 1)
    a = arena.ask(0x33)
    arena.wait(100)
    assert arena.ask(0x33) != a                                  # still displaying


@pytest.mark.parametrize('line', ['step', 'step -1', 'step 1x', '85 01 00', '01', 'put F5 100'])
def test_a_line_that_is_none_ends_the_program(line):
    r = subprocess.run([str(PROGRAM)], input=line + '\n01 1E\n', capture_output=True, text=True, timeout=20)
    assert (r.returncode, r.stdout) == (1, '') and r.stderr.startswith('error: ')


def test_a_stop_refused_on_request(arena):
    arena._line('set stop-fault 1 1')
    assert arena.p.stdout.readline() == 'ok\n'
    assert arena.ask(STOP, bytes(67))[0] == 1                    # too long: no Stop, the fault waits
    assert [arena.ask(STOP)[0] for _ in range(3)] == [0, 1, 0]


def test_the_same_number_twice_runs_twice(arena):
    assert [f[1:3] for f in arena.run([(0, frame(9, STOP) * 2)])] == [(9, STOP)] * 2


def test_counters(arena):
    a = arena.counters()
    bad = bytearray(frame(3, ALL_ON, b'\3'))
    bad[5] ^= 1
    arena.run([(0, b'\1\2\3'), (1, bytes(bad)), (2, frame(4, STOP)), (3, frame(5, ALL_ON, b'\3')[:5])])
    b = arena.counters()
    d = {k: b[k] - a[k] for k in a}
    assert (d['run'], d['bad'], d['given_up'], d['refused'], d['sent']) == (2, 1, 1, 0, 2)
    assert d['outside'] >= 3


def test_controller_info_names_the_frame(arena):
    status, p = arena.ask(INFO)
    assert status == 0 and num(p[8:12]) >> 20 & 1


def test_a_host_that_does_not_read_loses_no_reply():
    """Section 4, "One reply at a time": the controller stops taking commands instead."""
    with SimPort('--rows', 2) as port:
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        data = b''.join(frame(i % 255 + 1, STOP if i % 2 else GET_RATE) for i in range(3000))
        sent, replies, got = 0, Reader(LARGEST_REPLY, give_up_ms=1e9), []
        quiet = time.monotonic()
        while time.monotonic() - quiet < 1:                      # write until nothing more is taken
            try:
                n = os.write(fd, data[sent:sent + 700])
                sent, quiet = sent + n, time.monotonic() if n else quiet
            except BlockingIOError:
                time.sleep(0.01)
        assert sent < len(data)                                  # it did stop
        end = time.monotonic() + 30
        while len(got) < 3000 and time.monotonic() < end:
            try:
                got += replies.read(os.read(fd, 65536))
            except BlockingIOError:
                time.sleep(0.001)
            if sent < len(data):
                try:
                    sent += os.write(fd, data[sent:sent + 700])
                except BlockingIOError:
                    pass
        os.close(fd)
    assert [f[:2] for f in got] == [(i % 255 + 1, STOP if i % 2 else GET_RATE) for i in range(3000)]


# ---- files --------------------------------------------------------------------------

def test_block_read(arena):
    want = PATTERN.read_bytes()
    assert arena.download(1) == want
    assert arena.download(1, 1024) == want
    status, p = arena.ask(BLOCK, u16(1) + u32(0) + u16(65535))
    assert (status, len(p)) == (0, 12 + 4096)                    # asked for more: 4096 bytes, and the host goes on from there


def test_upload_replaces_only_at_commit(arena):
    old, new = PATTERN.read_bytes(), PATTERN.read_bytes()
    new = new[:-1] + bytes([new[-1] ^ 1])
    crc = zlib.crc32(new)
    assert arena.ask(BEGIN, u16(1) + u32(len(new)) + u32(crc))[0] == 0
    for at in range(0, len(new), 4096):
        assert arena.ask(CHUNK, u32(at) + new[at:at + 4096])[0] == 0
    assert arena.download(1) == old                              # other commands work in between
    assert arena.ask(COMMIT) == (0, u32(crc))
    assert arena.download(1) == new


@pytest.mark.parametrize('end', ['wrong CRC-32', 'not complete', 'cancel', 'silence', 'another begin'])
def test_a_failed_upload_leaves_the_old_file(arena, end):
    old = PATTERN.read_bytes()
    assert arena.ask(BEGIN, u16(1) + u32(5000) + u32(1))[0] == 0
    assert arena.ask(CHUNK, u32(0) + bytes(4096))[0] == 0
    if end == 'wrong CRC-32':
        assert arena.ask(CHUNK, u32(4096) + bytes(904))[0] == 0
    if end in ('wrong CRC-32', 'not complete'):
        assert arena.ask(COMMIT)[0] == 7
    elif end == 'cancel':
        assert arena.ask(CANCEL) == (0, b'')
    elif end == 'silence':
        arena.wait(31000)
    else:
        assert arena.ask(BEGIN, u16(0) + u32(5) + u32(1))[0] == 0
    assert arena.download(1) == old
    assert num(arena.ask(0x80)[1]) == 1


def test_upload_to_staging_and_name_it(arena):
    data = (HERE.parent / 'tests/data/G6_2x10_bright-bar_5pct.pat').read_bytes()
    assert arena.upload(data, size=1000) == (0, u32(zlib.crc32(data)))
    status, index = arena.ask(0x83, u16(0) + b'\x07new.pat')
    assert status == 0 and num(arena.ask(0x80)[1]) == 2
    assert arena.download(num(index)) == data
    assert arena.download(3 - num(index)) == PATTERN.read_bytes()


def test_upload_rules(arena):
    data = bytes(range(256)) * 20
    begin = u16(0) + u32(len(data)) + u32(zlib.crc32(data))
    assert arena.ask(CHUNK, u32(0) + b'x')[0] == 13
    assert arena.ask(COMMIT)[0] == 13
    assert arena.ask(CANCEL) == (0, b'')
    assert arena.ask(BEGIN, u16(0) + u32(0) + u32(0))[0] == 1    # size 0
    assert arena.ask(BEGIN, begin)[0] == 0
    assert arena.ask(CHUNK, u32(100) + data[:10]) == (2, u32(0))
    for _ in range(2):                                           # the last chunk again: accepted, not written twice
        assert arena.ask(CHUNK, u32(0) + data[:4096]) == (0, u32(4096))
    assert arena.ask(STOP)[0] == 0
    assert arena.ask(COMMIT)[0] == 7                             # not complete
    assert arena.ask(COMMIT)[0] == 13                            # "begin again"
    wrong = u16(0) + u32(10) + u32(1)
    assert arena.ask(BEGIN, wrong)[0] == 0
    assert arena.ask(CHUNK, u32(0) + data[:10])[0] == 0
    assert arena.ask(COMMIT)[0] == 7                             # wrong CRC-32
    assert arena.ask(BEGIN, wrong)[0] == 0
    assert arena.ask(BEGIN, begin)[0] == 0                       # ends the one left open
    assert arena.ask(CHUNK, u32(0) + data[:4096])[0] == 0
    assert arena.ask(CHUNK, u32(4096) + data[4096:]) == (0, u32(len(data)))
    assert arena.ask(COMMIT) == (0, u32(zlib.crc32(data)))


def test_upload_waits_for_a_display(arena):
    data = b'hello'
    assert arena.ask(BEGIN, u16(0) + u32(5) + u32(zlib.crc32(data)))[0] == 0
    assert arena.ask(ALL_ON, b'\3')[0] == 0
    assert arena.ask(CHUNK, u32(0) + data)[0] == 10
    assert arena.ask(STOP)[0] == 0
    assert arena.ask(CHUNK, u32(0) + data)[0] == 0
    assert arena.ask(COMMIT) == (0, u32(zlib.crc32(data)))


def test_upload_ends_after_30_s(arena):
    data = b'hello'
    assert arena.ask(BEGIN, u16(0) + u32(5) + u32(zlib.crc32(data)))[0] == 0
    arena.wait(29000)
    assert arena.ask(CHUNK, u32(0) + data[:2])[0] == 0
    arena.wait(29000)
    assert arena.ask(CHUNK, u32(2) + data[2:4])[0] == 0
    arena.wait(31000)
    assert arena.ask(CHUNK, u32(4) + data[4:])[0] == 13


def test_upload_to_a_changed_list(arena):
    data = PATTERN.read_bytes()
    arena.upload(data)
    assert arena.ask(0x83, u16(0) + b'\x07new.pat')[0] == 0
    assert arena.ask(BEGIN, u16(1) + u32(5) + u32(zlib.crc32(b'hello')))[0] == 0
    assert arena.ask(0x86, u16(2))[0] == 0
    status = arena.ask(CHUNK, u32(0) + b'hello')[0]
    assert 14 in (status, arena.ask(COMMIT)[0])


def test_no_card(tmp_path):
    with_out = tmp_path / 'no-card.txt'
    with_out.write_text('card none\n')
    a = Arena('--world', with_out)
    assert a.ask(BEGIN, u16(0) + u32(5) + u32(1))[0] == 4
    a.close()


@pytest.mark.parametrize('opcode, body', [(0x84, u16(1)), (0x8A, b''), (0x85, u16(1) + bytes(8)), (0xE0, bytes(8))])
def test_retired_commands_are_unknown(arena, opcode, body):
    assert arena.ask(opcode, body) == arena.ask(0x9F)            # 0x9F: never used
    assert arena.ask(GET_RATE)[0] == 0
