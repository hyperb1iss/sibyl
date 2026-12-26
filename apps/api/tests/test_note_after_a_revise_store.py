"""The note after a revise says how people get to read the new text.

For the memory's own entry it has the whole request. Somebody copies it and
runs it wherever they happen to be, with the command line in a folder of
another project as well, and then the readers of the memory have the new text,
and nobody else. For a copy it leaves open who gets to read the text. Runs on
the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sibyl_cli import memory as cli_memory, memory_admin
from sibyl_cli.config_store import set_path_mapping

from sibyl_core.models.entities import EntityType
from tests.test_cli_remember_store import sibyl
from tests.test_corrected_memory_store import found, rows_with
from tests.test_every_read_agrees_store import read as read  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_private_rows_store import join_team
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import stored_ids, world as world  # noqa: PLC0414
from tests.test_scope_backfill_store import capture as captured
from tests.test_who_may_replace_store import correct, ways as ways  # noqa: PLC0414

READERS = {
    "private": {"grace"},
    "project": {"ada", "grace"},
    "team": {"ada", "grace"},
    "team in a project": {"ada", "grace"},
}


@pytest.fixture
async def desk(
    ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> SimpleNamespace:
    """Grace's terminal in a folder of a project that she shares with Vic alone."""
    for variable in ("SIBYL_API_URL", "SIBYL_AUTH_TOKEN", "SIBYL_CONTEXT"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(memory_admin, "get_client", lambda: cli_memory.get_client())  # noqa: PLW0108
    ways.between_the_requests = AsyncMock()
    (project,) = await ways.auth.execute_query(
        "SELECT uuid FROM projects WHERE graph_project_id = $project;", project=ways.secret
    )
    member = {"uuid": str(uuid4()), "organization_id": ways.id, "user_id": ways.vic}
    await ways.auth.execute_query(
        "CREATE project_members CONTENT $member;",
        member={**member, "project_id": project["uuid"], "role": "project_contributor"},
    )
    pair = await join_team(ways, ways.ada, ways.grace)
    ways.scopes = {
        "private": {"target_scope": "private"},
        "project": {"target_scope": "project", "target_scope_key": ways.shared},
        "team": {"target_scope": "team", "target_scope_key": pair},
        "team in a project": {
            "target_scope": "team",
            "target_scope_key": ways.everybodys_team,
            "project_id": ways.shared,
        },
    }

    async def run(*command: str) -> str:
        done = await sibyl(ways, monkeypatch, ways.grace, *command)
        assert done.exit_code == 0, done.output
        return done.output

    ways.run = run
    return ways


async def saved_for(desk: SimpleNamespace, audience: str, content: str) -> tuple[str, str]:
    """An entry that Grace saves for these readers, and the memory behind it."""
    scope = desk.scopes[audience]
    options = ["--scope", scope["target_scope"]]
    if "target_scope_key" in scope:
        options += ["--scope-key", scope["target_scope_key"]]
    if "project_id" in scope:
        options += ["--project", scope["project_id"]]
    before = await stored_ids(desk)
    title = f"Deploy day {uuid4().hex[:8]}"
    await desk.run("remember", title, content, "--kind", "decision", "--wait-searchable", *options)
    for entry in await stored_ids(desk) - before:
        row = await desk.graph.entity_manager.get(entry)
        if row.entity_type is EntityType.DECISION:
            return entry, row.metadata["raw_memory_id"]
    raise AssertionError("no entry")


def request_in(note: str) -> dict[str, Any]:
    """The body that the note spells out for POST /api/memory/share."""
    (request,) = re.findall(r"POST /api/memory/share with ((?:, |\w+=[\w\[\]:-]+)+)", note)
    fields = dict(part.split("=", 1) for part in request.split(", "))
    return {**fields, "source_ids": [fields["source_ids"].strip("[]")]}


async def follow_the_note(desk: SimpleNamespace, way: str, memory: str, text: str) -> None:
    """Revise the memory, and do what the answer says."""
    if way == "command line":
        revise = ["correct", memory, "--action", "revise", "--content", text, "--reason", "Moved."]
        planned = re.findall(r"`(sibyl [^`\n]+)`", await desk.run(*revise, "--preview"))
        (command,) = re.findall(r"`(sibyl [^`\n]+)`", await desk.run(*revise))
        assert planned == [command]
        await desk.run(*shlex.split(command)[1:])
        return
    grace = desk.member("grace")
    if way == "REST":
        answer = await correct(grace, memory, "revise", revised_content=text)
        note = answer["recall_impact"]["note"]
    else:
        change = {"action": "revise", "reason": "Moved.", "revised_content": text}
        call = {"action": "correct_memory", "entity_id": memory, "data": change}
        status, answer = await grace.use("manage", call)
        assert status == 200, answer
        note = re.search(r'"message":\s*"([^"]+)"', answer.replace("\\", "")).group(1)
    shared = await grace.ask("POST", "/memory/share", json=request_in(note))
    assert shared.status_code == 200, (note, shared.text)
    assert shared.json()["applied"], shared.text


@pytest.mark.parametrize("way", ["command line", "REST", "MCP"])
@pytest.mark.parametrize("audience", list(READERS))
@pytest.mark.parametrize("change", ["edited", "moved"])
async def test_the_readers_of_the_memory_have_the_new_text_in_a_new_entry(
    desk: SimpleNamespace, tmp_path: Path, change: str, audience: str, way: str
) -> None:
    entry, memory = await saved_for(desk, audience, "The code is heliotrope.")
    # In a team without a project an edit takes an admin, who isn't in this world.
    moved = {"memory_scope": "project", "scope_key": desk.secret, "project_id": desk.secret}
    edit = {"content": "It is saffron."} if change == "edited" else {"metadata": moved}
    await desk.graph.entity_manager.update(entry, edit)
    set_path_mapping(str(tmp_path), desk.secret)
    before, new = await stored_ids(desk), f"vermilion{uuid4().hex[:8]}"

    await follow_the_note(desk, way, memory, f"The code is {new}.")

    made = [await desk.graph.entity_manager.get(row) for row in await stored_ids(desk) - before]
    (copy,) = [row.id for row in made if row.entity_type is not EntityType.PASSAGE]
    assert not [row.id for row in made if desk.secret in json.dumps(row.metadata, default=str)]
    for name in ("ada", "grace", "vic"):
        reads = name in READERS[audience]
        assert (copy in (await found(desk, name, new))["search"]) is reads, name
        for row, opens in ((copy, reads), (entry, False)):
            page = await call(desk, "GET", f"/entities/{row}", user=getattr(desk, name))
            assert (page.status_code == 200) is opens, (name, page.text)


@pytest.mark.parametrize("way", ["REST", "MCP"])
@pytest.mark.parametrize("put", [*READERS, "moved", "team in a closed project"])
async def test_who_reads_the_new_text_of_a_copy_is_left_open(
    desk: SimpleNamespace, put: str, way: str
) -> None:
    """The answer has nothing from the copy, and neither has the same answer again."""
    # The closed project is Grace's. Ada hears about a team's copy there, but not whose project it is.
    owner = "grace" if put == "moved" else "ada"
    caller = desk.member(owner)
    memory = await captured(desk, getattr(desk, owner), "private", None)
    audience = {"moved": "project", "team in a closed project": "team in a project"}.get(put, put)
    shared = await caller.ask(
        "POST", "/memory/share", json={"source_ids": [memory], **desk.scopes[audience]}
    )
    (copy,) = shared.json()["promoted_ids"]
    if put != audience:
        closed = {"project_id": desk.secret}
        if put == "moved":
            closed["scope_key"] = desk.secret
        await desk.graph.entity_manager.update(copy, {"metadata": closed})
    named_there = {desk.scopes[audience].get(name) for name in ("target_scope_key", "project_id")}
    readers = {desk.secret, *named_there} - {None}
    change = {"action": "revise", "reason": "Moved.", "revised_content": "The code is vermilion."}
    key = f"revise-{uuid4()}"

    async def revise() -> str:
        if way == "REST":
            answer = await caller.ask(
                "POST",
                f"/memory/inspect/{memory}/corrections",
                json=change,
                headers={"Idempotency-Key": key},
            )
            assert answer.status_code == 200, answer.text
            return answer.text
        data = {**change, "idempotency_key": key}
        call = {"action": "correct_memory", "entity_id": memory, "data": data}
        status, said = await caller.use("manage", call)
        assert status == 200, said
        return said

    for replayed in (False, True):
        said = await revise()

        assert ('"replayed":true' in re.sub(r"[\\\s]", "", said)) is replayed
        assert "the readers that you name: POST /api/memory/share with source_ids=[" in said
        for_the_command = "takes the project of your directory"
        assert said.count(for_the_command) == (way == "REST"), "only in `command_note`"
        assert "with target_scope and target_scope_key" in said
        assert "target_scope=" not in said
        if way == "REST":
            assert f"`sibyl admin memory share {memory} --scope <scope> --scope-key <key>`" in said
        assert not [named for named in readers if named in said]
    assert not await rows_with(desk, "vermilion")


async def test_an_edited_entry_and_a_copy_get_a_sentence_each(desk: SimpleNamespace) -> None:
    grace = desk.member("grace")
    entry, memory = await saved_for(desk, "private", "The code is heliotrope.")
    body = {"source_ids": [memory], **desk.scopes["project"]}
    (copy,) = (await grace.ask("POST", "/memory/share", json=body)).json()["promoted_ids"]
    await desk.graph.entity_manager.update(entry, {"content": "It is saffron."})

    answer = await correct(grace, memory, "revise", revised_content="The code is vermilion.")

    assert set(answer["recall_impact"]["outdated_entity_ids"]) == {entry, copy}
    assert re.findall(r"`sibyl admin memory ([^`]+)`", answer["recall_impact"]["command_note"]) == [
        f"share {memory} --scope private --apply",
        f"share {memory} --scope <scope> --scope-key <key>",
    ]


async def test_a_delegated_memory_is_not_corrected_and_not_shared(desk: SimpleNamespace) -> None:
    """So it never gets to the note."""
    grace = desk.member("grace")
    memory = await captured(desk, desk.grace, "delegated", desk.delegation)
    answer = await grace.ask(
        "POST",
        f"/memory/inspect/{memory}/corrections",
        json={"action": "revise", "reason": "Moved.", "revised_content": "Vermilion."},
    )
    assert answer.status_code >= 400 or answer.json()["applied"] is False, answer.text
    assert "/memory/share with" not in answer.text

    body = {"target_scope": "delegated", "target_scope_key": desk.delegation}
    _, own = await saved_for(desk, "private", "The code is heliotrope.")
    shared = await grace.ask("POST", "/memory/share", json={"source_ids": [own], **body})
    assert shared.status_code >= 400 or shared.json()["applied"] is False, shared.text
