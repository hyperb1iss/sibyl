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


def test_the_version_file_of_the_folder_a_server_starts_in_is_not_its_own(
    monkeypatch, tmp_path
) -> None:
    """An installed server started beside a VERSION file reported that version."""
    monkeypatch.delenv("SIBYL_VERSION", raising=False)
    monkeypatch.chdir(tmp_path)
    foreign = Path.cwd() / "VERSION"
    foreign.write_text("99.0.0\n")
    monkeypatch.setattr(Path, "exists", lambda path: path == foreign)

    assert _read_version() == version("sibyld")
