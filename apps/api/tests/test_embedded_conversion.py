"""An embedded database moves to the files of the engine in SDK 3.0, once."""

# ruff: noqa: S603, S608

from __future__ import annotations

import asyncio
import errno
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import cbor2
import httpx
import pytest
from surrealdb_embedded import SyncEmbeddedDB
from typer.testing import CliRunner

from sibyl import embedded_conversion as conversion
from sibyl.embedded import embedded_store_lock
from sibyl.embedded_old_engine import Ask, asking, load_engine
from sibyl_core.backends.surreal.dedicated_client import DedicatedSurrealClient
from sibyl_core.backends.surreal.embedded_files import NEW_FOLDER, OLD_FILES, EmbeddedFilesError
from sibyl_core.backends.surreal.url_schemes import ENGINE_OPTIONS, surreal_engine_url

CONVERT = (
    "import sys; from pathlib import Path; from sibyl import embedded_conversion as c;"
    " c.convert_embedded_database(Path(sys.argv[1]), say=print)"
)
cli_main = import_module("sibyl.cli.main")
get_online = httpx.get
ANALYZER = "DEFINE ANALYZER words TOKENIZERS BLANK FILTERS LOWERCASE;"


@pytest.fixture(scope="session")
def wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The wheel with the old engine, from where Sibyl gets it."""
    [name] = [name for name in conversion._WHEELS if conversion._fits(name)]
    place, _ = conversion._WHEELS[name]
    try:
        answer = httpx.get(f"{conversion._PYPI}/{place}/{name}", timeout=60).raise_for_status()
    except httpx.TransportError:
        if os.environ.get("CI"):
            raise
        pytest.skip("the old engine comes from PyPI")
    file = tmp_path_factory.mktemp("wheel") / name
    file.write_bytes(answer.content)
    return file


@pytest.fixture(scope="session")
def old_engine(wheel: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return conversion._old_engine(wheel.parent, tmp_path_factory.mktemp("engine"))


@pytest.fixture
def folder(wheel: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of a database, with the wheel in it and without the internet."""

    def offline(url: str, **_: object) -> None:
        raise httpx.ConnectError(f"no way to {url}")

    monkeypatch.setattr(conversion.httpx, "get", offline)
    place = tmp_path / "data"
    place.mkdir()
    (place / wheel.name).symlink_to(wheel)
    return place


@pytest.fixture
def old(folder: Path, old_engine: Path) -> Callable[..., Any]:
    """Statements for the old engine, on the files that it keeps in the folder."""

    def run(*statements: str, versions: bool = True, **values: object) -> list[Any]:
        scheme = "surrealkv+versioned" if versions else "surrealkv"
        engine = load_engine(str(old_engine)).SyncEmbeddedDB(f"{scheme}://{folder}")
        engine.connect()
        try:
            return [asking(engine)(statement, **values) for statement in statements]
        finally:
            engine.close()

    return run


@contextmanager
def converted(folder: Path) -> Generator[Ask]:
    with SyncEmbeddedDB(f"surrealkv://{folder / NEW_FOLDER}?{ENGINE_OPTIONS}") as engine:
        yield asking(engine)


def convert(folder: Path) -> list[str]:
    said: list[str] = []
    assert conversion.convert_embedded_database(folder, say=said.append)
    return said


def old_files(folder: Path) -> dict[str, str]:
    return {
        str(file.relative_to(folder)): sha256(file.read_bytes()).hexdigest()
        for name in ("clog", "manifest")
        for file in (folder / name).iterdir()
    }


def record(table: str, name: object) -> cbor2.CBORTag:
    return cbor2.CBORTag(8, (table, name))


