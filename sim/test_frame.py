"""The command frame on the firmware's own parser, against the spec of 2026-12-31 (version 2).

    python3 sim/build.py native && pytest sim/test_frame.py

Time is virtual here, so "after 1 s" is exact and a run gives the same result each time.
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
READS = bytes.fromhex('17 1C 1E 33 72 80 82 88 8C 91 93 95 97 9B 9C A1 A4 A5 A7 A9 AB AD AF B0 C1 C2 C4 C6'
                      'CA CB CC CD D1 D2 D4 D6 D8 DA DC DE E3')          # section 7


def u16(v): return v.to_bytes(2, 'little')
def u32(v): return v.to_bytes(4, 'little')
def num(b): return int.from_bytes(b, 'little')


class Arena:
    """The simulated controller in virtual time."""

    def __init__(self, *args):
        self.p = subprocess.Popen([str(PROGRAM), '--rows', '2', *map(str, args)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.replies, self.request = Reader(LARGEST_REPLY), 0
        self.model = Reader()                    # reads what the controller reads, from the start
        self.wait(15000)                         # past the panel checks after power-on, which hold the main loop up

    def silent(self, ms):
        """True when the controller sends not one byte in this time."""
        self._line(f'step {ms}')
        return self.p.stdout.readline().strip() == '<'

    def _line(self, text):
        self.p.stdin.write(text + '\n')
        self.p.stdin.flush()

    def write(self, data):
        self.model.read(data)
        for i in range(0, len(data), 1000):
            self._line('put ' + data[i:i + 1000].hex(' '))

    def wait(self, ms):
        """One step; the replies that came in it."""
        self._line(f'step {ms}')
        if not select.select([self.p.stdout], [], [], 60)[0]:
            self.p.kill()
            raise RuntimeError('the simulator hangs')
        got = self.replies.read(bytes.fromhex(self.p.stdout.readline()[1:]))
        assert not self.replies.dropped          # the controller sends frames and nothing else
        return got

    def run(self, writes, tail=600):
        """writes: [(ms, bytes)]. Returns [(ms, request, opcode, body)] of the replies."""
        got, t = [], 0
        for at, data in [*writes, (writes[-1][0] + tail, b'')]:
            while t < at:
                got += [(t, *f) for f in self.wait(1)]
                t += 1
            self.write(data)
        return got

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
        assert (status, len(p), p[0]) == (0, 29, 2)
        return dict(zip(('run', 'bad', 'unfinished', 'refused', 'dropped', 'sent', 'lost'),
                        (num(p[i:i + 4]) for i in range(1, 29, 4))))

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
    assert_counts(arena)
    assert got[-1][0] <= s['last_by_ms'] + 1
    if got[0][2] == ALL_ON:
        assert got[0][3] == b'\0All-On Received'


@pytest.mark.parametrize('s', VECTORS['replies'], ids=lambda s: s['name'])
def test_reply_vectors(s):
    got = Reader(LARGEST_REPLY).read(bytes.fromhex(s['bytes']))
    assert [[r, o, b.hex()] for r, o, b in got] == s['expect']


def assert_counts(arena):
    """The controller's counters of what was no good frame are those of the reader from the spec."""
    c, m = arena.counters(), arena.model
    assert (c['bad'], c['unfinished'], c['dropped']) == (m.bad, m.unfinished, m.dropped)


def broken_traffic(rnd):
    """Whole, split, cut and damaged frames and noise. Every frame has its own request number."""
    t, writes, k = 0, [], rnd.randint(0, 254)
    for _ in range(rnd.randint(2, 9)):
        k = k % 255 + 1
        opcode = rnd.choice([STOP, GET_RATE, SET_RATE, ALL_ON, 0x32])
        body = {SET_RATE: u16(rnd.choice([100, 200, 250, 400, 0xF5F5])), ALL_ON: bytes([rnd.randint(0, 6)]),
                0x32: b'FR\0\0' + rnd.choice([bytes(1060), rnd.randbytes(1060), b'\xF5\xF6\x01\x02' * 265])}.get(opcode, b'')
        f = bytearray(frame(k, opcode, body))
        if rnd.random() < .15:                                   # a check sum that ends in F5 or F6
            f = bytearray(next(x for x in (frame(k, ALL_ON, bytes([a, b])) for a in range(256) for b in range(256)) if x[-2] == 0xF6))
        kind = rnd.random()
        if kind < .25:
            del f[rnd.choice([rnd.randint(1, len(f) - 1), len(f) - 1]):]
        elif kind < .35:
            f[rnd.randrange(len(f))] ^= 1 << rnd.randrange(8)
        elif kind < .45:
            f = bytearray(rnd.choice([0xF5, 0xF6, 0, 1, 2, 5, 40, 0x30]) for _ in range(rnd.randint(1, 12)))
        elif kind < .6:
            cut = rnd.randint(1, len(f) - 1)
            writes.append((t, bytes(f[:cut])))
            del f[:cut]
            t += rnd.choice([0, 1, 40, 400])
        writes.append((t, bytes(f)))
        t += rnd.choice([0, 1, 20, 300])
    return writes


