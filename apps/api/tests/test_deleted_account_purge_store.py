"""When a deleted account's 30 days are over, nothing that was private to it is stored.

Its memories, what was made from them and what the server kept beside them are in
three stores. Each text here holds a word that is written nowhere else, so a
search of every table shows what is left of it. Runs on the embedded engine and,
with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from structlog.testing import capture_logs

from sibyl.api.routes import artifacts as artifact_routes
from sibyl.jobs import privacy, queue
from sibyl.persistence import content_archive
from sibyl.persistence.auth_runtime import (
    delete_bot,
    list_due_deletions,
    request_user_deletion,
)
from sibyl.persistence.organization_runtime import list_org_ids
from sibyl.persistence.row_captures import StoredRowCaptures
from sibyl.persistence.row_owners import resolve_row_owners
from sibyl_core.auth import OrganizationRole
from sibyl_core.backends.surreal.records import normalize_records, utcnow
from sibyl_core.migrate.scope_backfill import backfill_entity_scope_in_org
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.memory_extraction import ExtractedMemoryEntity
from sibyl_core.projection.memory import project_extracted_memory_entities
from sibyl_core.services import graph_entities
from sibyl_core.services.graph_records import entity_from_surreal_row
from sibyl_core.services.graph_runtime import background_graph_runtime, get_surreal_graph_runtime
from sibyl_core.services.graph_visibility import graph_row_only_reader
from sibyl_core.tasks.distillation import build_learning_episode
from sibyl_core.tools.admin import create_backup, restore_backup
from tests.test_every_named_entry_store import Caller, Jobs
from tests.test_every_read_agrees_store import add, read as read  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import (
    correct,
    remember,
    run_out,
    ways as ways,  # noqa: PLC0414
)

EITHER_ACCOUNT = pytest.mark.parametrize("who", ["ada", "bot"], ids=["person", "bot"])
IN_THE_GRAPH = {
    "a decision",
    "a long text",
    "an entry without a memory",
    "a name found in a text",
    "a decision that ran out",
    "a decision marked wrong",
    "a pattern without a memory",
    "a task",
    "a note on a task",
    "what a task taught",
}


@pytest.fixture
async def people(ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Ada, the bot she sponsors, Grace and Owen, all in one project. Ozzy is elsewhere."""
    app = ways
    jobs = Jobs()
    monkeypatch.setattr(queue, "get_queue", lambda: jobs)
    app.app.include_router(artifact_routes.router, prefix="/api")
    app.elsewhere = await get_surreal_graph_runtime(app.other_org)

    app.bot = str(uuid4())

    # A live server keeps the organizations and accounts of the tests before.
    async def our_organizations() -> list[str]:
        return [one for one in await list_org_ids() if one in {app.id, app.other_org}]

    async def our_accounts() -> set[str]:
        return await list_due_deletions() & {app.ada, app.bot, app.owen}

    monkeypatch.setattr(privacy, "list_org_ids", our_organizations)
    monkeypatch.setattr(privacy, "list_due_deletions", our_accounts)
    [project] = normalize_records(
        await app.auth.execute_query(
            "SELECT uuid FROM projects WHERE graph_project_id = $project;", project=app.shared
        )
    )
    placed = {"uuid": str(uuid4()), "organization_id": app.id, "user_id": app.bot}
    for table, record in {
        "users": {
            "uuid": app.bot,
            "name": "oncall",
            "email": f"oncall+{app.id[:8]}@example.test",
            "kind": "service",
            "sponsor_user_id": app.ada,
        },
        "organization_members": {**placed, "role": "member", "handle": "oncall"},
        "project_members": {
            **placed,
            "project_id": project["uuid"],
            "role": "project_contributor",
        },
    }.items():
        await app.auth.execute_query(f"CREATE {table} CONTENT $record;", record=record)
    return app


def new_word() -> str:
    return f"zq{uuid4().hex[:14]}"


async def ask(caller: Caller, path: str, **body: Any) -> dict[str, Any]:
    """Send a write the way a client does that may have to repeat it."""
    answer = await caller.ask("POST", path, json=body, headers={"Idempotency-Key": uuid4().hex})
    assert answer.status_code in {200, 201}, answer.text
    return answer.json()


async def add_task(caller: Caller, name: str, **metadata: Any) -> str:
    placed = {"project_id": caller.app.shared, **metadata}
    said = {"name": name, "content": "A lamp", "entity_type": "task", "metadata": placed}
    return (await ask(caller, "/entities?sync=true", **said))["id"]


