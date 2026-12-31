"""PANEL_INVENTORY_SCAN (0xD0) / GET_PANEL_INVENTORY (0xD1): per-panel presence +
firmware fingerprint.

Wire format is specified in src/PanelInventory.h. Run against a flashed arena;
the fingerprint tests need at least one responding panel.
"""

import re
import struct
import time

import pytest

from .commands import (
    ALL_OFF_CMD,
    ALL_ON_CMD,
    G6_VERIFY_PANEL_CMD,
    FEATURE_BOOT_SCAN_FLAG,
    FEATURE_LED_SCAN,
    FEATURE_PANEL_IDENTITY,
    FEATURE_PANEL_INVENTORY,
    GET_CONTROLLER_INFO_CMD,
    GET_FIRMWARE_INFO_CMD,
    GET_FIRMWARE_VERSION_CMD,
    GET_LED_SCAN_CMD,
    GET_PANEL_IDENTITY_CMD,
    GET_PANEL_INVENTORY_CMD,
    LED_SCAN_CMD,
    PANEL_INVENTORY_SCAN_CMD,
    SYSTEM_RESET_CMD,
    controller_features,
)

CE_DISPLAY_ACTIVE = 10

FLAG_PRESENCE_VALID = 0x01
FLAG_FP_VALID = 0x02
FLAG_FP_IN_PROGRESS = 0x04
FLAG_REF_PRESENT = 0x08
FLAG_FP_PREFIX = 0x10
FLAG_BOOT_SCAN_PENDING = 0x20

ABSENT, PRESENT, FW_MATCH, FW_DIFFERS, FW_NO_REF, FW_FAILED = 1, 2, 3, 4, 5, 6
FINGERPRINTED = {FW_MATCH, FW_DIFFERS, FW_NO_REF}

# version, count, flags, first, n, ref_crc, fp_len, age_ms, scan_id
HEADER = struct.Struct("<BBBBBIIIB")


def _parse_page(st, payload):
    if st != 0:
        return st, None, None
    assert len(payload) >= HEADER.size, payload.hex()
    (version, count, flags, first_echo, n, ref_crc, fp_len, age_ms,
     scan_id) = HEADER.unpack_from(payload)
    entries = [struct.unpack_from("<BI", payload, HEADER.size + 5 * k) for k in range(n)]
    assert len(payload) == HEADER.size + 5 * n
    hdr = dict(version=version, count=count, flags=flags, first=first_echo, n=n,
               ref_crc=ref_crc, fp_len=fp_len, age_ms=age_ms, scan_id=scan_id)
    return st, hdr, entries


def read_page(transport, first=0, timeout=1.0):
    st, echo, payload, _ = transport.command(GET_PANEL_INVENTORY_CMD, bytes([first]), timeout=timeout)
    assert echo == GET_PANEL_INVENTORY_CMD
    return _parse_page(st, payload)


def scan(transport, action, timeout=10.0):
    st, echo, payload, _ = transport.command(PANEL_INVENTORY_SCAN_CMD, bytes([action]), timeout=timeout)
    assert echo == PANEL_INVENTORY_SCAN_CMD
    return _parse_page(st, payload)


def build_panel_count(transport):
    st, _, payload, _ = transport.command(GET_FIRMWARE_VERSION_CMD)
    assert st == 0
    return payload[1] * payload[2]  # rows x cols


def read_all(transport, retries=3):
    """Read every page; re-read from the start when a scan lands between pages."""
    for _ in range(retries):
        st, hdr, entries = read_page(transport, 0)
        assert st == 0
        consistent = True
        while len(entries) < hdr["count"]:
            st, hdr2, more = read_page(transport, len(entries))
            assert st == 0
            # Check the scan first: a rescan or a change of the active rows
            # between pages can also leave this page empty.
            if hdr2["scan_id"] != hdr["scan_id"] or hdr2["count"] != hdr["count"]:
                consistent = False
                break
            assert more
            entries += more
        if consistent:
            return hdr, entries
    pytest.fail("scan_id kept changing between pages")


