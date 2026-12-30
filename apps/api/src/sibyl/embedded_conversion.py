"""Move an embedded database to the files of the engine in SDK 3.0, once.

Up to Sibyl 1.10 the engine of SDK 2.0 wrote them. The new engine refuses to open those
files, and leaves them as they are. So the old engine reads them, in a process of its own
(`sibyl.embedded_old_engine`), and the new one writes a new folder beside them:

1. The old engine is one file in a wheel on PyPI. It comes from there, or from the same
   wheel in the folder of the database.
2. It gets a copy of the old files, because it changes files that it only reads. When a
   unique index has let the same row in twice, it answers with the one that a look-up finds.
3. The new engine takes the rows into tables without fields, so that nothing changes or
   refuses one. Then come the old definitions in today's spelling, and the indexes.
4. Every row is compared.
5. The new folder gets its name. Until then a run that was stopped starts over, in a folder
   of its own: the old engine of the stopped one can still be at work for a moment.

The old files stay, so an earlier release still runs with them. When one has saved
something there since, `is_to_convert` refuses to choose between the two.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import IO, Any, NamedTuple
from zipfile import ZipFile

import cbor2
import httpx
from packaging.tags import sys_tags
from packaging.utils import parse_wheel_filename

from sibyl import embedded_old_engine
from sibyl.embedded_old_engine import Ask, asking
from sibyl_core.backends.surreal.embedded_files import (
    NEW_FOLDER,
    OLD_FILES,
    EmbeddedFilesError,
    is_to_convert,
    note_conversion,
)
from sibyl_core.backends.surreal.half_saved_edits import (
    bring_rows_and_ledgers_together,
    rows_are_half_saved,
)
from sibyl_core.backends.surreal.index_engine import INDEX_ENGINE, INDEX_ENGINE_FIELD
from sibyl_core.backends.surreal.schema_version import (
    SCHEMA_COMPATIBILITY_LEVEL,
    SCHEMA_VERSION_TABLE,
)
from sibyl_core.backends.surreal.url_schemes import ENGINE_OPTIONS

_LAST_RELEASE_WITH_THE_OLD_ENGINE = "1.10.0"
_ROWS_AT_ONCE = 50
_RECORD_ID = 8
# What the new files and the engine's log need beside the copy of the old ones.
_SPACE_BESIDE_THE_COPY = 200 * 2**20

_ENGINE_IN_THE_WHEEL = "surrealdb/_surrealdb_ext.abi3.so"
_PYPI = "https://files.pythonhosted.org/packages"
# Where each wheel is, and its SHA-256: https://pypi.org/project/surrealdb/2.0.0/#files
_WHEELS = {
    "surrealdb-2.0.0-cp39-abi3-macosx_10_12_x86_64.whl": (
        "86/47/85b04ef0224cb1538d8b0154a16c222e1e4174016ad3c7833e4b00cc6382",
        "5ade2dfd53fedd7c7ddb3b102d6223ccefa30ad8a1df1cde261ce8004e97aa2f",
    ),
    "surrealdb-2.0.0-cp39-abi3-macosx_11_0_arm64.whl": (
        "d3/8c/137e6d3e1ff0b2990dcf56c80920e2d64855ffdd16fe8195fa6c5c4adcf9",
        "8b0b24ea230a53ea6c67c51c8e45332d9383b4b8f42246b64c034a2b26d0cc2a",
    ),
    "surrealdb-2.0.0-cp39-abi3-manylinux_2_17_aarch64.manylinux2014_aarch64.whl": (
        "18/1d/d05be5d682b10ac8b2af74f93b374c43109585b7e6be3d9d2b4790960f20",
        "e3a4e9c35964af1dc6ce01fe2aa553d6c3fcd0a8bd02c05e38fc88433395ba74",
    ),
    "surrealdb-2.0.0-cp39-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl": (
        "4c/55/463e429e85e41c0941b3daa878b6005f76fcabaab9a09beab02d2852c4b3",
        "1e0d61545611cf86f13825932315e65c79a9f1bfb1c0fe3b40b0e48562b8673c",
    ),
    "surrealdb-2.0.0-cp39-abi3-musllinux_1_2_aarch64.whl": (
        "20/2e/1d02a9c1d6cbeea1dae079320c7baaf89c0d465b204eaeb5fe8a543ee53a",
        "d5dd4df823b407f58077a9dddc4f4bff938e365d091df56d2fe4108e980f8b87",
    ),
    "surrealdb-2.0.0-cp39-abi3-musllinux_1_2_x86_64.whl": (
        "1d/a4/d1259c9437e12bbe8e54416f610b9a4300791e655d8784e51c087394cce8",
        "e7163637c813e2e6daec7660c4d83462509c1c77ecb4086bdb3766af6fdfb571",
    ),
}

_WORK_FOLDER = f"{NEW_FOLDER}.partial-"

# How Python and the engine say that there is no space left, or that a quota is used up.
_DISK_IS_FULL = re.compile(r"No space left|quota exceeded|os error (?:28|69|122)\b", re.IGNORECASE)

# Each key in the log of the old engine comes after a checksum with the version of the format, the
# number of its transaction, the time, and how long what follows is. It begins with a slash.
_KEY_IN_THE_LOG = re.compile(rb"\x00\x01(\x00{4}.{4})[\x17-\x1a].{7}\x00.{5}/", re.DOTALL)
_CHECKSUM = 4


class EmbeddedConversionError(EmbeddedFilesError):
    """The database stays as it is for now."""

    def __init__(self, folder: Path, why: str) -> None:
        super().__init__(
            f"{why}\n\nYour database in {folder} is unchanged. To go on with it until then, "
            "install the last release that reads it: "
            f"uv tool install sibyld=={_LAST_RELEASE_WITH_THE_OLD_ENGINE}"
        )


class _Table(NamedTuple):
    use: str
    name: str
    about: dict[str, Any]
    rows: list[bytes]


def convert_embedded_database(folder: Path, *, say: Callable[[str], None]) -> bool:
    """Convert the database in a folder if that is still to do, and say whether it was.

    The caller holds the lock of the database. The new files are in `NEW_FOLDER`.
    """
    # A run that was stopped leaves its folder behind.
    for left in folder.glob(f"{_WORK_FOLDER}*"):
        shutil.rmtree(left, ignore_errors=True)
    if not is_to_convert(folder):
        return False
    started = time.monotonic()
    size = _size(folder)
    say(
        f"Converting your database to a new format, once. It has {_megabytes(size)}. That takes "
        "less than a minute for a few thousand entries. Sibyl answers when it is done."
    )
    work = None
    try:
        _check_space(folder, size)
        work = Path(tempfile.mkdtemp(prefix=_WORK_FOLDER, dir=folder))
        engine = _old_engine(folder, work)
        # The old engine does without the manifest, but then nothing says how it was opened.
        there = [name for name in OLD_FILES if (folder / name).is_dir()]
        for name in there:
            shutil.copytree(folder / name, work / "old" / name)
        half_saved = "manifest" not in there or rows_are_half_saved(folder)
        with _reading(engine, work) as source:
            rows = _build(source, work / "new", half_saved=half_saved, say=say)
        _check_what_was_cut_off(folder, work, say=say)
        note_conversion(folder, work / "new")
        _put_in_place(work / "new", folder / NEW_FOLDER)
    except EmbeddedConversionError:
        raise
    except Exception as exc:
        full = _DISK_IS_FULL.search(str(exc))
        why = "the disk is full" if full else f"{type(exc).__name__}: {str(exc)[:300]}"
        raise EmbeddedConversionError(
            folder, f"Sibyl could not convert your database: {why}. The next start tries again."
        ) from exc
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
    old = " and ".join(str(folder / name) for name in there)
    say(
        f"Converted {rows:,} rows in {time.monotonic() - started:,.0f} seconds. The old files are "
        f"still there. When everything works, you can delete {old}."
    )
    return True


def _size(folder: Path) -> int:
    return sum(
        file.stat().st_size
        for name in OLD_FILES
        for file in (folder / name).rglob("*")
        if file.is_file()
    )


def _megabytes(size: int) -> str:
    return f"{max(1, round(size / 2**20)):,} MB"


def _check_space(folder: Path, size: int) -> None:
    needed = size + size // 10 + _SPACE_BESIDE_THE_COPY
    free = shutil.disk_usage(folder).free
    if free < needed:
        raise EmbeddedConversionError(
            folder,
            f"Sibyl needs {_megabytes(needed)} of free space in {folder} to convert your database, "
            f"and there are {_megabytes(free)}. Make room and start Sibyl again.",
        )


def _fits(wheel: str) -> bool:
    return not parse_wheel_filename(wheel)[3].isdisjoint(sys_tags())


def _old_engine(folder: Path, work: Path) -> Path:
    """The file of the old engine, from its wheel in the folder of the database or on PyPI."""
    name = next(filter(_fits, _WHEELS), None)
    if name is None:
        raise EmbeddedConversionError(
            folder,
            "There is no engine for this computer that reads your database. Convert it on the "
            "kind of computer that it comes from.",
        )
    place, digest = _WHEELS[name]
    address = f"{_PYPI}/{place}/{name}"
    by_hand = f"download {address} on another computer and put it into {folder}"
    local = folder / name
    if local.is_file():
        wheel, origin = local.read_bytes(), str(local)
    else:
        try:
            wheel, origin = httpx.get(address, timeout=60).raise_for_status().content, address
        except Exception as exc:  # A proxy that isn't set up right raises more than httpx's own.
            raise EmbeddedConversionError(
                folder,
                "Sibyl needs one file from the internet to convert your database, and could not "
                f"get it ({type(exc).__name__}). Start Sibyl again when this computer is online, "
                f"or {by_hand}.",
            ) from exc
    if sha256(wheel).hexdigest() != digest:
        raise EmbeddedConversionError(
            folder,
            f"Sibyl needs one file to convert your database, and {origin} is not that file: its "
            f"checksum is wrong. To replace it, {by_hand}. Then start Sibyl again.",
        )
    engine = work / "engine.so"
    with ZipFile(BytesIO(wheel)) as archive:
        engine.write_bytes(archive.read(_ENGINE_IN_THE_WHEEL))
    return engine


@contextmanager
def _reading(engine: Path, work: Path) -> Generator[IO[bytes]]:
    """What the old engine writes about the copy, while its process runs."""
    with (work / "errors").open("w+b") as errors:
        reader = subprocess.Popen(  # noqa: S603
            [sys.executable, "-I", embedded_old_engine.__file__, str(engine), str(work / "old")],
            stdout=subprocess.PIPE,
            stderr=errors,
        )
        assert reader.stdout is not None
        try:
            yield reader.stdout
        except cbor2.CBORDecodeError as exc:
            reader.wait()
            errors.seek(0)
            last = errors.read().decode(errors="replace").strip().rpartition("\n")[2]
            raise RuntimeError(f"the old engine stopped ({reader.returncode}). {last}") from exc
        finally:
            reader.kill()
            reader.wait()


def _check_what_was_cut_off(folder: Path, work: Path, *, say: Callable[[str], None]) -> None:
    """Refuse files with damage that has later saves behind it.

    The old engine cuts its log off where it can't read on, and answers with what comes before.
    After a power cut that is in the last save, which was never finished.
    """
    lines = (work / "errors").read_text(errors="replace").splitlines()
    said = next((line for line in lines if line.startswith("Corruption error")), None)
    for log in (folder / "clog").iterdir():
        copy = work / "old" / "clog" / log.name
        kept = copy.stat().st_size if copy.exists() else 0
        if kept >= log.stat().st_size:
            continue
        with log.open("rb") as file:
            file.seek(kept)
            rest = file.read()
        cut_short = _KEY_IN_THE_LOG.match(rest, _CHECKSUM)
        later = set(_KEY_IN_THE_LOG.findall(rest)) - {cut_short and cut_short[1]}
        if later:
            raise EmbeddedConversionError(
                folder,
                f"{log} is damaged. The old engine reads only what was saved before the damage, and "
                f"at least {len(later):,} later saves would be lost. It says: {said}\n\n"
                "If you have a backup of the folder, put it back and start Sibyl again. To go on "
                "with what is left, make a copy of the folder first. Then start the earlier "
                "release once, which cuts the file off at the damage, and after it this one.",
            )
        if said:
            say(
                "The old files end in the middle of a save, as after a power cut. What is missing "
                f"there is missing in the new ones too. The old engine says: {said}"
            )


def _build(source: IO[bytes], store: Path, *, half_saved: bool, say: Callable[[str], None]) -> int:
    from surrealdb_embedded import SyncEmbeddedDB

    address = f"surrealkv://{store}?{ENGINE_OPTIONS}"
    # These files count once they have their name, so they are synced once before that and
    # not after each of a few thousand transactions.
    with SyncEmbeddedDB(f"{address}&sync=never") as engine:
        ask = asking(engine)
        tables = _take_rows(source, ask)
        rows = sum(len(table.rows) for table in tables)
        if twice := [table for table in tables if table.about["twice"]]:
            say(
                f"Rows that were there twice: {sum(table.about['twice'] for table in twice):,}, in "
                f"{', '.join(sorted({table.name for table in twice}))}. The new files have the one "
                "that Sibyl found when it looked for them. The old files still have both."
            )
        say(f"All {rows:,} rows are in the new files. Now come the search indexes.")
        for table in tables:
            _define(ask, table)
    # Opened again, so that the rows come from the files.
    with SyncEmbeddedDB(address) as engine:
        ask = asking(engine)
        for table in tables:
            _compare(ask, table)
        if half_saved:
            for use in dict.fromkeys(table.use for table in tables):
                _finish_rows(ask, use, say)
        for table in tables:
            if table.name == SCHEMA_VERSION_TABLE:
                # Otherwise the first start builds every index again.
                ask(
                    f"{table.use} DEFINE FIELD IF NOT EXISTS {INDEX_ENGINE_FIELD} ON"  # noqa: S608
                    f" {SCHEMA_VERSION_TABLE} TYPE option<int>;"
                    f" UPDATE {SCHEMA_VERSION_TABLE} SET {INDEX_ENGINE_FIELD} = {INDEX_ENGINE};"
                )
    return rows


def _take_rows(source: IO[bytes], ask: Ask) -> list[_Table]:
    tables: list[_Table] = []
    use = ""
    while "end" not in (head := cbor2.load(source)):
        if "namespace" in head:
            namespace, database = head["namespace"], head["database"]
            use = f"USE NS `{namespace}` DB `{database}`;"
            ask(
                f"DEFINE NAMESPACE IF NOT EXISTS `{namespace}`; USE NS `{namespace}`;"
                f" DEFINE DATABASE IF NOT EXISTS `{database}`; {use}"
                f" ALTER DATABASE COMPATIBILITY {SCHEMA_COMPATIBILITY_LEVEL};"
            )
            for definition in head["define"]:
                ask(f"{use} {_today(definition)};")
            continue
        table = _Table(use, head["table"], head, [])
        feed = re.search(r"CHANGEFEED \S+(?: INCLUDE ORIGINAL)?", head["define"])
        bare = f"`{table.name}` TYPE ANY SCHEMALESS"
        ask(f"{use} DEFINE TABLE {bare};")
        left = head["rows"]
        while left:
            if feed and left == head["unread"]:
                # These rows come last. The feed tells whoever reads it about them.
                ask(f"{use} DEFINE TABLE OVERWRITE {bare} {feed[0]};")
            rows = cbor2.load(source)
            for kind, some in (
                ("RELATION", [row for row in rows if _is_edge(row)]),
                ("", [row for row in rows if not _is_edge(row)]),
            ):
                if some:
                    ask(f"{use} INSERT {kind} INTO `{table.name}` $rows RETURN NONE;", rows=some)
            table.rows.extend(map(_seal, rows))
            left -= len(rows)
        tables.append(table)
    if head["end"] != sum(len(table.rows) for table in tables):
        raise RuntimeError("rows are missing in what the old engine wrote")
    return tables


def _is_edge(row: dict[str, Any]) -> bool:
    """Whether a row links two others. The table of an old one needn't say that it is for links."""
    ends = (row.get("in"), row.get("out"))
    return all(isinstance(end, cbor2.CBORTag) and end.tag == _RECORD_ID for end in ends)


