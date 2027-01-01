"""Tests of what is connected to the simulated controller (world.txt): panels, cables, supply
current, the card. Each reply here is the firmware's own.

    python3 sim/build.py native && pytest sim/test_world.py
"""
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from frame import LARGEST_REPLY, Reader, frame  # noqa: E402
from sim_port import PROGRAM, SimPort  # noqa: E402
from test_sim import Host  # noqa: E402

HERE = Path(__file__).parent
PATTERN = HERE.parent / 'tests/data/G6_2x10_grating_rotation_20px_range6.pat'


@pytest.fixture
def arena():
    sim = SimPort('--world', HERE / 'world.txt', PATTERN)
    with sim as port:
        h = Host(port)
        h.sim = sim
        h.bytes = lambda text, **k: bytes.fromhex(h.ask(text, **k))[3:]
        yield h
        os.close(h.fd)


def u16(b, at):
    return struct.unpack_from('<H', b, at)[0]


def test_panels_are_found_and_compared_with_the_card(arena):
    arena.sim.set('panel 7 absent')
    arena.ask('02 d0 01', wait=5)                                # presence and firmware
    time.sleep(1)
    r = arena.bytes('01 d1')
    status = [r[18 + 5 * i] for i in range(20)]
    assert status == [3] * 6 + [1] + [3] * 3 + [4] * 10          # same as the card, absent, other firmware


def test_a_table_is_set_stored_and_erased(arena):
    new = '10 27 20 4e 30 2a 58 1b'                              # 10000, 20000, 10800, 7000
    assert arena.bytes(f'0d dd 02 02 01 01 {new}', wait=5)[2:] == b'\x01\x00'
    assert arena.sim.state()['panels'][1]['stored'] == [10000, 20000, 10800, 7000]
    assert arena.bytes('02 dc 02')[4:12].hex(' ') == new
    assert arena.bytes('0d dd 02 02 02 00 00 00 00 00 00 00 00 00', wait=5)[2:] == b'\x01\x00'
    p = arena.sim.state()['panels'][1]
    assert p['stored'] is None and p['windows'] == [7700, 9900, 16100, 11300]


def test_a_table_that_is_not_taken_is_reported(arena):
    arena.sim.set('fault 2 keeps-table')
    assert arena.bytes('0d dd 01 02 00 01 e8 03 d0 07 b8 0b a0 0f', wait=5)[2:] == b'\x01\x00\x02'
    arena.sim.set('fault 2 none')
    arena.sim.set('fault 1 no-table 1')
    assert arena.ask('02 dc 01')[3:5] == '01'                    # once
    assert arena.ask('02 dc 01')[3:5] == '00'


def test_supply_current_follows_light_and_range(arena):
    ma = []
    for r in (0, 1, 2):
        arena.ask(f'02 ff {r:02x}')
        time.sleep(0.1)
        ma.append(arena.sim.state()['supply_ma'])
    assert ma == pytest.approx([240 + 4200, 240 + 2100, 240 + 1050])
    time.sleep(1.5)
    assert u16(arena.bytes('01 9b'), 8) == pytest.approx(ma[2], rel=0.03)   # the status record
    arena.ask('01 30')
    time.sleep(0.1)
    assert arena.sim.state()['supply_ma'] == 180


def test_a_pattern_plays_on_the_panels(arena):
    arena.sim.set('panel 21-30 present')                         # fitted, and not driven
    # mode 2, pattern 1, 20 frames a second, no end
    assert arena.ask('0c 08 02 01 00 14 00 00 00 00 00 00 00')[3:5] == '00'
    assert arena.sim.state()['panels'][20]['frames'] == 0
    seen, end = [], time.monotonic() + 1.0
    while time.monotonic() < end:
        p = arena.sim.state()['panels']
        if not seen or p[0]['image'] != seen[-1]:
            seen.append(p[0]['image'])
        assert p[0]['range'] == 6 and p[20]['frames'] == 0       # the range of the file; row 3 is not driven
    assert 12 <= len(seen) <= 22 and len(set(seen[:20])) == len(seen[:20])
    assert arena.ask('01 30')[3:5] == '00'


@pytest.mark.parametrize('rate', [10, 20])
def test_a_pattern_plays_at_its_rate(rate):
    """In virtual time, so the count is exact on a busy computer too."""
    play = frame(1, 0x08, bytes([2, 1, 0, rate]) + bytes(8))
    lines = ['step 15000', 'put ' + play.hex(' ')] + ['step 10', 'state'] * 100
    r = subprocess.run([PROGRAM, '--world', HERE / 'world.txt', PATTERN], input='\n'.join(lines) + '\n', capture_output=True, text=True, timeout=60)
    images = [json.loads(line)['panels'][0]['image'] for line in r.stdout.splitlines() if line.startswith('{')]
    assert len(images) == 100
    assert rate - 1 <= sum(a != b for a, b in zip(images, images[1:])) <= rate


