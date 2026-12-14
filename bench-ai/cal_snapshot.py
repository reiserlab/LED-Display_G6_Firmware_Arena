"""Print firmware, uptime-independent state that must survive a power cycle: calibration records, sampler config, active rows."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tests.transport import SerialTransport
t = SerialTransport(sys.argv[1]); t.open()
for name, op in (("fw", 0xCB), ("cal", 0xA7), ("ain_cfg", 0x91), ("rows", 0xD2), ("ain", 0xA4)):
    r = t.command(op); print(name, r[0], bytes(r[2]).hex())
t.close()
