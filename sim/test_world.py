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
from frame import frame  # noqa: E402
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


def test_the_supply_window(tmp_path):
    first, _, second = run(tmp_path, 'supply 1000 0 0\n', '02 9b 02\nstep 500\n02 9b 02\n')
    assert struct.unpack_from('<I', first, 3)[0] == 0
    n, total, low, high = struct.unpack_from('<2I2H', second, 3)
    assert n == pytest.approx(500, abs=5) and total / n == pytest.approx(610.5, abs=0.5) and low == high == 611
    change = '02 9b 02\nstep 250\nset supply 2000 0 0\nstep 250\n02 9b 02\n'
    n, total, low, high = struct.unpack_from('<2I2H', run(tmp_path, 'supply 1000 0 0\n', change)[-1], 3)
    assert (low, high) == (611, 1221) and total / n == pytest.approx(916, abs=10)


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
                                  'panel 1 windows 1,2,3', 'panel 1 windows 45000,45000,0,0', 'rows 9', 'nonsense', 'noise 3 4', 'host-pause 100'])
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