def test_every_reply_of_the_panels_is_good(arena):
    arena.ask('02 ff 06')
    time.sleep(1)
    r = arena.bytes('01 d4')
    checked, match, *bad = struct.unpack_from('<5I', r, 4)
    assert checked == match > 5000 and bad == [0, 0, 0]


def test_temperatures_arrive(arena):
    arena.sim.set('panel 3 temp 47.5')
    arena.ask('02 ff 06')
    time.sleep(1)
    r = arena.bytes('01 d8')
    assert [u16(r, 4 + 4 * i) for i in range(4)] == [325, 325, 475, 325]


def uncalibrated(mv):
    """What the firmware reports without a calibration: it takes 20 V for the full scale, the board has 19.8 V."""
    return (mv + 10000) * 20000 / 19800 - 10000


def test_cables(arena):
    arena.ask('03 a0 c4 09')                                     # Analog Out 2500 mV
    time.sleep(0.1)
    ai1, ai2 = struct.unpack_from('<2h', arena.bytes('01 a4'))
    assert ai1 == pytest.approx(uncalibrated(2499), abs=8) and ai2 == pytest.approx(uncalibrated(40), abs=8)
    arena.sim.set('cable ao ai2 150 1.046')
    time.sleep(0.1)
    assert struct.unpack_from('<2h', arena.bytes('01 a4'))[1] == pytest.approx(uncalibrated(150 + 1.046 * 2499), abs=8)
    arena.ask('03 ac 01 02')                                     # Digital IO 1: output
    for level in (1, 0):
        arena.ask(f'03 aa 01 0{level}')
        assert arena.bytes('01 af')[3:5] == bytes([level, 0])
    arena.ask('03 aa 01 01')
    arena.sim.set('unplug dio1')
    assert arena.bytes('01 af')[3:5] == b'\0\0'


def test_cable_mistakes(arena):
    arena.ask('03 ac 01 02')                                     # Digital IO 1: output, high
    arena.ask('03 aa 01 01')
    arena.sim.set('cable dio1 dio2')                             # the lines are joined: every port sees it
    assert arena.bytes('01 af')[3:5] == b'\1\1'
    arena.sim.set('unplug dio1')
    assert arena.bytes('01 af')[3:5] == b'\0\0'
    arena.sim.set('cable ao dio3')
    arena.ask('03 a0 c4 09')                                     # Analog Out 2500 mV
    assert arena.bytes('01 af')[3:5] == b'\1\0'
    arena.sim.set('dio-high 3500')
    assert arena.bytes('01 af')[3:5] == b'\0\0'


def edges(arena):
    """(port, level) of the Digital IO edges in the telemetry log since the last call."""
    sys.path.insert(0, str(HERE.parent / 'tests'))
    import telemetry_codec as tc
    found, ack = [], tc.NO_ACK
    while True:
        header, records = tc.parse_block(arena.bytes(f'{1 + len(tc.build_get_block(ack)):02x} a9 ' + tc.build_get_block(ack).hex()))
        found += [(r.fields['port'], r.fields['level']) for r in records if r.type == tc.REC_STATE and 'edge_count' in r.fields]
        if not records:
            return found
        ack = records[-1].seq


def test_an_edge_reaches_the_log(arena):
    arena.ask('03 ae 00 03')                                     # inputs, log both edges
    arena.ask('03 ac 01 02')
    edges(arena)
    for level in (1, 0, 1):
        arena.ask(f'03 aa 01 0{level}')
    assert edges(arena) == [(3, 1), (3, 0), (3, 1)]
    arena.sim.set('unplug dio1')                                 # low again
    arena.sim.set('cable ao dio3')
    edges(arena)
    for mv in ('88 13', '00 00'):                                # Analog Out 5 V, then 0 V
        arena.ask('03 a0 ' + mv)
    assert edges(arena) == [(3, 1), (3, 0)]


