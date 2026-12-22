"""Send ALL_OFF (0x00) once: three dark frames to every panel.  pixi run python bench-10-10-v2/all_off.py <port>

Also the recovery step after a failed panel OTA page ("ISP_WRITE_PAGE n failed"): the panel holds an unread page
receipt and takes the next transaction as the receipt read, so one plain command has to go first (2026-12-20).
"""
import sys

sys.path.insert(0, ".")
sys.path.insert(0, "bench-10-10-v2")
import light_tests as lt  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402

t = SerialTransport(sys.argv[1])
t.open()
lt.cmd(t, lt.ALL_OFF)
t.close()
