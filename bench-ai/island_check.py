"""Ground-island check (September conditions): ground cap on Analog In 1, Analog In 2 open.
Reads both inputs with the display dark / all on / dark / pattern / dark. Usage: island_check.py <port> <pattern id> [out.jsonl]"""
import json, os, statistics as st, struct, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport
t = SerialTransport(sys.argv[1]); t.open(); pat = int(sys.argv[2])
out = open(sys.argv[3], "a") if len(sys.argv) > 3 else None
def ain(n=600):
    v = [struct.unpack_from("<hh", bytes(t.command(0xA4)[2])) for _ in range(n)]
    raw = [struct.unpack_from("<HH", bytes(t.command(0xA5)[2])) for _ in range(100)]
    return [(round(st.mean(x), 1), round(st.pstdev(x), 1)) for x in zip(*v)], [round(st.mean(x), 1) for x in zip(*raw)]
try:
    t.command(0x00)
    if t.command(0x90, bytes([3, 0, 0]))[0] != 0: sys.exit("0x90 refused")
    for rep in range(2):
        for name in ("dark", "all_on", "dark", "pattern", "dark"):
            t.command(0x00)
            if name == "all_on": t.command(0xFF)
            if name == "pattern" and t.command(0x08, bytes([2]) + struct.pack("<HhHhH", pat, 30, 0, 0, 0))[0] != 0:
                sys.exit("pattern refused")
            time.sleep(1.0)
            ((m1, s1), (m2, s2)), raw = ain()
            k = dict(rep=rep, display=name, ai1_mv=m1, ai1_sd=s1, ai2_mv=m2, ai2_sd=s2, raw=raw)
            print(json.dumps(k)); sys.stdout.flush()
            if out: out.write(json.dumps(k) + "\n")
finally:
    t.command(0x00); t.command(0x90, bytes([0, 0, 0])); t.close()
