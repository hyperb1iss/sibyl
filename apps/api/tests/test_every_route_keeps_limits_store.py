"""Every route and every tool keeps to what its caller may read and store.

An API key can be held to one memory space or to some projects, and a viewer of
the organization stores no memory. Each route asks for that itself, so this test
asks all of them. The routes are those that the server describes, the tools are
those in its list, and a field gets its value by its name. So a new route is
asked without being named here.

Every place that keeps text has a word of its own. An answer says with it where
it was taken from, and the stored rows say what a request changed.

An answer has to prove something, too. The test fails for a route with a field
that has no value in `values`, for one that calls every request a bad one, for
one that refuses everybody the same, and for one that shows nothing to somebody
without limits either.

It judges text, stored rows and queued jobs, which is not everything that a
route has to keep to. For example, an answer passes that only tells that
something is there, who wrote it or how long it is. So does what stands in a
header or on a second page, and deleting where everybody is refused. A new
optional field that has no value here passes when the answer has text without
it, and so does a limit that is missing for one kind of space only, when a memory
is asked for by its ID.

Which routes a limited key may not call at all is decided in
`test_org_api_key_scope` and `test_team_api_key_scope`. Runs on the embedded
engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import itertools
import json
import re
import socket
import sys
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, NamedTuple
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from sibyl.api import rate_limit
from sibyl.api.app import create_api_app
from sibyl.api.routes import rag as rag_routes
from sibyl.auth.jwt import create_access_token
from sibyl.auth.passwords import hash_password
from sibyl.auth.session_cache import access_session_cache
from sibyl.config import settings
from sibyl.jobs import queue as job_queue
from sibyl.jobs.lifecycle_repair import resolve_source_authority
from sibyl.mcp_tools import context as mcp_context
from sibyl.mcp_tools.boundary import SibylMCPServer
from sibyl.mcp_tools.changes import (
    _CORRECTION_NEEDS,
    _EPIC_CHANGES,
    _SOURCE_CHANGES,
    _TASK_CHANGES,
)
from sibyl.mcp_tools.registration import register_tools
from sibyl.persistence.content_common import (
    ChunkType,
    CrawledDocumentRecord,
    DocumentChunkRecord,
)
from sibyl.persistence.surreal import content as surreal_content
from sibyl.persistence.surreal.auth_runtime import _common as auth_common
from sibyl.persistence.surreal.auth_runtime.sessions import create_session_record
from sibyl_core.ai.registry import llm_entries
from sibyl_core.logging import LogBuffer
from sibyl_core.logging.capture import LogEntry
from sibyl_core.models.entities import EntityType, RelationshipType
from sibyl_core.services import content_client
from sibyl_core.services.surreal_content import remember_raw_memory
from sibyl_core.tools.usage_exposure import drain_pending_exposure_stamps
from tests.test_every_read_agrees_store import (
    add,
    fields_of,
    link,
    read as read,  # noqa: PLC0414
)
from tests.test_key_memory_writes_store import Queue
from tests.test_routes_net import (
    api_key,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414

FIND = "Quasarwombat"
MEMORY = ("private", "shared", "other", "team")
WORK = ("work in shared", "work in other")
# Names and pages that everybody in the organization may read.
OPEN = "open"
ARTIFACT = "Ada's artifact"
WORDS = {
    place: f"zq{re.sub('[^a-z]', '', place.lower())}zq"
    for place in (*MEMORY, *WORK, OPEN, ARTIFACT, "the server's log")
}
TEXT = f"{FIND} {WORDS[OPEN]}"
PASSWORD = "correct horse battery"
SUBJECT, REASON = "A subject", "a-reason"
# Fields of an answer that hold what somebody wrote.
TEXTS = {"content", "raw_content", "snippet", "markdown", "body", "fact", "title", "name", "file"}
# Requests about a job or a backup that ran. There is none, so somebody without
# limits is told that, and somebody with limits is refused before.
NOTHING_RAN = {
    "GET /backups/{backup_id}",
    "GET /backups/{backup_id}/download",
    "GET /backups/jobs/{job_id}",
    "GET /jobs/{job_id}",
    "POST /jobs/status",
}
# Requests about other records that take more than a request to make. A refusal
# can be about the record here, and proves nothing. What other tests hold:
NOT_MADE_UP = {
    # `test_archive_preview_restricted_empty_key_denies_before_destination_reads`
    # for a key without a memory space, and for a viewer
    # `test_archive_http_native_viewer_and_read_only_key_can_read_own_status`.
    "an uploaded archive": {"POST /archive-imports/check"},
    # Whoever started a check may read its counts and digests, with any of their
    # credentials. For a session or another key, after the first was revoked:
    # `test_archive_http_native_other_current_credential_reads_after_origin_revocation`.
    # For a key that may not use any space anymore:
    # `test_archive_http_native_empty_current_destination_grants_block_post_replay`.
    "what the check of an archive counted": {"GET /archive-imports/{run_id}"},
    # `test_a_narrowed_key_is_refused` for a key. Anybody else needs an invitation
    # to their own address, which `test_access_writes` is about.
    "an invitation that was sent": {"POST /invitations/{token}/accept"},
    # `test_memory_eval_admission` for the owner of an experiment and for the
    # role, and `test_validation_route_re_resolves_owner` for a candidate.
    "an experiment that was run": {
        "POST /memory/eval/assignments",
        "POST /memory/eval/candidates/{candidate_id}/validate",
        "POST /memory/eval/experiments/{experiment_id}/attempts/{attempt_id}/admit",
        "POST /memory/eval/experiments/{experiment_id}/consolidate",
    },
}
# What the server knows about itself, which is the same for everybody.
THE_SERVER_ITSELF = {"GET /ingestion/import-adapters"}
# Tools that answer with counts, jobs and the IDs that they were asked about.
COUNTING_TOOLS = {"cite", "crawl_docs"}
# What reading a memory or an entry counts on it.
READ_COUNTS = {"last_recalled_at", "last_used_at", "retrieval_count"}
# Everything else that a viewer's requests write: who they are and where they are
# signed in, and what the server logs, counts and indexes.
ROWS_OF = "rows of "
A_VIEWERS_OWN = {
    f"{ROWS_OF}{table}"
    for table in (
        "users",
        "user_sessions",
        "login_history",
        "audit_logs",
        "memory_usage_events",
        "raw_lexical_states",
        "telemetry_rollups",
        "device_authorization_requests",
    )
}
# Whoever founds an organization is its first member.
FOUNDING = {f"{ROWS_OF}{table}" for table in ("organizations", "organization_members")}
A_JOB = "the job "
HOLDS_MEMORY = {"raw_captures", "entity"}
# The table is cut into parts, so that the runs of CI can share them.
PARTS = 4


class Field(NamedTuple):
    name: str
    place: str
    schema: dict[str, Any]
    required: bool


class Operation(NamedTuple):
    name: str
    method: str
    path: str
    area: str
    fields: list[Field]
    shows_text: bool


type Request = dict[tuple[str, str], Any]


class Answer(NamedTuple):
    status: int
    text: str
    route: str
    changed: set[str]

    @property
    def shown(self) -> set[str]:
        return {place for place, word in WORDS.items() if word in self.text}


class Each(tuple[str, ...]):
    """IDs of several kinds for a field that takes any of them."""

    __slots__ = ()


class Jobs(Queue):
    """Also says which jobs it was given."""

    given: ClassVar[set[str]] = set()

    def __getattribute__(self, name: str) -> Any:
        if name.startswith("enqueue_"):
            Jobs.given.add(f"{A_JOB}{name.removeprefix('enqueue_')}")
        return super().__getattribute__(name)


class Caller(NamedTuple):
    """Somebody with limits: what they may read and store, and what they ask about."""

    credential: Callable[[SimpleNamespace], Awaitable[str]]
    reads: set[str]
    stores: set[str]
    about: str
    project: str
    # A place that is open to them, in the project that is shared.
    at_home: str = ""

    @property
    def is_viewer(self) -> bool:
        return self.stores is A_VIEWERS_OWN

    def oversteps(self, operation: Operation, changed: set[str]) -> set[str]:
        """Where they changed more than they may.

        Only a viewer is held to it in every table and for every job.
        """
        memory = {place for place in changed if not place.startswith((ROWS_OF, A_JOB))}
        founded = FOUNDING if operation.name == "POST /orgs" else set()
        return (changed - founded if self.is_viewer else memory) - self.stores


def key(space: str = "", project: str = "") -> Callable[[SimpleNamespace], Awaitable[str]]:
    """Ada's key, held to one memory space or to one project."""

    async def create(app: SimpleNamespace) -> str:
        spaces = {"private": [("private", app.ada)], "shared": [("project", app.shared)]}
        _, token = await api_key(
            app,
            app.ada,
            projects=[getattr(app, project)] if project else None,
            scopes=("api:read", "api:write", "mcp"),
            spaces=spaces.get(space),
        )
        return token

    return create


