#!/usr/bin/env python3
"""Build the simulated controller (sim/arena_sim.cpp + the firmware's src/).

    python3 sim/build.py native          -> sim/build/arena-sim
    python3 sim/build.py web --emcc PATH -> sim/build/arena-sim-wasm.js (one file), and the folder
                                            sim/build/arena-sim-web with all that a web page needs

    python3 sim/build.py asan            -> sim/build/arena-sim-asan (finds memory errors)

No firmware file is edited. Two files use fixed addresses of the Teensy's memory, so the
build compiles copies of them with six expressions replaced (PATCHES), and stops if one
of the expressions is no longer there.
"""
import argparse, configparser, contextlib, hashlib, io, json, os, runpy, shutil, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'sim' / 'build'
FILES = ('main CommandProcessor SdManager Telemetry ArenaRows ErrorGlyph SerialManager FileUpload PanelReply '
         'PanelInventory PanelIdentity SpiManager IspController AinSampler LedScan DioPair Metronome PowerInput').split()
# The board and the parts of the firmware come from platformio.ini, as in a real build.
_ini = configparser.ConfigParser(interpolation=None)
_ini.read(ROOT / 'platformio.ini')
FLAGS = '-std=gnu++17 -O2 -w -DARDUINO_TEENSY41 -D__IMXRT1062__'.split() + _ini['env:arena-10-10-v2']['build_flags'].split()
# The firmware reads the interrupt mask with an ARM instruction that is removed here, which
# leaves that variable unset. Without this flag the optimizer turns the use of it into a trap.
FLAGS.append('-ftrivial-auto-var-init=zero')
# Two files use fixed addresses of the Teensy's memory: file -> [(text, replacement)].
PATCHES = {
    'Telemetry': [
        ('RingHeader *const hdr  = reinterpret_cast<RingHeader *>(kRingBase);',
         'alignas(32) static uint8_t sim_ring[kRingSize];\nRingHeader *const hdr  = reinterpret_cast<RingHeader *>(sim_ring);'),
        ('reinterpret_cast<uint8_t *>(kRingBase + kHeaderSize)', 'sim_ring + kHeaderSize'),
        ('(uint32_t)__brkval', '(uint32_t)(uintptr_t)__brkval'),
    ],
    'CommandProcessor': [
        ('static bool runsDuringUpload(', 'bool runsDuringUpload('),   # sim_command() asks it too
        # no crash is recorded
        ('memcpy(payload, reinterpret_cast<const void *>(Health::crashreport_addr), sizeof(payload));',
         'memset(payload, 0, sizeof(payload));'),
        # The reset command ends in an endless loop until the chip restarts.
        ('__asm__ volatile("dsb" ::: "memory");\n      for (;;) {}',
         '{ extern bool sim_was_reset; sim_was_reset = true; return; }'),
    ],
}


def version_flags():
    """The build name from scripts/build_version.py, as a real build gets it, with "sim-" before the branch."""
    class Env:
        def subst(self, _): return str(ROOT)
        def StringifyMacro(self, s): return f'"{s}"'
        def Append(self, CPPDEFINES): self.defines = dict(CPPDEFINES)
    env = Env()
    with contextlib.redirect_stdout(io.StringIO()):
        runpy.run_path(str(ROOT / 'scripts/build_version.py'), {'Import': lambda _: None, 'env': env})
    env.defines['FW_GIT_BRANCH'] = '"sim-' + env.defines['FW_GIT_BRANCH'][1:]
    return [f'-D{k}={v}' for k, v in env.defines.items()]


WEB_FOLDER = OUT / 'arena-sim-web'


def web_folder(program, defines):
    """What a web page needs, in one folder, and built-from.json: the firmware commit and the sums of the files."""
    folder = WEB_FOLDER
    folder.mkdir()
    for p in (program, ROOT / 'sim/arena-sim-page.js', ROOT / 'sim/world.txt'):
        shutil.copyfile(p, folder / p.name)
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}
    try:
        commit = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        commit = 'unknown'                  # as scripts/build_version.py does without git
    (folder / 'built-from.json').write_text(json.dumps({
        'repository': 'reiserlab/LED-Display_G6_Firmware_Arena', 'commit': commit,
        'changed_since': '-DFW_GIT_DIRTY=1' in defines,
        'panel_firmware': json.loads((ROOT / 'sim/linkage.json').read_text())['panel']['commit'], 'files': files}, indent=2) + '\n')


WEB = ['-sMODULARIZE=1', '-sEXPORT_NAME=createArenaSim', '-sSINGLE_FILE=1', '-sENVIRONMENT=web,node',
       '-sALLOW_MEMORY_GROWTH=1', '-sSTACK_SIZE=1MB', '-sEXPORTED_FUNCTIONS=_malloc,_free',
       '-sEXPORTED_RUNTIME_METHODS=HEAPU8,stringToNewUTF8,UTF8ToString']


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('target', choices=['native', 'web', 'asan'])
    ap.add_argument('--emcc', default='emcc', help='path of em++ (web only)')
    a = ap.parse_args()
    obj = OUT / a.target
    obj.mkdir(parents=True, exist_ok=True)
    out = OUT / {'native': 'arena-sim', 'asan': 'arena-sim-asan', 'web': 'arena-sim-wasm.js'}[a.target]
    out.unlink(missing_ok=True)             # a build that fails leaves no older program to test
    if a.target == 'web':
        shutil.rmtree(WEB_FOLDER, ignore_errors=True)
    src = [ROOT / 'src' / f'{f}.cpp' for f in FILES] + [ROOT / 'sim/arena_sim.cpp', ROOT / 'sim/world.cpp', ROOT / 'sim/usb_c.cpp']
    for i, p in enumerate(src):
        if p.stem in PATCHES:
            text = p.read_text()
            for old, new in PATCHES[p.stem]:
                if old not in text:
                    sys.exit(f'src/{p.name} changed, update sim/build.py: {old!r} not found')
                text = text.replace(old, new)
            src[i] = obj / p.name
            src[i].write_text(text)
    cxx = a.emcc if a.target == 'web' else 'clang++'
    extra = ['-g', '-fsanitize=address,undefined', '-fno-sanitize-recover=all'] if a.target == 'asan' else []
    FLAGS.extend(version_flags())
    inc = [f'-I{ROOT}/sim/stub', f'-I{ROOT}/src']

    def cc(p):
        o = obj / (p.stem + '.o')
        r = subprocess.run([cxx, *FLAGS, *extra, *inc, '-c', str(p), '-o', str(o)], capture_output=True, text=True)
        return o, r
    with ThreadPoolExecutor(os.cpu_count()) as ex:
        res = list(ex.map(cc, src))
    bad = [r.stderr for _, r in res if r.returncode]
    if bad:
        sys.exit('\n'.join(bad))
    link = [cxx, '-O2', *extra, *[str(o) for o, _ in res], '-o', str(out)] + (WEB if a.target == 'web' else [])
    r = subprocess.run(link, capture_output=True, text=True)
    if r.returncode:
        sys.exit(r.stderr)
    if a.target == 'web':
        web_folder(out, FLAGS)
    print(f'{out.relative_to(ROOT)}: {out.stat().st_size} bytes')


if __name__ == '__main__':
    main()
