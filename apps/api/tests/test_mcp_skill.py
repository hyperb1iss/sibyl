"""The skill that the server hands to MCP clients: who gets it, and that what it says is so."""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from functools import cache
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx2
import pytest
from jsonschema import Draft202012Validator
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.server.auth.provider import AccessToken

import sibyl.mcp_tools
import sibyl.server
from sibyl.config import settings
from sibyl.main import mcp_http_app
from sibyl.mcp_tools.boundary import SibylMCPServer
from sibyl.server import SKILL_DIR, create_mcp_server
from sibyl_core.auth import memory_policy
from sibyl_core.models.context import ContextItem, ContextPack
from sibyl_core.models.entities import EntityType
from sibyl_core.models.relations import (
    DECLARABLE_RELATIONSHIP_PREDICATES,
    PredicateLifecycleEffect,
    predicate_policy,
)
from sibyl_core.models.tasks import MAX_TITLE_LENGTH, AuthorType, Task, TaskStatus
from sibyl_core.services import memory_correction
from sibyl_core.services.surreal_content import MemoryScope
from sibyl_core.tasks.distillation import build_learning_episode, build_learning_procedure
from sibyl_core.tools import manage
from sibyl_core.tools.helpers import MAX_CONTENT_LENGTH
from sibyl_core.tools.responses import AddResponse
from sibyl_core.tools.traverse import MAX_SLICE_WINDOW

SKILL_URI = "skill://sibyl-tools/SKILL.md"
SKILL_TEXT = (SKILL_DIR / "SKILL.md").read_text()
SKILL_BODY = SKILL_TEXT.split("\n---\n", 1)[1]


@asynccontextmanager
async def connected(
    monkeypatch: pytest.MonkeyPatch, *, mode: str = "auto", knows_skills: bool = True
) -> AsyncIterator[Client]:
    """A client on the app that `sibyld serve` mounts, over streamable HTTP."""
    monkeypatch.setattr(settings, "mcp_auth_mode", "off")
    mcp = sibyl.server.create_mcp_server()
    transport = httpx2.ASGITransport(app=mcp_http_app(mcp, "testserver", 80))
    async with (
        mcp.session_manager.run(),
        httpx2.AsyncClient(transport=transport, base_url="http://testserver") as http_client,
        Client(
            streamable_http_client("http://testserver/mcp", http_client=http_client),
            mode=mode,
            extensions=[SkillsClientExtension()] if knows_skills else [],
        ) as client,
    ):
        yield client


# What a client gets


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_client_finds_and_loads_the_one_skill(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    async with connected(monkeypatch, mode=mode) as client:
        skills = client.extension(SkillsClientExtension)
        listed = (await skills.list_skills()).skills
        fetched = (await skills.get_skill(SKILL_URI)).skill
        # The SDK compares the file with the size and digest in the listing.
        loaded = await skills.read_file(fetched, "SKILL.md")

    assert [skill.uri for skill in listed] == [SKILL_URI]
    assert listed == [fetched]
    assert loaded.text == SKILL_TEXT


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_client_without_skills_only_sees_one_more_resource(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    async def surface() -> dict[str, Any]:
        async with connected(monkeypatch, mode=mode, knows_skills=False) as client:
            return {
                "tools": (await client.list_tools()).tools,
                "prompts": (await client.list_prompts()).prompts,
                "templates": (await client.list_resource_templates()).resource_templates,
                "resources": {str(r.uri) for r in (await client.list_resources()).resources},
                "instructions": client.instructions,
            }

    def without_extensions(*args: Any, **options: Any) -> SibylMCPServer:
        return SibylMCPServer(*args, **{**options, "extensions": []})

    with_skill = await surface()
    monkeypatch.setattr(sibyl.server, "SibylMCPServer", without_extensions)
    without_skill = await surface()

    assert with_skill.pop("resources") - without_skill.pop("resources") == {SKILL_URI}
    assert with_skill == without_skill


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 401),
        ({"Authorization": "Bearer billing:admin"}, 403),
        ({"Authorization": "Bearer mcp"}, 200),
    ],
)
async def test_the_skill_needs_the_same_sign_in_as_the_tools(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str], status: int
) -> None:
    async def load_access_token(_provider: object, token: str) -> AccessToken:
        return AccessToken(token=token, client_id="client-test", scopes=[token])

    monkeypatch.setattr(settings, "mcp_auth_mode", "on")
    monkeypatch.setattr(
        "sibyl.auth.mcp_oauth.SibylMcpOAuthProvider.load_access_token", load_access_token
    )
    mcp = create_mcp_server()
    transport = httpx2.ASGITransport(app=mcp_http_app(mcp, "testserver", 80))
    async with (
        mcp.session_manager.run(),
        httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        response = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "skills/list", "params": {}},
            headers={"Accept": "application/json, text/event-stream", **headers},
        )

    assert response.status_code == status
    assert (SKILL_URI in response.text) == (status == 200)