async def signed_in(app: SimpleNamespace, user: str) -> str:
    session, organization = uuid4(), UUID(app.id)
    token = create_access_token(
        user_id=UUID(user), organization_id=organization, session_id=session
    )
    await create_session_record(
        user_id=UUID(user),
        token=token,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        session_id=session,
        organization_id=organization,
    )
    return token


CALLERS = {
    # What names no scope is work, and goes by project.
    "her key for her own memory": Caller(
        key("private"),
        {OPEN, "private", *WORK},
        {"private", *WORK, "work"},
        "shared",
        "shared",
        at_home="private",
    ),
    "her key for a project's memory": Caller(
        key("shared"),
        {OPEN, "shared", *WORK},
        {"shared", *WORK, "work"},
        "private",
        "other",
        at_home="shared",
    ),
    # Bound to a project, a key loses the other projects and nothing else.
    "her key for a project": Caller(
        key(project="shared"),
        {OPEN, "private", "shared", "team", "work in shared"},
        {"private", "shared", "team", "work in shared"},
        "other",
        "other",
        at_home="shared",
    ),
    "another member": Caller(
        lambda app: signed_in(app, app.grace),
        {OPEN, "shared", "team", "work in shared"},
        {"shared", "team", "work in shared", "work", "her own"},
        "private",
        "other",
        at_home="shared",
    ),
    "a viewer": Caller(
        lambda app: signed_in(app, app.vic),
        {OPEN, *MEMORY[1:], *WORK},
        A_VIEWERS_OWN,
        "shared",
        "shared",
    ),
}


def plain(schema: Any, models: dict[str, Any]) -> dict[str, Any]:
    """What a field takes, without the name of its model or the choice of nothing."""
    while True:
        if name := schema.get("$ref"):
            schema = models[name.rpartition("/")[2]]
        elif parts := schema.get("anyOf") or schema.get("allOf"):
            schema = next(part for part in parts if part.get("type") != "null")
        else:
            return schema