@pytest.mark.parametrize('seed', range(int(os.environ.get('FRAME_SEEDS', 8))))   # 40 sequences each
def test_broken_traffic_runs_what_the_spec_says(seed, arena):
    rnd = random.Random(seed)
    for _ in range(40):
        writes = broken_traffic(rnd)
        probe = Reader()
        probe.core = None if arena.model.core is None else bytearray(arena.model.core)
        probe.escape = arena.model.escape
        want = [f[:2] for f in probe.read(b''.join(d for _, d in writes)) if f[0]]
        got = [f[1:3] for f in arena.run(writes)]
        assert got == want, [(t, d.hex()) for t, d in writes]
        assert_counts(arena)


def test_no_rule_has_a_time_in_it(arena):
    f = frame(1, ALL_ON, b'\3')
    assert arena.run([(0, f[:4]), (20000, f[4:])])[0][1:3] == (1, ALL_ON)


def test_nothing_left_of_a_frame_joins_with_what_follows(arena):
    """In 1a a stray F5 behind a frame waited without a limit and could make a Stop of later bytes."""
    arena.ask(ALL_ON, b'\3')
    ended_in_f5 = next(f for f in (frame(n, GET_RATE) for n in range(1, 256)) if f.endswith(b'\xF6\x01'))
    stop = frame(5, STOP)
    assert [g[2] for g in arena.run([(0, ended_in_f5), (300, stop[1:])])] == [GET_RATE]
    assert_counts(arena)


def test_a_reply_nobody_takes_is_dropped_after_1_s(arena):
    """Section 5. Nothing takes the replies while a `step` runs."""
    n = 1500                                                     # their replies need more than the USB buffers
    for ms, all_come in ((900, True), (1500, False)):
        assert arena.ask(ALL_ON, b'\3')[0] == 0
        before = arena.counters()
        arena.write(frame(1, GET_RATE) * n + frame(2, STOP))
        got = arena.wait(ms)
        assert 0 < len(got) < n
        shown = arena.ask(0x1E)[1][7] & 1 if not all_come else None
        for _ in range(20 if all_come else 0):
            got += arena.wait(100)
        lost = arena.counters()['lost'] - before['lost']
        assert (len(got) == n + 1 and lost == 0) if all_come else (len(got) + lost == n + 1 and lost > 0)
        assert shown in (None, 0)                                # the Stop at the end did run
        assert arena.ask(STOP)[0] == 0


def test_the_1_s_of_a_reply():
    """Six large replies are more than the USB buffers hold, so the third waits at once. Dropped
    after 1 s, it is a cut frame for the host, the ones behind it are lost, and a later question is answered."""
    def run(ms):
        a, r = Arena(PATTERN), Reader(LARGEST_REPLY)
        a.write(b''.join(frame(n, BLOCK, u16(1) + u32(0) + u16(2000)) for n in range(1, 7)) + frame(7, STOP))
        got = []
        for step in (ms, *[50] * 20):
            a._line(f'step {step}')
            got += [f[0] for f in r.read(bytes.fromhex(a.p.stdout.readline()[1:]))]
        lost = a.counters()['lost']
        a._line('put ' + frame(8, GET_RATE).hex(' '))            # the same reader goes on
        a._line('step 50')
        got += [f[0] for f in r.read(bytes.fromhex(a.p.stdout.readline()[1:]))]
        a.close()
        assert r.core is None and r.bad == 0 and (r.dropped > 0) == (r.unfinished > 0)
        return got, lost, r.unfinished
    assert run(999) == ([1, 2, 3, 4, 5, 6, 7, 8], 0, 0)      # the exact edge
    assert run(1000) == ([1, 2, 8], 5, 1)