@pytest.fixture
def display_off(transport):
    transport.command(ALL_OFF_CMD)
    yield
    transport.command(ALL_OFF_CMD)


def test_feature_bit_advertised(transport):
    st, _, payload, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    assert controller_features(payload) & (1 << FEATURE_PANEL_INVENTORY)


def ensure_presence(transport):
    """The boot scan fills the inventory, but a change of the active rows
    (another test file's fixture) voids it until a host rescans."""
    st, hdr, _ = read_page(transport)
    assert st == 0
    if not hdr["flags"] & FLAG_PRESENCE_VALID:
        transport.command(ALL_OFF_CMD)
        st, _, _ = scan(transport, 0)
        assert st == 0


def test_default_request_reads_first_page(transport):
    ensure_presence(transport)
    st, echo, payload, _ = transport.command(GET_PANEL_INVENTORY_CMD)
    assert st == 0 and echo == GET_PANEL_INVENTORY_CMD
    version, count, flags, first, n = payload[:5]
    assert version == 1
    assert count == build_panel_count(transport)
    assert flags & FLAG_PRESENCE_VALID
    assert first == 0 and n == min(32, count)


def test_pages_cover_every_panel_once(transport):
    hdr, entries = read_all(transport)
    assert len(entries) == hdr["count"]
    st, hdr2, past_end = read_page(transport, hdr["count"])
    assert st == 0 and hdr2["n"] == 0 and past_end == []
    assert hdr2["scan_id"] == hdr["scan_id"], "a pure read must not change scan_id"


def test_entries_are_well_formed(transport):
    _, entries = read_all(transport)
    for i, (status, crc) in enumerate(entries):
        assert 0 <= status <= FW_FAILED, f"panel {i + 1}: status {status}"
        if status not in FINGERPRINTED:
            assert crc == 0, f"panel {i + 1}: crc {crc:#x} with status {status}"


def test_bad_action_rejected(transport, display_off):
    st, _, _ = scan(transport, 3)   # 2 is the identity sweep (feature bit 11)
    assert st == 1


def test_scan_requires_action_byte(transport, display_off):
    st, echo, _, _ = transport.command(PANEL_INVENTORY_SCAN_CMD)
    assert echo == PANEL_INVENTORY_SCAN_CMD and st == 1


def test_rescan_refused_while_display_runs_but_read_allowed(transport, display_off):
    ensure_presence(transport)
    assert transport.command(ALL_ON_CMD)[0] == 0
    st, _, _ = scan(transport, 0)
    assert st == CE_DISPLAY_ACTIVE
    st, hdr, _ = read_page(transport)
    assert st == 0 and hdr["flags"] & FLAG_PRESENCE_VALID


def test_presence_rescan(transport, display_off):
    before, _ = read_all(transport)
    st, hdr, _ = scan(transport, 0)
    assert st == 0 and hdr["first"] == 0
    assert hdr["flags"] & FLAG_PRESENCE_VALID
    assert hdr["scan_id"] != before["scan_id"], "a presence scan must change scan_id"
    assert hdr["age_ms"] < 2000


def test_presence_rescan_keeps_fingerprints(transport, display_off):
    hdr0, before = fingerprint_sweep(transport)
    st, hdr1, _ = scan(transport, 0)
    assert st == 0
    assert hdr1["flags"] & FLAG_FP_VALID, "action 0 must not discard a completed sweep"
    assert not hdr1["flags"] & FLAG_FP_IN_PROGRESS
    assert hdr1["ref_crc"] == hdr0["ref_crc"] and hdr1["fp_len"] == hdr0["fp_len"]
    _, after = read_all(transport)
    for i, ((s0, crc0), (s1, crc1)) in enumerate(zip(before, after)):
        if s0 in FINGERPRINTED and s1 != ABSENT:
            assert (s1, crc1) == (s0, crc0), f"panel {i + 1} lost its fingerprint"