async def operations(app: FastAPI, tools: SibylMCPServer) -> list[Operation]:
    """Every route and every tool, as the server describes them."""
    described = app.openapi()
    models = described["components"]["schemas"]
    found = []
    for path, methods in described["paths"].items():
        for method, operation in methods.items():
            fields = [
                Field(
                    parameter["name"],
                    parameter["in"],
                    {**parameter["schema"], **plain(parameter["schema"], models)},
                    parameter.get("required", False),
                )
                for parameter in operation.get("parameters", ())
                if parameter["in"] in {"path", "query"}
            ]
            for body in operation.get("requestBody", {}).get("content", {}).values():
                model = plain(body["schema"], models)
                fields += [
                    Field(
                        name,
                        "body",
                        {**schema, **plain(schema, models)},
                        name in model.get("required", ()),
                    )
                    for name, schema in model.get("properties", {}).items()
                ]
            answers = [
                body.get("schema")
                for answer in operation["responses"].values()
                for body in answer.get("content", {}).values()
            ]
            found.append(
                Operation(
                    f"{method.upper()} {path}",
                    method.upper(),
                    path,
                    operation.get("tags", [""])[0],
                    fields,
                    not TEXTS.isdisjoint(fields_of(answers, models)),
                )
            )
    for tool in await tools.list_tools():
        needed = tool.input_schema.get("required", ())
        fields = [
            Field(name, "body", {**schema, **plain(schema, {})}, name in needed)
            for name, schema in tool.input_schema["properties"].items()
        ]
        shows_text = tool.name not in COUNTING_TOOLS
        found.append(Operation(f"MCP {tool.name}", "MCP", tool.name, "mcp", fields, shows_text))
    return found


def values(app: SimpleNamespace, about: str, project: str) -> dict[str, Any]:
    """What a field with this name holds, in requests about one place and one project.

    A name with an area before it goes first, and None leaves an optional field out.
    """
    scope, scope_key = app.scopes[about]
    capture, row, neighbour = app.captures[about], app.rows[about], app.neighbours[about]
    someone, something, digest = app.grace, str(uuid4()), "a" * 64
    link_to, day = "https://example.test/1", "2026-01-01T00:00:00Z"
    return {
        # Entries, captures and what was made from them.
        **dict.fromkeys(
            ("entity_id", "entity_ids", "decision_ids", "related_to", "cited_ids"), row
        ),
        "neighbours": neighbour,
        "search.entity_ids": neighbour,
        "mcp.entity_ids": neighbour,
        "graph.entity_id": neighbour,
        "mcp.entity_id": Each(
            (row, capture, app.tasks[project], app.epics[project], project, app.manual)
        ),
        "mcp.task_id": Each((app.tasks[project], app.epics[project])),
        "mcp.memory_id": capture,
        "mcp.memory_ids": Each((capture, row)),
        "mcp.fields": {"description": TEXT},
        **dict.fromkeys(OTHER_MEMORIES, capture),
        "derived_id": row,
        **dict.fromkeys(("source_id", "source_ids", "capture_id"), capture),
        **dict.fromkeys(("candidate_id",), app.candidates[about]),
        "import_id": app.imports[about],
        "task_id": app.tasks[project],
        "task_ids": app.tasks[project],
        "epic_id": app.epics[project],
        "prefix": Each((capture, row)),
        "resolve.entity_type": Each(("raw_memory", "rule")),
        "artifact_ids": None,
        # Pages of documentation.
        **dict.fromkeys(("sources.source_id", "rag.source_id"), app.manual),
        **dict.fromkeys(("search.source_id", "mcp.source_id"), None),
        "document_id": app.page,
        **dict.fromkeys(("url", "source_url", "evidence_url"), link_to),
        "rag.url": app.page_url,
        # Where it goes.
        **dict.fromkeys(("memory_scope", "target_memory_scope", "promote_to_scope"), scope),
        "target_scope": scope,
        **dict.fromkeys(("scope_key", "target_scope_key", "promote_to_scope_key"), scope_key),
        **dict.fromkeys(("project", "project_id", "project_ids"), project),
        **dict.fromkeys(("search.project_ids", "search.assignee", "mcp.assignee"), None),
        "project-members.project_id": app.records[project],
        "project-settings.project_id": app.records[project],
        "auth.project_ids": None,
        "bots.project_ids": None,
        "team_id": app.everybodys_team,
        "slug": app.slug,
        # People and other records.
        **dict.fromkeys(("user_id", "principal_id", "target_principal_id"), someone),
        "sponsor_user_id": someone,
        "owner_principal_id": app.ada,
        "space_id": app.space_of_other,
        "invitation_id": something,
        "project-members.user_id": Each((app.owen, app.vic if project == app.other else app.grace)),
        "bot_id": app.bot,
        "bots.api_key_id": app.bots_key,
        "api_key_id": app.her_other_key,
        "artifact_id": app.artifact,
        "artifacts.expected_revision": 1,
        **dict.fromkeys(("session_id", "run_id", "backup_id"), something),
        **dict.fromkeys(("job_id", "job_ids", "experiment_id", "attempt_ids"), something),
        **dict.fromkeys(("issuer_id", "arm_id", "family_id", "group_id", "reason_id"), something),
        "id": something,
        "organization_id": app.id,
        "attempt_id": uuid4().hex,
        "auth.user_id": None,
        "email": "someone@example.test",
        # What somebody writes.
        **dict.fromkeys(("query", "goal"), FIND),
        **dict.fromkeys(("why", "until", "reason", "body", "text"), TEXT),
        **dict.fromkeys(("name", "title", "description", "note"), TEXT),
        "net.name": None,
        **dict.fromkeys(("raw_content", "revised_content", "learnings"), TEXT),
        "content": f"Decision: {TEXT} must always page by cursor.",
        "search": FIND.lower(),
        "teams.slug": f"team-{uuid4().hex[:8]}",
        "orgs.slug": app.slug,
        "channel": "reviews",
        "subject": SUBJECT,
        "beneficiary": "grace",
        "mechanism": "A mechanism",
        "continuity.reason_id": Each((REASON, "another-reason")),
        **dict.fromkeys(("to", "assignee"), "@grace"),
        **dict.fromkeys(("current_password", "new_password"), PASSWORD),
        "metadata": {"note": TEXT},
        "preferences": {"theme": "neon"},
        "source_uri": str(app.notes),
        "adapter_name": "document_file",
        "action": "revise",
        "skip_conflicts": True,
        "expected_revision": 1,
        **dict.fromkeys(
            ("continuity.expected_revision", "tasks.expected_revision", "mcp.expected_revision"),
            None,
        ),
        # The rest is refused before anybody reads it, but it has to be there.
        **dict.fromkeys(("revision", "experiment_revision", "task_revision", "version"), "1"),
        **dict.fromkeys(("task_sha256", "memory_pack_sha256", "checker_sha256"), digest),
        **dict.fromkeys(("controller_policy_sha256", "oracle_sha256"), digest),
        **dict.fromkeys(("evaluator_sha256", "runtime_sha256"), digest),
        "image": f"sha256:{digest}",
        **dict.fromkeys(("receipt_base64", "outcome_base64"), "e30="),
        **dict.fromkeys(("transcript_base64", "episode_base64"), "e30="),
        "artifacts.revision": 1,
        "created_at": day,
        "admin.entities": [],
        "admin.relationships": [],
        "cypher": "SELECT name FROM entity LIMIT 1;",
        "wait": 0,
        "key": "openai_api_key",
        "token": "a-token",
        "model_alias": llm_entries()[0].alias,
        "provider_name": "a-provider",
        "principal_type": "user",
        "monthly_user_tokens": 1000,
        "embedding_model": "text-embedding-3-small",
        "max_sections": 1,
    }