@pytest.mark.parametrize('ms, whole, cut', [(500, [1, 2, 3, 4, 5, 6, 7], 0), (1500, [1, 2], 1)])
def test_host_pause_over_the_port(ms, whole, cut):
    """The setting `host-pause`: a host program meets the dropped replies without a trick of its own."""
    sim = SimPort('--rows', 2, PATTERN)
    with sim as port:
        fd, r = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK), Reader(LARGEST_REPLY)

        def read(s):
            raw, end = b'', time.monotonic() + s
            while time.monotonic() < end:
                try:
                    raw += os.read(fd, 65536)
                except BlockingIOError:
                    time.sleep(0.002)
            return raw

        def numbers(raw):
            return [f[0] for f in r.read(raw)]
        try:
            sim.set(f'host-pause {ms}')
            os.write(fd, b''.join(frame(n, BLOCK, u16(1) + u32(0) + u16(2000)) for n in range(1, 7)) + frame(7, STOP))
            assert read(ms / 1000 - .2) == b''                   # nothing comes during the pause
            assert numbers(read(1)) == whole
            os.write(fd, frame(8, GET_RATE))
            assert numbers(read(.3)) == [8] and (r.unfinished, r.bad) == (cut, 0)
        finally:
            os.close(fd)


def test_after_a_dropped_reply_the_next_ones_come(arena):
    arena.write(frame(1, GET_RATE) * 1500)
    arena.wait(1500)
    arena.wait(500)
    for _ in range(50):
        assert arena.ask(GET_RATE)[0] == 0
    assert_counts(arena)


def test_arguments_arrive(arena):
    for hz in (100, 250, 400):
        assert arena.ask(SET_RATE, u16(hz))[0] == 0
        assert arena.ask(GET_RATE) == (0, u16(hz))


def test_limits(arena):
    before = arena.counters()
    assert arena.ask(STOP, bytes(255))[0] == 1                   # N = 256
    lut = bytes([0]) + u16(100) + u16(124) + u16(1000) * 124     # Analog Out table, N = 254
    assert arena.ask(0xA2, lut) == (0, u16(124))
    got = arena.run([(0, frame(5, 0x32, bytes(LARGEST_COMMAND - 1)))])
    assert [f[1:3] for f in got] == [(5, 0x32)]                  # a frame; what the status says is not the parser's
    assert arena.run([(0, frame(6, 0x32, bytes(LARGEST_COMMAND)))]) == []
    after = arena.counters()
    assert after['refused'] - before['refused'] == 1
    assert after['bad'] - before['bad'] == 1                     # the length
    assert_counts(arena)


@pytest.mark.parametrize('largest', [LARGEST_COMMAND, LARGEST_REPLY])
def test_the_largest_length_by_direction(largest):
    whole, longer = frame(1, 0x32, bytes(largest - 1)), frame(2, 0x32, bytes(largest))
    r = Reader(largest)
    assert [f[0] for f in r.read(whole + longer + frame(3, STOP))] == [1, 3]
    assert (r.bad, r.unfinished, r.dropped) == (1, 0, len(longer))


def test_request_number_and_length_escaped_and_split_behind_every_f6(arena):
    data = bytes([0xF5, 0xF6, 1, 2] * 60) + b'\xF6'             # with the offset and the opcode: N = F6
    assert arena.ask(BEGIN, begin(data))[0] == 0
    f = frame(0xF5, CHUNK, u32(0) + data)
    assert f.startswith(bytes.fromhex('F5 F6 02 00 F6 01'))
    parts = [p + b'\xF6' for p in f.split(b'\xF6')]
    parts[-1] = parts[-1][:-1]
    assert b''.join(parts) == f
    assert [g[1:] for g in arena.run([(i, p) for i, p in enumerate(parts)])] == [(0xF5, CHUNK, b'\0' + u32(len(data)))]
    assert_counts(arena)
    assert arena.ask(COMMIT) == (0, u32(zlib.crc32(data)))


def test_request_numbers_go_around(arena):
    for _ in range(300):
        assert arena.ask(GET_RATE)[0] == 0                       # ask() goes from 255 to 1


