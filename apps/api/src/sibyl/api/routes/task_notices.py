"""Who hears about a task on sibylnet, and who may read what was posted about it.

Every member of an organization reads every channel, inboxes included, so what
the server writes about a task also reaches people who can't open that task.
Two checks keep its title from them. A notice is posted only where the people
it is for can open the task, and its text is shown only to a reader who can,
however long ago it was posted and wherever the task has gone since. Both ask
the rule that decides who may open the task itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import structlog
from fastapi import HTTPException
from pydantic import ValidationError

from sibyl.api.routes import entity_policy as policy
from sibyl.auth.context import AuthContext
from sibyl.persistence.auth_runtime import (
    InvalidAuthClaimsError,
    UserNotFoundError,
    find_handle_owner,
    resolve_auth_context,
)
from sibyl_core.auth import AuthOrganization, AuthUser, OrganizationRole
from sibyl_core.errors import EntityNotFoundError
from sibyl_core.models.entities import EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.graph_capture_availability import available_capture_projection_rows
from sibyl_core.services.net import (
    MAX_BODY_CHARS,
    NetMessageRecord,
    normalize_body,
    normalize_channel,
)

log = structlog.get_logger()

TASK_THREAD_PREFIX = "task:"
WITHHELD_BODY = "This is about a task you can't open."
# Nobody's ID, for a member who has no project, team or delegation.
_NOBODY = UUID(int=0)


async def get_entity_graph_runtime(group_id: str) -> Any:
    from sibyl.persistence.graph_runtime import get_entity_graph_runtime as service

    return await service(group_id)


def thread_task_id(thread: str) -> str | None:
    """The task ID in a ``task:<id>`` thread name, or None for any other thread."""
    if not thread.startswith(TASK_THREAD_PREFIX):
        return None
    return thread.removeprefix(TASK_THREAD_PREFIX).strip() or None


def assignment_body(title: str, task_id: str, note: str | None) -> str:
    """``Assigned: <title>``, then the note, then the task id."""
    lines = [f"Assigned: {title}", *([note] if note else []), f"Task: {task_id}"]
    try:
        return normalize_body("\n".join(lines))
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"note is too long: the handoff must fit in {MAX_BODY_CHARS} characters",
        ) from exc


def unassignment_body(title: str, task_id: str) -> str:
    """One line: ``Unassigned: <title> (task <task_id>)``."""
    return normalize_body(f"Unassigned: {title} (task {task_id})")


def noticed_task_id(message: NetMessageRecord) -> str | None:
    """The task a stored message is a notice about, or None when a person wrote it.

    Only the server writes events. A handoff is stored as a plain message of
    whoever made it, so it is known by the lines that `assignment_body` and
    `unassignment_body` put around the title.
    """
    task_id = thread_task_id(message.thread)
    if task_id is None:
        return None
    body = message.body
    handoff = (body.startswith("Assigned: ") and body.endswith(f"\nTask: {task_id}")) or (
        body.startswith("Unassigned: ") and body.endswith(f" (task {task_id})")
    )
    return task_id if handoff or message.kind == "event" else None


def assigned_channels(assignees: object) -> list[str]:
    """The sibylnet channels among a task's assignees, each once, in order.

    An assignee from before handoffs is a free-text name. Only an ``@inbox``
    or a ``#room`` is somewhere a notice can be read, so a bare name is left
    alone even where it would pass as a channel.
    """
    channels: list[str] = []
    for entry in assignees if isinstance(assignees, list) else []:
        text = str(entry).strip()
        if not text.startswith(("@", "#")):
            continue
        try:
            channel = normalize_channel(text)
        except ValueError:
            continue
        if channel not in channels:
            channels.append(channel)
    return channels


def _may_read(ctx: AuthContext, projects: set[str], task: Any) -> bool:
    """Whether ``ctx``, who can open these projects, may read a task's row."""
    return policy.entity_visible_to_projects(task, projects) and policy.reader_filter(
        ctx, projects
    )(task)


async def _open_to(ctx: AuthContext, projects: set[str], tasks: Iterable[Any]) -> set[str]:
    """The IDs of the tasks that ``ctx`` can open, by the two checks that a task's page makes.

    ``ctx`` may read the row, and the capture that it was made from, if there
    is one, hasn't been taken back since. The capture can be filed under
    another project than the task, which is why only the row has to be in one
    of ``projects``.
    """
    return set(
        await available_capture_projection_rows(
            str(ctx.organization_id),
            {task.id: task for task in tasks if policy.entity_visible_to_projects(task, projects)},
            source_visible=policy.reader_filter(ctx, projects),
        )
    )


def _newcomer(organization_id: str) -> AuthContext:
    """A member who was given nothing. What they can open, everybody here can."""
    return AuthContext(
        user=AuthUser(id=_NOBODY),
        organization=AuthOrganization(id=UUID(organization_id)),
        org_role=OrganizationRole.VIEWER,
    )


