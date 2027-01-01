"""Random but repeatable commands for comparing the two builds: python3 sim/random_commands.py SEED COUNT"""
import random, re, sys
from pathlib import Path
seed, count = int(sys.argv[1]), int(sys.argv[2])
r = random.Random(seed)
text = (Path(__file__).resolve().parent.parent / 'src/commands.h').read_text()
# 0x01 restarts the controller, which the simulator does not model yet; 0x32 has its own frame layout.
ops = sorted({int(x, 16) for x in re.findall(r'^\s*\w+_CMD\s*=\s*0x([0-9A-Fa-f]{2})', text, re.M)} - {0x01, 0x32})
print(f'# {len(ops)} commands')
for i in range(count):
    k = r.random()
    if k < 0.08: print('step', r.choice([1, 7, 50, 300]))
    elif k < 0.16: print('01 30')
    elif k < 0.22: print(f'0C 08 {r.choice([2, 3, 4]):02X} 01 00 {r.randrange(1, 100):02X} 00 00 00 0A 00 {r.randrange(30):02X} 00')
    elif k < 0.24: print('02 D3 02')
    else:
        n = r.choice([0, 0, 1, 1, 2, 3, 4, 7, 10])
        args = [r.choice([0, 1, 2, 3, r.randrange(256)]) for _ in range(n)]
        print(' '.join(f'{b:02X}' for b in [n + 1, r.choice(ops), *args]))
    if i % 50 == 49: print('spi')