def test_known_limit_one_bit_can_make_a_marker(arena):
    """Accepted on 2026-12-31: F4 turned into F5 in front of the bytes of a good frame. The
    controller does what the reader from the spec does: the inner frame runs."""
    f = bytearray(frame(1, 0x32, b'FR\0\0' + bytes(500) + b'\xF4' + frame(9, STOP)[1:] + bytes(552)))
    f[f.index(0xF4)] ^= 1
    assert [g[:2] for g in Reader().read(f)] == [(9, STOP)]
    assert [g[1:3] for g in arena.run([(0, bytes(f))])] == [(9, STOP)]
    assert_counts(arena)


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
    assert arena.ask(STOP, bytes(255))[0] == 1                   # too long: no Stop, the fault waits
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
    assert (d['run'], d['bad'], d['unfinished'], d['refused'], d['sent'], d['lost']) == (2, 1, 1, 0, 2, 0)
    assert d['dropped'] == 3 + len(bad) + 5


def test_controller_info_names_the_frame(arena):
    status, p = arena.ask(INFO)
    assert status == 0 and num(p[8:12]) >> 20 & 1


def test_a_host_that_reads_late_loses_no_reply():
    """Section 5: within the 1 s the controller stops taking commands instead. How many it takes
    first depends on the computer's own buffers, so the host sends until no more is taken."""
    with SimPort('--rows', 2) as port:
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        frames = [frame(i % 255 + 1, STOP if i % 2 else GET_RATE) for i in range(40000)]
        data = b''.join(frames)
        sent, replies, got = 0, Reader(LARGEST_REPLY), []
        try:
            quiet = time.monotonic()
            while time.monotonic() - quiet < .3:                     # write until nothing more is taken
                try:
                    n = os.write(fd, data[sent:sent + 700])
                    sent, quiet = sent + n, time.monotonic() if n else quiet
                except BlockingIOError:
                    time.sleep(0.01)
            assert sent < len(data)                                  # it did stop
            count, size = 0, 0
            while size < sent or count < 3000:                       # ends with a whole command
                size, count = size + len(frames[count]), count + 1
            data = data[:size]
            end = time.monotonic() + 120
            while len(got) < count and time.monotonic() < end:
                try:
                    more = os.read(fd, 65536)
                    assert more, 'the simulator has ended'
                    got += replies.read(more)
                except BlockingIOError:
                    time.sleep(0.001)
                if sent < len(data):
                    try:
                        sent += os.write(fd, data[sent:sent + 700])
                    except BlockingIOError:
                        pass
        finally:
            os.close(fd)
    assert [f[:2] for f in got] == [(i % 255 + 1, STOP if i % 2 else GET_RATE) for i in range(count)]
    assert (replies.bad, replies.unfinished) == (0, 0)


@pytest.mark.parametrize('pause', [False, True])
def test_a_host_that_never_reads_still_stops_the_display(pause):
    """Section 5, over the pseudo-terminal: the replies fill every buffer (the computer's too without
    the `pause`), and the Stop at the end runs."""
    sim = SimPort('--rows', 2, '--world', HERE / 'world.txt')
    with sim as port:
        fd, r = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK), Reader(LARGEST_REPLY)

        def left():
            """Reads until nothing has come for 0.3 s."""
            raw, quiet = b'', time.monotonic()
            end = quiet + 15
            while time.monotonic() - quiet < .3:
                assert time.monotonic() < end, 'the replies do not end'
                try:
                    more = os.read(fd, 65536)
                    assert more, 'the simulator has ended'
                    raw, quiet = raw + more, time.monotonic()
                except BlockingIOError:
                    time.sleep(0.01)
            return r.read(raw)

        def light():
            return sim.state()['panels'][0]['light']
        try:
            if pause:
                sim.set('host-pause 600000')                     # no byte leaves the controller
            data = b''.join(frame(i % 255 + 1, GET_RATE) for i in range(20000))
            for part, lit in ((frame(1, ALL_ON, b'\3'), True), (data + frame(9, STOP), False)):
                end = time.monotonic() + 15
                while part:
                    assert time.monotonic() < end, 'the controller takes no more bytes'
                    try:
                        part = part[os.write(fd, part[:700]):]
                    except BlockingIOError:
                        time.sleep(0.01)
                while (light() > 0) != lit:                      # nobody has read a byte yet
                    assert time.monotonic() < end, 'the display does not follow'
                    time.sleep(0.01)
            sim.set('host-pause 0')
            assert 0 < len(left()) < 20000                       # first read, then ask: until USB has room, replies are dropped
            os.write(fd, frame(77, 0x1E))
            mode = left()
            assert [f[:2] for f in mode] == [(77, 0x1E)] and not mode[0][2][8] & 1
        finally:
            os.close(fd)


