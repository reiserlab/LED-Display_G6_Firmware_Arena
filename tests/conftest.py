"""Pytest configuration for the Arena-Firmware HIL test suite.

CLI options
-----------
--transport  serial | tcp   (default: serial)
--host-only  run only the tests that need no controller and open no port,
             whatever --transport says (pixi run test-host, CI)
--port       USB-CDC device node (auto-discovered if omitted)
--ip         controller IP address (required for --transport=tcp)

Markers
-------
serial_only  tests that only make sense over USB-CDC
tcp_only     tests that only make sense over TCP

The session-scoped `transport` fixture opens/closes the selected backend.
"""

import os

import pytest

from scripts.arena_port import AmbiguousArenaPort, describe_usb_ports, find_arena_port

from .transport import HOST_ONLY_ENV, SerialTransport, TcpTransport


def pytest_addoption(parser):
    parser.addoption(
        "--transport",
        default="serial",
        choices=["serial", "tcp"],
        help="Transport backend to use (default: serial)",
    )
    parser.addoption(
        "--host-only",
        action="store_true",
        default=False,
        help="Host tests only: every test that needs a controller is left out and "
             "no port is opened. A flag of its own, so that no --transport given "
             "after it can undo it (pixi run test-host).",
    )
    parser.addoption(
        "--port",
        default=None,
        help="Teensy USB-CDC device node (auto-detected if omitted)",
    )
    parser.addoption(
        "--ip",
        default=None,
        help="Controller IP address (required for --transport=tcp)",
    )
    parser.addoption(
        "--pat",
        default=None,
        help="Path to a .pat file for the T5 SD playback test in test_lab79_sd.py",
    )
    parser.addoption(
        "--visual",
        action="store_true",
        default=False,
        help="Run opt-in guided visual tests (need a human observing the arena; "
             "pair with -s so prompts/output are shown).",
    )
    parser.addoption(
        "--ad3",
        action="store_true",
        default=False,
        help="Run opt-in AD3-instrumented tests (need a Digilent Analog "
             "Discovery 3 wired per the test's docstring; run under the "
             "debugad3 pixi environment, e.g. `pixi run -e debugad3 "
             "test-serial-ad3`).",
    )


def pytest_configure(config):
    if config.getoption("--host-only"):
        # SerialTransport / TcpTransport refuse to open, in this process and in every
        # program it starts. Put back when the session ends.
        before = os.environ.get(HOST_ONLY_ENV)
        os.environ[HOST_ONLY_ENV] = "1"

        def restore():
            if before is None:
                os.environ.pop(HOST_ONLY_ENV, None)
            else:
                os.environ[HOST_ONLY_ENV] = before
        config.add_cleanup(restore)
    config.addinivalue_line(
        "markers", "serial_only: skip when TCP transport is selected"
    )
    config.addinivalue_line(
        "markers", "tcp_only: skip when serial transport is selected"
    )
    config.addinivalue_line(
        "markers", "visual: opt-in guided visual test (needs a human + --visual)"
    )
    config.addinivalue_line(
        "markers", "ad3: opt-in AD3-instrumented test (needs an AD3 + --ad3)"
    )


def needs_controller(item):
    """True for a test that takes the `transport` fixture, by itself or through
    another fixture (`pat`). Such a test opens a controller's port."""
    return "transport" in getattr(item, "fixturenames", ())


def pytest_collection_modifyitems(config, items):
    tr = config.getoption("--transport")
    if config.getoption("--host-only"):
        # Host tests only (CI, or a machine whose arena must not be touched). The
        # tests that need a controller are deselected, not skipped: the summary
        # line then counts only what ran. The `transport` fixture refuses as
        # well, for a test that asks for it by name at run time, and so do the
        # transports of tests/transport.py, for code that constructs its own.
        hardware = [item for item in items if needs_controller(item)]
        if hardware:
            items[:] = [item for item in items if not needs_controller(item)]
            config.hook.pytest_deselected(items=hardware)
    for item in items:
        if "serial_only" in item.keywords and tr != "serial":
            item.add_marker(pytest.mark.skip(reason="--transport=serial not selected"))
        if "tcp_only" in item.keywords and tr != "tcp":
            item.add_marker(pytest.mark.skip(reason="--transport=tcp not selected"))
        if "visual" in item.keywords and not config.getoption("--visual"):
            item.add_marker(pytest.mark.skip(
                reason="guided visual test — pass --visual (with -s) to run"))
        if "ad3" in item.keywords and not config.getoption("--ad3"):
            item.add_marker(pytest.mark.skip(
                reason="AD3-instrumented test — pass --ad3 to run"))


@pytest.fixture(scope="session")
def transport(pytestconfig):
    tr = pytestconfig.getoption("--transport")
    if pytestconfig.getoption("--host-only"):
        pytest.fail("host tests only (--host-only): this test needs a controller")
    if tr == "serial":
        try:
            port = pytestconfig.getoption("--port") or find_arena_port()
        except AmbiguousArenaPort as e:
            pytest.fail(str(e))  # never run the HIL suite against a guessed controller
        if not port:
            pytest.fail(
                "No G6 arena USB-CDC port found; pass --port <device>. "
                f"USB serial ports seen: {describe_usb_ports()}"
            )
        t = SerialTransport(port)
    else:
        ip = pytestconfig.getoption("--ip")
        if not ip:
            pytest.fail("TCP transport requires --ip <controller-address>")
        t = TcpTransport(ip)
    t.open()
    yield t
    t.close()


@pytest.fixture(scope="session")
def pat_data(pytestconfig):
    """Raw bytes from the --pat file, or None if --pat was not supplied."""
    path = pytestconfig.getoption("--pat")
    if path is None:
        return None
    with open(path, "rb") as f:
        return f.read()


@pytest.fixture(scope="session")
def pat(transport, pat_data):
    """Upload --pat to the SD card and return its 1-based pattern index.

    Skips the test if --pat was not supplied.  Uploads once per session and
    leaves the file on the SD card (named 'conftest.pat').
    """
    if pat_data is None:
        pytest.skip("--pat not provided; pass a .pat file path to run this test")
    st, _, _, _ = transport.upload_file(0, pat_data, timeout=120.0)
    assert st == 0, "upload of --pat file failed"
    st2, _, payload, _ = transport.rename_file(0, "conftest.pat")
    assert st2 == 0, "rename of --pat file failed"
    import struct
    idx = struct.unpack_from("<H", bytes(payload[:2]))[0]
    return idx
