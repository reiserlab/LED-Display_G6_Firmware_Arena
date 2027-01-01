"""These tests need no controller. tests/transport.py refuses to open one while this is set, also
when an option or PYTEST_ADDOPTS brings in tests of another folder."""
import pytest


def pytest_configure(config):
    patch = pytest.MonkeyPatch()
    patch.setenv('ARENA_HOST_ONLY', '1')
    config.add_cleanup(patch.undo)