async def note_over_mcp(caller: Caller, task: str, text: str) -> None:
    said = {"action": "add_note", "entity_id": task, "data": {"content": text}}
    status, answer = await caller.use("manage", said)
    assert status == 200, answer


async def old_note_over_mcp(caller: Caller, task: str, text: str) -> None:
    """A note as MCP stored it until 1.9.1: without the account that wrote it."""
    await note_over_mcp(caller, task, text)
    await caller.app.graph.client.execute_query(
        "UPDATE entity SET created_by = NONE WHERE entity_type = 'note' AND content = $text;",
        text=text,
    )


async def write_privately(app: SimpleNamespace, who: str) -> dict[str, str]:
    """One word in everything that only ``who`` can open."""
    caller = app.member(who)
    private = {"memory_scope": "private", "project": app.shared}
    words = {
        case: new_word()
        for case in (*sorted(IN_THE_GRAPH), "a text", "a reason", "an artifact page")
    }

    await remember(caller, words["a decision"], **private)
    sentence = f"The {words['a long text']} lamps go to the Berlin office on Fridays. "
    long = "\n\n".join(f"Part {part}. " + sentence * 8 for part in range(8))
    await remember(caller, "long", content=long, **private)
    await ask(
        caller,
        "/entities?sync=true",
        name="A lamp",
        content=words["an entry without a memory"],
        entity_type="decision",
        metadata={"memory_scope": "private"},
    )
    only_theirs = {
        "created_by": caller.user,
        "metadata": {"memory_scope": "private", "principal_id": caller.user},
    }
    entry = await add(app, EntityType.EPISODE, "A visit", content=sentence, **only_theirs)
    found = ExtractedMemoryEntity(
        name=f"Berlin {words['a name found in a text']}",
        summary="A city with an office.",
        evidence=sentence.strip(),
    )
    await project_extracted_memory_entities(
        sources=[await app.graph.entity_manager.get(entry)],
        extractions_by_source_id={entry: [found]},
        entity_manager=app.graph.entity_manager,
        relationship_manager=app.graph.relationship_manager,
        group_id=app.id,
        generate_embeddings=False,
    )
    _, capture = await remember(caller, words["a decision that ran out"], expires="1h", **private)
    await run_out(app, capture)
    _, capture = await remember(caller, words["a decision marked wrong"], **private)
    await correct(caller, capture, "mark_wrong", reason=f"Seen {words['a reason']}.")
    await add(app, EntityType.PATTERN, words["a pattern without a memory"], **only_theirs)
    task = await add_task(caller, words["a task"], memory_scope="private")
    await old_note_over_mcp(caller, task, words["a note on a task"])
    await ask(caller, f"/tasks/{task}/complete", learnings=words["what a task taught"])
    done = await app.graph.entity_manager.get(task)
    await app.graph.entity_manager.create_direct(
        build_learning_episode(done), generate_embedding=False
    )
    await ask(caller, "/memory/raw", title="A text", raw_content=words["a text"])
    await ask(caller, "/artifacts", title="A page", content=words["an artifact page"])
    return words


async def share(app: SimpleNamespace, who: str) -> dict[str, str]:
    """One word in everything that ``who`` gave to the project or the organization."""
    caller = app.member(who)
    words = {case: new_word() for case in ("a copy", "a project decision", "a shared page")}
    _, capture = await remember(caller, words["a copy"], memory_scope="private", project=app.shared)
    shared = await ask(
        caller,
        "/memory/share",
        source_ids=[capture],
        target_scope="project",
        target_scope_key=app.shared,
        project_id=app.shared,
    )
    assert shared["applied"], shared
    app.copy = shared["promotions"][0]["promoted_id"]
    await remember(caller, words["a project decision"], project=app.shared, memory_scope="project")
    await ask(
        caller,
        "/artifacts",
        title="A page",
        content=words["a shared page"],
        visibility="org",
    )
    return words


async def rows_with(app: SimpleNamespace, *words: str) -> dict[str, list[tuple[str, str]]]:
    """Every row of every table that holds one of these words, by word."""
    found: dict[str, list[tuple[str, str]]] = {word: [] for word in words}
    for store, client in (
        ("auth", app.auth),
        ("content", app.content),
        ("graph", app.graph.client),
        ("graph elsewhere", app.elsewhere.client),
    ):
        info = await client.execute_query("INFO FOR DB;")
        [tables] = [one["tables"] for one in (info if isinstance(info, list) else [info])]
        for table in sorted(tables):
            rows = await client.execute_query(f"SELECT * FROM {table};")  # noqa: S608
            for row in normalize_records(rows):
                said = json.dumps(row, default=str, sort_keys=True)
                for word in words:
                    if word in said.lower():
                        found[word].append((f"{store}.{table}", said))
    return {word: sorted(rows) for word, rows in found.items()}


