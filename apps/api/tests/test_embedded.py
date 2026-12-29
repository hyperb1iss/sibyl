"""One process at a time on the files of an embedded database."""

from __future__ import annotations

import asyncio
import fcntl
import os
import subprocess
import sys
import tomllib
from collections.abc import Generator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from sibyl.cli.common import info
from sibyl.embedded import (
    EmbeddedStoreInUseError,
    default_embedded_lock_path,
    embedded_store_lock,
)
from sibyl_core.backends.surreal import SurrealAuthClient
from sibyl_core.backends.surreal.embedded_files import NEW_FOLDER, EmbeddedFilesError

# The package has a function of this name, too.
cli_main = import_module("sibyl.cli.main")
HOLD = "from sibyl.embedded import embedded_store_lock\nwith embedded_store_lock({url!r}):\n  "


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def url(tmp_path: Path) -> str:
    return f"surrealkv://{tmp_path}/data"


@contextmanager
def older_server(folder: Path) -> Generator[None]:
    """A server that holds only the lock in the home folder, as they all did before."""
    lock_path = default_embedded_lock_path()
    lock_path.parent.mkdir(parents=True)
    with lock_path.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lock.write(f'pid = 1\ndata_dir = "{folder}"\n')
        lock.flush()
        yield


def test_the_lock_says_who_has_the_folder_open_until_it_is_released(
    tmp_path: Path, url: str
) -> None:
    lock_path = default_embedded_lock_path()

    with embedded_store_lock(url) as folder:
        said = tomllib.loads(lock_path.read_text())

    assert folder == tmp_path / "data"
    assert (said["pid"], said["data_dir"]) == (os.getpid(), str(folder.resolve()))
    assert not lock_path.exists()
    assert list(folder.iterdir()) == []
    with embedded_store_lock(url):
        pass


@pytest.mark.parametrize("options", ["", "?versioned=true"])
def test_nobody_else_opens_the_folder_from_whichever_home(
    tmp_path: Path, url: str, options: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "link").symlink_to(tmp_path / "data")
    with embedded_store_lock(url):
        monkeypatch.setenv("HOME", str(tmp_path / "another home"))
        for name in ("data", "link"):
            with (
                pytest.raises(EmbeddedStoreInUseError, match="Another process"),
                embedded_store_lock(f"surrealkv://{tmp_path}/{name}{options}"),
            ):
                pass


def test_two_folders_are_open_from_one_home(tmp_path: Path, url: str) -> None:
    with embedded_store_lock(url), embedded_store_lock(f"file://{tmp_path}/other"):
        with (
            pytest.raises(EmbeddedStoreInUseError),
            embedded_store_lock(f"file://{tmp_path}/other"),
        ):
            pass
        with pytest.raises(EmbeddedStoreInUseError), embedded_store_lock(url):
            pass


def test_an_older_server_is_noticed_on_its_own_folder_only(tmp_path: Path, url: str) -> None:
    with older_server(tmp_path / "data"):
        with pytest.raises(EmbeddedStoreInUseError), embedded_store_lock(url):
            pass
        with embedded_store_lock(f"surrealkv://{tmp_path}/other"):
            pass


@pytest.mark.parametrize("closed", ["a home", "a folder", "a file"])
def test_a_home_that_cannot_be_written_to_keeps_no_server_from_starting(
    url: str, home: Path, closed: str
) -> None:
    """The lock on the folder of the database holds without the one in the home folder."""
    lock_path = default_embedded_lock_path()
    if closed == "a home":
        # Like a home folder that is read-only, but also for root.
        home.write_text("")
    else:
        lock_path.parent.mkdir(parents=True)
        lock_path.touch()
        shut = lock_path.parent if closed == "a folder" else lock_path
        shut.chmod(0o500 if closed == "a folder" else 0o400)
    try:
        with embedded_store_lock(url) as folder:
            assert folder is not None
            with pytest.raises(EmbeddedStoreInUseError), embedded_store_lock(url):
                pass
    finally:
        if closed != "a home":
            lock_path.parent.chmod(0o700)


def test_a_process_that_was_killed_leaves_no_lock(url: str) -> None:
    killed = subprocess.run(  # noqa: S603
        [sys.executable, "-c", HOLD.format(url=url) + "import os; os.kill(os.getpid(), 9)"],
        check=False,
    )
    assert killed.returncode == -9
    assert default_embedded_lock_path().exists()

    with embedded_store_lock(url):
        assert tomllib.loads(default_embedded_lock_path().read_text())["pid"] == os.getpid()


