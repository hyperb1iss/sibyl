"""Every request that names an entry by its ID asks what opening it asks.

An ID can be guessed, kept from before or read in a log. So a request about an
entry that its caller couldn't open has to answer like one about an ID that
names nothing, and to change nothing, whether it acts on the entry or only
mentions it. One test holds every route and tool to that, and a second one fails
when a field that takes an ID is new and the first doesn't ask about it. Runs on
the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from sibyl.api.app import create_api_app
from sibyl.api.routes import memory as memory_routes
from sibyl.jobs import queue
from sibyl.mcp_tools import context as mcp_context
from sibyl.mcp_tools.boundary import SibylMCPServer
from sibyl.mcp_tools.registration import register_tools
from sibyl.server import create_mcp_server
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.models.entities import EntityType, RelationshipType
from sibyl_core.tools import usage_citation
from sibyl_core.tools.manage import ANALYSIS_ACTIONS, EPIC_ACTIONS, TASK_ACTIONS
from tests.harness.mcp_changes import as_tool
from tests.harness.mcp_client import ask_tool
from tests.test_every_read_agrees_store import (
    NAMED_OR_WRITTEN,
    NO_ENTRIES,
    add,
    fields_of,
    link,
    read as read,  # noqa: PLC0414
    source,
    template,
)
from tests.test_routes_net import (
    api_key,
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414

# A request, after the field that names the entry: what a client sends, or a
# tool and its arguments.
type Rest = tuple[str, str, str, dict[str, Any]]
type Tool = tuple[str, str, dict[str, Any]]
# What was asked, the status and the text of its answer, and the entry it was about.
type Answer = tuple[str, int, str, str]

# Grace maintains the project that every entry is in, and Ada wrote them all.
CALLERS = ("Grace", "Ada's key for the project")
# The fields that name what a synthesis is about.
SOURCES = ("artifact_ids", "decision_ids", "entity_ids", "task_ids", "required_source_ids")
# Requests that say and do the same about an entry that is there and open.
SAYS_NOTHING = {
    "cites knowledge, and neither tasks nor epics": {
        f"{operation} {' '.join(SOURCES)} ({kind})"
        for operation in (
            "MCP synthesis_draft",
            "MCP synthesis_plan",
            "MCP synthesis_verify",
            "POST /synthesis/draft",
            "POST /synthesis/plan",
        )
        for kind in ("epic", "task")
    },
    "doesn't look at the links yet": {
        "POST /memory/promote/preview related_to",
        "POST /memory/reflection/promote/preview related_to",
    },
    "lists the tasks that name it": {"POST /search/explore epic"},
    "takes away what the caller's own task waits for, there or not": {
        "PATCH /tasks/task_<id> remove_depends_on"
    },
    "is about a project": {
        "MCP analyze_tasks detect_cycles entity_id",
        "MCP analyze_tasks prioritize entity_id",
    },
    "compares the word that a message was posted with": {
        "GET /net/feed thread",
        "MCP read_messages thread",
    },
}

# Fields that name something else than an entry, whichever request has them.
OTHER_IDS = {
    "projects, which have roles": {"project_id", "project_ids"},
    "people, their groups and their credentials": {
        "actor_id",
        "actor_user_id",
        "agent_id",
        "api_key_id",
        "bot_id",
        "issuer_id",
        "memory_space_ids",
        "owner_principal_id",
        "principal_id",
        "sponsor_user_id",
        "target_principal_id",
        "team_id",
        "user_id",
    },
    "captures and their spaces, which have a rule of their own": {
        "additional_space_ids",
        "candidate_id",
        "capture_id",
        "derived_id",
        "duplicate_of_source_id",
        "other_memory_id",
        "replacement_source_id",
        "source_ids",
        "space_id",
    },
    "crawled sources, their pages and imports": {"document_id", "import_id", "source_id"},
    "jobs, files, sessions and experiments": {
        "arm_id",
        "artifact_id",
        "attempt_id",
        "attempt_ids",
        "backup_id",
        "experiment_id",
        "family_id",
        "group_id",
        "id",
        "invitation_id",
        "job_id",
        "job_ids",
        "organization_id",
        "reason_id",
        "recipient_organization_id",
        "run_id",
        "session_id",
        "thread_id",
    },
}
# Notes that a request keeps, and that nothing reads an ID from.
KEPT_NOTES = {
    "PATCH /memory/spaces/{space_id} metadata",
    "POST /memory/cite metadata",
    "POST /memory/experience metadata",
    "POST /memory/inspect/{source_id}/corrections metadata",
    "POST /memory/inspect/{source_id}/corrections/preview metadata",
    "POST /memory/spaces metadata",
}
# The exercise of an experiment, which isn't in the graph.
NO_ENTRY = {"POST /memory/eval/assignments task_id"}
# A name that says that a field holds the ID of something, or anything at all.
NAMES_SOMETHING = re.compile(
    r"id|ids|.*_ids?|related_to|.*depends_on|supersedes|epic|parent|thread|prefix|metadata|data"
)
# Tools that do one of several things, and the argument that says which.
CHOICES = {"analyze_tasks": "question", "change_task": "action"}


def get(field: str, path: str, **params: Any) -> Rest:
    return field, "GET", path, {"params": params}


def post(field: str, path: str, **body: Any) -> Rest:
    return field, "POST", path, {"json": body}


def patch(field: str, path: str, **body: Any) -> Rest:
    return field, "PATCH", path, {"json": body}


def syntheses(kind: EntityType, row: str, word: str) -> tuple[list[Rest], list[Tool]]:
    """Every request for a synthesis about ``row``, over REST and as a tool.

    It names the entry in each field that takes an ID. But it cites what a search
    finds, so it has the word of the entry for a goal, in small letters: in an
    answer, the word with a capital is from the entry.
    """
    goal = word.lower()
    field = f"{' '.join(SOURCES)} ({kind.value})"
    about = {
        "goal": goal,
        "max_sections": 1,
        **{name: [row] for name in SOURCES[:-1]},
        "required_sections": [{"title": goal, "required_source_ids": [row]}],
    }
    return (
        [post(field, path, **about) for path in ("/synthesis/plan", "/synthesis/draft")],
        [
            (field, tool, about)
            for tool in ("synthesis_plan", "synthesis_draft", "synthesis_verify")
        ],
    )


def own_rows(candidates: list[list[str]], other_project: str) -> SimpleNamespace:
    """Rows of the caller, for the requests that change one or put it to use.

    Only the candidates are there already. `Caller.answer` makes any other one
    for the first request that has its name.
    """
    names = ("task", "other_task", "rule", "capture", "corrected", "replacement")
    return SimpleNamespace(
        **{name: f"{{own {name}}}" for name in names},
        candidates=candidates,
        other_project=other_project,
    )


def requests(app: SimpleNamespace, kind: EntityType, row: str, own: SimpleNamespace) -> list[Rest]:
    """Every other request over REST that names ``row``. ``own`` are rows of the caller."""
    words = f"queue{uuid4().hex}"
    text = {"name": words, "content": words}
    project = {"project_id": app.shared}
    noted = {"content": f"Decision: {words} stays.", "persist": True, "project": app.shared}
    entry = f"/entities/{row}"
    requeue = "/entities/bulk/requeue-background-jobs"
    embed = {"jobs": ["embedding_backfill"]}
    asked = [
        get("entity_id", entry),
        get("entity_id", f"{entry}/deletable", expected_revision=1),
        patch("entity_id", entry, content="Changed."),
        patch("entity_id", entry, metadata={"project_id": None}),
        post("entity_id", f"{entry}/links", expected_revision=1, related_to=[own.rule]),
        post("entity_ids", requeue, entity_ids=[row], **embed),
        post("manifest_id", requeue, manifest_id=row, **embed),
        get("prefix", f"/resolve/{row}"),
        post("entity_ids", "/search/expand", entity_ids=[row]),
        post("entity_id", "/search/slice", entity_id=row),
        post("entity_id", "/graph/subgraph", entity_id=row),
        *(
            post("entity_id", "/search/explore", mode=mode, entity_id=row)
            for mode in ("related", "traverse", "dependencies")
        ),
        *(
            post("entity_id", "/search/temporal", mode=mode, entity_id=row)
            for mode in ("timeline", "history", "conflicts")
        ),
        post("cited_ids", "/memory/cite", cited_ids=[row]),
        post("cited_ids", "/context/reflect", **noted, cited_ids=[row]),
        post("cited_ids", f"/tasks/{own.task}/complete", cited_ids=[row]),
        post(
            "metadata",
            "/memory/raw",
            raw_content=words,
            memory_scope="project",
            scope_key=app.shared,
            metadata={"supersedes": [row]},
        ),
        *(
            post(
                f"metadata of a capture, {action}",
                f"/memory/inspect/{own.capture}/{step}",
                action=action,
                reason=words,
            )
            for action in ("mark_wrong", "restore")
            for step in ("corrections/preview", "corrections")
        ),
        post(
            "metadata of a capture",
            "/memory/promote",
            candidate_id=own.replacement,
            promote_to_scope="project",
            promote_to_scope_key=app.shared,
            project=app.shared,
        ),
        get("thread", "/net/feed", thread=f"task:{row}"),
    ]
    for number, related in enumerate((row, f"supersedes:{row}")):
        rule = {**text, "entity_type": "rule", "metadata": project, "related_to": [related]}
        link_to = {"expected_revision": 1, "related_to": [related]}
        into = {
            "promote_to_scope": "project",
            "promote_to_scope_key": app.shared,
            "project": app.shared,
            "related_to": [related],
        }
        review = "/memory/reflection/review"
        reviewed, promoted, reflected = own.candidates[number]
        asked += [
            post("related_to", "/entities?sync=true", **rule),
            post("related_to", "/entities?sync=false", **rule),
            post("related_to", "/entities/bulk", entities=[{**rule, "skip_conflicts": True}]),
            post("related_to", f"/entities/{own.rule}/links", **link_to),
            post("related_to", "/context/reflect", **noted, related_to=[related]),
            *(
                post("related_to", f"{path}{step}", candidate_id=candidate, **into)
                for path, candidate in (
                    ("/memory/promote", promoted),
                    ("/memory/reflection/promote", reflected),
                )
                for step in ("/preview", "")
            ),
            post("related_to", f"{review}/auto", candidate_id=reviewed, **into),
        ]
    if kind is EntityType.TASK:
        asked += about_a_task(app, row, own, text, noted)
    if kind is EntityType.EPIC:
        asked += about_an_epic(app, row, own, text)
    # When all of the others are reviewed, one candidate is left for this.
    into["related_to"] = [row]
    drain = post("related_to", f"{review}/drain", dry_run=False, limit=1, **into)
    return [*asked, drain, ("entity_id", "DELETE", entry, {})]


def about_a_task(
    app: SimpleNamespace,
    row: str,
    own: SimpleNamespace,
    text: dict[str, Any],
    noted: dict[str, Any],
) -> list[Rest]:
    task = f"/tasks/{row}"
    note = {**text, "entity_type": "note", "metadata": {"task_id": row}}
    asked = [
        patch("task_id", task, title="Renamed"),
        get("task_id", f"{task}/notes"),
        post("task_id", f"{task}/notes", content="Seen."),
        post("task_id", f"{task}/assign", to="@grace"),
        post("task_id", f"{task}/unassign", assignee="@grace"),
        post("task_id", f"{task}/start", assignee="grace"),
        post("task_id", f"{task}/block", reason="Late."),
        post("task_id", f"{task}/unblock"),
        post("task_id", f"{task}/review", pr_url="https://example.test/1"),
        post("task_id", f"{task}/complete", learnings="Drain it first."),
        post("task_id", f"{task}/archive", reason="Done with it."),
        post("task_ids", "/context/reflect", **noted, task_ids=[row]),
        post("metadata.task_id", "/entities?sync=true", **note),
        post("metadata.task_id", "/entities/bulk", entities=[{**note, "skip_conflicts": True}]),
        patch("add_depends_on", f"/tasks/{own.task}", add_depends_on=[row]),
        patch("remove_depends_on", f"/tasks/{own.task}", remove_depends_on=[row]),
        post(
            "thread",
            "/net/messages",
            channel="#reviews",
            thread=f"task:{row}",
            body="Hello.",
            project_id=own.other_project,
        ),
    ]
    link_to = f"/entities/{own.other_task}/links"
    for field, value in {"depends_on": [row], "parent_task_id": row}.items():
        asked += [
            *on_a_task(app, own, text, field, value),
            post(field, link_to, expected_revision=1, **{field: value}),
        ]
    return [*asked, patch("parent_task_id", f"/tasks/{own.task}", parent_task_id=row)]


def on_a_task(
    app: SimpleNamespace, own: SimpleNamespace, text: dict[str, Any], field: str, value: Any
) -> list[Rest]:
    """The requests that name another entry in a field of a task."""
    fields = {"project_id": app.shared, field: value}
    new = {**text, "entity_type": "task", "metadata": fields}
    return [
        post(field, "/tasks", title=text["name"], **fields),
        post(f"metadata.{field}", "/entities?sync=true", **new),
        post(f"metadata.{field}", "/entities?sync=false", **new),
        patch(f"metadata.{field}", f"/entities/{own.task}", metadata={field: value}),
    ]


def about_an_epic(
    app: SimpleNamespace, row: str, own: SimpleNamespace, text: dict[str, Any]
) -> list[Rest]:
    epic = f"/epics/{row}"
    return [
        patch("epic_id", epic, title="Renamed"),
        post("epic_id", f"{epic}/start"),
        post("epic_id", f"{epic}/complete", learnings="Drain it first."),
        post("epic_id", f"{epic}/archive", reason="Done with it."),
        post("epic", "/search/explore", mode="list", types=["task"], epic=row),
        patch("epic_id", f"/tasks/{own.task}", epic_id=row),
        # An epic can be named as the parent of a task as well.
        patch("parent_task_id", f"/tasks/{own.task}", parent_task_id=row),
        post(
            "epic_id",
            f"/entities/{own.other_task}/links",
            expected_revision=1,
            epic_id=row,
        ),
        *on_a_task(app, own, text, "epic_id", row),
        *on_a_task(app, own, text, "parent_task_id", row),
    ]


def tool_calls(
    app: SimpleNamespace, kind: EntityType, row: str, own: SimpleNamespace
) -> list[Tool]:
    """Every other call of a tool that names ``row``."""
    words = f"queue{uuid4().hex}"
    text = {"title": words, "content": words, "project": app.shared}
    noted = {"content": f"Decision: {words} stays.", "persist": True, "project": app.shared}
    data = {
        "add_note": {"content": "Seen."},
        "archive_epic": {"reason": "Late."},
        "assign_task": {"to": "#reviews"},
        "block_task": {"reason": "Late."},
        "complete_epic": {"learnings": "Drain it first."},
        "complete_task": {"learnings": "Drain it first."},
        "unassign_task": {"assignee": "#reviews"},
        "update_epic": {"priority": "high"},
        "update_task": {"priority": "high"},
    }
    actions = {
        EntityType.TASK: TASK_ACTIONS | {"assign_task", "unassign_task"},
        EntityType.EPIC: EPIC_ACTIONS,
    }.get(kind, frozenset())
    calls: list[Tool] = [
        *(("task_id", *as_tool(action, row, data.get(action))) for action in sorted(actions)),
        *(("entity_id", *as_tool(question, row)) for question in sorted(ANALYSIS_ACTIONS)),
        ("memory_ids", "cite", {"memory_ids": [row]}),
        *(
            ("entity_id", "explore", {"mode": mode, "entity_id": row})
            for mode in ("related", "traverse", "dependencies")
        ),
        ("entity_ids", "expand_neighbors", {"entity_ids": [row]}),
        ("entity_id", "fetch_slice", {"entity_id": row}),
        ("cited_ids", "reflect", {**noted, "cited_ids": [row]}),
        # Another request posts to this thread in #reviews, and a new message shows up
        # two seconds later. In a room without one, the answer doesn't depend on that.
        ("thread", "read_messages", {"channel": "#ops", "thread": f"task:{row}"}),
        ("cited_ids", *as_tool("complete_task", own.task, {"cited_ids": [row]})),
        *(
            (
                "memory_id",
                *as_tool("correct_memory", own.corrected, {"action": change, "reason": words}),
            )
            for change in ("wrong", "restore")
        ),
    ]
    for related in (row, f"supersedes:{row}"):
        calls += [
            ("related_to", "add", {**text, "entity_type": "rule", "related_to": [related]}),
            ("related_to", "remember", {**text, "related_to": [related]}),
            ("metadata", "remember", {**text, "metadata": {"supersedes": [related]}}),
            ("related_to", "reflect", {**noted, "related_to": [related]}),
        ]
    task = {**text, "entity_type": "task"}
    if kind is EntityType.TASK:
        calls += [
            ("depends_on", "add", {**task, "depends_on": [row]}),
            ("metadata.depends_on", "add", {**task, "metadata": {"depends_on": [row]}}),
            ("task_ids", "remember", {**text, "task_ids": [row]}),
            ("task_ids", "reflect", {**noted, "task_ids": [row]}),
            (
                "thread",
                "send_message",
                {
                    "to": "#reviews",
                    "thread": f"task:{row}",
                    "body": "Hello.",
                    "project": own.other_project,
                },
            ),
        ]
    if kind is EntityType.EPIC:
        calls += [("metadata.epic_id", "add", {**task, "metadata": {"epic_id": row}})]
    if kind in {EntityType.TASK, EntityType.EPIC}:
        parent = {"parent_task_id": row}
        calls += [("metadata.parent_task_id", "add", {**task, "metadata": parent})]
    return calls


def told(answer: str, row: str) -> str:
    """An answer without what differs between any two of the same kind."""
    for pattern, stand_in in (
        (re.escape(row), "<entry>"),
        ("zebrafinch|quokka", "<goal>"),
        (r'"(cursor|next_since)": ?"[^"]+"', "<cursor>"),
        (r"\d{4}-\d\d-\d\d[T ][\d:.]+(Z|[+-]\d\d:\d\d)?", "<time>"),
        (r"\b\d+\.\d+\b", "<score>"),
        # An id that begins with a digit may stand in brackets.
        (r"\bentity:⟨?\w+⟩?", "<record>"),
        (r"[0-9a-f]{8}-[0-9a-f-]{27}|[0-9a-f]{8,}\b", "<id>"),
    ):
        answer = re.sub(pattern, stand_in, answer)
    return answer


async def stored(app: SimpleNamespace) -> dict[str, dict[str, Any]]:
    """Every row of the graph, and every capture, citation and message, by its ID."""
    found: dict[str, dict[str, Any]] = {}
    links = "SELECT *, in.uuid AS source, out.uuid AS target OMIT fact_embedding FROM relates_to;"
    for client, name, statement in (
        (app.graph.client, "entry", "SELECT * OMIT embedding, name_embedding FROM entity;"),
        (app.graph.client, "link", links),
        (app.content, "capture", "SELECT * OMIT embedding FROM raw_captures;"),
        (app.content, "citation", "SELECT * FROM memory_usage_events;"),
        (app.content, "message", "SELECT * FROM net_messages;"),
    ):
        for row in normalize_records(await client.execute_query(statement)):
            found[f"{name} {row['uuid']}"] = row
    return found


async def a_task_of(app: SimpleNamespace, epic: str) -> str:
    placed = {"project_id": app.shared, "epic_id": epic}
    return await add(app, EntityType.TASK, "Neighbour", metadata=placed)


async def an_entry(app: SimpleNamespace, kind: EntityType, word: str, **metadata: Any) -> str:
    """An entry of the shared project with a neighbour, an epic's being a task of it."""
    fields = {"description": word, "content": word}
    placed = {"project_id": app.shared, "status": "doing", **metadata}
    row = await add(app, kind, word, **fields, metadata=placed)
    if kind is EntityType.EPIC:
        await link(app, await a_task_of(app, row), row, RelationshipType.BELONGS_TO)
    else:
        near = await add(app, EntityType.RULE, "Neighbour", metadata={"project_id": app.shared})
        await link(app, near, row, RelationshipType.RELATED_TO)
    return row