async def tables_with(app: SimpleNamespace, words: dict[str, str]) -> dict[str, set[str]]:
    found = await rows_with(app, *words.values())
    return {case: {table for table, _ in found[word]} for case, word in words.items()}


async def delete_account(app: SimpleNamespace, who: str) -> None:
    if who != "bot":
        await request_user_deletion(
            user_id=UUID(getattr(app, who)), organization_id=UUID(app.id), request=None
        )
        return
    asked_by = SimpleNamespace(
        user=SimpleNamespace(id=UUID(app.ada)),
        organization=SimpleNamespace(id=UUID(app.id)),
        org_role=OrganizationRole.OWNER,
    )
    await delete_bot(ctx=asked_by, bot_id=UUID(app.bot), request=None)


async def let_the_window_elapse(app: SimpleNamespace, who: str) -> None:
    over = {"over": utcnow() - timedelta(minutes=1), "user": getattr(app, who)}
    await app.auth.execute_query(
        "UPDATE users SET purge_after = $over WHERE uuid = $user AND deleted_at != NONE;", **over
    )
    await app.content.execute_query(
        "UPDATE raw_captures SET purge_after = $over "
        "WHERE principal_id = $user AND deleted_at != NONE;",
        **over,
    )


NOTHING: set[str] = set()


@pytest.mark.parametrize(
    "accounts", [["ada"], ["bot"], ["bot", "ada"]], ids=["a person", "a bot", "both at once"]
)
async def test_only_what_was_shared_is_left_of_accounts_whose_window_is_over(
    people: SimpleNamespace, accounts: list[str]
) -> None:
    app = people
    private, shared = {}, {}
    for who in accounts:
        private[who], shared[who] = await write_privately(app, who), await share(app, who)
        before = await tables_with(app, private[who])
        assert all("graph.entity" in before[case] for case in IN_THE_GRAPH), before
        assert "graph.relates_to" in before["a name found in a text"]
        assert "content.api_idempotency_records" in before["a text"]
        assert "content.artifact_revisions" in before["an artifact page"]
        assert before["a reason"] != NOTHING

    for who in accounts:
        await delete_account(app, who)
        await let_the_window_elapse(app, who)
    await privacy.purge_due_deleted_personal_memories({})

    for who in accounts:
        assert await tables_with(app, private[who]) == dict.fromkeys(private[who], NOTHING)
        left = await tables_with(app, shared[who])
        assert "graph.entity" in left["a copy"]
        assert "graph.entity" in left["a project decision"]
        assert left["a shared page"] == {"content.artifact_revisions"}


async def test_one_run_covers_every_account_in_every_organization(
    people: SimpleNamespace,
) -> None:
    """Two accounts are due and each wrote in two organizations, as did Grace, who stays."""
    app = people
    words: dict[str, dict[str, str]] = {name: {} for name in ("ada", "bot", "grace")}
    for name, theirs in words.items():
        user = getattr(app, name)
        for organization_id, graph in ((app.id, app.graph), (app.other_org, app.elsewhere)):
            for kind in ("an answer", "a page", "an entry"):
                theirs[f"{kind} in {organization_id}"] = new_word()
            answer, page, entry = list(theirs.values())[-3:]
            placed = {"uuid": str(uuid4()), "organization_id": organization_id}
            await app.content.execute_query(
                "CREATE api_idempotency_records CONTENT $record;",
                record={
                    **placed,
                    "principal_id": user,
                    "idempotency_key": uuid4().hex,
                    "method": "POST",
                    "path": "/memory/raw",
                    "request_hash": "hash",
                    "response_status_code": 200,
                    "response_body": {"title": answer},
                },
            )
            await app.content.execute_query(
                "CREATE artifact_revisions CONTENT $record;",
                record={
                    **placed,
                    "author_id": user,
                    "artifact_id": str(uuid4()),
                    "revision": 1,
                    "title": "A page",
                    "content": page,
                    "sha256": "hash",
                    "visibility": "private",
                },
            )
            await graph.entity_manager.create_direct(
                Entity(
                    id=f"decision_{uuid4().hex[:12]}",
                    entity_type=EntityType.DECISION,
                    name=entry,
                    created_by=user,
                    metadata={"memory_scope": "private", "principal_id": user},
                ),
                generate_embedding=False,
            )
    stays = await rows_with(app, *words["grace"].values())
    for who in ("bot", "ada"):
        assert all((await tables_with(app, words[who])).values())
        await delete_account(app, who)
        await let_the_window_elapse(app, who)

    await privacy.purge_due_deleted_personal_memories({})

    for who in ("bot", "ada"):
        assert await tables_with(app, words[who]) == dict.fromkeys(words[who], NOTHING)
    assert await rows_with(app, *words["grace"].values()) == stays