def test_fingerprint_rescan_discards_fingerprints(transport, display_off):
    fingerprint_sweep(transport)
    st, hdr, entries = scan(transport, 1)
    assert st == 0
    assert hdr["flags"] & FLAG_FP_IN_PROGRESS and not hdr["flags"] & FLAG_FP_VALID
    for i, (status, crc) in enumerate(entries):
        assert status in (ABSENT, PRESENT) and crc == 0, f"panel {i + 1}: stale {status}/{crc:#x}"


def _reconnect_after_reset(transport, first_cmd, deadline_s=20.0):
    """Reopen the port after SYSTEM_RESET and make `first_cmd` the first command the controller
    processes. The controller answers nothing until setup() ends (~4 s on the 2x10), so probes
    sent before that are answered late; those replies are drained afterwards so the transport
    stays in sync (a stale reply would otherwise shift every later echo by one)."""
    transport.close()  # tolerates a CDC node that the reset already removed
    time.sleep(0.5)
    deadline = time.monotonic() + deadline_s
    while True:
        try:
            transport.open()
            st, echo, _, _ = transport.command(first_cmd, timeout=0.5)
            if st == 0 and echo == first_cmd:
                break
        except Exception:  # noqa: BLE001 — the CDC node comes and goes during a reboot
            pass
        try:
            transport.close()
        except Exception:  # noqa: BLE001
            pass
        if time.monotonic() > deadline:
            raise RuntimeError("controller did not come back after SYSTEM_RESET")
        time.sleep(0.2)
    time.sleep(0.5)  # late replies to the probes that timed out arrive now
    transport._ser.reset_input_buffer()
    # 4 s: the boot presence scan or a fingerprint step can hold a reply for seconds here.
    st, echo, _, _ = transport.command(GET_CONTROLLER_INFO_CMD, timeout=4.0)
    assert st == 0 and echo == GET_CONTROLLER_INFO_CMD, "transport out of sync after reset"


@pytest.mark.serial_only  # the reset helper reopens the USB CDC port
def test_display_started_before_boot_scan_cancels_it(transport, display_off):
    """A display the host starts before the 3.5 s late boot step must cancel the boot scan —
    otherwise the scan lands in the display's first inter-trial ALL_OFF and delays the next
    trial. presence_valid stays clear until the host rescans with 0xD0. ~8 s."""
    st, _, payload, _ = transport.command(SYSTEM_RESET_CMD)
    assert st == 0 and bytes(payload) == b"rebooting"
    _reconnect_after_reset(transport, ALL_ON_CMD)  # ALL_ON is the first command processed
    st, hdr, _ = read_page(transport)
    assert st == 0
    if hdr["flags"] & FLAG_PRESENCE_VALID:
        # setup() (power settle, SD, Ethernet) outlasted the 3.5 s late-boot mark: the boot
        # scan ran on the first loop() pass, before ALL_ON was processed (2x10 performance
        # build: first reply ~4.0 s after reset). Nothing to cancel on this build.
        pytest.skip("boot scan ran before the controller processed its first command")
    time.sleep(2.0)  # past the late boot step while the display runs
    assert transport.command(ALL_OFF_CMD)[0] == 0
    time.sleep(1.0)  # a still-pending scan would run here
    st, hdr, _ = read_page(transport)
    assert st == 0
    assert not hdr["flags"] & FLAG_PRESENCE_VALID, "boot scan ran after the display started"
    assert not hdr["flags"] & FLAG_BOOT_SCAN_PENDING, "a cancelled boot scan must not stay pending"
    st, hdr, _ = scan(transport, 0)
    assert st == 0 and hdr["flags"] & FLAG_PRESENCE_VALID, "host rescan must still work"
    assert not hdr["flags"] & FLAG_BOOT_SCAN_PENDING, "0xD0 reply: a cancelled boot scan must not stay pending"


