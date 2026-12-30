"""The tools for what is already there: tasks, memories, documentation and ratings.

Each does one kind of thing, because a client asks a person, and remembers their
answer, by the name of the tool.
"""

from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

import sibyl.mcp_tools.context as mcp_context
import sibyl.mcp_tools.policy as mcp_policy
from sibyl.api.routes.memory_raw import cite_memory
from sibyl.api.schemas.memory import MemoryCitationRequest
from sibyl.mcp_tools.completion import uninterruptible
from sibyl.mcp_tools.contracts import READ_ONLY, SAVES, ToolRefusedError
from sibyl.mcp_tools.management import _manage_mcp_action, _readable_target
from sibyl.mcp_tools.messages import explained, rest_caller
from sibyl_core.models.entities import EntityType
from sibyl_core.tools.manage import EPIC_FIELDS, TASK_FIELDS

TaskChange = Literal[
    "start",
    "block",
    "unblock",
    "submit_review",
    "complete",
    "archive",
    "assign",
    "unassign",
    "add_note",
    "update",
]
Correction = Literal[
    "revise",
    "superseded",
    "duplicate",
    "stale",
    "wrong",
    "hide",
    "mark_sensitive",
    "redact",
    "delete",
    "restore",
]
SourceChange = Literal["crawl", "sync", "refresh", "link_graph", "link_graph_status"]
TaskQuestion = Literal["estimate", "suggest", "prioritize", "detect_cycles"]

IdempotencyKey = Annotated[
    str | None,
    Field(description="Send the same one when you retry, and the change happens once."),
]

# The stored name of each change, and what it takes beside the task.
_TASK_CHANGES: dict[str, tuple[str, frozenset[str]]] = {
    "start": ("start_task", frozenset({"assignee", "expected_revision"})),
    "block": ("block_task", frozenset({"reason", "expected_revision"})),
    "unblock": ("unblock_task", frozenset({"expected_revision"})),
    "submit_review": ("submit_review", frozenset({"pr_url", "commit_shas", "expected_revision"})),
    "complete": (
        "complete_task",
        frozenset({"learnings", "cited_ids", "actual_hours", "expected_revision"}),
    ),
    "archive": ("archive_task", frozenset({"reason", "expected_revision"})),
    "assign": ("assign_task", frozenset({"to", "note"})),
    "unassign": ("unassign_task", frozenset({"assignee"})),
    "add_note": ("add_note", frozenset({"note", "author_type"})),
    "update": ("update_task", frozenset({"fields", "expected_revision"})),
}
_EPIC_CHANGES: dict[str, tuple[str, frozenset[str]]] = {
    "start": ("start_epic", frozenset()),
    "complete": ("complete_epic", frozenset({"learnings"})),
    "archive": ("archive_epic", frozenset({"reason"})),
    "add_note": ("add_note", frozenset({"note", "author_type"})),
    "update": ("update_epic", frozenset({"fields"})),
}
_SOURCE_CHANGES: dict[str, frozenset[str]] = {
    "crawl": frozenset(
        {
            "url",
            "depth",
            "max_pages",
            "patterns",
            "exclude",
            "name",
            "description",
            "generate_embeddings",
        }
    ),
    "sync": frozenset({"source_id"}),
    "refresh": frozenset(),
    "link_graph": frozenset({"source_id", "max_chunks", "create_new_entities"}),
    "link_graph_status": frozenset(),
}
# What a correction needs beside its reason: the argument, and the server's name for it.
_CORRECTION_NEEDS = {
    "revise": ("revised_content", "revised_content"),
    "superseded": ("other_memory_id", "replacement_source_id"),
    "duplicate": ("other_memory_id", "duplicate_of_source_id"),
}
_NOT_CITED = {
    "stamp_target_missing": "Not found, or this account may not open it.",
    "unsupported_item_kind": "Imported documents have no rating.",
}


def _only(action: str, takes: frozenset[str], given: dict[str, Any]) -> dict[str, Any]:
    """What was given, once it is known that the action uses all of it.

    An argument that is quietly left out looks as if it had been followed.
    """
    sent = {name: value for name, value in given.items() if value is not None}
    if unused := sorted(sent.keys() - takes):
        names = ", ".join(f"`{name}`" for name in unused)
        fitting = ", ".join(f"`{name}`" for name in sorted(takes)) or "nothing else"
        raise ToolRefusedError(f"Nothing was done: `{action}` takes {fitting}, not {names}.")
    return sent


