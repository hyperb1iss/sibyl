"""One process at a time on the files of an embedded database."""

from __future__ import annotations

import contextlib
import fcntl
import os
import tomllib
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import structlog
import tomli_w

from sibyl_core.backends.surreal.url_schemes import is_file_backed_surreal_url

log = structlog.get_logger()


class EmbeddedStoreInUseError(RuntimeError):
    """Another process has the files of an embedded database open."""

    def __init__(self, folder: Path) -> None:
        super().__init__(
            f"Another process has the embedded database in {folder} open: a server, or a "
            "migration. Stop it first, or wait until it is done."
        )


def default_embedded_data_dir() -> Path:
    return Path.home() / ".sibyl" / "data" / "surreal"


def default_embedded_lock_path() -> Path:
    return Path.home() / ".sibyl" / "run" / "embedded-surreal.lock"


@contextlib.contextmanager
def embedded_store_lock(url: str) -> Generator[Path | None]:
    """Hold the folder of an embedded database, and give it, while its files are open.

    The engine inside each process misses what another one writes, and its own
    writes fail from then on until it is started again. So a server and a
    migration both take this first. A database behind a server needs no lock.
    """
    if not is_file_backed_surreal_url(url):
        yield None
        return
    folder = Path(url.partition("://")[2].partition("?")[0]).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    # The folder itself is locked, so that there is no file to clean up and
    # everybody who can open the database finds the same lock.
    held = os.open(folder, os.O_RDONLY)
    try:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise EmbeddedStoreInUseError(folder) from None
        except OSError as exc:
            # Some network file systems lock files only.
            log.warning("embedded_folder_cannot_be_locked", folder=str(folder), error=str(exc))
        with _lock_in_the_home_folder(folder):
            yield folder
    finally:
        os.close(held)


@contextlib.contextmanager
def _lock_in_the_home_folder(folder: Path) -> Generator[None]:
    """Hold the one lock that older servers know, which also tells `sibyl doctor` who runs.

    It says which folder its holder has open. When that is another one, both run.
    Without a home folder to write to, the lock on the database's own folder has
    to do.
    """
    try:
        lock_path = default_embedded_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = lock_path.open("a+", encoding="utf-8")
    except (OSError, RuntimeError) as exc:
        log.warning("embedded_home_lock_unavailable", error=str(exc))
        yield
        return
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if _folder_of(lock_path) in {None, folder.resolve()}:
                raise EmbeddedStoreInUseError(folder) from None
            yield
            return
        lock.truncate(0)
        holder = {"pid": os.getpid(), "data_dir": str(folder.resolve())}
        lock.write(tomli_w.dumps({**holder, "acquired_at": datetime.now(UTC).isoformat()}))
        lock.flush()
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                lock_path.unlink()


def _folder_of(lock_path: Path) -> Path | None:
    try:
        return Path(tomllib.loads(lock_path.read_text())["data_dir"]).resolve()
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError):
        return None