@pytest.mark.serial_only  # the reset helper reopens the USB CDC port
def test_short_display_inside_the_retry_wait_cancels_the_retry(transport, display_off):
    """The cancel is latched: a display that starts AND ends while the boot scan's retry is
    still waiting must cancel it. Otherwise the retry runs in the gap before the next
    trial. Needs an arena whose first boot scan leaves the retry due. ~15 s."""
    st, _, payload, _ = transport.command(SYSTEM_RESET_CMD)
    assert st == 0 and bytes(payload) == b"rebooting"
    _reconnect_after_reset(transport, ALL_OFF_CMD)
    # Wait for the first boot scan: still pending and no presence yet means it has not run.
    # 4 s per command: the boot scan or a fingerprint step can hold a reply for seconds.
    deadline = time.monotonic() + 8.0
    while True:
        st, hdr, _ = read_page(transport, timeout=4.0)
        assert st == 0
        waiting = hdr["flags"] & FLAG_BOOT_SCAN_PENDING and not hdr["flags"] & FLAG_PRESENCE_VALID
        if not waiting or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    if not (hdr["flags"] & FLAG_BOOT_SCAN_PENDING and hdr["flags"] & FLAG_PRESENCE_VALID):
        pytest.skip("no retry is waiting on this arena (the first boot scan found every panel)")
    first_scan_id = hdr["scan_id"]  # the scan that left the retry due; the retry would change it
    try:
        assert transport.command(ALL_ON_CMD, timeout=4.0)[0] == 0
        time.sleep(0.3)
    finally:
        st_off = transport.command(ALL_OFF_CMD, timeout=4.0)[0]
    assert st_off == 0
    st, hdr, _ = read_page(transport, timeout=4.0)
    assert st == 0
    assert hdr["scan_id"] == first_scan_id, "the retry ran before or during the short display"
    assert not hdr["flags"] & FLAG_BOOT_SCAN_PENDING, "a short display did not cancel the waiting retry"
    time.sleep(5.0)  # past the 4 s retry interval
    st, hdr, _ = read_page(transport, timeout=4.0)
    assert st == 0
    assert hdr["scan_id"] == first_scan_id, "the retry ran after a display had cancelled it"
    assert not hdr["flags"] & FLAG_BOOT_SCAN_PENDING


def test_boot_scan_flag_feature_bit(transport):
    st, _, payload, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    assert controller_features(payload) & (1 << FEATURE_BOOT_SCAN_FLAG)


@pytest.mark.serial_only  # the reset helper reopens the USB CDC port
def test_boot_scan_pending_marks_the_slow_start(transport, display_off):
    """After a reset the boot blank + presence scan (and its one retry when panels are
    absent) stall replies. Flags bit 0x20 must stay set until the last of them has run.
    Checked on its own, not together with fp_in_progress: once the bit has cleared it may
    not come back and scan_id may not change (a scan after that is an unflagged retry).
    Then, with the sweep done too, no reply may be slow for 8 s. ~20 s."""
    st, _, payload, _ = transport.command(SYSTEM_RESET_CMD)
    assert st == 0 and bytes(payload) == b"rebooting"
    _reconnect_after_reset(transport, ALL_OFF_CMD)
    start_deadline = time.monotonic() + 30.0  # to become ready; the 8 s watch has its own clock
    saw_pending = False
    scan_id_at_clear = None  # set when the pending bit is first seen clear
    retry_due_scan_id = None  # scan_id of a finished boot scan that left the retry due
    ready_at = None
    while True:
        t = time.monotonic()
        st, echo, payload, _ = transport.command(GET_PANEL_INVENTORY_CMD, bytes([0]), timeout=4.0)
        took = time.monotonic() - t
        assert echo == GET_PANEL_INVENTORY_CMD
        st, hdr, _ = _parse_page(st, payload)
        assert st == 0
        pending = bool(hdr["flags"] & FLAG_BOOT_SCAN_PENDING)
        sweeping = bool(hdr["flags"] & FLAG_FP_IN_PROGRESS)
        if pending:
            assert scan_id_at_clear is None, "boot scan pending came back after it had cleared"
            saw_pending = True
            if hdr["flags"] & FLAG_PRESENCE_VALID:
                # Pending with a finished scan: that scan found absent panels, the retry is due.
                retry_due_scan_id = hdr["scan_id"]
        else:
            if scan_id_at_clear is None:
                scan_id_at_clear = hdr["scan_id"]
                # No display ran, so nothing cancelled the scan: clear means it has run.
                assert hdr["flags"] & FLAG_PRESENCE_VALID, "pending cleared without a presence scan"
                assert retry_due_scan_id is None or scan_id_at_clear != retry_due_scan_id, \
                    "the retry was due, but the pending bit cleared without another scan"
            assert hdr["scan_id"] == scan_id_at_clear, "a boot scan ran after the pending bit cleared"
        if ready_at is None:
            if not pending and not sweeping:
                ready_at = time.monotonic()
            else:
                assert time.monotonic() < start_deadline, "boot scan pending / fingerprint sweep never cleared"
        else:
            assert not sweeping, "a fingerprint sweep started after the controller reported ready"
            assert took < 0.25, f"a reply took {took * 1000:.0f} ms after the controller reported ready"
            if time.monotonic() - ready_at > 8.0:  # past the 4 s retry interval, twice over
                break
        time.sleep(0.1)
    if not saw_pending:
        # setup() can outlast the 3.5 s mark, and with every panel present there is no retry.
        # The 8 s with an unchanged scan_id above shows no unflagged retry ran either.
        pytest.skip("the boot scan had finished before the first reply (no retry on this arena)")