def test_every_row_is_as_it_was_in_every_organization(
    folder: Path, old: Callable[..., Any]
) -> None:
    fields = (
        "DEFINE TABLE entity TYPE NORMAL SCHEMAFULL; DEFINE FIELD name ON entity TYPE string;"
        " DEFINE FIELD attributes ON entity FLEXIBLE TYPE object DEFAULT {};"
        " DEFINE FIELD vector ON entity TYPE option<array<float>>;"
        " DEFINE FIELD revision ON entity TYPE int DEFAULT 1;"
        " DEFINE TABLE relates_to TYPE RELATION IN entity OUT entity SCHEMAFULL;"
        " DEFINE FIELD weight ON relates_to TYPE float;"
    )
    kinds = (
        "{ none: NONE, null: NULL, time: d'2026-01-02T03:04:05.123456789Z', long: 1w2d3ns,"
        " price: 12.5dec, id: u'0190f5c4-8c5e-7a4c-9d9e-3f1f6f5b7a10', bytes: <bytes>'abc',"
        " to: entity:other, list: [1, 1.0, 'é⟩`'], many: { deep: { deeper: [NULL] } } }"
    )
    rows = (
        f"CREATE entity:first SET name = 'Ada', attributes = {kinds}, vector = [0.5, 0.25f];"
        " CREATE entity:⟨1 with a space⟩ SET name = ''; CREATE entity:7 SET name = 'a number';"
        " CREATE entity:['a', 7] SET name = 'a list'; CREATE entity:gone SET name = 'Gone';"
        " UPDATE entity:7 SET name = 'edited', revision = 2; DELETE entity:gone;"
        " RELATE entity:first->relates_to:link->entity:7 SET weight = 0.5;"
    )
    uses = ["USE NS org_a DB graph;", "USE NS org_b DB graph;"]
    selects = [
        f"{use} SELECT * FROM {table} ORDER BY id;"
        for use in uses
        for table in ("entity", "relates_to")
    ]
    before = old(
        *(f"{use} {fields} {rows}" for use in uses),
        f"{uses[1]} UPDATE entity:first SET name = 'Grace';",
        *selects,
    )[3:]
    files = old_files(folder)

    said = convert(folder)

    with converted(folder) as ask:
        assert [ask(select) for select in selects] == before
    assert [len(rows) for rows in before] == [4, 1, 4, 1]
    assert (before[0][-1]["name"], before[2][-1]["name"]) != ("", "")
    assert "10 rows" in said[-1]
    assert old_files(folder) == files
    assert not list(folder.glob("*.partial*"))
    assert (folder / NEW_FOLDER).stat().st_mode & 0o777 == 0o750


def test_the_definitions_work_as_they_did(folder: Path, old: Callable[..., Any]) -> None:
    use = "USE NS n DB d;"
    old(
        f"{use} {ANALYZER} DEFINE TABLE note SCHEMAFULL; DEFINE TABLE said SCHEMALESS;"
        " DEFINE FIELD text ON note TYPE string ASSERT type::is::string($value);"
        " DEFINE FIELD more ON note FLEXIBLE TYPE option<object> DEFAULT {} PERMISSIONS FULL;"
        " DEFINE FIELD vector ON note TYPE option<array<float>>;"
        " DEFINE INDEX words ON note FIELDS text SEARCH ANALYZER words BM25(1.2, 0.75) HIGHLIGHTS;"
        " DEFINE INDEX near ON note FIELDS vector HNSW DIMENSION 2 DIST COSINE TYPE F32;"
        " DEFINE INDEX one ON note FIELDS text UNIQUE;"
        " DEFINE EVENT tell ON note WHEN $event = 'CREATE' THEN {"
        " CREATE said SET what = type::thing('note', record::id($after.id)) };"
        " CREATE note:1 SET text = 'red apple', more = { a: { b: 1 } }, vector = [1, 0];"
        " CREATE note:2 SET text = 'green pear', vector = [0, 1];"
    )

    convert(folder)

    with converted(folder) as ask:
        one, two = record("note", 1), record("note", 2)
        assert ask(f"{use} SELECT VALUE id FROM note WHERE text @@ 'apple';") == [one]
        assert ask(f"{use} SELECT VALUE id FROM note WHERE vector <|1,20|> [0, 1];") == [two]
        with pytest.raises(RuntimeError, match="already contains"):
            ask(f"{use} CREATE note:3 SET text = 'red apple';")
        with pytest.raises(RuntimeError, match="text"):
            ask(f"{use} CREATE note:4 SET text = 5;")
        assert len(ask(f"{use} SELECT * FROM said;")) == 2
        ask(f"{use} CREATE note:5 SET text = 'plum', more = {{ any: 1 }};")
        assert len(ask(f"{use} SELECT * FROM said;")) == 3
        assert ask(f"{use} INFO FOR DB;")["compatibility"] == 3


