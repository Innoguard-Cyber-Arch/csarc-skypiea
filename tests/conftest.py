import shutil
import socket
from pathlib import Path

import pytest

from csarc_skypiea.config import CONFIG_ENV

FIXTURES = Path(__file__).parent / "fixtures"


class NetworkBlockedError(AssertionError):
    pass


@pytest.fixture(autouse=True)
def isolated_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Point HOME at a temporary folder so no test reads a real path."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(CONFIG_ENV, raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return home


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that opens a network connection."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise NetworkBlockedError("tests must not use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def example_config(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Install the example configuration and select it by environment."""
    path = isolated_home / "config" / "config.toml"
    path.parent.mkdir()
    shutil.copy(FIXTURES / "config.toml", path)
    monkeypatch.setenv(CONFIG_ENV, str(path))
    return path