def _define(ask: Ask, table: _Table) -> None:
    """The definitions of a table, now that its rows are there."""
    definitions = [
        _today(table.about["define"]).replace("DEFINE TABLE", "DEFINE TABLE OVERWRITE", 1),
        *(
            _today(field).replace("DEFINE FIELD", "DEFINE FIELD OVERWRITE", 1)
            for field in table.about["fields"]
        ),
        *map(_today, table.about["events"]),
    ]
    ask(f"{table.use} {'; '.join(definitions)};")
    for definition in table.about["indexes"].values():
        ask(f"{table.use} {_today(definition)};")


def _compare(ask: Ask, table: _Table) -> None:
    ids = ask(f"{table.use} SELECT VALUE id FROM `{table.name}` WITH NOINDEX;")  # noqa: S608
    now: list[bytes] = []
    for start in range(0, len(ids), _ROWS_AT_ONCE):
        some = ids[start : start + _ROWS_AT_ONCE]
        now.extend(map(_seal, ask(f"{table.use} SELECT * FROM $ids;", ids=some)))  # noqa: S608
    if sorted(now) != sorted(table.rows):
        different = len(set(table.rows) - set(now))
        raise RuntimeError(
            f"{different} of {len(table.rows)} rows of {table.name} are not the same"
        )