# ---- files --------------------------------------------------------------------------

def test_block_read(arena):
    want = PATTERN.read_bytes()
    assert arena.download(1) == want
    assert arena.download(1, 1024) == want
    status, p = arena.ask(BLOCK, u16(1) + u32(0) + u16(65535))
    assert (status, len(p)) == (0, 12 + 4096)                    # asked for more: 4096 bytes, and the host goes on from there


@pytest.mark.parametrize('byte', [0xF5, 0xF6])
def test_the_largest_chunk_and_block_with_every_byte_escaped(arena, byte):
    data = bytes([byte]) * 9000
    assert arena.upload(data) == (0, u32(zlib.crc32(data)))
    status, index = arena.ask(0x83, u16(0) + b'\x07new.pat')
    assert status == 0 and arena.download(num(index)) == data


def test_upload_replaces_only_at_commit(arena):
    old, new = PATTERN.read_bytes(), PATTERN.read_bytes()
    new = new[:-1] + bytes([new[-1] ^ 1])
    crc = zlib.crc32(new)
    assert arena.ask(BEGIN, u16(1) + u32(len(new)) + u32(crc))[0] == 0
    for at in range(0, len(new), 4096):
        assert arena.ask(CHUNK, u32(at) + new[at:at + 4096])[0] == 0
    assert arena.download(1) == old                              # reads work in between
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
    assert arena.ask(COMMIT)[0] == 13                            # not committed: begin again
    wrong = u16(0) + u32(10) + u32(1)
    assert arena.ask(BEGIN, wrong)[0] == 0
    assert arena.ask(CHUNK, u32(0) + data[:10])[0] == 0
    assert arena.ask(COMMIT)[0] == 7                             # wrong CRC-32
    assert arena.ask(BEGIN, wrong)[0] == 0
    assert arena.ask(BEGIN, begin)[0] == 0                       # ends the one left open
    assert arena.ask(CHUNK, u32(0) + data[:4096])[0] == 0
    assert arena.ask(CHUNK, u32(4096) + data[4096:]) == (0, u32(len(data)))
    assert arena.ask(COMMIT) == (0, u32(zlib.crc32(data)))


def begin(data, target=0):
    return u16(target) + u32(len(data)) + u32(zlib.crc32(data))


def test_a_commit_may_be_sent_again(arena):
    one, two = b'hello', b'other'
    assert arena.ask(COMMIT)[0] == 13
    for data in (one, two):
        assert arena.upload(data) == (0, u32(zlib.crc32(data)))
        assert arena.ask(STOP)[0] == 0
        for _ in range(2):
            assert arena.ask(COMMIT) == (0, u32(zlib.crc32(data)))
    assert arena.ask(CANCEL) == (0, b'') and arena.ask(COMMIT)[0] == 13
    arena.upload(one)
    assert arena.ask(BEGIN, begin(two))[0] == 0                  # ends the memory of the one before
    assert arena.ask(COMMIT)[0] == 7 and arena.ask(COMMIT)[0] == 13


@pytest.mark.parametrize('body, status, ends', [
    (u16(0) + u32(0) + u32(1), 1, True),                         # its size
    (u16(9) + u32(5) + u32(1), None, True),                      # its target: no such pattern
    (u16(0) + u32(5), None, False)], ids=['size 0', 'no such pattern', 'wrong length'])
def test_a_refused_begin_during_an_upload(arena, body, status, ends):
    data = b'hello'
    assert arena.ask(BEGIN, begin(data))[0] == 0
    got = arena.ask(BEGIN, body)[0]
    assert got != 0 and status in (None, got)
    assert arena.ask(CHUNK, u32(0) + data)[0] == (13 if ends else 0)
    assert arena.ask(COMMIT)[0] == (13 if ends else 0)