def test_text_with_a_nul_character_comes_over(folder: Path, old: Callable[..., Any]) -> None:
    use, text = "USE NS n DB d;", "one\0two"
    old(
        f"{use} CREATE t:1 SET a = $text, b = 1dec, c = [1, {{ d: $text, e: NULL }}], f = {{}}"
        " RETURN NONE; CREATE t:2 SET a = 'plain';",
        text=text,
    )

    convert(folder)

    with converted(folder) as ask:
        [first, second] = ask(f"{use} SELECT * FROM t;")
    assert (first["a"], second["a"]) == (text, "plain")
    assert first["c"] == [1, {"d": text, "e": None}]
    assert (first["b"], first["f"]) == (cbor2.CBORTag(10, "1"), {})


def test_a_link_stays_one_in_a_table_that_does_not_say_so(
    folder: Path, old: Callable[..., Any]
) -> None:
    use = "USE NS n DB d;"
    links = f"{use} SELECT VALUE ->supersedes->raw FROM ONLY raw:new;"
    [_, before] = old(
        f"{use} DEFINE TABLE supersedes TYPE ANY SCHEMALESS; CREATE raw:old; CREATE raw:new;"
        " RELATE raw:new->supersedes:1->raw:old SET uuid = 'u'; CREATE supersedes:2 SET in = 'x';",
        links,
    )

    convert(folder)

    with converted(folder) as ask:
        assert ask(links) == before == [record("raw", "old")]
        ask(f"{use} DELETE supersedes:2;")
        # Sibyl does this to a table from before 1.2. The engine refuses a row that is no link.
        ask(f"{use} ALTER TABLE supersedes TYPE RELATION IN raw OUT raw ENFORCED;")
        assert ask(links) == before


def test_a_unique_index_stays_when_a_row_is_there_twice(
    folder: Path, old: Callable[..., Any]
) -> None:
    """After a power cut the old engine can have a row without its entry in the index."""
    use = "USE NS n DB d;"
    ids = f"{use} SELECT VALUE id FROM entity WITH NOINDEX ORDER BY id;"
    found = f"{use} SELECT VALUE id FROM entity WHERE uuid = 'u';"
    old(
        f"{use} DEFINE TABLE entity; DEFINE INDEX one ON entity FIELDS uuid UNIQUE;"
        " DEFINE INDEX two ON entity FIELDS org, uuid UNIQUE; CREATE entity:other SET uuid = 'o';"
        " CREATE entity:none; CREATE entity:neither;"
    )
    [log] = (folder / "clog").iterdir()
    start = log.stat().st_size
    old(f"{use} CREATE entity:first SET uuid = 'u', org = 'o';")
    whole = log.read_bytes()
    first = record("entity", "first")
    for size in range(len(whole) - 8, start, -8):
        log.write_bytes(whole[:size])
        if (first in old(ids)[0], old(found)[0]) == (True, []):
            break
    else:
        pytest.fail("the engine didn't lose the end of the index")
    old(f"{use} CREATE entity:second SET uuid = 'u', org = 'o';")
    assert len(old(ids)[0]) == 5

    said = convert(folder)

    assert any("there twice: 1, in entity." in line for line in said)
    with converted(folder) as ask:
        names = [name.value[1] for name in ask(ids)]
        assert names == ["neither", "none", "other", "second"]
        assert sorted(ask(f"{use} INFO FOR TABLE entity;")["indexes"]) == ["one", "two"]
        with pytest.raises(RuntimeError, match="already contains"):
            ask(f"{use} CREATE entity:third SET uuid = 'u';")


def test_a_row_that_was_written_twice_at_once_has_the_later_value(
    folder: Path, old: Callable[..., Any]
) -> None:
    use = "USE NS n DB d;"
    old(f"{use} BEGIN; UPSERT t:1 SET a = 1; UPSERT t:1 SET a = 2; COMMIT;")

    convert(folder)

    with converted(folder) as ask:
        assert ask(f"{use} SELECT VALUE a FROM ONLY t:1;") == 2


