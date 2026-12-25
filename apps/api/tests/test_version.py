from importlib.metadata import version
from pathlib import Path

from sibyl import _read_version


def test_read_version_prefers_deployment_env(monkeypatch) -> None:
    monkeypatch.setenv("SIBYL_VERSION", "1.1.0-rc.1")

    assert _read_version() == "1.1.0-rc.1"


def test_read_version_ignores_blank_deployment_env(monkeypatch) -> None:
    monkeypatch.setenv("SIBYL_VERSION", " ")

    assert _read_version() != ""


def test_a_server_without_a_version_file_asks_its_package(monkeypatch) -> None:
    monkeypatch.delenv("SIBYL_VERSION", raising=False)
    monkeypatch.setattr(Path, "exists", lambda _path: False)

    assert _read_version() == version("sibyld")
