import socket
import warnings
from datetime import date
from pathlib import Path

import pytest

# pandas 2.3 with NumPy 2.5 warns on every Timestamp +/- Timedelta; it is noise here.
warnings.filterwarnings("ignore", "The 'generic' unit for NumPy timedelta", DeprecationWarning)

from sense.config import SenseConfig  # noqa: E402
from sense.tests.synthetic import make_data  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def pytest_configure(config):
    config.addinivalue_line("filterwarnings", "ignore:The 'generic' unit for NumPy timedelta:DeprecationWarning")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Sense tests must pass offline: any socket connection fails the test."""

    def blocked(*args, **kwargs):
        raise RuntimeError("network access attempted in a test")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


@pytest.fixture
def cfg(tmp_path):
    return SenseConfig(data_dir=tmp_path / "data", forecast_error_sd_mw=1_500.0)


@pytest.fixture(scope="session")
def july():
    """SYNTHETIC data for 1-20 July 2025."""
    return make_data(date(2025, 7, 1), 20)