def _five_saves(folder: Path, old: Callable[..., Any]) -> tuple[Path, list[int]]:
    """The log of a database with five rows, and where the setup and each row begin in it."""
    old("USE NS n DB d; DEFINE TABLE t; DEFINE INDEX one ON t FIELDS a UNIQUE;")
    [log] = (folder / "clog").iterdir()
    first = conversion._KEY_IN_THE_LOG.search(log.read_bytes())
    assert first is not None
    places = [first.start() - conversion._CHECKSUM]
    for number in range(5):
        places.append(log.stat().st_size)
        old(f"USE NS n DB d; CREATE t:{number} SET a = {number};", versions=number % 2 == 0)
    return log, places


@pytest.mark.parametrize("then", [b"", b"\0" * 5000], ids=["nothing", "zeros"])
@pytest.mark.parametrize("written", [12, 40])
def test_a_save_that_was_cut_short_is_no_damage(
    folder: Path, old: Callable[..., Any], written: int, then: bytes
) -> None:
    log, places = _five_saves(folder, old)
    log.write_bytes(log.read_bytes()[: places[-1] + written] + then)
    files = old_files(folder)

    said = convert(folder)

    assert any("in the middle of a save" in line and "Corruption error" in line for line in said)
    assert old_files(folder) == files
    with converted(folder) as ask:
        assert ask("USE NS n DB d; SELECT VALUE a FROM t;") == [0, 1, 2, 3]


@pytest.mark.parametrize("damaged", range(5))
def test_damage_with_later_saves_behind_it_is_no_success(
    folder: Path, old: Callable[..., Any], damaged: int
) -> None:
    """The old engine reads what comes before the damage, and says so where nobody looks."""
    log, places = _five_saves(folder, old)
    whole = bytearray(log.read_bytes())
    whole[places[damaged] : places[damaged] + 40] = b"\xff" * 40
    log.write_bytes(whole)
    files = old_files(folder)

    with pytest.raises(conversion.EmbeddedConversionError) as refused:
        convert(folder)

    lost = re.search(r"/clog/\S+ is damaged\..* at least (\d+) later saves", str(refused.value))
    assert lost is not None, refused.value
    assert int(lost[1]) >= 5 - damaged
    assert re.search(r"It says: Corruption error: .*offset", str(refused.value))
    assert old_files(folder) == files
    assert not (folder / NEW_FOLDER).exists()

    # What it says works.
    old("RETURN 1;")
    convert(folder)
    if damaged:
        with converted(folder) as ask:
            assert ask("USE NS n DB d; SELECT VALUE a FROM t;") == list(range(damaged - 1))


def test_a_database_with_nothing_in_it_comes_over(folder: Path, old: Callable[..., Any]) -> None:
    """The old engine prints that it deletes the log, to where the rows go."""
    old()

    said = convert(folder)

    assert len(said) == 3
    assert said[-1].startswith("Converted 0 rows")


def test_files_without_a_manifest_come_over(folder: Path, old: Callable[..., Any]) -> None:
    """The old engine opens them. How it was opened before is in the manifest."""
    use = "USE NS n DB d;"
    old(
        f"{use} CREATE raw_captures:1 SET uuid = 'e', organization_id = 'o', revision = 2;"
        " CREATE source_states:1 SET source_kind = 'raw_capture', source_id = 'e',"
        " organization_id = 'o', revision = 1;"
    )
    shutil.rmtree(folder / "manifest")

    said = convert(folder)

    assert said[-1].endswith(f"you can delete {folder / 'clog'}.")
    with converted(folder) as ask:
        assert ask(f"{use} SELECT VALUE revision FROM source_states;") == [2]