@pytest.mark.serial_only  # the reset helper reopens the USB CDC port
def test_led_scan_refused_while_boot_scan_pending(transport, display_off):
    """An LED scan (0xDB) sent while the start-up panel scan is still due is refused with
    status 1 and "Start-up panel scan not done yet": that scan would end it a few seconds
    later with no error code (src/LedScanGate.h; a build of a3edfcb or older accepts it).
    Once the start-up scan and the sweeps are over, the same request reaches the check of
    its arguments, so the refusal does not stay.

    The request asks for mode 3, which no build accepts: no scan starts and no LED is lit,
    on a build with the fix (refused first, then "mode: ...") and on one without (always
    "mode: ...", which fails the test). Builds with feature bit 18 only: elsewhere 0xDB is
    an unknown opcode (error glyph), so the bit is read first and nothing is sent without
    it. Restarts the controller. ~20 s on the bench arena, 100 s at most.
    Written 2026-12-31 with the fix; not yet run on a controller."""
    st, _, payload, _ = transport.command(GET_CONTROLLER_INFO_CMD)
    assert st == 0
    features = controller_features(payload)
    if not features >> FEATURE_LED_SCAN & 1:
        pytest.skip("this build has no LED scan (feature bit 18)")
    st, _, payload, _ = transport.command(SYSTEM_RESET_CMD)
    assert st == 0 and bytes(payload) == b"rebooting"
    _reconnect_after_reset(transport, ALL_OFF_CMD)

    def scan_record():
        # 0xDA: allowed at any time; the record of a scan that is not running does not change.
        st, echo, payload, _ = transport.command(GET_LED_SCAN_CMD, timeout=4.0)
        assert st == 0 and echo == GET_LED_SCAN_CMD
        return bytes(payload)

    def bad_mode_start():
        st, echo, payload, _ = transport.command(LED_SCAN_CMD, bytes([3, 1, 1]), timeout=4.0)
        assert echo == LED_SCAN_CMD
        return st, bytes(payload)

    record = scan_record()
    assert record[1] != 1, "an LED scan runs right after a restart"
    refused = 0
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        st, hdr, _ = read_page(transport, timeout=4.0)
        assert st == 0
        if not hdr["flags"] & FLAG_BOOT_SCAN_PENDING:
            break
        st, text = bad_mode_start()
        after = scan_record()
        st2, hdr2, _ = read_page(transport, timeout=4.0)
        assert st2 == 0
        assert after == record, "a refused start changed the LED scan's record"
        if not hdr2["flags"] & FLAG_BOOT_SCAN_PENDING:
            break  # the start-up scan ran in between: which check answered is not known
        # Due before the start and after it, and the flag never comes back: it was due
        # when the start was handled.
        assert st == 1 and text == b"Start-up panel scan not done yet", \
            f"a scan start with the start-up scan due: status {st} {text!r}"
        refused += 1
        time.sleep(0.3)

    # README, "When a scan can start": the three flags clear, with a time limit. Waiting here
    # also keeps the slow replies of the sweeps out of the fixture's last command.
    has_identity = bool(features >> FEATURE_PANEL_IDENTITY & 1)
    deadline = time.monotonic() + 90.0
    while True:
        st, hdr, _ = read_page(transport, timeout=4.0)
        assert st == 0
        busy = bool(hdr["flags"] & (FLAG_BOOT_SCAN_PENDING | FLAG_FP_IN_PROGRESS))
        if not busy and has_identity:
            st, echo, payload, _ = transport.command(GET_PANEL_IDENTITY_CMD, timeout=4.0)
            assert st == 0 and echo == GET_PANEL_IDENTITY_CMD
            busy = bool(bytes(payload)[1] & 0x02)  # summary flags bit 1: a sweep is running
        if not busy:
            break
        assert time.monotonic() < deadline, "start-up scan, fingerprints or identity sweep never ended"
        time.sleep(0.5)
    st, text = bad_mode_start()
    assert st == 1 and text.startswith(b"mode"), \
        f"with nothing due or running the start must reach its argument check: status {st} {text!r}"
    assert scan_record() == record, "a refused start changed the LED scan's record"
    if not refused:
        # setup() can outlast the 3.5 s mark, and with every panel present there is no retry.
        pytest.skip("the start-up panel scan was never seen due on this arena")