async def closed_entries(app: SimpleNamespace, kind: EntityType, caller: str) -> dict[str, str]:
    """Entries of Ada's that the caller couldn't open, by what closes them."""
    closed = {
        "private to Ada": {"memory_scope": "private", "principal_id": app.ada},
        "made from Ada's private capture": {
            "raw_memory_id": await source(app, "Ada's private capture")
        },
    }
    if caller == "Grace":
        # These are closed to Ada herself, and so to each of her keys.
        closed["hidden"] = {"excluded_from_recall": True}
        for name in ("a deleted", "an archived", "a hidden", "a missing"):
            memory = await source(app, f"{name} capture")
            closed[f"made from {name} capture"] = {"raw_memory_id": memory}
    return {
        name: await an_entry(app, kind, "Zebrafinch", **metadata)
        for name, metadata in closed.items()
    }


# What a capture says that was made to name an entry.
MADE_FROM = "The entry was made from"


class Jobs:
    """A queue that keeps what it is given."""

    def __init__(self) -> None:
        self.given: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def enqueue(*arguments: Any, **named: Any) -> str:
            self.given.append(f"{name} {arguments} {named}")
            return "a job"

        return enqueue


class Caller:
    """Somebody who asks about entries of one kind, over REST and MCP."""

    def __init__(self, app: SimpleNamespace, kind: EntityType, name: str, token: str) -> None:
        self.app, self.kind, self.name, self.token = app, kind, name, token
        self.user = app.grace if name == "Grace" else app.ada
        self.tools = SibylMCPServer("test")
        register_tools(self.tools)

    async def ask(self, method: str, path: str, **request: Any) -> httpx.Response:
        async with client_for(self.app, self.user, token=self.token) as client:
            return await client.request(method, f"/api{path}", **request)

    async def use(self, tool: str, arguments: dict[str, Any]) -> tuple[int, str]:
        try:
            if tool in {"read_messages", "send_message"}:
                # They ask which program calls, so there has to be one.
                return 200, json.dumps((await ask_tool(tool, arguments)).structured_content)
            return 200, str(await self.tools.call_tool(tool, arguments))
        except Exception as refused:
            return 404, str(refused)

    async def candidates(self) -> list[str]:
        """Candidates of one reflection, as many as `requests` puts to a review."""
        decisions = [f"Decision: we keep queue {uuid4().hex}." for _ in range(7)]
        reflected = {
            "content": "\n".join(decisions),
            "persist": True,
            "persist_review": True,
            "project": self.app.shared,
        }
        answer = await self.ask("POST", "/context/reflect", json=reflected)
        return [candidate["persisted_id"] for candidate in answer.json()["candidates"]]

    async def own(self, name: str, row: str) -> str:
        """A new row of the caller. A capture is one that says that ``row`` came of it."""
        fields = {"created_by": self.user, "metadata": {"project_id": self.app.shared}}
        if name in {"task", "other_task"}:
            return await add(self.app, EntityType.TASK, "Mine", **fields)
        if name == "rule":
            return await add(self.app, EntityType.RULE, "Mine", **fields)
        remembered = {
            "raw_content": f"{MADE_FROM} {uuid4().hex}.",
            "memory_scope": "project",
            "scope_key": self.app.shared,
            "metadata": {"supersedes": [row]} if name == "replacement" else {},
        }
        answer = await self.ask("POST", "/memory/raw", json=remembered)
        capture = answer.json()["id"]
        if name != "replacement":
            # As a promotion stores it. No request takes this key.
            await self.app.content.execute_query(
                "UPDATE raw_captures SET metadata.promoted_entity_id = $row WHERE uuid = $uuid;",
                row=row,
                uuid=capture,
            )
        return capture

    async def answer(self, asked: Rest | Tool, about: str, own: dict[str, str]) -> Answer:
        """What a request answers. Rows of the caller that it names go into ``own``."""
        words = json.dumps(asked)
        for name in re.findall(r"\{own (\w+)\}", words):
            if name not in own:
                own[name] = await self.own(name, about)
            words = words.replace(f"{{own {name}}}", own[name])
        if len(asked) == 4:
            field, method, path, request = json.loads(words)
            answer = await self.ask(method, path, **request)
            where = f"{method} {told(path.partition('?')[0], about)} {field}"
            return where, answer.status_code, answer.text, about
        field, tool, arguments = json.loads(words)
        status, text = await self.use(tool, arguments)
        action = [arguments[CHOICES[tool]]] if tool in CHOICES else []
        return " ".join(["MCP", tool, *action, field]), status, text, about

    async def syntheses(self, row: str, word: str) -> list[Answer]:
        over_rest, over_mcp = syntheses(self.kind, row, word)
        return [await self.answer(asked, row, {}) for asked in (*over_rest, *over_mcp)]

    async def answers(self, row: str | None = None) -> list[Answer]:
        """What each other request answers about ``row``, or about an open entry of its own."""
        ids = await self.candidates()
        # Grace may also write in a project that the entries aren't in.
        other_project = self.app.secret if self.name == "Grace" else self.app.shared
        names = own_rows([ids[:3], ids[3:6]], other_project)

        def asked(about: str) -> list[Rest | Tool]:
            return [
                *requests(self.app, self.kind, about, names),
                *tool_calls(self.app, self.kind, about, names),
            ]

        if row is not None:
            own: dict[str, str] = {}
            return [await self.answer(request, row, own) for request in asked(row)]
        given: list[Answer] = []
        for number in range(len(asked(""))):
            about = await an_entry(self.app, self.kind, "Quokka")
            given.append(await self.answer(asked(about)[number], about, {}))
        return given