def test_the_change_feed_goes_on_where_its_reader_was(
    folder: Path, old: Callable[..., Any]
) -> None:
    use, changes = "USE NS n DB d;", "SHOW CHANGES FOR TABLE raw SINCE 0 LIMIT 100;"
    old(
        f"{use} DEFINE TABLE raw SCHEMALESS CHANGEFEED 7d;",
        *(f"{use} CREATE raw:{name} SET a = 1;" for name in ("read", "edited", "deleted")),
    )
    [_, seen] = old(f"{use} RETURN 1;", f"{use} {changes}")
    old(
        # Each organization has a place of its own, and the first one has read less.
        f"{use} FOR $place IN [$at, $at * 2] {{ CREATE content_changefeed_cursors SET"
        " table_name = 'raw', versionstamp = $place };",
        f"{use} UPDATE raw:edited SET a = 2; DELETE raw:deleted; CREATE raw:new SET a = 1;",
        at=seen[-1]["versionstamp"],
    )

    convert(folder)

    with converted(folder) as ask:

        def feed(since: int) -> list[Any]:
            return [
                change["update"]["id"].value[1]
                for some in ask(f"{use} {changes}".replace("SINCE 0", f"SINCE {since}"))
                for change in some["changes"]
                if "update" in change and some["versionstamp"] > since
            ]

        at = seen[-1]["versionstamp"]
        assert sorted(feed(at)) == ["edited", "new"]
        ask(f"{use} CREATE raw:later SET a = 1;")
        assert sorted(feed(at)) == ["edited", "later", "new"]


def test_one_change_in_the_feed_tells_about_few_rows(folder: Path, old: Callable[..., Any]) -> None:
    use = "USE NS n DB d;"
    old(
        f"{use} DEFINE TABLE raw SCHEMALESS CHANGEFEED 7d;",
        f"{use} FOR $number IN 1..=25 {{ CREATE type::thing('raw', $number) }};",
    )

    convert(folder)

    with converted(folder) as ask:
        changes = ask(f"{use} SHOW CHANGES FOR TABLE raw SINCE 0 LIMIT 100;")
    rows = [sum("update" in change for change in some["changes"]) for some in changes]
    assert [count for count in rows if count] == [10, 10, 5]


def test_the_first_start_does_not_build_the_indexes_again(
    folder: Path, old: Callable[..., Any]
) -> None:
    use = "USE NS n DB d;"
    old(
        f"{use} DEFINE TABLE schema_version SCHEMAFULL;"
        " DEFINE FIELD version ON schema_version TYPE int;"
        " CREATE schema_version:graph SET version = 38;"
    )

    convert(folder)

    with converted(folder) as ask:
        [row] = ask(f"{use} SELECT version, index_engine FROM schema_version;")
    assert row == {"version": 38, "index_engine": 4}


@pytest.mark.parametrize("versions", [True, False], ids=["1.10.0", "1.9.0"])
async def test_an_edit_that_was_saved_in_part_is_finished(
    folder: Path, old: Callable[..., Any], versions: bool
) -> None:
    """Only the releases that opened the database without versions left such edits behind.

    It is async because the caller can have a loop that runs.
    """
    use = "USE NS n DB d;"
    old(
        f"{use} CREATE entity:1 SET uuid = 'e', group_id = 'o', revision = 1, name = 'Name',"
        " entity_type = 'task', description = 'new', summary = 'old', content = 'old',"
        " attributes = {};"
        " CREATE source_states:1 SET source_kind = 'graph_entity', source_id = 'e',"
        " organization_id = 'o', revision = 2;",
        versions=versions,
    )
    files = old_files(folder)

    convert(folder)

    # The old engine would write down in them how it opened them.
    assert old_files(folder) == files
    with converted(folder) as ask:
        [row] = ask(f"{use} SELECT content, summary, revision FROM entity;")
    whole = {"content": "new", "summary": "new", "revision": 2}
    assert row == ({"content": "old", "summary": "old", "revision": 1} if versions else whole)


def test_a_database_from_before_a_table_or_a_field_comes_over(
    folder: Path, old: Callable[..., Any]
) -> None:
    """Release 1.4.0 brought the ledger. Every table is missing in one database or another."""
    row = "SET uuid = 'e', group_id = 'o', organization_id = 'o', name = 'Name'"
    ledger = (
        "CREATE source_states:1 SET source_kind = 'graph_entity', source_id = 'e',"
        " organization_id = 'o', revision = 1;"
    )
    databases = {
        "graph": f"CREATE entity:1 {row}, revision = 1;",
        "content": f"CREATE raw_captures:1 {row}, revision = 1;",
        "ledger": ledger,
        "unnumbered": f"CREATE entity:1 {row}; {ledger}",
    }
    old(*(f"USE NS n DB {name}; {rows}" for name, rows in databases.items()), versions=False)

    said = convert(folder)

    assert "Converted 5 rows" in said[-1]
    with converted(folder) as ask:
        assert ask("USE NS n DB unnumbered; SELECT VALUE revision FROM entity;") == [1]