@EITHER_ACCOUNT
async def test_the_texts_of_living_accounts_stay_as_they_are(
    people: SimpleNamespace, who: str
) -> None:
    """Grace has an entry of the same title, and Ozzy one in another organization."""
    app = people
    title = f"Lamps {uuid4().hex}"
    texts = {name: new_word() for name in ("ada", "bot", "grace")}
    for name, text in texts.items():
        asked = {"title": title, "content": text, "kind": "decision", "project": app.shared}
        status, answer = await app.member(name).use(
            "remember", {**asked, "memory_scope": "private"}
        )
        assert status == 200, answer
    words = {name: await write_privately(app, name) for name in ("ada", "bot", "grace")}
    for name in ("ozzy", who):
        texts[f"{name} elsewhere"] = new_word()
        await app.elsewhere.entity_manager.create_direct(
            Entity(
                id=f"decision_{uuid4().hex[:12]}",
                entity_type=EntityType.DECISION,
                name=title,
                content=texts[f"{name} elsewhere"],
                created_by=getattr(app, name),
                metadata={"memory_scope": "private", "principal_id": getattr(app, name)},
            ),
            generate_embedding=False,
        )
    gone = {texts.pop(who), texts.pop(f"{who} elsewhere"), *words.pop(who).values()}
    living = {*texts.values(), *(word for each in words.values() for word in each.values())}
    before = await rows_with(app, *living)
    assert all(before.values())

    await delete_account(app, who)
    await let_the_window_elapse(app, who)
    await privacy.purge_due_deleted_personal_memories({})

    assert await rows_with(app, *living) == before
    assert not any((await rows_with(app, *gone)).values())