@pytest.mark.parametrize("name", CALLERS)
@pytest.mark.parametrize("kind", [EntityType.TASK, EntityType.EPIC, EntityType.RULE])
async def test_an_entry_that_cannot_be_opened_answers_like_none(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: EntityType, name: str
) -> None:
    read.app.include_router(memory_routes.router, prefix="/api")
    held = [("project", read.shared)]
    scopes = ("api:read", "api:write", "mcp")
    _, key = await api_key(read, read.ada, projects=[read.shared], scopes=scopes, spaces=held)
    caller = Caller(read, kind, name, token_for(read, read.grace) if name == "Grace" else key)
    monkeypatch.setattr(
        mcp_context, "get_access_token", lambda: SimpleNamespace(token=caller.token)
    )
    jobs = Jobs()
    monkeypatch.setattr(queue, "get_queue", lambda: jobs)
    # The server hands this out from its settings, which name another database
    # than the one of the test.
    citations = AsyncMock(return_value=read.content)
    monkeypatch.setattr(usage_citation, "get_shared_surreal_content_client", citations)

    closed = await closed_entries(read, kind, name)
    none = f"{kind.value}_{uuid4().hex[:12]}"
    if kind is EntityType.EPIC:
        # Its tasks still name an epic that is gone.
        await a_task_of(read, none)
    opened = await an_entry(read, kind, "Quokka")
    before = await stored(read)
    # A synthesis finds what other requests save. So each is asked for before
    # them, when all of them search the same rows.
    cited = {row: await caller.syntheses(row, "Zebrafinch") for row in (none, *closed.values())}
    cited[opened] = await caller.syntheses(opened, "Quokka")
    usual = [
        (where, status, told(text, row))
        for where, status, text, row in cited[none] + await caller.answers(none)
    ]
    wrong: set[str] = set()
    for what, entry in closed.items():
        answers = cited[entry] + await caller.answers(entry)
        for (where, status, text, row), expected in zip(answers, usual, strict=True):
            if (where, status, told(text, row)) != expected:
                wrong.add(f"{where}: {what} answers {status} {text}, and none answers {expected}")
            if "Zebrafinch" in text:
                wrong.add(f"{where}: {what} is shown in {text}")
    after = await stored(read)
    # What the caller did to their own rows shows on the project they are in.
    del before[f"entry {read.shared}"]
    wrong |= {f"{row} was changed" for row, was in before.items() if after.get(row) != was}
    for row in after.keys() - before.keys():
        if "Zebrafinch" in str(after[row]):
            wrong.add(f"{row} is new and has the entry's text: {after[row]}")
        ends = {after[row].get("source"), after[row].get("target")}
        if row.startswith("link") and ends & set(closed.values()):
            wrong.add(f"{row} is a new {after[row]['name']} link of the entry")
        if row.startswith("citation") and after[row]["item_id"] in closed.values():
            wrong.add(f"{row} is a new citation of the entry")
    wrong |= {job for job in jobs.given if any(row in job for row in closed.values())}
    assert not wrong, "\n".join(sorted(wrong))

    # Each request says or does something else about an entry that is open.
    about_open_ones = cited[opened] + await caller.answers()
    kept = [
        str(row)
        for row in (await stored(read)).values()
        if not str(row.get("raw_content")).startswith(MADE_FROM)
    ]

    def mentions(row: str) -> int:
        return sum(row in text for text in kept)

    def but_for_the_revision(answer: tuple[str, int, str]) -> tuple[str, int, str]:
        """The caller's own task has a new one with every write, whatever that names."""
        where, status, text = answer
        return where, status, re.sub(r'"revision": ?\d+', "", text)

    telling = {
        where
        for (where, status, text, row), expected in zip(about_open_ones, usual, strict=True)
        if but_for_the_revision((where, status, told(text, row))) != but_for_the_revision(expected)
        or mentions(row) > mentions(opened)
    }
    asked = {where for where, *_ in usual}
    assert asked - telling == asked & set().union(*SAYS_NOTHING.values())


