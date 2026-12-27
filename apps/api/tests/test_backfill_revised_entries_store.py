"""`sibyld db backfill-revised-entries` brings the entries of revised memories up to date.

It runs here over what an earlier version left behind: a memory with its new
text, and an entry with the old one that nobody is shown.
"""

from __future__ import annotations

import json
import signal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from sibyl import embedded
from sibyl.cli import db as db_cli, migrate as migrate_cli
from sibyl.coordination import broker as queue
from sibyl.core_runtime_ports import ApiQueuePort
from sibyl_core.migrate import revised_entries as backfill
from sibyl_core.projection.memory import project_memory_entity
from sibyl_core.services import memory_lineage, revised_entries
from sibyl_core.services.graph_embedding_sweep import sweep_graph_embeddings
from tests.test_corrected_memory_store import (
    assert_found,
    edited,
    episode,
    private_entry,
    private_text,
    revised,
    rows_with,
    saved,
    shared,
)
from tests.test_edited_entity_embeddings import offline_provider
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import (
    correct,
    read as read,  # noqa: PLC0414
    ways as ways,  # noqa: PLC0414
)

LONG = "\n\n".join(f"Paragraph {n}. " + "We deploy on Fridays. " * 40 for n in range(12))


@pytest.fixture
def earlier(ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The world, with a way to revise a memory as an earlier version did."""
    monkeypatch.setattr("sibyl.core_runtime_ports.install_core_runtime_ports", lambda: None)
    monkeypatch.setattr("sibyl.services.settings.load_api_keys_from_db", AsyncMock(return_value=[]))

    async def revise(capture: str, text: str = "It is {word} now.", by: str = "ada") -> str:
        with monkeypatch.context() as older:
            older.setattr(memory_lineage, "follow_revised_text", AsyncMock(return_value=[]))
            return await revised(ways.member(by), capture, text)

    ways.revise = revise
    return ways


async def run(app: SimpleNamespace, capsys: pytest.CaptureFixture[str], **options: Any) -> Any:
    """Run the command, and return whether it finished and what it printed on one line."""
    capsys.readouterr()
    finished = await db_cli._update_revised_entries(app.id, **options)
    return finished, " ".join(capsys.readouterr().out.split())


async def everything(app: SimpleNamespace) -> str:
    tables = [
        await app.graph.client.execute_query("SELECT * FROM entity ORDER BY uuid;"),
        await app.graph.client.execute_query("SELECT * FROM relates_to ORDER BY uuid;"),
        await app.content.execute_query("SELECT * FROM raw_captures ORDER BY uuid;"),
    ]
    return json.dumps(tables, default=str, sort_keys=True)


async def test_it_counts_first_then_writes_and_then_finds_nothing_to_do(
    earlier: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    ada = earlier.member("ada")
    entry, capture, old = await saved(earlier, "ada")
    new = await earlier.revise(capture, by="grace")
    hers = f"heliotrope{uuid4().hex[:8]}"
    note = await private_text(ada, f"The code is {hers}.")
    noted = await private_entry(ada, note, f"The code is {hers}.")
    newer = await earlier.revise(note)
    promised = await private_text(ada, "The code is tamarind.")
    assert (await shared(ada, promised))["applied"]
    await earlier.revise(promised)
    await assert_found(earlier, entry, new=new, old=old, by=())
    before = await everything(earlier)

    finished, told = await run(earlier, capsys, dry_run=True)

    assert finished
    assert "private: revised memories 2, entries to update 1, hidden copies 1" in told
    assert "project: revised memories 1, entries to update 1 " in told
    assert "publishes the new text to the readers that you name" in told
    assert not any(word in told for word in (new, newer, old, hers, "tamarind"))
    assert await everything(earlier) == before

    finished, told = await run(earlier, capsys, dry_run=False)

    assert finished
    assert "Updated entries: 2." in told
    await assert_found(earlier, entry, new=new, old=old)
    await assert_found(earlier, noted, new=newer, old=hers, by=("ada",))
    assert await rows_with(earlier, "tamarind"), "the shared copy is left as it is"
    after = await everything(earlier)

    finished, told = await run(earlier, capsys, dry_run=False)

    assert finished
    assert "Updated entries: 0. Made missing passages for entries: 0" in told
    assert await everything(earlier) == after


@pytest.mark.parametrize("editor", ["ada", "grace"])
async def test_it_counts_edited_entries_and_leaves_them_as_they_are(
    earlier: SimpleNamespace, capsys: pytest.CaptureFixture[str], editor: str
) -> None:
    entry, capture, _ = await saved(earlier, "ada")
    words = await edited(earlier.member(editor), entry)
    new = await earlier.revise(capture)
    before = await everything(earlier)

    for dry_run in (True, False):
        finished, told = await run(earlier, capsys, dry_run=dry_run)

        assert finished
        assert "project: revised memories 1, entries that stay as they are 1 " in told
        assert ("Would update entries: 0." if dry_run else "Updated entries: 0.") in told
        assert "share the memory with its own scope and key" in told
        assert "--scope project --scope-key <project-id> --apply`" in told
        assert words not in told
        assert await everything(earlier) == before
    await assert_found(earlier, entry, new=new, old=words, by=())


async def test_a_memory_that_was_taken_away_stays_away(
    earlier: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    ada = earlier.member("ada")
    entry, capture, old = await saved(earlier, "ada", content=f"{LONG}\n\nThe code is tamarind.")
    new = await earlier.revise(capture, f"{LONG}\n\nIt is {{word}} now.")
    await correct(ada, capture, "hide")

    assert (await run(earlier, capsys, dry_run=False))[0]

    await assert_found(earlier, entry, new=new, old=old, by=())
    after = await everything(earlier)
    assert (await run(earlier, capsys, dry_run=False))[0]
    assert await everything(earlier) == after


async def test_a_run_that_is_stopped_finishes_its_memory_and_leaves_the_rest(
    earlier: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = {}
    for _ in range(3):
        entry, capture, old = await saved(earlier, "ada", content=f"{LONG}\n\nIt is tamarind.")
        entries[entry] = (await earlier.revise(capture, f"{LONG}\n\nIt is {{word}} now."), old)
    rebuild = backfill.rebuild_revised_entry_here

    async def interrupted(*arguments: Any) -> bool:
        signal.raise_signal(signal.SIGINT)
        return await rebuild(*arguments)

    with monkeypatch.context() as during:
        during.setattr(backfill, "rebuild_revised_entry_here", interrupted)
        finished, told = await run(earlier, capsys, dry_run=False)

    assert not finished
    assert "Updated entries: 1." in told
    assert "memories not reached: 2" in told
    assert "Run it again to do the rest" in told
    done = [entry for entry, (new, _) in entries.items() if await rows_with(earlier, new)]
    assert len(done) == 1
    assert await rows_with(earlier, entries[done[0]][0]) == {"decision", "passage"}

    finished, told = await run(earlier, capsys, dry_run=False)

    assert finished
    assert "Updated entries: 2." in told
    for entry, (new, old) in entries.items():
        await assert_found(earlier, entry, new=new, old=old)


async def test_a_run_that_was_killed_is_made_up_for_by_the_next_one(
    earlier: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The text was written, and nothing that is made from it."""
    entry, capture, _ = await saved(earlier, "ada", content=f"{LONG}\n\nIt is tamarind.")
    new = await earlier.revise(capture, f"{LONG}\n\nIt is {{word}} now.")
    with monkeypatch.context() as during:
        during.setattr(backfill, "rebuild_revised_entry_here", AsyncMock(side_effect=SystemExit))
        with pytest.raises(SystemExit):
            await run(earlier, capsys, dry_run=False)
    assert await rows_with(earlier, new) == {"decision"}

    finished, told = await run(earlier, capsys, dry_run=True)
    assert finished
    assert "revised memories 1, entries with missing passages 1" in told
    assert "Would update entries: 0." in told

    finished, told = await run(earlier, capsys, dry_run=False)

    assert finished
    assert "Made missing passages for entries: 1" in told
    assert await rows_with(earlier, new) == {"decision", "passage"}
    await assert_found(earlier, entry, new=new, old="tamarind")


async def test_an_entry_gets_the_facts_of_its_new_text_and_later_its_vector(
    earlier: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without Redis, the command has no queue to give a job to, and does what it can itself."""
    monkeypatch.setattr("sibyl_core.runtime_ports._queue_port", ApiQueuePort())
    monkeypatch.setattr(queue, "_broker", None)
    provider = offline_provider()
    monkeypatch.setattr(revised_entries, "configured_embedding_provider", lambda: provider)
    graph = earlier.graph
    text = "Ada Lovelace moved to Berlin with {word} in March."
    entry, capture = await episode(earlier.member("ada"), text.format(word="tamarind"))
    await project_memory_entity(
        entity_manager=graph.entity_manager,
        relationship_manager=graph.relationship_manager,
        source=entry,
        group_id=earlier.id,
        generate_embeddings=False,
    )
    assert "MENTIONS" in await rows_with(earlier, "tamarind")
    [vector] = await provider.embed_texts([entry.content])
    await graph.client.execute_query(
        "UPDATE entity SET name_embedding = $vector, attributes.embedding_metadata = $stamp "
        "WHERE uuid = $uuid;",
        uuid=entry.id,
        vector=vector,
        stamp=provider.metadata.to_dict(),
    )
    new = await earlier.revise(capture, text)

    finished, told = await run(earlier, capsys, dry_run=False)

    assert finished
    assert "Updated entries: 1." in told
    assert "MENTIONS" in await rows_with(earlier, new)
    assert "MENTIONS" not in await rows_with(earlier, "tamarind")
    assert not (await graph.entity_manager.get(entry.id)).embedding

    await sweep_graph_embeddings(graph, embedding_provider=provider)

    assert (await graph.entity_manager.get(entry.id)).embedding


async def test_one_memory_that_fails_does_not_keep_the_others_back(
    earlier: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A text that is too long for an entry, which the author has to shorten."""
    _, much, _ = await saved(earlier, "ada")
    word = await earlier.revise(much, "It is {word} now. " + "We deploy on Fridays. " * 2500)
    entry, capture, old = await saved(earlier, "ada")
    new = await earlier.revise(capture)

    finished, told = await run(earlier, capsys, dry_run=False)

    assert not finished
    assert f"failed: {much}: entity content exceeds the 50,000 character limit" in told
    assert word not in told
    assert "Updated entries: 1." in told
    assert "Run it again" not in told
    assert await rows_with(earlier, word) == set()
    await assert_found(earlier, entry, new=new, old=old)


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncMock:
    """What the command would run, on an embedded database of its own."""
    ran = AsyncMock(return_value=True)
    url = f"surrealkv://{tmp_path}/data"
    monkeypatch.setattr(embedded, "default_embedded_lock_path", lambda: tmp_path / "surreal.lock")
    monkeypatch.setattr(migrate_cli, "settings", SimpleNamespace(resolved_surreal_url=url))
    monkeypatch.setattr(db_cli, "_update_revised_entries", ran)
    ran.url = url
    return ran


@pytest.mark.parametrize(("flags", "dry_run"), [([], True), (["--apply"], False)])
@pytest.mark.parametrize("finished", [True, False])
def test_it_writes_only_when_told_to_and_says_when_something_is_left(
    ran: AsyncMock, flags: list[str], dry_run: bool, finished: bool
) -> None:
    ran.return_value = finished

    result = CliRunner().invoke(db_cli.app, ["backfill-revised-entries", *flags])

    assert result.exit_code == (0 if finished else 1), result.output
    ran.assert_awaited_once_with("", dry_run=dry_run)
    assert ("DRY RUN" in result.output) is dry_run


def test_it_does_not_run_beside_an_embedded_server(ran: AsyncMock) -> None:
    with embedded.embedded_store_lock(ran.url):
        refused = CliRunner().invoke(db_cli.app, ["backfill-revised-entries"])

    assert refused.exit_code == 1
    assert "Another process has the embedded database" in refused.output
    ran.assert_not_awaited()