@pytest.fixture
def converted(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    convert = MagicMock()
    monkeypatch.setattr("sibyl.embedded_conversion.convert_embedded_database", convert)
    return convert


@pytest.mark.parametrize("url", ["memory://", "ws://localhost:8000/rpc"])
def test_a_database_without_files_needs_no_lock(url: str) -> None:
    with embedded_store_lock(url) as folder, embedded_store_lock(url):
        assert folder is None
        assert not default_embedded_lock_path().exists()


@pytest.mark.parametrize("options", [[], ["--embedded"], ["--reload"]])
def test_every_start_takes_the_lock_and_says_who_is_in_the_way(
    tmp_path: Path,
    url: str,
    options: list[str],
    monkeypatch: pytest.MonkeyPatch,
    converted: MagicMock,
) -> None:
    ran = MagicMock()
    monkeypatch.setattr("sibyl.main.run_server", ran)
    monkeypatch.setattr(cli_main, "_serve_with_reload", ran)
    monkeypatch.setattr(cli_main, "_configure_embedded_environment", lambda: None)
    monkeypatch.setattr("sibyl.config.settings.surreal_url", url)

    def is_held(*_: object, **__: object) -> None:
        with pytest.raises(EmbeddedStoreInUseError), embedded_store_lock(url):
            pass

    def comes_first(*_: object, **__: object) -> None:
        is_held()
        ran.assert_not_called()

    ran.side_effect = is_held
    converted.side_effect = comes_first
    started = CliRunner().invoke(cli_main.app, ["serve", *options])
    assert started.exit_code == 0, started.output
    ran.assert_called_once()
    converted.assert_called_once_with(tmp_path / "data", say=info)

    with embedded_store_lock(url):
        refused = CliRunner().invoke(cli_main.app, ["serve", *options])
    assert refused.exit_code == 1
    assert "Another process has the embedded database" in refused.output
    assert "Traceback" not in refused.output
    ran.assert_called_once()
    converted.assert_called_once()


@pytest.mark.parametrize("name", ["why?", "data?versioned=true", "a?b/data"])
def test_a_database_behind_a_question_mark_is_not_replaced_by_an_empty_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, converted: MagicMock, name: str
) -> None:
    """Earlier releases took it as a part of the name. The engine now ends the name there."""
    (tmp_path / name / "clog").mkdir(parents=True)
    before = sorted(tmp_path.rglob("*"))
    ran, waited = MagicMock(), MagicMock()
    monkeypatch.setattr("sibyl.main.run_server", ran)
    monkeypatch.setattr(cli_main.time, "sleep", waited)
    url = f"surrealkv://{tmp_path}/{name}"
    monkeypatch.setattr("sibyl.config.settings.surreal_url", url)

    refused = CliRunner().invoke(cli_main.app, ["serve"])
    with pytest.raises(EmbeddedFilesError, match="question mark"):
        save_something(url)

    assert refused.exit_code == 1
    assert f"can't open the database in {tmp_path / name} any more" in refused.output
    assert "Rename that folder" in refused.output
    waited.assert_called_once()
    ran.assert_not_called()
    converted.assert_not_called()
    assert sorted(tmp_path.rglob("*")) == before


def test_a_refusal_is_one_message_that_can_be_copied(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Whichever command opens the database, there is no traceback, line break or markup."""
    said = f"Download https://example.com/{'a' * 90}/old.whl and put it into /srv/[data]/sibyl."
    monkeypatch.setattr(cli_main, "app", MagicMock(side_effect=EmbeddedFilesError(said)))

    with pytest.raises(SystemExit) as stopped:
        cli_main.main()

    assert stopped.value.code == 1
    assert capsys.readouterr().out == f"✗ {said}\n"


def test_nobody_else_on_the_computer_reads_a_new_database(tmp_path: Path) -> None:
    """The engine would let everybody read a folder that it makes itself."""
    save_something(f"surrealkv://{tmp_path}/data")

    assert (tmp_path / "data" / NEW_FOLDER).stat().st_mode & 0o007 == 0


def test_a_database_behind_a_server_is_not_converted(
    monkeypatch: pytest.MonkeyPatch, converted: MagicMock
) -> None:
    ran = MagicMock()
    monkeypatch.setattr("sibyl.main.run_server", ran)
    monkeypatch.setattr("sibyl.config.settings.surreal_url", "ws://localhost:8000/rpc")

    started = CliRunner().invoke(cli_main.app, ["serve"])

    assert started.exit_code == 0, started.output
    ran.assert_called_once()
    converted.assert_not_called()


@pytest.fixture
def migrated(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """What the commands of a migration call first on the database."""
    called = AsyncMock(return_value=[])
    monkeypatch.setattr("sibyl.core_runtime_ports.install_core_runtime_ports", lambda: None)
    monkeypatch.setattr("sibyl.cli.migrate._org_ids_to_migrate", called)
    return called


def save_something(url: str) -> None:
    async def save() -> None:
        client = SurrealAuthClient(url=url)
        try:
            await client.execute_query("CREATE users CONTENT { uuid: 'ada' };")
        finally:
            await client.close()

    asyncio.run(save())


MIGRATIONS = [
    ["migrate", "scope-backfill"],
    ["migrate", "collapse-epics"],
]


@pytest.mark.parametrize("options", [["--apply"], []], ids=["writes", "counts"])
@pytest.mark.parametrize("command", MIGRATIONS, ids=lambda command: command[1])
def test_a_migration_waits_until_a_server_has_converted_the_files(
    tmp_path: Path,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    migrated: AsyncMock,
    command: list[str],
    options: list[str],
) -> None:
    monkeypatch.setattr("sibyl.config.settings.surreal_url", url)
    folder = tmp_path / "data"
    (folder / "clog").mkdir(parents=True)
    (folder / "clog" / "1.clog").write_bytes(b"rows")

    refused = CliRunner().invoke(cli_main.app, [*command, *options])

    assert refused.exit_code == 1
    assert "Start the server once, and it converts them" in " ".join(refused.output.split())
    assert "Traceback" not in refused.output
    migrated.assert_not_awaited()
    assert [entry.name for entry in folder.iterdir()] == ["clog"]


@pytest.mark.parametrize("database", ["of this version", "an empty folder", "behind a server"])
@pytest.mark.parametrize("command", MIGRATIONS, ids=lambda command: command[1])
def test_a_migration_writes_at_once_where_nothing_is_to_convert(
    tmp_path: Path,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    migrated: AsyncMock,
    command: list[str],
    database: str,
) -> None:
    if database == "behind a server":
        url = "ws://localhost:8000/rpc"
    elif database == "of this version":
        save_something(url)
    else:
        (tmp_path / "data").mkdir()
    monkeypatch.setattr("sibyl.config.settings.surreal_url", url)

    CliRunner().invoke(cli_main.app, [*command, "--apply"])

    migrated.assert_awaited_once()