# What an agent sees before it loads the skill, and what loading it costs


@pytest.mark.asyncio
async def test_the_listing_tells_the_two_sibyl_skills_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with connected(monkeypatch) as client:
        listed = await client.extension(SkillsClientExtension).list_skills()
    frontmatter = listed.skills[0].frontmatter

    # `sibyl setup` installs a skill named `sibyl`, and an agent can hold both.
    assert frontmatter["name"] == "sibyl-tools"
    assert "installed sibyl skill" in frontmatter["description"]
    # The Agent Skills format allows no more, and hosts drop a longer one.
    assert len(frontmatter["description"]) <= 1024


def test_the_skill_survives_a_compacted_conversation() -> None:
    # The Agent Skills format recommends at most 5,000 tokens, and Claude Code
    # keeps only the first 5,000 of a loaded skill when it compacts. Tables and
    # identifiers take up to one token for two characters.
    assert len(SKILL_TEXT) <= 5_000 * 2


def test_the_skill_asks_for_no_shell() -> None:
    assert "```" not in SKILL_BODY
    commands = [span for span in _spans() if re.match(r"(\$|sibyld?\b)", span)]
    assert commands == []


# Every name in it exists


def _spans(text: str = SKILL_BODY) -> list[str]:
    """The text between backticks, the only place where the skill writes a name."""
    return re.findall(r"`([^`]+)`", text)


def _corrections() -> dict[str, str]:
    """Each action in the list of corrections, and what it needs in `data`."""
    section = SKILL_BODY.split("\n## Correct it")[1].split("\n## ")[0]
    return dict(re.findall(r"^- `(\w+)`(?:, with `(\w+)`)?:", section, re.MULTILINE))


@cache
def _tools() -> dict[str, dict[str, Any]]:
    return {tool.name: tool.input_schema for tool in asyncio.run(create_mcp_server().list_tools())}


def _arguments(call: ast.Call) -> dict[str, Any]:
    arguments: dict[str, Any] = {}
    for keyword in call.keywords:
        assert keyword.arg
        value = keyword.value
        if isinstance(value, ast.Name) and value.id in {"true", "false"}:
            arguments[keyword.arg] = value.id == "true"
        elif isinstance(value, ast.Set):  # data={...} stands for whatever the action needs
            arguments[keyword.arg] = {}
        else:
            arguments[keyword.arg] = ast.literal_eval(value)
    return arguments