def run(tmp_path, world, commands):
    """Replies to commands in virtual time, without a port."""
    (tmp_path / 'w.txt').write_text(world)
    r = subprocess.run([PROGRAM, '--world', tmp_path / 'w.txt'], input=commands, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return [bytes.fromhex(x[1:]) for x in r.stdout.splitlines() if x[0] == '<']


DONE = 2                                                         # LedScan.h


@pytest.mark.parametrize('led, value', [('led 2\n', 200), ('', 0)])
def test_an_led_scan(tmp_path, led, value):
    world = 'rows 2\npanel 1-20 present\nsupply 180 60 210\n' + led
    _, start, _, status, row = run(tmp_path, world, 'step 6000\n05 db 01 01 01 02\nstep 25000\n01 da\n03 da 01 13\n')
    assert start[1] == 0 and status[4] == DONE and struct.unpack_from('<I', status, 11)[0] == 400   # of 400 LEDs
    assert struct.unpack_from('<20h', row, 3) == pytest.approx([value] * 20, abs=5)              # 0.01 mA


def test_a_negative_temperature(tmp_path):
    r = run(tmp_path, 'rows 2\npanel 1-20 present\npanel 1 temp -5\n', '02 d6 01\n')[0]
    assert r[1] == 0 and struct.pack('<h', -50) * 2 in r


START = 'step 15000\n'                                          # past the panel checks after power-on


def test_the_supply_window(tmp_path):
    _, first, _, second = run(tmp_path, 'supply 1000 0 0\n', START + '02 9b 02\nstep 500\n02 9b 02\n')
    assert struct.unpack_from('<I', first, 3)[0] == 0
    n, total, low, high = struct.unpack_from('<2I2H', second, 3)
    # Means of 1 ms, counted with their conversions: two in every seventh one (src/Metronome.cpp).
    assert n == pytest.approx(500 * 8 / 7, abs=6) and total / n == pytest.approx(610.5, abs=0.5) and 610 <= low <= high <= 611
    change = '02 9b 02\nstep 250\nset supply 2000 0 0\nstep 250\n02 9b 02\n'
    n, total, low, high = struct.unpack_from('<2I2H', run(tmp_path, 'supply 1000 0 0\n', START + change)[-1], 3)
    assert low in (610, 611) and high in (1221, 1222) and total / n == pytest.approx(916, abs=10)


def test_a_refused_setting_changes_nothing(arena):
    for line in ('panel 1 absent junk', 'supply 3e38 3e38 3e38', 'supply 1 2 -3', 'panel 1 temp 500', 'cable ao ai1 5 1 9',
                 'panel 4294967297 absent', 'panel 1 windows -65535,10,10,10', 'fault 1 no-table 99999999999', 'fault 1 no-table 1 typo'):
        before = arena.sim.state()
        with pytest.raises(ValueError):
            arena.sim.set(line)
        after = arena.sim.state()
        assert after['panels'][0]['present'] and after['supply_ma'] == before['supply_ma'], line


def test_fewer_panels_draw_less(arena):
    arena.ask('02 ff 00')
    time.sleep(0.1)
    arena.sim.set('panel 2-20 absent')
    assert arena.sim.state()['supply_ma'] == pytest.approx(240 + 210)


@pytest.mark.parametrize('line', ['panel 41 present', 'panel 0 absent', 'panel 5-2 absent', 'panel 1', 'panel 1 blue',
                                  'cable ao dio5', 'cable dio1 dio1', 'card', 'card none 2', 'dio-high', 'input ai1', 'supply 1 2', 'fault 1 smoke',
                                  'panel 1 windows 1,2,3', 'panel 1 windows 45000,45000,0,0', 'rows 9', 'nonsense', 'noise 3 4', 'host-pause 100',
                                  'busy 100', 'power', 'power on', 'power contract 5005', 'power contract 50', 'power contract x', 'power off 1',
                                  'load', 'load 101', 'load -1', 'load 5 101', 'load 5 1 1', 'load x', 'load 5 x', 'load +', 'load 1e', 'load 5 +'])
def test_a_wrong_setting_stops_the_start(tmp_path, line):
    f = tmp_path / 'w.txt'
    f.write_text('# one wrong line\n' + line + '\n')
    r = subprocess.run([PROGRAM, '--world', f], input='', capture_output=True, text=True, timeout=10)
    assert r.returncode == 1 and str(f) in r.stderr


def test_card_files_are_relative_to_the_settings_file(tmp_path):
    (tmp_path / 'a.pat').write_bytes(PATTERN.read_bytes())
    (tmp_path / 'w.txt').write_text('rows 2\ncard a.pat\n')
    r = subprocess.run([PROGRAM, '--world', tmp_path / 'w.txt'], input='03 82 01 00\n', capture_output=True, text=True, timeout=10, cwd='/')
    assert b'a.pat'.hex(' ') in r.stdout


def test_no_card(tmp_path):
    (tmp_path / 'w.txt').write_text('card none\n')
    r = subprocess.run([PROGRAM, '--world', tmp_path / 'w.txt'], input='01 cd\n', capture_output=True, text=True, timeout=10)
    reply = bytes.fromhex(r.stdout.split('<')[1])
    assert reply[:4] == b'\x20\x01\xcd\x01' and reply[4] & 1 == 0    # refused, and "mounted" is 0


def power(reply):
    """The fields of the status record (src/PowerInput.h) that a host shows."""
    r = reply[3:]
    assert reply[1] == 0 and len(r) == 24 + 4 * r[15]
    names = {0x01: 'chip', 0x02: 'good', 0x04: 'current', 0x08: '5V', 0x10: 'contract', 0x20: 'on', 0x40: 'offer'}
    return {names[b] for b in names if r[1] & b} - {'good', 'current'}, r[2], r[3], u16(r, 10), u16(r, 12)


CONTRACT = ({'chip', '5V', 'contract', 'on', 'offer'}, 4, 1, 5000, 5000)
NO_ANSWER_TO_PD = ({'chip', '5V', 'on'}, 5, 1, 0, 0)
PD_OFF = ({'chip', '5V'}, 0, 1, 0, 0)


@pytest.mark.parametrize('line, want', [
    ('', CONTRACT),
    ('power contract', CONTRACT),
    ('power contract 3000', CONTRACT[:4] + (3000,)),
    ('power no-contract', NO_ANSWER_TO_PD),
    ('power off', PD_OFF),
    ('power no-source', ({'chip', '5V'}, 0, 0, 0, 0)),
    ('power no-answer', ({'chip', '5V'}, 7, 1, 0, 0)),
    ('power no-chip', (set(), 0, 0, 0, 0)),
])
def test_the_usb_c_power_as_it_was_set_before_the_start(tmp_path, line, want):
    assert power(run(tmp_path, line + '\n', START + '01 9b\n')[-1]) == want


def test_the_usb_c_power_changes_during_a_run(arena):
    def now():
        return power(bytes.fromhex(arena.ask('01 9b')))
    assert now() == CONTRACT
    arena.sim.set('power no-contract')
    time.sleep(0.1)
    assert now() == ({'chip', '5V', 'on'}, 1, 1, 0, 0)            # it waits for an offer of the source
    time.sleep(2.1)
    assert now() == NO_ANSWER_TO_PD
    assert arena.bytes('01 9b')[19] == 1                          # one hard reset
    for line, want in (('power no-answer', 7), ('power off', 0), ('power contract 1500', 4)):
        arena.sim.set(line)
        time.sleep(0.5)
        assert now()[1] == want, line
    assert now()[3:] == (5000, 1500)
    with pytest.raises(ValueError):
        arena.sim.set('power no-chip')
    assert now()[3:] == (5000, 1500)


@pytest.mark.parametrize('ms', [0, 1, 2, 3, 5, 10, 30, 60, 100])
def test_the_source_changes_in_the_middle_of_a_request(tmp_path, ms):
    r = run(tmp_path, '', START + f'05 9a 02 01 d0 07\nstep {ms}\nset power no-contract\nstep 2500\n01 9b\n05 9a 02 01 d0 07\n')
    assert power(r[-2]) == NO_ANSWER_TO_PD and refused(r[-1]) == 'no Source_Capabilities received yet'


def refused(reply):
    assert reply[1] == 1
    return reply[3:].decode()


def test_the_power_commands_follow_the_state(tmp_path):
    def ask(world, *lines):
        replies = [r for r in run(tmp_path, world + '\n', START + '\n'.join(lines) + '\n')[1:] if r]
        return replies if len(replies) > 1 else replies[0]
    # Stop: refused while the source is in a session, unless forced. Start: the contract is back.
    a, b, c, d = ask('power contract 3000', '02 9a 00', '03 9a 00 a5', '02 9a 01', 'step 300', '01 9b')   # it asks for the offer after 200 ms
    assert 'add A5 to force' in refused(a)
    assert power(b) == (PD_OFF[0] | {'offer'},) + PD_OFF[1:]
    assert power(c)[1] == 1 and power(d) == CONTRACT[:4] + (3000,)
    assert 'request an object' in refused(ask('', '02 9a 01'))
    # A request for less than the offer, and for more.
    a, b, c = ask('power contract 3000', '05 9a 02 01 d0 07', 'step 100', '01 9b', '05 9a 02 02 d0 07')
    assert power(a)[1] == 2 and power(b) == CONTRACT[:4] + (2000,) and 'object is not a fixed supply of 4.75' in refused(c)   # 9 V
    assert refused(ask('', '05 9a 02 05 d0 07')) == 'no such source object'
    assert power(ask('power contract 3000', '05 9a 02 01 88 13', 'step 100', '01 9b')[1])[4] == 3000
    # After a hard reset the firmware negotiates again, for what it wants itself.
    *_, r = ask('power contract 3000', '05 9a 02 01 d0 07', 'step 100', '03 9a 03 a5', 'step 300', '01 9b')
    assert power(r) == CONTRACT[:4] + (3000,)
    # A source without PD.
    a, b, c = ask('power no-contract', '05 9a 02 01 d0 07', '02 9a 00', '02 9a 01')
    assert 'no Source_Capabilities' in refused(a) and power(b) == PD_OFF and power(c)[1] == 1
    assert 'no source on CC1 or CC2' in refused(ask('power no-source', '02 9a 01'))
    assert 'I2C error' in refused(ask('power no-answer', '02 9a 01'))
    assert refused(ask('power no-chip', '02 9a 01')) == 'no FUSB302 on this board'


def panel_message(panel, read, *body):
    """0xD7: one message to a panel, with its parity, and `read` bytes back."""
    body = bytes(body)
    body = bytes([body[0] | sum(b.bit_count() for b in body) % 2 << 7]) + body[1:]
    return f'{len(body) + 3:02x} d7 {panel:02x} {read:02x} {body.hex(" ")}\n'


TWENTY = 'rows 2\npanel 1-20 present\n'


def panel_states(tmp_path, world, commands):
    """The state of panel 1 at each `state` line, and the replies."""
    (tmp_path / 'w.txt').write_text(world)
    r = subprocess.run([PROGRAM, '--world', tmp_path / 'w.txt', PATTERN], input=commands, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    return [json.loads(x)['panels'][0] for x in lines if x[0] == '{'], [bytes.fromhex(x[1:]) for x in lines if x[0] == '<' and len(x) > 2]


def test_a_panel_shows_an_error_and_then_takes_only_queries(tmp_path):
    start, hold, diag = START + 'step 11000\n', (3, 4, 20, 0, 1), (3, 2, 0, 0, 0)   # a hold of row 20: PE05
    say = lambda *b: panel_message(1, 24, *b)
    states, r = panel_states(tmp_path, TWENTY + 'led 2\n', start + say(*hold) + 'state\n' + say(3, 4, 1, 1, 1) + say(*diag) + 'step 3000\nstate\n' + say(3, 4, 1, 1, 1))
    first, during, query, after = [x[3:] for x in r[-4:]]
    assert [p['error'] for p in states] == [5, 0]
    assert first[1] == 4 and during[1] == 0 and after[1] == 4    # it confirms the wrong one too, then nothing, for 3 s
    assert query[0] == 0 and u16(query, 1 + 13) == 1             # one error was shown
    assert u16(query, 1 + 5) < u16(query, 1 + 7)                 # temperatures taken, messages seen


@pytest.mark.parametrize('body, code', [((1, 0x77, 0), 1), ((3, 2, 0, 0), 3), ((1, 2, 0, 0, 0), 4), ((1, 0xC2, 7, 0, 0), 7), ((1, 0xC2, 7, 1, 0), 5),
                                        ((3, 6, 3, 0, 0), 5), ((3, 4, 1, 1, 1), 4)])   # the last: an older panel, without the LED hold
def test_the_error_that_a_panel_shows(tmp_path, body, code):
    (p,), r = panel_states(tmp_path, TWENTY, START + panel_message(1, 24, *body) + 'state\n')
    assert p['error'] == code
    assert (r[-1][4] == body[1]) == (code in (5, 7))             # a command that it knows is confirmed


def test_a_panel_reports_its_error_while_it_shows(tmp_path):
    """In the tail of its replies to display commands, which the controller keeps for 0xD8 (src/PanelTail.h)."""
    sys.path.insert(0, str(HERE.parent / 'tests'))
    import panel_tail_codec as tail
    lines = START + panel_message(1, 24, 1, 0xC2, 7, 0, 0) + '02 ff 06\nstep 2000\n02 d8 01\nstate\n01 30\nstep 9000\n02 ff 06\nstep 2000\n02 d8 01\nstate\n'
    states, r = panel_states(tmp_path, TWENTY, lines)
    during, after = [tail.parse_one(x[3:]) for x in r if x[2] == 0xD8]
    assert states[0]['error'] == 7 and states[0]['light'] == 0 and states[1]['light'] > 0
    assert during['error_name'] == 'PE07' and 'error_showing' in during['flag_names'] and during['rejected'] == 0
    assert 'error_showing' not in after['flag_names'] and after['error_events'] == 1


def test_a_read_that_fails_once_leaves_the_panel_as_it_was(tmp_path):
    (p,), r = panel_states(tmp_path, TWENTY, START + 'set fault 1 no-table 1\n02 dc 01\n02 dc 01\n02 ff 06\nstep 100\nstate\n')
    assert [x[1] for x in r[-3:]] == [1, 0, 0] and p['error'] == 0 and p['light'] > 0


def crc8(data):
    c = 0xFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c << 1 ^ (0x2F if c & 0x80 else 0)) & 0xFF
    return c ^ 0xFF


def test_a_short_message_is_an_error_and_ends_a_hold(tmp_path):
    hold = START + 'step 11000\n' + panel_message(1, 0, 3, 4, 1, 1, 100)
    for short in ((0,), (3, 2)):
        states, _ = panel_states(tmp_path, TWENTY + 'led 2\nsupply 180 0 0\n', hold + 'state\n' + panel_message(1, 0, *short) + 'state\n')
        assert [p['error'] for p in states] == [0, 3]
    (tmp_path / 'w.txt').write_text(TWENTY + 'led 2\nsupply 180 0 0\n')
    r = subprocess.run([PROGRAM, '--world', tmp_path / 'w.txt'], input=hold + 'state\n' + panel_message(1, 0, 0) + 'state\n', capture_output=True, text=True, timeout=60)
    assert [json.loads(x)['supply_ma'] for x in r.stdout.splitlines() if x[0] == '{'] == [182, 180]


def test_a_panel_drops_its_answer_when_the_other_one_of_its_pair_is_asked(tmp_path):
    """Panels 1 and 6 share a chip select (src/hw/ArenaConfig_10_10.h)."""
    ask, read = panel_message(1, 0, 3, 2, 0, 0, 0), panel_message(1, 24, 3, 2, 0, 0, 0)
    for other, kept in ((2, False), (6, True)):
        (p,), r = panel_states(tmp_path, TWENTY, START + ask + f'02 d6 {other:02x}\n' + read + 'state\n')
        # Still armed, the answer swallows the next query, and the read after it is a message of zeros: an error.
        assert (p['error'] == 0) == kept and r[-2][1] == 0


def test_a_firmware_check_needs_its_key(tmp_path):
    for key, status in ((b'G6PANELISPENTER\0ISP!', 0), (bytes(20), 1)):
        reply = panel_states(tmp_path, TWENTY, START + panel_message(1, 20, 1, 0xE4, *key))[1][-1][3:]
        size = 1 if status else 18                               # status and payload, then the check
        assert reply[0] == status and crc8(reply[:size]) == reply[size]


def test_only_a_set_command_sets_a_table(tmp_path):
    """0xE6 (a firmware update, which is not modeled) has the same length."""
    body = bytes([0, 1]) + struct.pack('<4H', 1000, 2000, 3000, 4000)
    before, after = panel_states(tmp_path, TWENTY, START + 'state\n' + panel_message(1, 3, 1, 0xE6, *body, crc8(b'\xe6' + body)) + 'state\n')[0]
    assert (before['trig'], before['windows'], before['error']) == (after['trig'], after['windows'], after['error'])


def test_a_label_with_a_wrong_byte_is_refused(tmp_path):
    for reserved, error in ((0, 0), (1, 5)):
        body = bytes([8, 1, reserved]) + bytes(range(1, 9))
        (p,), r = panel_states(tmp_path, TWENTY, START + panel_message(1, 3, 3, *body, crc8(body)) + 'step 300\n' + panel_message(1, 24, 3, 6, 2, 0, 0) + 'state\n')
        assert p['error'] == error and r[-1][3 + 11:3 + 19] == (b'\xcd' + bytes(7) if error else bytes(range(1, 9)))   # 205: the label from the start


def test_the_checksum_of_a_panel_covers_the_trigger_edge(tmp_path):
    def crc16(data):
        c = 0xFFFF
        for b in data:
            c ^= b << 8
            for _ in range(8):
                c = (c << 1 ^ (0x1021 if c & 0x8000 else 0)) & 0xFFFF
        return c
    now, trig = struct.pack('<4H', 7700, 9900, 16100, 11300), struct.pack('<4H', 1000, 2000, 3000, 4000)
    for edge in (0, 1):
        body = bytes([7, 0, edge]) + trig
        r = run(tmp_path, 'rows 2\npanel 1-20 present\n', START + panel_message(1, 3, 3, *body, crc8(body)) + panel_message(1, 24, 3, 6, 2, 0, 0))
        assert r[-2][4] == 7                                     # confirmed
        assert u16(r[-1], 3 + 1 + 18) == crc16(b'\x01' + now + bytes([1 | edge << 1]) + trig + struct.pack('<4H', 39, 25, 26, 13))


LABEL = panel_message(1, 24, 3, 6, 2, 0, 0)                      # reads the label page


def set_panel(cmd, *body):
    """0x05 table, 0x07 Triggered table, 0x08 label: action and nine bytes, with the check."""
    body = bytes([cmd, *body]).ljust(11, b'\0')
    return panel_message(1, 0, 3, *body, crc8(body[cmd == 5:]))   # the check of 0x05 leaves out the command


@pytest.mark.parametrize('code, windows, flags, checksum', [
    (205, [7700, 9900, 16100, 11300], 0x0F, 0x7BB8), (204, [3200, 4500, 10200, 29900], 0x0F, 0x082A),
    (103, [4200, 5500, 12700, 22500], 0x0F, 0xDB55), (900, [8000] * 4, 0x0F, None), (304, [8000] * 4, 0x0B, None), (0, [8000] * 4, 0x09, None)])
def test_the_type_of_a_panel_gives_its_table(tmp_path, code, windows, flags, checksum):
    """The checksums are those in the release notes of the panel firmware (g6-panel-v0.9.0). 304 has no row in it, 0 is no label."""
    (p,), r = panel_states(tmp_path, TWENTY + f'panel 1 type {code}\n', START + LABEL + 'state\n')
    assert (p['type'], p['windows'], p['mode']) == (code, windows, int(code != 103)) and p['stored'] is None
    page = r[-1][4:]
    assert (page[0], page[1], u16(page, 10)) == (3, flags, code) and checksum in (None, u16(page, 18))


def test_a_panel_without_a_type_shows_no_frame(tmp_path):
    on, off, label, table = '02 ff 00\nstep 50\n', '01 00\nstep 50\n', set_panel(8, 1, 0, 205, 0) + 'step 300\n', set_panel(5, 0, 1, *struct.pack('<4H', 1000, 2000, 3000, 4000))
    states, _ = panel_states(tmp_path, TWENTY + 'panel 1 type 0\n', START + 'state\n'.join([
        off, table, 'step 6000\n' + on, 'step 3000\n', off + 'step 3000\n', on + off, label, on, off + table, set_panel(8, 2) + 'step 300\n', on, '']))
    # A dark frame passes, a table is refused. PE06 comes again as long as lit frames come. The label is taken while it
    # shows, and ends it. Without the label it is as before.
    assert [p['error'] for p in states] == [0, 5, 6, 6, 0, 6, 0, 0, 0, 0, 6]
    assert [p['light'] for p in states] == [0] * 7 + [1, 0, 0, 0]
    assert [p['windows'][0] for p in states] == [8000] * 6 + [7700] * 2 + [1000] + [8000] * 2


def test_a_panel_that_gets_another_type_drops_its_frame(tmp_path):
    """A label with the same type leaves it as it is."""
    states, _ = panel_states(tmp_path, TWENTY, START + '01 00\nstep 50\n' + ''.join(f'{set_panel(8, 1, 0, t, 0, 9)}step 300\nstate\n' for t in (205, 204)))
    assert [(p['type'], p['command']) for p in states] == [(205, 0x11), (204, 0)]


def test_a_type_that_is_set_while_it_runs(tmp_path):
    """As with the command: a lit panel without a type goes dark, and a type ends PE06. What is not stored stays if the type does."""
    states, r = panel_states(tmp_path, TWENTY, START + set_panel(7, 0, 0, *struct.pack('<4H', 2000, 2500, 3000, 3500)) + set_panel(8, 1, 0, 205, 0, 9) + 'step 300\n'
                             'set panel 1 type 205\nset panel 1 windows 1000,2000,3000,4000\nstate\n02 ff 00\nstep 50\nstate\n'
                             'set panel 1 type 0\nstate\nstep 50\nstate\nset panel 1 type 204\nstate\nstep 50\nstate\n01 00\nstep 50\n' + LABEL)
    assert [(p['error'], p['light']) for p in states] == [(0, 0), (0, 1), (0, 0), (6, 0), (0, 0), (0, 1)]
    assert [p['trig'][0] for p in states[:3]] == [2000, 2000, 2667] and [p['windows'][0] for p in states] == [1000] * 2 + [8000] * 2 + [1000] * 2
    assert r[-1][4 + 10:4 + 16] == bytes([204, 0, 0, 0, 0, 0])   # the serial went with the label


def test_a_type_and_a_table_in_any_order(tmp_path):
    for line in ('type 103 windows 1000,2000,3000,4000', 'windows 1000,2000,3000,4000 type 103'):
        (p,), _ = panel_states(tmp_path, TWENTY + f'panel 1 {line}\n', START + 'state\n')
        assert (p['type'], p['mode'], p['windows']) == (103, 0, [1000, 2000, 3000, 4000])


def test_another_type_ends_the_hold_of_an_led(tmp_path):
    (tmp_path / 'w.txt').write_text(TWENTY + 'led 2\nsupply 180 0 0\n')
    r = subprocess.run([PROGRAM, '--world', tmp_path / 'w.txt'], input=START + panel_message(1, 0, 3, 4, 1, 1, 5) + 'state\nset panel 1 type 204\nstate\n',
                       capture_output=True, text=True, timeout=60)
    assert [json.loads(x)['supply_ma'] for x in r.stdout.splitlines() if x[0] == '{'] == [182, 180]


def test_a_stored_table_waits_for_the_type(tmp_path):
    """Stored in the panel, it replaces the table of the type; without a type it is kept and not used."""
    other = set_panel(8, 1, 0, 204, 0) + 'step 300\n'
    states, _ = panel_states(tmp_path, TWENTY + 'panel 1 type 0 windows 1000,2000,3000,4000\n',
                             START + 'state\n' + other + 'state\n' + set_panel(5, 2) + 'step 300\nstate\n')
    assert [p['windows'][0] for p in states] == [8000, 1000, 3200]
    assert [bool(p['stored']) for p in states] == [True, True, False]


def load(reply):
    """The load at the end of the health record: busy, the most so far, interrupts, 5 sections, loops a second,
    window in ms, windows, windows dropped."""
    return struct.unpack_from('<8HI3H', reply, len(reply) - 26)


def test_the_cpu_load_is_what_was_set(tmp_path):
    a, b, c, d = [r for r in run(tmp_path, 'rows 2\n', START + '01 ca\nset load 62.5 8\nstep 2100\n01 ca\nset load 10\nstep 1100\n01 ca\n'
                                 'step 1100\n01 ca\n') if r]
    assert load(a) == (0,) * 12                                   # nothing was set: no load is reported
    busy, most, interrupts, *sections, loops, ms, windows, dropped = load(b)
    assert (busy, most, interrupts, sum(sections), dropped) == (625, 625, 80, 625, 0)
    assert windows in (2, 3) and 1000 <= ms <= 1001 and loops == pytest.approx(20000, rel=0.1)
    *_, long = [r for r in run(tmp_path, 'rows 2\n', START + '02 a8 51\nset load 10\nstep 2100\nset busy 7000\nstep 8000\n01 ca\n') if r]
    assert load(long)[11] == 1                                    # as src/Health.cpp: a section of 6 s is not counted (watchdog off)
    assert load(c)[:3] == (100, 625, 0) and (load(c)[10], load(d)[10]) == (windows + 1, windows + 2)


def test_a_busy_controller_takes_no_command_and_then_all(tmp_path):
    numbers = [201, 202, 203]
    asks = ''.join('put ' + frame(n, 0xd2).hex(' ') + '\n' for n in numbers)
    r = run(tmp_path, 'rows 2\n', START + 'set busy 1500\n' + asks + 'step 1490\nstep 20\n01 ca\n')
    assert r[1] == b'' and [x[0] for x in Reader(LARGEST_REPLY).read(r[2])] == numbers   # none, then the three replies
    assert struct.unpack_from('<I', r[3], 3 + 10)[0] == pytest.approx(1500000, abs=1000)   # the longest pass of the main loop


def test_a_write_waits_while_the_controller_is_busy(arena):
    query, sent, replies = frame(7, 0xd2), 0, b''
    data = query * 40000                                          # more than USB and the terminal take

    def read():
        try:
            return os.read(arena.fd, 4096)
        except BlockingIOError:
            time.sleep(0.005)
            return b''
    arena.sim.set('busy 700')
    began = time.monotonic()
    while time.monotonic() - began < 0.5:
        try:
            sent += os.write(arena.fd, data[sent:sent + 1000])
        except BlockingIOError:
            pass
        replies += read()
    assert replies == b'' and 4096 <= sent < len(data) / 2
    end = time.monotonic() + 10
    while replies.count(query[:1]) < sent // len(query) and time.monotonic() < end:
        replies += read()
    assert replies.count(query[:1]) == sent // len(query)


def test_the_supply_current_is_not_fresh_after_a_stall(tmp_path):
    asks = 'put ' + frame(200, 0x9B).hex(' ') + '\n'
    flags = [Reader(LARGEST_REPLY).read(r)[0][2][2] for r in
             run(tmp_path, '', START + f'set busy 400\n{asks}step 420\nset busy 600\n{asks}step 620\n')[1:]]
    assert [f & 4 for f in flags] == [4, 0]


def test_the_listed_features_are_answered(tmp_path):
    """The feature list (0xC2) is the firmware's. For each bit that brought a command, that command is known here. What the
    replies hold is the matter of the other tests. Bits 4 and 17 are in the next test, bit 7 in test-page.js (calibrate)."""
    commands = {0: '02 d0 01', 1: '01 b0', 2: '01 91', 3: '01 d4', 5: '04 3a 00 00 06', 6: '02 d6 03', 8: '01 d8', 9: '01 93',
                10: '02 dc 02', 11: '01 de', 12: '01 d1', 13: '09 8c 00 ff 00 00 00 00 10 00', 14: '02 ff 06', 15: '01 1e', 16: '01 9b',
                18: '01 da', 19: '04 d7 01 01 01', 20: '01 9c'}
    replies = run(tmp_path, 'rows 2\npanel 1-20 present\n', START + '01 c2\n' + 'step 3000\n'.join(c + '\n' for c in commands.values()))[1:]
    assert struct.unpack_from('<I', replies[0], 12)[0] == 0x1FFFFF
    for bit, reply in zip(commands, replies[1::2]):
        assert reply[2] == int(commands[bit][3:5], 16) and reply[3:] != b'Unknown command', bit


def test_the_features_without_a_command_of_their_own():
    def play(rows, mode, *more):
        params = bytes([mode, 1, 0, 20, 0, 0, 0, 10, 0, 0, 0, *more])
        r = subprocess.run([PROGRAM, '--rows', str(rows), PATTERN], input=START + f'{len(params) + 1:02x} 08 {params.hex(" ")}\n', capture_output=True, text=True, timeout=60)
        return bytes.fromhex(r.stdout.splitlines()[-1][1:])[1]
    assert [play(2, 4, 0, loop_input) for loop_input in (0, 1, 2)] == [0, 0, 1]   # bit 4: the input of the closed loop
    assert play(1, 2) == 0                                        # bit 17: a pattern with more rows than the arena