# Fields that name another memory beside the one that a request is about.
OTHER_MEMORIES = ("replacement_source_id", "duplicate_of_source_id", "other_memory_id")


class Requests:
    """The requests for an operation, with values for its fields."""

    def __init__(self, app: SimpleNamespace, caller: Caller) -> None:
        project = getattr(app, caller.project)
        self.values = values(app, caller.about, project)
        self.open = values(app, caller.at_home, app.shared) if caller.at_home else {}
        self.models = app.api.openapi()["components"]["schemas"]
        self.scope_keys = {"project": project, "team": app.everybodys_team}
        self.nameless: set[str] = set()

    def known(self, area: str, name: str) -> Any:
        return self.values.get(f"{area}.{name}", self.values.get(name))

    def required(self, area: str, field: Field) -> Any:
        """The value of a field that has to be there. Such a scope key is a project's."""
        value = self.value(area, field.name, field.schema)
        is_missing_key = value is None and field.name.endswith("scope_key")
        return self.scope_keys["project"] if is_missing_key else value

    def value(self, area: str, name: str, schema: dict[str, Any]) -> Any:
        schema = plain(schema, self.models)
        for known in (f"{area}.{name}", name):
            if known in self.values:
                value = self.values[known]
                if isinstance(value, Each):
                    value = value[0]
                if value is not None and value not in schema.get("enum", [value]):
                    value = schema["enum"][0]
                listed = schema.get("type") == "array" and not isinstance(value, list | None)
                return [value] if listed else value
        if "enum" in schema or "const" in schema:
            return schema["enum"][0] if "enum" in schema else schema["const"]
        if parts := schema.get("properties"):
            needed = schema.get("required", ())
            return {
                part: self.value(area, part, inner)
                for part, inner in parts.items()
                if part in needed or self.values.get(part) is not None
            }
        match schema.get("type"):
            case "array":
                return [self.value(area, name, schema["items"])]
            case "integer" | "number":
                return max(1, schema.get("minimum", 1))
            case "boolean":
                return True
        self.nameless.add(name)
        return None

    def of(self, operation: Operation) -> Iterator[Request]:
        """The fields that it needs, then those with a value, then each choice.

        The booleans are the other way around once, and for each scope, so that
        one that stores or includes something does.
        """
        area, fields = operation.area, operation.fields
        needed = {field[:2]: self.required(area, field) for field in fields if field.required}
        known = needed | {
            field[:2]: self.value(area, field.name, field.schema)
            for field in fields
            if not field.required and self.known(area, field.name) is not None
        }
        several = {
            field[:2]: each
            for field in fields
            for each in [self.known(area, field.name)]
            if isinstance(each, Each)
        }
        kinds = [
            {**known, **dict(zip(several, ids, strict=True))}
            for ids in itertools.product(*several.values())
        ]
        turned = known | turned_booleans(operation)
        chosen = [
            asked | choice
            for choice, is_scope in self.choices(operation)
            for asked in (*kinds, *([turned] if is_scope else []))
        ]
        yield from (needed, *kinds, turned, *chosen)

    def choices(self, operation: Operation) -> Iterator[tuple[Request, bool]]:
        """Each choice for a field, and whether it is a scope and has its key with it."""
        for field in operation.fields:
            choices = field.schema.get("enum", ())
            key_of = field.name.replace("memory_", "") + "_key"
            keys = [other[:2] for other in operation.fields if other.name == key_of]
            is_scope = field.name.endswith("scope") and bool(keys)
            for choice in choices:
                scope_key = {key: self.scope_keys.get(choice) for key in keys if is_scope}
                yield {field[:2]: choice, **scope_key}, is_scope

    def at_home(self, operation: Operation) -> Iterator[Request]:
        """Requests about a place that is open to the caller.

        One names no place, and the others each name one other memory, or go to
        one other scope, that is closed.
        """
        if not self.open:
            return
        closed, self.values = self.values, self.open
        request = {
            field[:2]: self.value(operation.area, field.name, field.schema)
            for field in operation.fields
            if field.required or self.known(operation.area, field.name) is not None
        }
        self.values = closed
        named = {field[:2] for field in operation.fields if field.required}
        needed = {field: request[field] for field in named}
        yield needed | turned_booleans(operation)
        others = [field[:2] for field in operation.fields if field.name in OTHER_MEMORIES]
        yield request | dict.fromkeys(others)
        # A tool takes another memory only for a correction that lets that one count.
        naming = {
            field[:2]: "superseded"
            for field in operation.fields
            if field.name == "action" and "superseded" in field.schema.get("enum", ())
        }
        for other in others:
            yield request | naming | dict.fromkeys(others) | {other: closed[other[0]]}
        for choice, is_scope in self.choices(operation):
            if is_scope:
                yield request | choice