def fingerprint_sweep(transport, timeout_s=90.0):
    st, hdr, _ = scan(transport, 1)
    assert st == 0 and hdr["flags"] & FLAG_FP_IN_PROGRESS
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        hdr, entries = read_all(transport)
        if hdr["flags"] & FLAG_FP_VALID:
            return hdr, entries
        time.sleep(0.5)
    pytest.fail("fingerprint sweep did not complete")


def test_fingerprint_sweep_completes(transport, display_off):
    hdr, entries = fingerprint_sweep(transport)
    assert not hdr["flags"] & FLAG_FP_IN_PROGRESS
    assert bool(hdr["flags"] & FLAG_REF_PRESENT) != bool(hdr["flags"] & FLAG_FP_PREFIX)
    assert hdr["fp_len"] > 0
    for i, (status, _) in enumerate(entries):
        assert status != PRESENT, f"panel {i + 1} responded but was never fingerprinted"


def test_reference_matches_sd_footer(transport, display_off):
    hdr, _ = fingerprint_sweep(transport)
    st, _, footer, _ = transport.command(GET_FIRMWARE_INFO_CMD)
    if st != 0 or not hdr["flags"] & FLAG_REF_PRESENT:
        pytest.skip("no /firmware/panel.bin on SD")
    crc, size = struct.unpack_from("<II", footer, 24)
    assert hdr["ref_crc"] == crc and hdr["fp_len"] == size


def test_fingerprint_agrees_with_verify_panel(transport, display_off):
    hdr, entries = fingerprint_sweep(transport)
    if not hdr["flags"] & FLAG_REF_PRESENT:
        pytest.skip("0xC9 needs /firmware/panel.bin on SD")
    idx = next((i for i, (s, _) in enumerate(entries) if s in FINGERPRINTED), None)
    if idx is None:
        pytest.skip("no fingerprinted panel")
    st, _, msg, _ = transport.command(G6_VERIFY_PANEL_CMD, bytes([idx + 1]), timeout=10.0)
    m = re.search(rb"running-app CRC=0x([0-9A-Fa-f]{8})", msg)
    assert m, msg
    assert int(m.group(1), 16) == entries[idx][1]
