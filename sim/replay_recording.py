"""Send a recorded session with a real controller to the simulator and compare the replies.

    python3 sim/replay_recording.py wire.log [ROWS]

For recordings from before the command frame (2026-12-31): one command and one reply in the short layout on a line.
The simulator answers those in the same layout; only 0x8C has other arguments now, so its replies differ.
wire.log: lines "seconds tx|rx hex...", as g6_studio_hw_bridge.py writes them. The card's pattern files are put
together from the file blocks (0x8C) in the recording. Prints, for each command: replies with the same bytes, the
same status and length but other contents, and a different status or length.
"""
import collections, re, subprocess, sys
from pathlib import Path
here = Path(__file__).resolve().parent
rows = int(sys.argv[2]) if len(sys.argv) > 2 else 4
pairs, tx = [], None
for line in open(sys.argv[1]):
    m = re.match(r'\s*([\d.]+) (tx|rx) ([0-9a-f ]+)$', line)
    if not m: continue
    t, d, b = float(m[1]), m[2], bytes.fromhex(m[3])
    if d == 'tx': tx = (t, b)
    elif tx: pairs.append((*tx, b)); tx = None
names, files, sizes = {}, collections.defaultdict(dict), {}
for t, q, a in pairs:
    if q[1] == 0x82 and a[1] == 0: names[q[2] | q[3] << 8] = a[4:4 + a[3]].decode()
    if q[1] == 0x8C and a[1] == 0:
        size, off, _, idx = (int.from_bytes(a[i:j], 'little') for i, j in ((3, 7), (7, 11), (11, 13), (13, 15)))
        if idx < 0xFF00: sizes[idx] = size; files[idx][off] = a[15:]
card = here / 'build' / 'card'
card.mkdir(parents=True, exist_ok=True)
for f in card.iterdir(): f.unlink()
paths = []
for i, n in names.items():
    data = bytearray(sizes.get(i, 0))
    for off, d in files[i].items(): data[off:off + len(d)] = d
    got = sum(map(len, files[i].values()))
    print(f'card file {i} {n}: {got} of {sizes.get(i, "unknown")} bytes in the recording')
    (card / n).write_bytes(data); paths.append(str(card / n))
script, last = [f'02 D3 {rows:02X}'], pairs[0][0]
for t, q, _ in pairs:
    if (ms := round((t - last) * 1000)) > 1: script.append(f'step {ms}')
    last = t; script.append(q.hex(' '))
r = subprocess.run([str(here / 'build/arena-sim'), *paths], input='\n'.join(script) + '\n', capture_output=True, text=True, timeout=50)
out = [bytes.fromhex(o[1:]) for s, o in zip(script, r.stdout.splitlines()) if not s.startswith('step')][1:]
if len(out) != len(pairs): sys.exit(f'{len(out)} replies for {len(pairs)} commands (exit {r.returncode})')
n = collections.defaultdict(collections.Counter); ex = {}
for (t, q, a), s in zip(pairs, out):
    k = 'same' if a == s else 'contents' if len(a) == len(s) and a[:3] == s[:3] else 'status' if a[1:2] != s[1:2] else 'length'
    n[q[1]][k] += 1
    if k != 'same': ex.setdefault((q[1], k), (t, q, a, s))
tot = sum(n.values(), collections.Counter())
print(f'{len(pairs)} commands:', dict(tot))
print('op   same contents length status')
for op, c in sorted(n.items()): print(f'{op:02x} {c["same"]:6} {c["contents"]:8} {c["length"]:6} {c["status"]:6}')
for (op, k), (t, q, a, s) in sorted(ex.items()):
    print(f'{op:02x} {k} at {t}: {q.hex(" ")[:60]}\n   real {a.hex(" ")[:150]}\n   sim  {s.hex(" ")[:150]}')