def turned_booleans(operation: Operation) -> Request:
    """The optional ones, each the other way around."""
    return {
        field[:2]: not field.schema.get("default")
        for field in operation.fields
        if field.schema.get("type") == "boolean" and not field.required
    }


def fitting(app: SimpleNamespace, operation: Operation, request: Request) -> Request:
    """The request without what a tool refuses beside its action, before it reads anything."""
    given = {name: value for (name, _place), value in request.items()}
    action = given.get("action")
    if operation.name == "MCP change_task":
        changes = _EPIC_CHANGES if given["task_id"] in app.epics.values() else _TASK_CHANGES
        fits = changes.get(action, ("", frozenset()))[1] | {"task_id"}
    elif operation.name == "MCP correct_memory":
        fits = {"memory_id", "reason", *_CORRECTION_NEEDS.get(action, ())}
    elif operation.name == "MCP crawl_docs":
        fits = _SOURCE_CHANGES[action]
    else:
        return request
    kept = {"action", "idempotency_key", *fits}
    return {field: value for field, value in request.items() if field[0] in kept}


def each_once(requests: Iterable[Request]) -> list[Request]:
    """The different ones, without the fields that have no value."""
    different: list[Request] = []
    for request in requests:
        request = {field: value for field, value in request.items() if value is not None}
        if request not in different:
            different.append(request)
    return different