def test_there_is_nothing_to_do_without_old_files_or_a_second_time(
    folder: Path, old: Callable[..., Any], tmp_path: Path
) -> None:
    said: list[str] = []
    assert not conversion.convert_embedded_database(tmp_path, say=said.append)
    old("USE NS n DB d; CREATE t:1;")
    (folder / NEW_FOLDER).mkdir()
    convert(folder)
    # As when the run was killed after the new folder had its name.
    partial = folder / f"{NEW_FOLDER}.partial-1"
    partial.mkdir()

    assert not conversion.convert_embedded_database(folder, say=said.append)
    assert said == []
    assert not partial.exists()
    shutil.rmtree(folder / "clog")
    assert not conversion.convert_embedded_database(folder, say=said.append)


@pytest.mark.parametrize("versions", [True, False], ids=["1.10.0", "1.9.0"])
def test_it_does_not_pass_over_what_an_earlier_release_saved_since(
    folder: Path, old: Callable[..., Any], tmp_path: Path, versions: bool
) -> None:
    use, places = "USE NS n DB d;", [folder / name for name in (*OLD_FILES, NEW_FOLDER)]
    old(f"{use} CREATE t:1;")
    convert(folder)
    old(f"{use} CREATE t:2;", versions=versions)
    before = {file: file.read_bytes() for place in places for file in place.rglob("*.*")}

    for _ in range(2):
        with pytest.raises(EmbeddedFilesError) as refused:
            convert(folder)

    assert re.search(rf"two databases in {folder},", str(refused.value))
    assert re.search(
        rf"saved nothing .* one in {NEW_FOLDER}: move clog and manifest .* move {NEW_FOLDER}",
        str(refused.value),
    )
    assert {file: file.read_bytes() for place in places for file in place.rglob("*.*")} == before

    # What it says works, whichever of the two the person wants.
    (folder / NEW_FOLDER).rename(tmp_path / "aside")
    convert(folder)
    with converted(folder) as ask:
        assert ask(f"{use} SELECT VALUE id FROM t;") == [record("t", 1), record("t", 2)]


@pytest.mark.parametrize("scheme", ["surrealkv", "surrealkv+versioned", "file"])
def test_the_start_of_a_server_converts_before_anybody_opens_the_files(
    folder: Path, old: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, scheme: str
) -> None:
    url = f"{scheme}://{folder}"
    monkeypatch.setattr("sibyl.config.settings.surreal_url", url)
    started, waited = MagicMock(), MagicMock()
    monkeypatch.setattr("sibyl.main.run_server", started)
    monkeypatch.setattr(cli_main.time, "sleep", waited)
    old("USE NS n DB d; CREATE t:1 SET a = 1;")

    async def rows() -> object:
        client = DedicatedSurrealClient(url=url, namespace="n", database="d")
        try:
            return await client.execute_query("SELECT VALUE a FROM t;")
        finally:
            await client.close()

    # Everybody else would find a new and empty database beside the old files.
    with pytest.raises(EmbeddedFilesError, match="Start the server once"):
        asyncio.run(rows())
    assert not (folder / NEW_FOLDER).exists()

    served = CliRunner().invoke(cli_main.app, ["serve"])

    assert served.exit_code == 0, served.output
    assert "Converted 1 rows" in served.output
    assert asyncio.run(rows()) == [1]
    started.assert_called_once()

    old("USE NS n DB d; CREATE t:2 SET a = 2;")
    # Somebody has to choose, and a service would start the server again at once.
    waited.side_effect = lambda _: old("USE NS n DB d; RETURN 1;") and lock_is_free(url)
    refused = CliRunner().invoke(cli_main.app, ["serve"])

    assert refused.exit_code == 1
    assert "There are two databases in" in " ".join(refused.output.split())
    started.assert_called_once()
    waited.assert_called_once_with(300)
    with pytest.raises(EmbeddedFilesError, match="two databases"):
        asyncio.run(rows())