async def test_every_field_that_names_an_entry_is_asked_about() -> None:
    """A field that is new belongs in `requests` or `tool_calls`, or in the lists above."""
    own = own_rows([["{own}"] * 3] * 2, "{own}")
    app = create_api_app()
    schema = app.openapi()
    models = schema["components"]["schemas"]

    places = SimpleNamespace(shared="{own}", secret="{own}")
    asked: set[str] = set()
    chosen: dict[str, set[str]] = {tool: set() for tool in CHOICES}
    for kind in (EntityType.TASK, EntityType.EPIC, EntityType.RULE):
        over_rest, over_mcp = syntheses(kind, "{row}", "{word}")
        for field, method, path, _ in requests(places, kind, "{row}", own) + over_rest:
            # A field inside of metadata, or one of several, or in what a capture keeps.
            names = {name.partition(".")[0].rstrip(",") for name in field.split()}
            operation = f"{method} {template(schema['paths'], path.partition('?')[0])}"
            asked |= {f"{operation} {name}" for name in names}
        for field, tool, arguments in tool_calls(places, kind, "{row}", own) + over_mcp:
            if tool in CHOICES:
                chosen[tool].add(arguments[CHOICES[tool]])
            asked |= {f"MCP {tool} {name.partition('.')[0]}" for name in field.split()}

    named: set[str] = set()
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            taken = [parameter["name"] for parameter in operation.get("parameters", ())]
            for body in operation.get("requestBody", {}).get("content", {}).values():
                taken += fields_of(body["schema"], models)
            named |= {
                f"{method.upper()} {path} {name}"
                for name in taken
                if NAMES_SOMETHING.fullmatch(name)
            }
    server = create_mcp_server()
    tools = {tool.name: tool for tool in await server.list_tools()}
    for tool in tools.values():
        taken = fields_of(tool.input_schema, tool.input_schema.get("$defs", {}))
        named |= {f"MCP {tool.name} {name}" for name in taken if NAMES_SOMETHING.fullmatch(name)}

    others = set().union(*OTHER_IDS.values())
    named -= {where for where in named if where.rpartition(" ")[2] in others}
    assert named - asked - KEPT_NOTES - NO_ENTRY == set()
    assert named >= KEPT_NOTES | NO_ENTRY
    assert {where.rpartition(" ")[0] for where in asked} >= NO_ENTRIES[NAMED_OR_WRITTEN]
    assert chosen == {
        name: set(tools[name].input_schema["properties"][choice]["enum"])
        for name, choice in CHOICES.items()
    }
