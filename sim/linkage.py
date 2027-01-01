#!/usr/bin/env python3
"""Keeps the simulator together with the firmware. GitHub's checks run this on every pull request.

    python3 sim/linkage.py                          what changed since the simulator was last compared with it
    python3 sim/linkage.py --panel DIR [--ref REF]  the same for a checkout of the panel firmware (default: its HEAD)
    python3 sim/linkage.py ... --reviewed           you compared them, and changed the simulator where needed: note it

Most of the simulator is the firmware's own code (FILES in build.py), which needs no check. Here is the rest: code
that the simulator writes again by hand, and the panel firmware. linkage.json holds the versions that it was
compared with.
"""
import argparse, hashlib, json, runpy, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTE = ROOT / 'sim/linkage.json'
# File of this repository -> where the simulator has it.
BY_HAND = {
    'src/Health.cpp': 'sim/arena_sim.cpp (the watchdog of the chip, and the CPU load) and PATCHES in sim/build.py; the rest is compiled',
    'src/QwiicBus.cpp': 'sim/arena_sim.cpp, namespace QwiicBus (an empty bus)',
    'src/DmaCache.cpp': 'nowhere: it sets up the memory of the processor',
}
# Files of the panel firmware. The first list needs nothing of the processor: sim/panel/ has copies, which the
# panel model compiles, and --reviewed copies them again. The model in sim/world.cpp follows the second by hand.
SHARED, FOLLOWED = [[f'panel/src/{f}' for f in names.split()] for names in (
    'bank_logic.h bank_store_logic.h diag_logic.h isp_logic.h panel_types.h protocol.cpp protocol.h reply_tail_logic.h scan_config.h scan_logic.h single_led_logic.h',
    'bank_store.cpp constants.cpp diag.cpp display.cpp isp.cpp message.cpp messenger.cpp panel_spi_custom.cpp pattern.cpp')]
PANEL = SHARED + FOLLOWED


def blob(data):
    """The name that git gives to this content."""
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def copies():
    return {f: ROOT / 'sim/panel' / Path(f).name for f in SHARED}


def firmware_now():
    return {f: blob((ROOT / f).read_bytes()) for f in BY_HAND if (ROOT / f).exists()}


def panel_now(folder, ref):
    def git(*a):
        return subprocess.run(['git', '-C', str(folder), *a], capture_output=True, text=True, check=True).stdout
    rows = [r.split(None, 3) for r in git('ls-tree', ref, '--', *PANEL).splitlines()]
    return git('rev-parse', ref).strip(), {path: name for _, _, name, path in rows}


def firmware_problems(note, now=None, sources=None):
    now = firmware_now() if now is None else now
    compiled = {f'src/{f}.cpp' for f in runpy.run_path(str(ROOT / 'sim/build.py'))['FILES']}
    sources = {f'src/{p.name}' for p in (ROOT / 'src').glob('*.cpp')} if sources is None else sources
    out = [f'{f}: new, and the simulator does not have it. Add it to FILES in sim/build.py, or to BY_HAND in sim/linkage.py'
           for f in sorted(sources - compiled - set(BY_HAND))]
    out += [f'{f}: gone. Take it out of sim/build.py or sim/linkage.py' for f in sorted((compiled | set(BY_HAND)) - sources)]
    return out + [f'{f} changed. The simulator has it in {BY_HAND[f]}' for f in sorted(set(now) & sources) if note['firmware'].get(f) != now[f]]


def panel_problems(note, now):
    was = note['panel']['files']
    return [f'{f} changed. ' + ('--reviewed copies it to sim/panel' if f in SHARED else 'The panel model in sim/world.cpp follows it')
            for f in PANEL if was.get(f) != now.get(f) or f not in now]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--panel', metavar='DIR')
    ap.add_argument('--ref', default='HEAD')
    ap.add_argument('--reviewed', action='store_true')
    a = ap.parse_args()
    note = json.loads(NOTE.read_text()) if NOTE.exists() else {'firmware': {}, 'panel': {'commit': '', 'files': {}}}
    what = f' --panel {a.panel} --ref {a.ref}' if a.panel else ''
    if a.panel:
        commit, now = panel_now(a.panel, a.ref)
        bad, old = panel_problems(note, now), note['panel']['commit']
        look = f'git -C {a.panel} diff {old[:12]} {commit[:12]} -- panel/src'
        new = {**note, 'panel': {'repository': 'reiserlab/LED-Display_G6_Firmware_Panel', 'commit': commit, 'files': now}}
    else:
        now = firmware_now()
        bad, look = firmware_problems(note, now), 'git log -p -- ' + ' '.join(BY_HAND)
        new = {**note, 'firmware': now}
    if a.reviewed:
        if gone := [f for f in (PANEL if a.panel else BY_HAND) if f not in now]:
            sys.exit('not noted, gone: ' + ', '.join(gone) + '. Change the lists in sim/linkage.py first')
        new_copies = [(copy, subprocess.run(['git', '-C', a.panel, 'show', f'{commit}:{f}'], capture_output=True, check=True).stdout)
                      for f, copy in copies().items()] if a.panel else []
        for copy, data in new_copies:
            copy.write_bytes(data)
        NOTE.write_text(json.dumps(new, indent=2) + '\n')
        print('noted in sim/linkage.json')
    elif bad:
        sys.exit('\n'.join(bad) + f'\n\nCompare them with the simulator ({look}), change it where needed, then:\n'
                 f'  python3 sim/linkage.py{what} --reviewed')
    else:
        print('the simulator was compared with these versions')


if __name__ == '__main__':
    main()