def test_a_commit_whose_reply_was_dropped(arena):
    data = PATTERN.read_bytes()[:-1] + b'\x01'
    assert arena.ask(BEGIN, begin(data, 1))[0] == 0
    for at in range(0, len(data), 4096):
        assert arena.ask(CHUNK, u32(at) + data[at:at + 4096])[0] == 0
    arena.write(frame(1, GET_RATE) * 1500 + frame(2, COMMIT))
    r = Reader(LARGEST_REPLY)
    for ms in (1500, 500):                                       # nobody reads for 1.5 s
        arena._line(f'step {ms}')
        assert (2, COMMIT) not in [f[:2] for f in r.read(bytes.fromhex(arena.p.stdout.readline()[1:]))]
    def generation():
        return arena.ask(BLOCK, u16(1) + u32(0) + u16(1))[1][8:10]
    done = generation()
    assert arena.download(1) == data                             # it was done
    assert arena.ask(COMMIT) == (0, u32(zlib.crc32(data)))
    assert arena.download(1) == data and generation() == done    # not a second time
    arena.upload(data, 1)
    assert generation() != done                                  # which would show


def test_only_stop_the_upload_and_reads_run_during_an_upload(arena):
    data = b'hello'
    assert arena.ask(BEGIN, begin(data))[0] == 0
    assert arena.ask(CHUNK, u32(0) + data[:2])[0] == 0
    runs = {STOP, BEGIN, CHUNK, COMMIT, CANCEL, *READS}
    for opcode in range(256):
        if opcode not in runs:
            assert arena.ask(opcode)[0] == 15, hex(opcode)
    assert arena.ask(ALL_ON, bytes(255))[0] == 1                 # too long comes first
    assert arena.ask(ALL_ON, b'\3')[0] == 15
    assert not arena.ask(0x1E)[1][7] & 1                         # no display
    refused = arena.counters()['refused'], arena.ask(ALL_ON)[0], arena.counters()['refused']
    assert refused[2] - refused[0] == 1                          # a 15 counts there
    assert {hex(o) for o in READS if arena.ask(o, wait=10000)[0] == 15} == set()
    assert arena.ask(STOP)[0] == 0
    assert arena.ask(CHUNK, u32(2) + data[2:]) == (0, u32(5))    # the upload is still open
    assert arena.ask(COMMIT) == (0, u32(zlib.crc32(data)))
    assert arena.ask(ALL_ON, b'\3')[0] == 0


def test_no_upload_begins_during_a_display(arena):
    assert arena.ask(ALL_ON, b'\3')[0] == 0
    assert arena.ask(BEGIN, begin(b'hello'))[0] == 10
    assert arena.ask(STOP)[0] == 0
    assert arena.upload(b'hello') == (0, u32(zlib.crc32(b'hello')))


def test_a_repeated_chunk_of_another_length_changes_nothing(arena):
    data = bytes(range(200))
    assert arena.ask(BEGIN, begin(data))[0] == 0
    assert arena.ask(CHUNK, u32(0) + data[:100])[0] == 0
    for other, status in ((data[:50], 2), (data[:150], 2), (b'\xAA' * 100, 0)):
        assert arena.ask(CHUNK, u32(0) + other) == (status, u32(100))   # go on from 100
    assert arena.ask(CHUNK, u32(100) + data[100:])[0] == 0
    assert arena.ask(COMMIT) == (0, u32(zlib.crc32(data)))


@pytest.mark.parametrize('ms, open_', [(29980, True), (30020, False)])
def test_the_30_s_of_an_upload(arena, ms, open_):
    assert arena.ask(BEGIN, begin(b'hello'))[0] == 0
    arena.wait(ms)
    assert arena.ask(CHUNK, u32(0) + b'hello')[0] == (0 if open_ else 13)


def test_upload_ends_after_30_s(arena):
    data = b'hello'
    assert arena.ask(BEGIN, u16(0) + u32(5) + u32(zlib.crc32(data)))[0] == 0
    arena.wait(29000)
    assert arena.ask(CHUNK, u32(0) + data[:2])[0] == 0
    arena.wait(29000)
    assert arena.ask(CHUNK, u32(2) + data[2:4])[0] == 0
    arena.wait(31000)
    assert arena.ask(CHUNK, u32(4) + data[4:])[0] == 13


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