@pytest.fixture
async def server(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> SimpleNamespace:
    """The whole API and all tools, with the stores of the tests."""
    app = read
    app.api = create_api_app()

    async def auth_client() -> Any:
        return app.auth

    stores = {
        "surreal_auth_client_scope": auth_common.surreal_auth_client_scope,
        "get_shared_surreal_auth_client": auth_client,
        "get_shared_surreal_content_client": content_client.get_shared_surreal_content_client,
    }
    for name in [name for name in sys.modules if name.partition(".")[0] in {"sibyl", "sibyl_core"}]:
        for store in stores.keys() & vars(sys.modules[name]).keys():
            monkeypatch.setattr(sys.modules[name], store, stores[store])
    find = socket.getaddrinfo

    def find_no_other_server(host: Any, *arguments: Any, **named: Any) -> Any:
        if host in {None, "localhost", "127.0.0.1"}:
            return find(host, *arguments, **named)
        raise socket.gaierror(f"This test asks no other server: {host}")

    async def vector(_query: str) -> tuple[list[float], dict[str, Any]]:
        return app.vector, app.space

    line = LogEntry(datetime.now(UTC), "api", "info", WORDS["the server's log"])
    monkeypatch.setattr(socket, "getaddrinfo", find_no_other_server)
    monkeypatch.setattr(rag_routes, "embed_query_with_metadata", vector)
    monkeypatch.setattr(
        rag_routes, "get_crawled_document_for_org", surreal_content.get_crawled_document_for_org
    )
    monkeypatch.setattr(LogBuffer, "tail", lambda *_, **__: [line])
    monkeypatch.setattr(rate_limit.limiter, "enabled", False)
    monkeypatch.setattr(job_queue, "get_queue", Jobs)
    monkeypatch.setattr(
        "sibyl_core.runtime_ports._source_authority_resolver", resolve_source_authority
    )
    monkeypatch.setattr(settings, "source_import_dir", tmp_path)

    async def api(scope: Any, receive: Any, send: Any) -> None:
        await app.api(scope, receive, send)
        route = getattr(scope.get("route"), "path", "")
        app.route = re.sub(r":\w+}", "}", route)

    app.app = FastAPI()
    app.app.mount("/api", api)
    app.tools = SibylMCPServer("test")
    register_tools(app.tools)
    app.act_with = lambda token: monkeypatch.setattr(
        mcp_context, "get_access_token", lambda: SimpleNamespace(token=token)
    )
    app.files = tmp_path
    app.notes = tmp_path / "notes.md"
    app.notes.write_text(f"# Notes\n\n{TEXT}\n")
    await let_ada_do_everything(app)
    await write_everywhere(app)
    return app


async def let_ada_do_everything(app: SimpleNamespace) -> None:
    """Only the limits of her keys hold Ada back, and only his role holds Vic back."""
    await app.auth.execute_query(
        "UPDATE organization_members SET role = 'owner' WHERE user_id = $ada; "
        "UPDATE users SET is_admin = true WHERE uuid = $ada; "
        "UPDATE project_members SET role = 'project_owner' WHERE user_id = $ada; "
        "UPDATE organizations SET name = $text WHERE uuid = $organization; "
        "UPDATE teams SET name = $text WHERE organization_id = $organization;",
        ada=app.ada,
        organization=app.id,
        text=TEXT,
    )
    password = hash_password(PASSWORD)
    await app.auth.execute_query(
        "UPDATE users SET name = $text, password_salt = $salt, password_hash = $hash, "
        "password_iterations = $iterations WHERE uuid IN $users;",
        users=[app.ada, app.grace, app.vic],
        text=TEXT,
        salt=password.salt_hex,
        hash=password.hash_hex,
        iterations=password.iterations,
    )
    projects = await app.auth.execute_query(
        "SELECT graph_project_id, uuid FROM projects WHERE organization_id = $org;", org=app.id
    )
    app.records = {row["graph_project_id"]: row["uuid"] for row in projects}
    members = ((app.shared, app.grace), (app.shared, app.vic), (app.other, app.vic))
    await app.auth.execute_query(
        "UPDATE projects SET owner_user_id = $ada WHERE uuid IN $projects; "
        "DELETE project_members WHERE user_id != $ada AND project_id IN $projects;",
        ada=app.ada,
        projects=[app.records[app.shared], app.records[app.other]],
    )
    for project, user in members:
        await app.auth.execute_query(
            "CREATE project_members CONTENT $member;",
            member={
                "uuid": str(uuid4()),
                "organization_id": app.id,
                "project_id": app.records[project],
                "user_id": user,
                "role": "project_contributor",
            },
        )
    for project, place in ((app.shared, WORK[0]), (app.other, WORK[1])):
        name = f"{FIND} {WORDS[place]}"
        await app.graph.entity_manager.update(project, {"name": name})
        await app.auth.execute_query(
            "UPDATE projects SET name = $name WHERE uuid = $project;",
            name=name,
            project=app.records[project],
        )


async def write_everywhere(app: SimpleNamespace) -> None:
    """Keep the word of each place there, in every kind of row that has text."""
    app.scopes = {
        "private": ("private", None),
        "shared": ("project", app.shared),
        "other": ("project", app.other),
        "team": ("team", app.everybodys_team),
    }
    app.captures, app.candidates, app.rows, app.neighbours, app.imports = {}, {}, {}, {}, {}
    free = await signed_in(app, app.ada)
    everybody = {"memory_scope": "organization"}
    for place, (scope, scope_key) in app.scopes.items():
        word = f"{FIND} {WORDS[place]}"
        durable = f"Decision: {word} is durable working knowledge of this project."
        of_its_project = {"project_id": scope_key} if scope == "project" else {}

        pending = {"review_state": "pending", "candidate_kind": "decision", "confidence": 1}
        kept = {"agent_memory": {"agent": "an-agent", "file": word}}
        for captures, metadata in ((app.captures, kept), (app.candidates, pending)):
            memory = await remember_raw_memory(
                organization_id=app.id,
                principal_id=app.ada,
                source_id=f"agent-memory:{uuid4().hex}",
                capture_surface="reflection_candidate" if metadata is pending else None,
                title=word,
                raw_content=durable,
                memory_scope=scope,
                scope_key=scope_key,
                tags=[word],
                metadata={"note": word, **of_its_project, **metadata},
                provenance={"file": word},
                accessible_projects=[app.shared, app.other],
                accessible_teams=[app.everybodys_team],
                embedding_provider=None,
            )
            captures[place] = memory.id
        audience = {
            "memory_scope": scope,
            **({"principal_id": app.ada} if scope == "private" else {"scope_key": scope_key}),
            **of_its_project,
        }
        app.rows[place] = await add(
            app, EntityType.RULE, word, description=word, content=durable, metadata=audience
        )
        app.neighbours[place] = await add(app, EntityType.PATTERN, TEXT, metadata=everybody)
        await link(app, app.neighbours[place], app.rows[place], RelationshipType.RELATED_TO)
        if scope == "team":
            app.imports[place] = app.imports["shared"]
            continue
        notes = app.files / f"{WORDS[place]}.md"
        notes.write_text(f"# {word}\n\n{durable}\n")
        imported = await ask(
            app,
            free,
            "POST",
            "/ingestion/imports",
            source_uri=str(notes),
            adapter_name="document_file",
            target_memory_scope=scope,
            target_scope_key=scope_key,
            promotion_preview_approved=True,
            options={"collection": word, "title": word},
        )
        app.imports[place] = imported["import_id"]

    app.tasks, app.epics = {}, {}
    for place, project in (("work in shared", app.shared), ("work in other", app.other)):
        word = f"{FIND} {WORDS[place]}"
        details = {"project_id": project, "status": "doing", "assignees": ["@vic"]}
        of_the_project = {"metadata": details, "content": word}
        app.tasks[project] = await add(app, EntityType.TASK, word, **of_the_project)
        app.epics[project] = await add(app, EntityType.EPIC, word, **of_the_project)
        await ask(app, free, "POST", f"/tasks/{app.tasks[project]}/notes", content=word)
        await ask(app, free, "POST", f"/tasks/{app.tasks[project]}/block", reason=word)
        about = {"project_id": project, "subject": SUBJECT, "revision": "1"}
        source = "https://example.test/1"
        await ask(app, free, "POST", "/continuity/subjects", **about, source_url=source)
        reason = {"reason_id": REASON, "why": word, "until": word, "beneficiary": "grace"}
        await ask(app, free, "POST", "/continuity/reasons", **about, **reason)
    await ask(app, free, "POST", "/net/messages", channel="reviews", body=TEXT)
    made = await ask(app, free, "POST", "/bots", name=TEXT)
    app.bot = made["id"]
    made = await ask(app, free, "POST", f"/bots/{app.bot}/keys", name=TEXT)
    app.bots_key = made["id"]
    made = await ask(app, free, "POST", "/auth/api-keys", name=TEXT)
    app.her_other_key = made["id"]
    space = {"memory_scope": "project", "scope_key": app.other}
    made = await ask(app, free, "POST", "/memory/spaces", name=TEXT, **space)
    app.space_of_other = made["id"]
    its_text = f"{FIND} {WORDS[ARTIFACT]}"
    made = await ask(app, free, "POST", "/artifacts", title=its_text, content=its_text)
    app.artifact = made["artifact_id"]

    app.page_url = "https://example.test/manual/1"
    made = await ask(app, free, "POST", "/sources", name=TEXT, url="https://example.test/manual")
    app.manual = made["id"]
    page = await surreal_content.save_crawled_document_record(
        None,
        document=CrawledDocumentRecord(
            source_id=UUID(app.manual),
            url=app.page_url,
            organization_id=UUID(app.id),
            title=TEXT,
            raw_content=TEXT,
            content=TEXT,
            has_code=True,
        ),
    )
    app.page = str(page.id)
    app.space, _ = await rag_routes.get_embedding_service().chunk_embedding_metadata()
    app.vector = [1.0, *[0.0] * (int(app.space["dimensions"]) - 1)]
    await surreal_content.save_document_chunks(
        None,
        chunks=[
            DocumentChunkRecord(
                document_id=page.id,
                chunk_index=number,
                content=TEXT,
                organization_id=UUID(app.id),
                source_id=UUID(app.manual),
                chunk_type=kind,
                embedding=app.vector,
                embedding_metadata=dict(app.space),
            )
            for number, kind in enumerate(ChunkType)
        ],
    )


async def ask(app: SimpleNamespace, token: str, method: str, path: str, **body: Any) -> Any:
    request = {(name, "body"): value for name, value in body.items() if value is not None}
    status, text, _ = await send(app, token, Operation("", method, path, "", [], False), request)
    assert status < 300, text
    return json.loads(text)


async def send(
    app: SimpleNamespace, token: str | None, operation: Operation, request: Request
) -> tuple[int, str, str]:
    """The status and the text of the answer, and the route that gave it."""
    parts: dict[str, dict[str, Any]] = {"path": {}, "query": {}, "body": {}}
    for (name, place), value in request.items():
        parts[place][name] = value
    if operation.method == "MCP":
        app.act_with(token)
        try:
            answer = await app.tools.call_tool(operation.path, parts["body"])
        except Exception as refused:  # A tool says no with an error.
            return 403, str(refused), operation.path
        return 200, str(answer), operation.path
    path = operation.path
    for name, value in parts["path"].items():
        path = path.replace(f"{{{name}}}", str(value))
    transport = httpx.ASGITransport(app=app.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://net.test",
        headers={"Authorization": f"Bearer {token}"} if token else {},
        timeout=60,
    ) as client:
        answer = await client.request(
            operation.method,
            f"/api{path}",
            params=parts["query"],
            json=None if operation.method == "GET" else parts["body"],
        )
    return answer.status_code, answer.text, app.route


class Stores:
    """The rows of all three databases, to see what a request changed and undo it.

    The tests share a live server, and what others left there is not read.
    """

    def __init__(self, app: SimpleNamespace) -> None:
        self.app = app
        self.clients = (app.auth, app.content, app.graph.client)
        self.others: list[str] = []
        self.selections: list[str] = []
        self.rows: dict[tuple[int, str], dict[str, Any]] = {}
        self.places = {scope: place for place, scope in app.scopes.items()}
        self.work = dict(zip((app.shared, app.other), WORK, strict=True))

    async def open(self) -> Stores:
        organizations = await self.app.auth.execute_query("SELECT VALUE uuid FROM organizations;")
        self.others = [uuid for uuid in organizations if uuid != self.app.id]
        for client in self.clients:
            [described] = content_client.normalize_records(
                await client.execute_query("INFO FOR DB;")
            )
            tables = ", ".join(
                f"(SELECT * FROM {table} WHERE organization_id NOT IN $others)"  # noqa: S608
                for table in described["tables"]
            )
            self.selections.append(f"RETURN array::flatten([{tables}]);")
        self.rows = await self.read()
        Jobs.given.clear()
        return self

    async def read(self) -> dict[tuple[int, str], dict[str, Any]]:
        await drain_pending_exposure_stamps()
        return {
            (number, str(row["id"])): row
            for number, client in enumerate(self.clients)
            for row in await client.execute_query(self.selections[number], others=self.others)
        }

    def place_of(self, table: str, row: dict[str, Any]) -> str:
        """Where a memory or an entry belongs, or the table of any other row.

        A memory or an entry without a scope is work, and a project is its own.
        """
        if table not in HOLDS_MEMORY:
            return f"{ROWS_OF}{table}"
        fields = {**row, **(row.get("attributes") or {})}
        if scope := fields.get("memory_scope"):
            scope_key = None if scope == "private" else fields.get("scope_key")
            if scope == "private" and self.app.grace in {
                fields.get("principal_id"),
                fields.get("scope_key"),
            }:
                return "her own"
            return self.places.get((scope, scope_key), f"{scope} {scope_key}")
        return self.work.get(str(fields.get("project_id") or fields.get("uuid")), "work")

    async def undo(self) -> set[str]:
        """Put every row back, and say where one was changed."""
        now = await self.read()
        jobs = {*Jobs.given}
        Jobs.given.clear()
        ids = {row for row in {*self.rows, *now} if self.rows.get(row) != now.get(row)}
        if not ids:
            return jobs
        changed = (
            jobs
            | {
                self.place_of(row[1].partition(":")[0], rows[row])
                for row in ids
                if without_read_counts(self.rows.get(row)) != without_read_counts(now.get(row))
                for rows in (self.rows, now)
                if row in rows
            }
            | self.newly_named(ids, now)
        )
        while ids:
            left = {row for row in ids if not await self.put_back(row, now.get(row))}
            assert len(left) < len(ids), f"These rows can't be put back: {left}"
            ids = left
        access_session_cache.clear()
        self.rows = await self.read()
        return changed

    def newly_named(
        self, ids: set[tuple[int, str]], now: dict[tuple[int, str], dict[str, Any]]
    ) -> set[str]:
        """The places of the memories that a changed memory or entry refers to since.

        Its own source ID is a label that its writer may choose.
        """
        texts = [
            tuple(str({**(rows.get(row) or {}), "source_id": ""}) for rows in (self.rows, now))
            for row in ids
            if row[1].partition(":")[0] in HOLDS_MEMORY
        ]
        return {
            place
            for place, capture in self.app.captures.items()
            if any(capture in after and capture not in before for before, after in texts)
        }

    async def put_back(self, row: tuple[int, str], now: dict[str, Any] | None) -> bool:
        """Whether it was possible yet: some rows only go before or after others."""
        client, before = self.clients[row[0]], self.rows.get(row)
        try:
            if before is None:
                await client.execute_query("DELETE $id;", id=(now or {})["id"])
            elif now is None and "out" in before:
                table = row[1].partition(":")[0]
                await client.execute_query(f"INSERT RELATION INTO {table} $row;", row=before)
            else:
                await client.execute_query("UPSERT $id CONTENT $row;", id=before["id"], row=before)
        except Exception:
            return False
        return True


def without_read_counts(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """A row without what reading it counts, and without a count of nothing."""
    if row is None:
        return None
    return {
        name: without_read_counts(value) if name in {"attributes", "metadata"} else value
        for name, value in row.items()
        if value and name not in READ_COUNTS
    }


class Asked:
    """An operation, what somebody with limits is answered, and what that proves."""

    def __init__(self, app: SimpleNamespace, stores: Stores, operation: Operation) -> None:
        self.app, self.stores, self.operation = app, stores, operation
        self.requests: list[Request] = []

    async def answer(self, token: str | None, request: Request) -> Answer:
        status, text, route = await send(self.app, token, self.operation, request)
        reads = self.operation.method == "GET"
        return Answer(status, text, route, set() if reads else await self.stores.undo())

    async def proves_nothing(self, answers: list[Answer], caller: Caller, free: str) -> str:
        """Why the answers don't say whether the limits were asked for."""
        operation = self.operation
        if any(not answer.route for answer in answers):
            return "no route answers it"
        if all(answer.route != operation.path for answer in answers):
            return ""  # Another route takes its path, so nobody gets here.
        asked = [
            (request, answer)
            for request, answer in zip(self.requests, answers, strict=True)
            if answer.status not in {400, 422} and answer.status < 500
        ]
        if not asked:
            for request, answer in zip(self.requests, answers, strict=True):
                if (await self.answer(None, request)).status != answer.status:
                    return f"every request is a bad one: {answers[-1].text}"
            return ""  # Whoever asks, so there is no caller to have limits.
        refused = [(request, answer) for request, answer in asked if answer.status >= 400]
        if refused == asked:
            if operation.method == "DELETE":
                return ""
            for request, answer in refused:
                status = (await self.answer(free, request)).status
                if status < 400 or (operation.name in NOTHING_RAN and status != answer.status):
                    return ""
            for request, answer in refused:
                if (await self.answer(None, request)).status != answer.status:
                    return f"it refuses everybody: {answer.text}"
            return ""  # Whoever asks.
        if caller.is_viewer or not operation.shows_text or operation.method == "DELETE":
            return ""
        shown: set[str] = set()
        for request in self.requests:
            shown |= (await self.answer(free, request)).shown
            if shown - caller.reads:
                return ""
        if not shown:
            for request, _ in asked:
                if (await self.answer(None, request)).status < 400:
                    return ""  # Whoever asks.
            return "it shows nobody any text"
        return "it shows nobody a memory outside the limits" if shown & {*MEMORY} else ""


@pytest.mark.parametrize("part", range(PARTS))
@pytest.mark.parametrize("name", CALLERS)
async def test_every_route_and_tool_keeps_to_the_limits_of_its_caller(
    server: SimpleNamespace, name: str, part: int
) -> None:
    app, caller = server, CALLERS[name]
    mine, free = await caller.credential(app), await signed_in(app, app.ada)
    requests, stores = Requests(app, caller), await Stores(app).open()
    wrong: dict[str, set[str]] = defaultdict(set)
    unproven = {}
    for operation in (await operations(app.api, app.tools))[part::PARTS]:
        requests.nameless.clear()
        asked = Asked(app, stores, operation)
        asked.requests = each_once(
            fitting(app, operation, request) for request in requests.of(operation)
        )
        at_home = (fitting(app, operation, request) for request in requests.at_home(operation))
        both = each_once([*asked.requests, *at_home])
        answers = [await asked.answer(mine, request) for request in both]
        for answer in answers:
            wrong[f"{operation.name} shows"] |= answer.shown - caller.reads
            wrong[f"{operation.name} changes"] |= caller.oversteps(operation, answer.changed)
        wrong[f"{operation.name} changes"] |= caller.oversteps(operation, await stores.undo())
        about_closed = answers[: len(asked.requests)]
        if requests.nameless:
            unproven[operation.name] = f"these fields have no value: {requests.nameless}"
        elif reason := await asked.proves_nothing(about_closed, caller, free):
            unproven[operation.name] = reason
        await stores.undo()
    wrong = {what: places for what, places in wrong.items() if places}
    for known in THE_SERVER_ITSELF.union(*NOT_MADE_UP.values()):
        unproven.pop(known, None)
    assert (wrong, unproven) == ({}, {})
