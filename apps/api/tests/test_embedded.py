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
from sibyl_core.backends.surreal import SurrealAuthClient, dedicated_client
from sibyl_core.backends.surreal.embedded_indexes import (
    rebuild_command,
    repair_embedded_database,
)
from sibyl_core.backends.surreal.url_schemes import normalize_surreal_url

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
def repaired(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    repair = MagicMock()
    monkeypatch.setattr(
        "sibyl_core.backends.surreal.embedded_indexes.repair_embedded_database", repair
    )
    return repair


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
    repaired: MagicMock,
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
    repaired.side_effect = comes_first
    started = CliRunner().invoke(cli_main.app, ["serve", *options])
    assert started.exit_code == 0, started.output
    ran.assert_called_once()
    # A large database is for `sibyld db rebuild-search`, so the limit stays.
    repaired.assert_called_once_with(url, tmp_path / "data", say=info)

    with embedded_store_lock(url):
        refused = CliRunner().invoke(cli_main.app, ["serve", *options])
    assert refused.exit_code == 1
    assert "Another process has the embedded database" in refused.output
    assert "Traceback" not in refused.output
    ran.assert_called_once()
    repaired.assert_called_once()


def test_a_database_behind_a_server_is_not_repaired(
    monkeypatch: pytest.MonkeyPatch, repaired: MagicMock
) -> None:
    ran = MagicMock()
    monkeypatch.setattr("sibyl.main.run_server", ran)
    monkeypatch.setattr("sibyl.config.settings.surreal_url", "ws://localhost:8000/rpc")

    started = CliRunner().invoke(cli_main.app, ["serve"])

    assert started.exit_code == 0, started.output
    ran.assert_called_once()
    repaired.assert_not_called()


@pytest.mark.parametrize(
    ("outcome", "code", "said"),
    [
        ("done", 0, ""),
        ("nothing", 0, "Nothing to rebuild. The search indexes in"),
        ("failed", 1, "Run this again to do the rest"),
    ],
)
def test_rebuild_search_repairs_a_database_of_any_size(
    tmp_path: Path,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    repaired: MagicMock,
    outcome: str,
    code: int,
    said: str,
) -> None:
    monkeypatch.setattr("sibyl.config.settings.surreal_url", url)
    repaired.return_value = outcome

    with embedded_store_lock(url):
        refused = CliRunner().invoke(cli_main.app, ["db", "rebuild-search"])
    assert refused.exit_code == 1
    assert "Another process has the embedded database" in refused.output
    repaired.assert_not_called()

    result = CliRunner().invoke(cli_main.app, ["db", "rebuild-search"])
    assert result.exit_code == code, result.output
    assert said in result.output
    repaired.assert_called_once_with(url, tmp_path / "data", say=info, up_to=None)


@pytest.mark.parametrize(
    ("address", "code", "said"),
    [
        ("ws://localhost:8000/rpc", 0, "Nothing to rebuild"),
        ("memory://", 1, "/.sibyl/data/surreal"),
    ],
)
def test_rebuild_search_without_an_embedded_database(
    monkeypatch: pytest.MonkeyPatch, repaired: MagicMock, address: str, code: int, said: str
) -> None:
    """`sibyl serve` keeps its database where no other command looks unless it is told."""
    monkeypatch.setattr("sibyl.config.settings.surreal_url", address)

    result = CliRunner().invoke(cli_main.app, ["db", "rebuild-search"])

    assert result.exit_code == code, result.output
    assert said in result.output
    repaired.assert_not_called()


@pytest.fixture
def migrated(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """What the commands of a migration call first on the database."""
    called = AsyncMock(return_value=[])
    monkeypatch.setattr("sibyl.core_runtime_ports.install_core_runtime_ports", lambda: None)
    monkeypatch.setattr("sibyl.cli.migrate._org_ids_to_migrate", called)
    monkeypatch.setattr("sibyl.cli.db._update_revised_entries", called)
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
    ["db", "backfill-revised-entries"],
]


@pytest.mark.parametrize("command", MIGRATIONS, ids=lambda command: command[1])
def test_a_migration_writes_only_after_the_repair_of_an_earlier_versions_database(
    tmp_path: Path,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    migrated: AsyncMock,
    command: list[str],
) -> None:
    monkeypatch.setattr("sibyl.config.settings.surreal_url", url)
    with monkeypatch.context() as earlier:
        earlier.setattr(dedicated_client, "surreal_engine_url", normalize_surreal_url)
        save_something(url)
    folder = tmp_path / "data"
    files = {file: file.read_bytes() for file in folder.rglob("*") if file.is_file()}

    refused = CliRunner().invoke(cli_main.app, [*command, "--apply"])

    assert refused.exit_code == 1
    assert f"\n  {rebuild_command(folder)}\n" in refused.output
    assert "Traceback" not in refused.output
    migrated.assert_not_awaited()
    assert {file: file.read_bytes() for file in folder.rglob("*") if file.is_file()} == files

    counted = CliRunner().invoke(cli_main.app, command)
    assert rebuild_command(folder) not in counted.output
    migrated.assert_awaited_once()

    assert repair_embedded_database(url, folder, say=info, up_to=None) == "done"
    CliRunner().invoke(cli_main.app, [*command, "--apply"])
    assert migrated.await_count == 2


@pytest.mark.parametrize("database", ["of this version", "an empty folder", "behind a server"])
@pytest.mark.parametrize("command", MIGRATIONS, ids=lambda command: command[1])
def test_a_migration_writes_at_once_where_no_repair_is_due(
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