def _seal(row: object) -> bytes:
    return sha256(cbor2.dumps(row, canonical=True)).digest()


def _finish_rows(ask: Ask, use: str, say: Callable[[str], None]) -> None:
    """Finish the edits that Sibyl 1.9.0 and earlier saved only in part."""

    async def read(statement: str, /, **values: object) -> object:
        return ask(f"{use} {statement}", **values)

    # In a thread of its own, because the caller can have a loop that runs.
    with ThreadPoolExecutor(1) as thread:
        thread.submit(asyncio.run, bring_rows_and_ledgers_together(read, say)).result()


def _today(definition: str) -> str:
    """A definition of the old engine as the new one spells it."""
    definition = re.sub(
        r"SEARCH ANALYZER (\S+) (BM25(?:\([^)]*\))?)(?: [A-Z_]+_(?:ORDER|CACHE) \d+)*",
        r"FULLTEXT ANALYZER \1 \2",
        definition,
    )
    definition = re.sub(
        r"\bFLEXIBLE TYPE (.+?)(?= (?:DEFAULT|READONLY|VALUE|ASSERT|PERMISSIONS|COMMENT)\b|$)",
        r"TYPE \1 FLEXIBLE",
        definition,
    )
    definition = re.sub(r"\b(type|string)::is::", r"\1::is_", definition)
    return definition.replace("type::thing(", "type::record(")


def _put_in_place(new: Path, name: Path) -> None:
    """Rename the new folder, once its files would survive a power cut."""
    # Like the old folders. The new engine lets everybody on the computer read its own.
    new.chmod(0o750)
    for place in (*new.rglob("*"), new):
        _sync(place)
    new.rename(name)
    _sync(name.parent)


def _sync(place: Path) -> None:
    handle = os.open(place, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)