def lock_is_free(url: str) -> None:
    with embedded_store_lock(url):
        pass


def test_the_new_files_are_on_the_disk_before_they_count(
    folder: Path, old: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    old("USE NS n DB d; CREATE t:1;")
    synced: set[int] = set()
    sync, rename = os.fsync, Path.rename

    def note(handle: int) -> None:
        synced.add(os.fstat(handle).st_ino)
        sync(handle)

    def check(place: Path, name: Path) -> Path:
        if name == folder / NEW_FOLDER:
            assert {entry.stat().st_ino for entry in (*place.rglob("*"), place)} <= synced
            synced.clear()
        return rename(place, name)

    monkeypatch.setattr(conversion.os, "fsync", note)
    monkeypatch.setattr(Path, "rename", check)
    convert(folder)

    assert folder.stat().st_ino in synced


def _offline(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    next(folder.glob("*.whl")).unlink()


def _wrong_file(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    file = next(folder.glob("*.whl"))
    file.unlink()
    file.write_bytes(b"<html>Sign in to the network</html>")


def _wrong_download(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    next(folder.glob("*.whl")).unlink()
    request = httpx.Request("GET", "https://example.com")
    answer = httpx.Response(200, content=b"something else", request=request)
    monkeypatch.setattr(conversion.httpx, "get", lambda *_, **__: answer)


def _no_space(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    usage = SimpleNamespace(free=100 * 2**20)
    monkeypatch.setattr(conversion.shutil, "disk_usage", lambda _: usage)


def _full_while_it_copies(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    def full(*_: object) -> None:
        raise shutil.Error([("clog/1", "old/clog/1", f"[Errno {errno.ENOSPC}] No space left")])

    monkeypatch.setattr(conversion.shutil, "copytree", full)


def _full_while_it_writes(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    def full(*_: object) -> None:
        raise RuntimeError("IO error: No space left on device (os error 28)")

    monkeypatch.setattr(conversion, "_take_rows", full)


def _a_proxy_that_httpx_does_not_know(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    next(folder.glob("*.whl")).unlink()
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:1")
    monkeypatch.setattr(conversion.httpx, "get", get_online)


def _another_computer(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    monkeypatch.setattr(conversion, "sys_tags", list)


def _a_broken_engine(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    def broken(folder: Path, work: Path) -> Path:
        (work / "engine.so").write_bytes(b"not a library")
        return work / "engine.so"

    monkeypatch.setattr(conversion, "_old_engine", broken)


def _a_lost_row(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    monkeypatch.setattr(conversion, "_define", lambda ask, table: ask(f"{table.use} DELETE t:1;"))


@pytest.mark.parametrize(
    ("trouble", "told"),
    [
        (_offline, r"could not get it \(ConnectError\).*when this computer is online"),
        (_offline, r"download https://files\.pythonhosted\.org/\S+\.whl .* put it into /"),
        (_wrong_file, r"/data/surrealdb-2\.0\.0-\S+\.whl is not that file.*checksum is wrong"),
        (_wrong_download, r"https://files\.\S+\.whl is not that file.*checksum is wrong"),
        (_no_space, r"needs 2\d\d MB of free space.*there are 100 MB. Make room"),
        (_full_while_it_copies, r"the disk is full\. The next start tries again"),
        (_full_while_it_writes, r"the disk is full\. The next start tries again"),
        (_a_proxy_that_httpx_does_not_know, r"could not get it \(\w+\).*, or download https://"),
        (_another_computer, r"no engine for this computer"),
        (_a_broken_engine, r"the old engine stopped \(1\)\. ImportError"),
        (_a_lost_row, r"1 of 2 rows of t are not the same"),
    ],
)
def test_it_says_what_to_do_and_leaves_the_old_files_alone(
    folder: Path,
    old: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
    trouble: Callable[[pytest.MonkeyPatch, Path], None],
    told: str,
) -> None:
    old("USE NS n DB d; CREATE t:1 SET a = 1; CREATE t:2 SET a = 2;")
    files = old_files(folder)
    wheel = next(folder.glob("*.whl")).resolve()
    with monkeypatch.context() as patch:
        trouble(patch, folder)
        with pytest.raises(conversion.EmbeddedConversionError) as refused:
            convert(folder)

    assert re.search(told, str(refused.value))
    assert re.search(rf"in {folder} is unchanged.*uv tool install sibyld==", str(refused.value))
    assert old_files(folder) == files
    assert {entry.name for entry in folder.iterdir() if entry.is_dir()} == {"clog", "manifest"}

    # It works once the trouble is gone.
    local = folder / wheel.name
    local.unlink(missing_ok=True)
    local.symlink_to(wheel)
    convert(folder)
    with converted(folder) as ask:
        assert len(ask("USE NS n DB d; SELECT * FROM t;")) == 2


@pytest.mark.parametrize("reached", ["old/clog", "new/manifest"])
def test_a_run_that_was_killed_starts_over(
    folder: Path, old: Callable[..., Any], reached: str
) -> None:
    old(
        "USE NS n DB d; FOR $i IN 0..5000 { CREATE t SET i = $i, text = string::repeat('a', 400) };"
    )
    files = old_files(folder)
    run = subprocess.Popen([sys.executable, "-c", CONVERT, str(folder)], stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 60
    while not list(folder.glob(f"{NEW_FOLDER}.partial-*/{reached}")):
        assert run.poll() is None
        assert time.monotonic() < deadline
        time.sleep(0.001)
    run.send_signal(signal.SIGKILL)
    run.wait()
    assert not (folder / NEW_FOLDER).exists()

    convert(folder)

    with converted(folder) as ask:
        [counted] = ask("USE NS n DB d; SELECT count() FROM t GROUP ALL;")
    assert counted["count"] == 5000
    assert old_files(folder) == files


def test_the_old_engine_of_a_killed_run_is_in_nobodys_way(
    folder: Path, old: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """It lives for a moment longer, and makes its files again when they are gone."""
    old("USE NS n DB d; CREATE t:1;")
    (folder / f"{NEW_FOLDER}.partial-1" / "old" / "clog").mkdir(parents=True)
    copytree, remove = shutil.copytree, shutil.rmtree
    removed: list[Path] = []

    def note(place: Path, **how: Any) -> None:
        remove(place, **how)
        removed.append(place)

    def copy(source: Path, target: Path) -> object:
        for place in removed:
            (place / "old" / source.name).mkdir(parents=True, exist_ok=True)
        return copytree(source, target)

    monkeypatch.setattr(conversion.shutil, "rmtree", note)
    monkeypatch.setattr(conversion.shutil, "copytree", copy)
    convert(folder)

    with converted(folder) as ask:
        assert len(ask("USE NS n DB d; SELECT * FROM t;")) == 1


def test_the_engine_knows_the_options_of_its_address(tmp_path: Path) -> None:
    """It ignores one that it doesn't know. So this looks at what they do."""
    store = tmp_path / "store"
    with SyncEmbeddedDB(surreal_engine_url(f"surrealkv://{store}")) as engine:
        for _ in range(48):
            asking(engine)("USE NS n DB d; CREATE t SET text = $text;", text="a" * 1_000_000)
        # More than its buffer holds, so a part is in a table by now. Without the option
        # the buffer has 64 MB or more, depending on the computer.
        deadline = time.monotonic() + 30
        while not (tables := list(store.rglob("*.sst"))) and time.monotonic() < deadline:
            time.sleep(0.05)

    assert tables, "48 MB are saved, and the engine still has all of them in memory"
    assert not list(store.rglob("vlog"))


def test_the_time_is_not_rounded(folder: Path, old: Callable[..., Any]) -> None:
    use, now = "USE NS n DB d;", datetime.now(UTC)
    stamp = cbor2.CBORTag(12, [int(now.timestamp()), 123_456_789])
    old(f"{use} CREATE t:1 SET at = $at;", at=stamp)

    convert(folder)

    with converted(folder) as ask:
        [row] = ask(f"{use} SELECT at FROM t;")
    assert row["at"] == cbor2.CBORTag(12, (int(now.timestamp()), 123_456_789))
