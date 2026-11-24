import socket
import warnings

import pytest

# pandas 2.3 with NumPy 2.5 warns on every Timestamp +/- Timedelta; it is noise here.
warnings.filterwarnings("ignore", "The 'generic' unit for NumPy timedelta", DeprecationWarning)


def pytest_configure(config):
    config.addinivalue_line("filterwarnings", "ignore:The 'generic' unit for NumPy timedelta:DeprecationWarning")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Bench tests must pass offline: any socket connection fails the test."""

    def blocked(*args, **kwargs):
        raise RuntimeError("network access attempted in a test")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