def _calls() -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Each call the skill writes out: its text, the tool, and the arguments."""
    for span in _spans():
        if re.match(r"\w+\(", span):
            call = ast.parse(span, mode="eval").body
            assert isinstance(call, ast.Call), span
            assert isinstance(call.func, ast.Name), span
            yield span, call.func.id, _arguments(call)


def test_every_call_is_one_that_the_server_accepts() -> None:
    called = set()
    problems = []
    for span, tool, arguments in _calls():
        called.add(tool)
        schema = _tools().get(tool)
        if schema is None:
            problems.append(f"no tool for {span}")
            continue
        invented = set(arguments) - set(schema["properties"])
        errors = Draft202012Validator(schema).iter_errors(arguments)
        problems += [f"{span}: no parameter {name}" for name in sorted(invented)]
        problems += [f"{span}: {error.message}" for error in errors]

    assert problems == []
    assert called >= {"add", "context", "explore", "fetch_slice", "remember", "search"}
    assert called >= {"change_task", "cite", "correct_memory"}


def test_every_value_in_a_call_means_something_to_the_server() -> None:
    kinds, statuses, actions = set(), set(), set()
    for _span, _tool, arguments in _calls():
        kinds |= {*arguments.get("types", []), arguments.get("entity_type")} - {None}
        statuses |= set(arguments.get("status", "").split(",")) - {""}
        actions |= {arguments.get("action")} - {None}

    assert kinds == {EntityType.PROJECT.value, EntityType.TASK.value}
    # The list of open work has to show a task that was just made.
    finished = {TaskStatus.DONE, TaskStatus.ARCHIVED}
    assert Task.model_fields["status"].default not in finished
    assert statuses == {status.value for status in set(TaskStatus) - finished}
    assert actions == {"revise", "start"}


def test_every_number_and_default_is_the_servers() -> None:
    text = " ".join(SKILL_BODY.split())
    assert f"A title of more than {MAX_TITLE_LENGTH} characters" in text
    assert f"a content of more than {MAX_CONTENT_LENGTH:,} gets `success: false`" in text
    default_kind = _tools()["remember"]["properties"]["kind"]["default"]
    assert f"`kind` is `{default_kind}` unless you name another" in text

    # What opens a memory in full has to be as much as the server gives, and
    # enough for the longest memory that it takes.
    (whole,) = [arguments for _span, tool, arguments in _calls() if tool == "fetch_slice"]
    assert whole["window"] == MAX_SLICE_WINDOW
    assert whole["content_max_chars"] == MAX_CONTENT_LENGTH


def test_every_id_has_the_form_that_the_server_gives_it() -> None:
    task = Task(id="task_...", title="Mend the till", description="Oil it.", learnings="Oil it.")
    lessons = [build_learning_episode(task), build_learning_procedure(task, ["1. Oil it."])]
    known = {f"{kind.value}_..." for kind in EntityType}
    known |= {lesson.id for lesson in lessons if lesson}
    ids = {span for span in _spans() if re.match(r"\w+_\.\.\.$", span)}

    assert {"episode_task_...", "procedure_task_..."} <= ids
    assert ids <= known


def test_the_relation_to_leave_out_is_the_one_that_hides_a_memory() -> None:
    declared = [span for span in _spans() if span.startswith("related_to=")]
    assert declared
    for span in declared:
        for value in ast.literal_eval(span.removeprefix("related_to=")):
            predicate = DECLARABLE_RELATIONSHIP_PREDICATES[value.split(":")[0]]
            policy = predicate_policy(predicate)
            assert policy
            assert policy.lifecycle_effect is PredicateLifecycleEffect.HIDE_TARGET


def _keys_in_code(folder: Path, *names: str) -> set[str]:
    """Every string that the code looks up, stores under or lists, as in `data.get("reason")`."""
    keys: set[str] = set()
    for name in names:
        for node in ast.walk(ast.parse((folder / name).read_text())):
            found: list[ast.expr | None] = []
            if isinstance(node, ast.Subscript):
                found = [node.slice]
            elif isinstance(node, ast.Dict):
                found = list(node.keys)
            elif isinstance(node, ast.Set):
                found = list(node.elts)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
            ):
                found = list(node.args[:1])
            keys |= {
                key.value
                for key in found
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            }
    return keys


def test_every_other_name_is_in_the_code() -> None:
    mcp_tools = Path(next(iter(sibyl.mcp_tools.__path__)))
    core_tools = Path(manage.__file__).parent
    parameters = {name for schema in _tools().values() for name in schema["properties"]}
    choices = {
        choice
        for schema in _tools().values()
        for detail in schema["properties"].values()
        for choice in detail.get("enum", [])
    }
    names = {
        *_tools(),
        *parameters,
        *choices,
        *manage.ALL_ACTIONS,
        *_corrections(),
        *(choice.value for choice in (*AuthorType, *MemoryScope)),
        *_keys_in_code(mcp_tools, "changes.py", "management.py", "memory.py", "messages.py"),
        *_keys_in_code(core_tools, "manage.py"),
        *(
            field.name
            for answer in (AddResponse, ContextPack, ContextItem)
            for field in dataclasses.fields(answer)
        ),
    }
    calls_and_ids = re.compile(r"\w+\(|\w+_\.\.\.$|raw_memory:")
    guidance, refusals = SKILL_BODY.split("\n## When a tool refuses\n")
    policy = Path(memory_policy.__file__)
    messages = "\n".join(path.read_text() for path in (*mcp_tools.glob("*.py"), policy))

    unknown = [
        span
        for span in _spans(guidance)
        if not calls_and_ids.match(span) and re.split(r"[=:]", span)[0] not in names
    ]
    unknown += [
        span
        for span in _spans(refusals)
        if re.split(r"[=:]", span)[0] not in names
        and not re.search(rf"\b{re.escape(span)}\b", messages)
    ]
    assert unknown == []


def test_the_skill_explains_each_choice_of_readers_and_starts_with_the_narrow_one() -> None:
    section = SKILL_BODY.split("\n### Who can read it\n")[1].split("\n## ")[0]
    explained = re.findall(r"^- `(\w+)`:", section, re.MULTILINE)
    offered = _tools()["remember"]["properties"]["memory_scope"]["anyOf"][0]["enum"]
    (example,) = [arguments for _span, tool, arguments in _calls() if tool == "remember"]

    assert explained == offered == ["private", "project"]
    assert example["memory_scope"] == "private"


@pytest.mark.asyncio
async def test_the_list_of_corrections_is_what_the_server_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(memory_correction, "_load_correction_memory", AsyncMock(return_value=None))

    async def answer(action: str) -> str:
        preview = await memory_correction.preview_memory_correction(
            organization_id="org", source_id="memory", principal_id="ada", action=action
        )
        return preview.reason

    assert await answer("forget") == "invalid_correction_action"
    assert {await answer(action) for action in _corrections()} == {"memory_source_not_found"}
    assert {action: needs for action, needs in _corrections().items() if needs} == {
        "revise": "revised_content",
        "superseded": "other_memory_id",
        "duplicate": "other_memory_id",
    }