def _needs(action: str, name: str, given: dict[str, Any]) -> None:
    if not str(given.get(name) or "").strip():
        raise ToolRefusedError(f"Nothing was done: `{action}` needs `{name}`.")


async def _change_task(action: str, task_id: str, given: dict[str, Any]) -> dict[str, Any]:
    ctx = await mcp_context.require_context(write=True)
    key = given.pop("idempotency_key", None)
    target = await _readable_target(ctx, task_id)
    is_epic = target.entity_type == EntityType.EPIC
    changes = _EPIC_CHANGES if is_epic else _TASK_CHANGES
    if action not in changes:
        raise ToolRefusedError(f"An epic has no `{action}`. It has: {', '.join(changes)}.")
    stored_name, takes = changes[action]
    data = _only(action, takes, given)
    if action == "update":
        fields = data.pop("fields", None)
        known = EPIC_FIELDS if is_epic else TASK_FIELDS
        if not fields or fields.keys() - known:
            raise ToolRefusedError(
                f"Nothing was done: `fields` takes {', '.join(sorted(known))}"
                + (f", not {', '.join(sorted(fields.keys() - known))}." if fields else ".")
            )
        data = {**fields, **data}
    elif action == "add_note":
        _needs(action, "note", data)
        data = {"content": data["note"], "author_type": data.get("author_type", "agent")}
    if key is not None:
        data["idempotency_key"] = key
    return await _manage_mcp_action(action=stored_name, entity_id=task_id, data=data)


async def _cite(memory_ids: list[str], *, misled: bool) -> dict[str, Any]:
    caller, org = rest_caller(await mcp_context.require_context(write=True))
    with explained():
        done = await cite_memory(
            MemoryCitationRequest(
                cited_ids=memory_ids,
                source_surface="mcp_cite_misled" if misled else "mcp_cite",
                misled=misled,
            ),
            org=org,
            ctx=caller,
        )
    left_out = {
        each["cited_id"]: _NOT_CITED.get(each["reason"], "Not saved. Try again.")
        for each in done.usage["exclusions"]
    }
    count = done.usage["stamped_count"]
    rated = "misleading" if misled else "helpful"
    return {
        "success": count > 0,
        "message": f"{count} of {done.usage['cited_count']} marked as {rated}.",
        "not_marked": left_out,
    }