async def _addressee(organization_id: str, channel: str) -> AuthContext | None:
    """Who a post to ``channel`` is for, or None for an inbox that nobody reads.

    An inbox is one person's. A room has no list of members: everybody in the
    organization can read it, so it stands for the member who was given nothing.
    """
    if not channel.startswith("@"):
        return _newcomer(organization_id)
    owner = await find_handle_owner(
        organization_id=organization_id, handle=channel.removeprefix("@")
    )
    if owner is None:
        return None
    try:
        return await resolve_auth_context(
            claims={"sub": owner, "org": organization_id, "scopes": []}
        )
    except (InvalidAuthClaimsError, UserNotFoundError):
        return None


async def channel_can_open(organization_id: str, channel: str, task: Any) -> bool:
    """Whether everyone a post to ``channel`` is for can open ``task``."""
    addressee = await _addressee(organization_id, channel)
    if addressee is None:
        return False
    projects = await policy.accessible_project_ids_for_read(addressee)
    return task.id in await _open_to(addressee, projects, [task])


async def project_can_open(organization_id: str, project_id: str | None, task: Any) -> bool:
    """Whether everyone who can read the project can open ``task``."""
    return project_id is not None and task.id in await _open_to(
        _newcomer(organization_id), {project_id}, [task]
    )


def cannot_open(channel: str, task: Any) -> str:
    """What to tell whoever assigned ``task`` to a channel that can't open it."""
    scope = (getattr(task, "metadata", None) or {}).get("memory_scope")
    keeps_its_readers = scope not in (None, MemoryScope.PROJECT.value)
    if channel.startswith("@"):
        problem = f"{channel} can't open this task yet, so they get no message about it."
        where = "a project you share"
    else:
        problem = (
            f"{channel} only hears about tasks that are open to your whole organization, and "
            "this one isn't, so no message goes there."
        )
        where = "a project that is open to everyone"
    if keeps_its_readers:
        return f"{problem} Moving it won't change who can read it: create it again in {where}."
    return f"{problem} Put it in {where}, then assign it again."


def row_in_flight(entity_type: str, metadata: Mapping[str, Any], created_by: str | None) -> Any:
    """What says who can open a row that is still being written, and can't be read back yet."""
    return SimpleNamespace(
        entity_type=EntityType(entity_type), metadata=dict(metadata), created_by=created_by
    )


async def assignment_warnings(organization_id: str, row: Any, assignees: object) -> list[str]:
    """What to tell whoever gave ``row`` these assignees, one line per channel it doesn't reach.

    ``row`` is the task, or its ID to read it as it is stored now. Only a task
    has notices to miss, so any other row gets no lines. The write is made by
    the time this runs, so a lookup that fails is logged and costs the advice,
    not the answer.
    """
    warnings: list[str] = []
    channels = assigned_channels(assignees)
    if not channels:
        return warnings
    try:
        if isinstance(row, str):
            row = next(iter(await stored_tasks(organization_id, [row])), None)
        if row is None or row.entity_type != EntityType.TASK:
            return warnings
        for channel in channels:
            addressee = await _addressee(organization_id, channel)
            if addressee is None:
                warnings.append(
                    f"Nobody reads {channel}, so nobody hears about this task there. "
                    "Check the name."
                )
            elif not _may_read(
                addressee, await policy.accessible_project_ids_for_read(addressee), row
            ):
                warnings.append(cannot_open(channel, row))
    except Exception as exc:
        log.warning("task_assignment_check_failed", error=str(exc))
    return warnings


async def stored_tasks(organization_id: str, task_ids: Iterable[str]) -> list[Any]:
    """These tasks as they are stored now, without the ones that are gone.

    A stored row can hold a value its model refuses. Nobody can open such a
    task, and it must not cost the others their answer.
    """
    wanted = list(dict.fromkeys(task_ids))
    manager = (await get_entity_graph_runtime(organization_id)).entity_manager
    try:
        return await manager.get_many(wanted, include_embeddings=False)
    except ValidationError:
        tasks = []
        for task_id in wanted:
            try:
                tasks.append(await manager.get(task_id))
            except (EntityNotFoundError, ValidationError):
                continue
        return tasks


async def without_closed_notices(
    ctx: AuthContext, messages: Sequence[NetMessageRecord]
) -> list[NetMessageRecord]:
    """The same messages, minus the text of each notice about a task ``ctx`` can't open.

    The message itself stays, so cursors and counts mean the same to everybody.
    A task that is gone can be opened by nobody.
    """
    about = {message.id: noticed_task_id(message) for message in messages}
    task_ids = [task_id for task_id in about.values() if task_id is not None]
    if not task_ids:
        return list(messages)
    organization_id = str(ctx.organization_id)
    tasks, projects = await asyncio.gather(
        stored_tasks(organization_id, task_ids), policy.accessible_project_ids_for_read(ctx)
    )
    readable = {None, *await _open_to(ctx, projects, tasks)}
    return [
        message if about[message.id] in readable else replace(message, body=WITHHELD_BODY)
        for message in messages
    ]


__all__ = [
    "TASK_THREAD_PREFIX",
    "WITHHELD_BODY",
    "assigned_channels",
    "assignment_body",
    "assignment_warnings",
    "cannot_open",
    "channel_can_open",
    "noticed_task_id",
    "project_can_open",
    "row_in_flight",
    "stored_tasks",
    "thread_task_id",
    "unassignment_body",
    "without_closed_notices",
]