@EITHER_ACCOUNT
async def test_an_account_keeps_everything_until_its_window_is_over(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    """With no account whose window is over, the run opens no graph at all."""
    app = people
    words = (await write_privately(app, who)).values()
    await delete_account(app, who)
    before = await rows_with(app, *words)
    assert all(before.values())
    opened = AsyncMock()
    monkeypatch.setattr(privacy, "background_graph_runtime", opened)
    monkeypatch.setattr(privacy, "list_org_ids", opened)

    await privacy.purge_due_deleted_personal_memories({})

    opened.assert_not_called()
    assert await rows_with(app, *words) == before


async def find_readers(app: SimpleNamespace, owner: str, *, reverse: bool = False) -> None:
    """What `sibyld migrate scope-backfill --apply` does, and undoes with `--reverse`."""
    who = await resolve_row_owners(app.id)
    result = await backfill_entity_scope_in_org(
        app.graph.client,
        group_id=app.id,
        captures=StoredRowCaptures(app.id),
        members=who.members,
        bots=who.bots,
        owner=owner,
        dry_run=False,
        reverse=reverse,
    )
    assert result.success, result.errors


async def test_what_the_owner_holds_for_nobody_else_waits_for_the_next_owner(
    people: SimpleNamespace,
) -> None:
    """Two old entries have no reader. Owen gets them, and passages with the next edit."""
    app = people
    word = new_word()
    entries = [
        await add(app, EntityType.EPISODE, f"{word} {who}", created_by=who)
        for who in (None, str(uuid4()))
    ]
    await find_readers(app, app.owen)
    sentence = f"The {word} lamps go to the Berlin office on Fridays. "
    long = "\n\n".join(f"Part {part}. " + sentence * 8 for part in range(8))
    for entry in entries:
        edit = {"content": long}
        edited = await app.member("owen").ask("PATCH", f"/entities/{entry}?sync=true", json=edit)
        assert edited.status_code == 200, edited.text
    before = await rows_with(app, word)
    passages = [row for _, row in before[word] if json.loads(row).get("entity_type") == "passage"]
    assert len(passages) > len(entries)
    own = await write_privately(app, "owen")

    await delete_account(app, "owen")
    await let_the_window_elapse(app, "owen")
    await privacy.purge_due_deleted_personal_memories({})

    assert await tables_with(app, own) == dict.fromkeys(own, NOTHING)
    assert await rows_with(app, word) == before
    await find_readers(app, app.grace, reverse=True)
    await find_readers(app, app.grace)
    for entry in entries:
        opened = await app.member("grace").ask("GET", f"/entities/{entry}")
        assert opened.status_code == 200, opened.text


async def test_what_another_person_wrote_stays(people: SimpleNamespace) -> None:
    """A task leaves its project, and the notes on it become private to Ada, who made it."""
    app = people
    cases = ("Ada's note", "Grace's note", "Grace's note over MCP", "an old note over MCP")
    words = {case: new_word() for case in cases}
    task = await add_task(app.member("ada"), "Lamps")
    await ask(app.member("ada"), f"/tasks/{task}/notes", content=words["Ada's note"])
    await ask(app.member("grace"), f"/tasks/{task}/notes", content=words["Grace's note"])
    await note_over_mcp(app.member("grace"), task, words["Grace's note over MCP"])
    await old_note_over_mcp(app.member("grace"), task, words["an old note over MCP"])
    leaves = {"metadata": {"project_id": None}}
    moved = await app.member("owen").ask("PATCH", f"/entities/{task}", json=leaves)
    assert moved.status_code == 200, moved.text
    before = await rows_with(app, *words.values())
    writers = (app.ada, app.grace, app.grace, None)
    for word, writer in zip(words.values(), writers, strict=True):
        [note] = [json.loads(row) for table, row in before[word] if table == "graph.entity"]
        assert (note["attributes"]["principal_id"], note.get("created_by")) == (app.ada, writer)

    await delete_account(app, "ada")
    await let_the_window_elapse(app, "ada")
    await privacy.purge_due_deleted_personal_memories({})

    assert await rows_with(app, *words.values()) == {**before, words["Ada's note"]: []}
    assert (await app.graph.entity_manager.get(task)).name == "Lamps"


async def move(app: SimpleNamespace, who: str, entry: str, project: str | None) -> None:
    said = {"metadata": {"project_id": project}}
    moved = await app.member(who).ask("PATCH", f"/entities/{entry}?sync=true", json=said)
    assert moved.status_code == 200, moved.text


async def entries_with(app: SimpleNamespace, *words: str) -> list[dict[str, Any]]:
    found = await rows_with(app, *words)
    return [
        json.loads(row) for rows in found.values() for table, row in rows if table == "graph.entity"
    ]


async def test_what_does_not_say_who_wrote_it_stays_with_whoever_moved_it(
    people: SimpleNamespace,
) -> None:
    """Owen takes entries out of the project. That makes them private to him, not his."""
    app = people
    words = {case: new_word() for case in ("a decision", "a task", "a note", "a name")}
    placed = {"project_id": app.shared}
    decision, task = [
        await add(app, kind, words[case], created_by=None, metadata=placed)
        for case, kind in (("a decision", EntityType.DECISION), ("a task", EntityType.TASK))
    ]
    await old_note_over_mcp(app.member("grace"), task, words["a note"])
    source = await add(app, EntityType.EPISODE, "A visit", created_by=app.grace, metadata=placed)
    from_it = {**placed, "source_entity_id": source}
    name = await add(app, EntityType.TOPIC, words["a name"], created_by=None, metadata=from_it)
    for entry in (decision, task, name):
        await move(app, "owen", entry, None)
    deleted = await app.member("grace").ask("DELETE", f"/entities/{source}")
    assert deleted.status_code == 204, deleted.text
    before = await entries_with(app, *words.values())
    assert len(before) == len(words)
    for row in before:
        assert (row.get("created_by"), row["attributes"]["principal_id"]) == (None, app.owen)

    await delete_account(app, "owen")
    await let_the_window_elapse(app, "owen")
    await privacy.purge_due_deleted_personal_memories({})

    assert await entries_with(app, *words.values()) == before


@pytest.mark.parametrize("became", ["by the migration", "by a move"])
@pytest.mark.parametrize("way", ["names a task", "is saved again", "is saved again without a text"])
async def test_an_entry_of_nobody_stays_when_its_reader_edits_it(
    people: SimpleNamespace, became: str, way: str
) -> None:
    """Owen reads an entry alone that names no writer. No edit of his makes it his."""
    app = people
    owen = app.member("owen")
    word = new_word()
    said = {"name": f"Lamps {word}", "entity_type": "decision"}
    entry = (await ask(owen, "/entities?sync=true", **said, content=f"Old {word}"))["id"]
    await app.graph.client.execute_query(
        "UPDATE entity SET created_by = NONE, memory_scope = NONE, attributes.memory_scope = NONE, "
        "attributes.principal_id = NONE, attributes.project_id = $project, project_id = $project "
        "WHERE uuid = $entry;",
        entry=entry,
        project=app.shared if became == "by a move" else None,
    )
    if became == "by a move":
        await move(app, "owen", entry, None)
    else:
        await find_readers(app, app.owen)
    private = {"memory_scope": "private"}
    if way == "names a task":
        task = await add_task(owen, "Lamps", **private)
        edit = {"metadata": {"task_id": task}}
        edited = await owen.ask("PATCH", f"/entities/{entry}?sync=true", json=edit)
        assert edited.status_code == 200, edited.text
    else:
        content = {} if way.endswith("text") else {"content": f"New {word}"}
        again = await ask(owen, "/entities?sync=true", **said, **content, metadata=private)
        assert again["id"] == entry
    before = await entries_with(app, word)
    [row] = before
    assert row["revision"] > 2
    own = await write_privately(app, "owen")

    await delete_account(app, "owen")
    await let_the_window_elapse(app, "owen")
    await privacy.purge_due_deleted_personal_memories({})

    assert await tables_with(app, own) == dict.fromkeys(own, NOTHING)
    assert await entries_with(app, word) == before


async def test_what_names_two_accounts_stays_when_both_are_due(people: SimpleNamespace) -> None:
    """Ada wrote it, and after she left, Owen took it out of the project."""
    app = people
    word = new_word()
    sentence = f"The {word} lamps go to the Berlin office on Fridays. "
    long = "\n\n".join(f"Part {part}. " + sentence * 8 for part in range(8))
    said = {"name": "Lamps", "content": long, "entity_type": "episode"}
    placed = {"metadata": {"project_id": app.shared}}
    entry = (await ask(app.member("ada"), "/entities?sync=true", **said, **placed))["id"]
    await delete_account(app, "ada")
    await move(app, "owen", entry, None)
    before = await entries_with(app, word)
    private = [row for row in before if row.get("memory_scope") == "private"]
    assert {row["entity_type"] for row in private} == {"episode", "passage"}
    for row in private:
        assert (row["created_by"], row["attributes"]["principal_id"]) == (app.ada, app.owen)

    await delete_account(app, "owen")
    for who in ("ada", "owen"):
        await let_the_window_elapse(app, who)
    await privacy.purge_due_deleted_personal_memories({})

    assert await entries_with(app, word) == before


async def test_a_note_whose_task_was_deleted_stays(people: SimpleNamespace) -> None:
    """The task left its project and came back. Its notes stayed private to Ada."""
    app = people
    word = new_word()
    task = await add_task(app.member("ada"), "Lamps")
    await old_note_over_mcp(app.member("grace"), task, word)
    await move(app, "owen", task, None)
    await move(app, "ada", task, app.shared)
    deleted = await app.member("owen").ask("DELETE", f"/entities/{task}")
    assert deleted.status_code == 204, deleted.text
    [note] = await entries_with(app, word)
    assert (note.get("created_by"), note["attributes"]["principal_id"]) == (None, app.ada)

    await delete_account(app, "ada")
    await let_the_window_elapse(app, "ada")
    await privacy.purge_due_deleted_personal_memories({})

    assert await entries_with(app, word) == [note]


async def test_a_note_stays_that_became_private_with_its_task(people: SimpleNamespace) -> None:
    """The task goes: the migration finds that Ada once captured it for herself alone."""
    app = people
    captured = await ask(app.member("ada"), "/memory/raw", title="Lamps", raw_content="Lamps")
    word = new_word()
    task = await add_task(app.member("ada"), word)
    await old_note_over_mcp(app.member("grace"), task, word)
    await app.graph.client.execute_query(
        "UPDATE entity SET attributes.raw_memory_id = $capture WHERE uuid = $task;",
        capture=captured["id"],
        task=task,
    )
    await find_readers(app, app.owen)
    note, its_task = sorted(await entries_with(app, word), key=lambda row: row["entity_type"])
    for row in (note, its_task):
        assert (row["memory_scope"], row["attributes"]["principal_id"]) == ("private", app.ada)

    await delete_account(app, "ada")
    await let_the_window_elapse(app, "ada")
    await privacy.purge_due_deleted_personal_memories({})

    assert await entries_with(app, word) == [note]


async def test_a_row_stays_when_its_parts_name_different_people(people: SimpleNamespace) -> None:
    """The oldest rows hold a second copy of their metadata, and a scope is a column too."""
    app = people
    private = {"memory_scope": "private", "principal_id": app.ada}
    project = {"memory_scope": "project", "project_id": app.shared}
    goes: dict[str, dict[str, Any]] = {
        "the same in the copy": {"attributes": {**private, "metadata": json.dumps(private)}},
        "the scope only in the column": {"attributes": {"principal_id": app.ada}},
        "Ada only as the key": {"attributes": {"memory_scope": "private", "scope_key": app.ada}},
    }
    stays: dict[str, dict[str, Any]] = {
        "a project in the copy": {"attributes": {**private, "metadata": json.dumps(project)}},
        "Grace in the copy": {
            "attributes": {
                "memory_scope": "private",
                "scope_key": app.ada,
                "metadata": {"principal_id": app.grace},
            }
        },
        "Grace as the writer in the copy": {
            "attributes": {**private, "metadata": {"created_by": app.grace}}
        },
        "a copy that can't be read": {"attributes": {**private, "metadata": '{"project_id": '}},
        "Grace as the key": {"attributes": {**private, "scope_key": app.grace}},
        "a program as the writer": {"attributes": private, "created_by": "raw_promotion"},
        "nobody as the writer": {"attributes": private, "created_by": None},
        "a project beside the column": {"attributes": {**project, "principal_id": app.ada}},
    }
    common = {
        "group_id": app.id,
        "entity_type": "decision",
        "memory_scope": "private",
        "created_by": app.ada,
    }
    rows = [
        {"uuid": name, "name": name, "content": name, **common, **row}
        for name, row in {**goes, **stays}.items()
    ]
    await app.graph.client.execute_query("INSERT INTO entity $rows;", rows=rows)
    stored = normalize_records(await app.graph.client.execute_query("SELECT * FROM entity;"))
    readers = {
        str(row["uuid"]): graph_row_only_reader(entity_from_surreal_row(row)) for row in stored
    }
    assert {readers[name] for name in goes} == {app.ada}

    await delete_account(app, "ada")
    await let_the_window_elapse(app, "ada")
    await privacy.purge_due_deleted_personal_memories({})

    left = normalize_records(await app.graph.client.execute_query("SELECT uuid FROM entity;"))
    assert {str(row["uuid"]) for row in left} == readers.keys() - goes.keys()


async def test_an_entry_saved_during_the_run_stays(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its title gives it the id of the row that this run is about to delete."""
    app = people
    title = f"Lamps {uuid4().hex}"
    said = {"title": title, "kind": "decision", "project": app.shared, "content": "Ada's"}
    status, answer = await app.member("ada").use("remember", {**said, "memory_scope": "private"})
    assert status == 200, answer
    asked = "SELECT uuid, content FROM entity WHERE name = $title;"
    [adas] = normalize_records(await app.graph.client.execute_query(asked, title=title))
    await delete_account(app, "ada")
    await let_the_window_elapse(app, "ada")
    delete_many = graph_entities.EntityManager.delete_many

    async def after_grace_saved(self: Any, ids: Any, **more: Any) -> set[str]:
        monkeypatch.setattr(graph_entities.EntityManager, "delete_many", delete_many)
        assert await delete_many(self, ids) == {adas["uuid"]}
        entry = {**said, "content": "Grace's", "memory_scope": "project"}
        status, answer = await app.member("grace").use("remember", entry)
        assert status == 200, answer
        return await delete_many(self, ids, **more)

    monkeypatch.setattr(graph_entities.EntityManager, "delete_many", after_grace_saved)
    with capture_logs() as logs:
        await privacy.purge_due_deleted_personal_memories({})

    [held_back] = [one for one in logs if one["event"] == "deleted_accounts_rows_held_back"]
    assert (held_back["organization_id"], held_back["entries"]) == (app.id, 1)
    assert held_back["entry_ids"] == [adas["uuid"]]
    [left] = normalize_records(await app.graph.client.execute_query(asked, title=title))
    assert left == {"uuid": adas["uuid"], "content": "Grace's"}


def stop_in_the_content_store(app: SimpleNamespace, broken: pytest.MonkeyPatch) -> None:
    execute = app.content.execute_query

    async def failing(query: str, **params: Any) -> object:
        if query.startswith("DELETE") and "artifact_revisions" in query:
            raise ConnectionError
        return await execute(query, **params)

    broken.setattr(app.content, "execute_query", failing)


def stop_in_the_graph(app: SimpleNamespace, broken: pytest.MonkeyPatch) -> None:
    """After some rows went, and before the last."""
    execute, runs = graph_entities._execute_graph_transaction, 0

    async def failing(*args: Any, **params: Any) -> list[dict[str, Any]]:
        nonlocal runs
        runs += 1
        if runs > 3:
            raise ConnectionError
        return await execute(*args, **params)

    broken.setattr(graph_entities, "_DELETED_TOGETHER", 1)
    broken.setattr(graph_entities, "_execute_graph_transaction", failing)


def stop_at_the_first_organization(app: SimpleNamespace, broken: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def failing(organization_id: str) -> AsyncIterator[Any]:
        if organization_id == app.id:
            raise ConnectionError
        async with background_graph_runtime(organization_id) as runtime:
            yield runtime

    broken.setattr(privacy, "background_graph_runtime", failing)


@pytest.mark.parametrize(
    "stop", [stop_in_the_content_store, stop_in_the_graph, stop_at_the_first_organization]
)
async def test_a_run_that_stops_is_finished_by_the_next(
    people: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    stop: Callable[[SimpleNamespace, pytest.MonkeyPatch], None],
) -> None:
    app = people
    words = await write_privately(app, "ada")
    words["elsewhere"] = new_word()
    await app.elsewhere.entity_manager.create_direct(
        Entity(
            id="decision_elsewhere",
            entity_type=EntityType.DECISION,
            name=words["elsewhere"],
            created_by=app.ada,
            metadata={"memory_scope": "private", "principal_id": app.ada},
        ),
        generate_embedding=False,
    )
    await delete_account(app, "ada")
    await let_the_window_elapse(app, "ada")

    with monkeypatch.context() as broken:
        stop(app, broken)
        with pytest.raises(RuntimeError, match="organizations still have to be searched"):
            await privacy.purge_due_deleted_personal_memories({})
    halfway = await tables_with(app, words)
    assert any(halfway.values())
    if stop is stop_at_the_first_organization:
        assert halfway["elsewhere"] == NOTHING, "the others go on"

    await privacy.purge_due_deleted_personal_memories({})

    assert await tables_with(app, words) == dict.fromkeys(words, NOTHING)


async def test_the_purge_changes_nothing_that_others_made_of_a_shared_copy(
    people: SimpleNamespace,
) -> None:
    app = people
    await share(app, "ada")
    grace = app.member("grace")
    mine = new_word()
    entry, _ = await remember(grace, mine, project=app.shared, related_to=[app.copy])
    drafted = await ask(
        grace,
        "/synthesis/draft",
        goal=f"Quasarwombat {mine}",
        project=app.shared,
        remember=True,
        entity_ids=[app.copy, entry],
    )
    draft = drafted["artifact"]["remembered_memory_id"]
    await delete_account(app, "ada")
    await let_the_window_elapse(app, "ada")
    before = (await rows_with(app, mine))[mine]
    assert any(table == "content.raw_captures" and draft in row for table, row in before)

    await privacy.purge_due_deleted_personal_memories({})

    assert (await rows_with(app, mine))[mine] == before
    assert (await grace.ask("GET", f"/entities/{entry}")).status_code == 200


@pytest.mark.parametrize("clean", [False, True])
@EITHER_ACCOUNT
async def test_an_older_backup_does_not_bring_them_back(
    people: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, who: str, clean: bool
) -> None:
    """The memories stay away at once. What else came with the backup goes with the next run."""
    app = people
    words = await write_privately(app, who)

    @asynccontextmanager
    async def content_store() -> AsyncIterator[None]:
        with monkeypatch.context() as patched:
            patched.setattr(app.content, "close", AsyncMock())
            patched.setattr(content_archive, "build_surreal_content_client", lambda: app.content)
            yield

    async with content_store():
        content = await content_archive.export_content_archive_payload(app.id)
    graph = await create_backup(organization_id=app.id)
    assert graph.success, graph.message
    await delete_account(app, who)
    await let_the_window_elapse(app, who)
    await privacy.purge_due_deleted_personal_memories({})

    async with content_store():
        restored = await content_archive.restore_content_archive_payload(content, clean=clean)
    assert restored.success, restored.errors
    result = await restore_backup(
        graph.backup_data, organization_id=app.id, clean=clean, skip_existing=not clean
    )
    assert result.success, result.message

    memories = {"content.raw_captures", "graph.entity", "graph.relates_to"}
    back = await tables_with(app, words)
    assert not any(tables & memories for tables in back.values()), back
    await privacy.purge_due_deleted_personal_memories({})
    assert await tables_with(app, words) == dict.fromkeys(words, NOTHING)