def register_change_tools(mcp: MCPServer) -> None:
    """Register the tools that change tasks, memories and documentation."""

    @mcp.tool(title="Change a task or an epic", annotations=SAVES)
    @uninterruptible
    async def change_task(
        action: Annotated[TaskChange, Field(description="What to do, from the description.")],
        task_id: Annotated[str, Field(description="ID of the task or the epic.")],
        note: Annotated[
            str | None,
            Field(
                description="For add_note: the text. For assign: what the new owner should know."
            ),
        ] = None,
        reason: Annotated[str | None, Field(description="For block and archive.")] = None,
        learnings: Annotated[
            str | None,
            Field(
                description=(
                    "For complete: what the next person should know. It becomes a memory for "
                    "everybody who can read the task."
                )
            ),
        ] = None,
        cited_ids: Annotated[
            list[str] | None, Field(description="For complete: IDs of memories that helped.")
        ] = None,
        actual_hours: Annotated[
            int | float | None, Field(description="For complete: how long it took.")
        ] = None,
        to: Annotated[
            str | None,
            Field(description='For assign: an inbox from `list_inboxes`, such as "@ada".'),
        ] = None,
        assignee: Annotated[
            str | None,
            Field(description="For unassign: who no longer has it. For start: who does it."),
        ] = None,
        pr_url: Annotated[str | None, Field(description="For submit_review.")] = None,
        commit_shas: Annotated[list[str] | None, Field(description="For submit_review.")] = None,
        fields: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "For update: the fields to change, such as title, description, status, "
                    "priority, assignees or due_date (for an epic, target_date)."
                )
            ),
        ] = None,
        author_type: Annotated[
            Literal["agent", "user"] | None,
            Field(description="For add_note: `user` if the person dictated it. Default: agent."),
        ] = None,
        expected_revision: Annotated[
            int | None,
            Field(
                description=(
                    "The revision that you read. If the task has a newer one, nothing changes. "
                    "Not for epics, notes and assignments."
                )
            ),
        ] = None,
        idempotency_key: IdempotencyKey = None,
    ) -> dict[str, Any]:
        """Move a task through its work, edit it, write a note on it, or hand it over.

        - start: somebody begins. Do it before you do, so that others see it is taken.
        - block, with `reason`, and unblock when it goes on
        - submit_review, with `pr_url` and `commit_shas`
        - complete, with `learnings`. Only when the person agrees that it is done.
        - archive, with `reason`: for work that is dropped
        - assign, with `to` and a `note`: their agents get a message. unassign, with `assignee`
        - add_note, with `note`: what you found on the way
        - update, with `fields`

        An epic has start, complete, archive, add_note and update. `add` creates tasks and epics.

        `success: false` means that it was refused or did not finish, and `message` says why.
        """
        return await _change_task(
            action,
            task_id,
            {
                "note": note,
                "reason": reason,
                "learnings": learnings,
                "cited_ids": cited_ids,
                "actual_hours": actual_hours,
                "to": to,
                "assignee": assignee,
                "pr_url": pr_url,
                "commit_shas": commit_shas,
                "fields": fields,
                "author_type": author_type,
                "expected_revision": expected_revision,
                "idempotency_key": idempotency_key,
            },
        )

    @mcp.tool(title="Correct a memory", annotations=SAVES)
    @uninterruptible
    async def correct_memory(
        action: Annotated[Correction, Field(description="What is wrong, from the description.")],
        memory_id: Annotated[
            str,
            Field(
                description=(
                    "The memory's `raw_memory_id`: in the answer of `remember`, and in `metadata` "
                    "of what `context` and `search` return."
                )
            ),
        ],
        reason: Annotated[str, Field(description="Why, for whoever looks at it later.")],
        revised_content: Annotated[
            str | None, Field(description="For revise: the whole new text.")
        ] = None,
        other_memory_id: Annotated[
            str | None,
            Field(
                description=(
                    "For superseded and duplicate: the `raw_memory_id` of the memory that counts."
                )
            ),
        ] = None,
        expected_revision: Annotated[
            int | None,
            Field(
                description="The revision that you read. If there is a newer one, nothing changes."
            ),
        ] = None,
        idempotency_key: IdempotencyKey = None,
    ) -> dict[str, Any]:
        """Fix a saved memory, replace it, hide it, or bring it back.

        - revise: something changed or was missing. The title stays, so if it no longer fits, say
          so in the first sentence of `revised_content`.
        - superseded or duplicate: `other_memory_id` counts instead. Refused if somebody who can
          read this memory can't read that one.
        - stale: outdated. wrong: it was never true.
        - delete, hide, redact, mark_sensitive: hides it from all its readers. The server keeps the
          text, so if that was a password or a code, tell the person to change it.
        - restore: brings back a memory that a correction hid. To undo a `revise`, `revise` again
          with the old text.

        Only the account that saved a memory, a maintainer of its project or an admin can correct
        it. A correction counts for everybody who can read the memory. If others can, ask the
        person first, unless they just asked for it. What a finished task taught can't be
        corrected here: `complete` it again with `change_task`.

        `success: false` means that it was refused or did not finish, and `message` says why.
        """
        needs, stored_name = _CORRECTION_NEEDS.get(action, (None, None))
        extra = _only(
            action,
            frozenset({needs} if needs else ()),
            {"revised_content": revised_content, "other_memory_id": other_memory_id},
        )
        for name in ("memory_id", "reason", *([needs] if needs else [])):
            _needs(action, name, {**extra, "memory_id": memory_id, "reason": reason})
        data = {
            # Spelled as before the split, so that a retry of an older call finds its answer.
            "action": action,
            "reason": reason,
            **({stored_name: extra[needs]} if needs and stored_name else {}),
            "expected_revision": expected_revision,
            "idempotency_key": idempotency_key,
        }
        return await _manage_mcp_action(
            action="correct_memory",
            entity_id=mcp_policy.raw_memory_id(memory_id),
            data={name: value for name, value in data.items() if value is not None},
        )

    @mcp.tool(
        title="Say which memories helped or misled",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    @uninterruptible
    async def cite(
        memory_ids: Annotated[
            list[str],
            Field(
                min_length=1,
                max_length=100,
                description=(
                    "The `id` of each, as `context` or `search` gave it, or its `raw_memory_id`."
                ),
            ),
        ],
        misled: Annotated[
            bool, Field(description="True if they led you astray, instead of helping.")
        ] = False,
    ) -> dict[str, Any]:
        """Say which memories your answer or your work was based on, so that they are found first.

        Name only what you used, not everything that `context` returned. With `misled`, they are
        found later than others. This changes no text: if one is wrong, use `correct_memory`.
        """
        return await _cite(memory_ids, misled=misled)

    @mcp.tool(title="Ask about tasks", annotations=READ_ONLY)
    async def analyze_tasks(
        question: Annotated[TaskQuestion, Field(description="From the description.")],
        entity_id: Annotated[
            str,
            Field(description="ID of the task for estimate and suggest, of the project otherwise."),
        ],
    ) -> dict[str, Any]:
        """Answer a planning question. Nothing changes.

        - estimate: how long a task may take, from similar finished ones that recorded their hours
        - suggest: patterns, rules, procedures and past lessons that may help with a task
        - prioritize: a project's tasks, the most important first, whatever their status
        - detect_cycles: tasks of a project that wait for each other
        """
        return await _manage_mcp_action(action=question, entity_id=entity_id, data=None)

    # This one visits websites.
    @mcp.tool(
        title="Import documentation from websites",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    @uninterruptible
    async def crawl_docs(
        action: Annotated[SourceChange, Field(description="From the description.")],
        url: Annotated[str | None, Field(description="For crawl: where to start.")] = None,
        depth: Annotated[
            int | None, Field(description="For crawl: how many links to follow, 1 to 5.")
        ] = None,
        max_pages: Annotated[
            int | None, Field(description="For crawl: up to 500. Default: 50.")
        ] = None,
        patterns: Annotated[
            list[str] | None,
            Field(description='For crawl: only pages that match one of these, such as "/api/*".'),
        ] = None,
        exclude: Annotated[
            list[str] | None, Field(description="For crawl: skip pages that match one of these.")
        ] = None,
        name: Annotated[
            str | None, Field(description="For crawl: how the source is listed.")
        ] = None,
        description: Annotated[
            str | None, Field(description="For crawl: what the source is about.")
        ] = None,
        generate_embeddings: Annotated[
            bool | None,
            Field(description="For crawl: false if the pages are not to be found by meaning."),
        ] = None,
        source_id: Annotated[
            str | None, Field(description="For sync, and for link_graph to take only one source.")
        ] = None,
        max_chunks: Annotated[
            int | None, Field(description="For link_graph: how many passages. Default: 1000.")
        ] = None,
        create_new_entities: Annotated[
            bool | None,
            Field(description="For link_graph: also add things that are not in Sibyl yet."),
        ] = None,
        idempotency_key: IdempotencyKey = None,
    ) -> dict[str, Any]:
        """Read a documentation website into Sibyl, so that `search` can quote it.

        - crawl: reads the site at `url`, or reads it again. Everybody in the organization can
          find its pages.
        - sync, with `source_id`, or refresh for all of them: counts the stored pages again
        - link_graph: links the pages to the things that they mention
        - link_graph_status: how many passages wait for that
        """
        data = _only(
            action,
            _SOURCE_CHANGES[action],
            {
                "url": url,
                "depth": depth,
                "max_pages": max_pages,
                "patterns": patterns,
                "exclude": exclude,
                "name": name,
                "description": description,
                "generate_embeddings": generate_embeddings,
                "source_id": source_id,
                "max_chunks": max_chunks,
                "create_new_entities": create_new_entities,
            },
        )
        if needs := {"crawl": "url", "sync": "source_id"}.get(action):
            _needs(action, needs, data)
        if idempotency_key is not None:
            data["idempotency_key"] = idempotency_key
        return await _manage_mcp_action(
            action=action, entity_id=data.pop("source_id", None), data=data
        )
