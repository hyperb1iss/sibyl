"""Each person's home page, laid out by Sibyl from what is going on around them.

Everything the model reads comes from rows its reader could already open, and
what it returns is a layout: which sections, in which order, about which
project or thread. The page looks the content up live, as its reader. Without
a language model there is no layout, and the page shows its standard one.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from sibyl.api.routes import entity_contracts as contracts
from sibyl.api.routes.activity import (
    execute_surreal_graph_query,
    load_graph_rows,
    private_row_clause,
    readable_entities,
    resolve_reader_scope,
)
from sibyl.api.routes.activity_rollup import resolve_window
from sibyl.api.routes.metrics import get_project_summaries
from sibyl.api.routes.net import author_directory
from sibyl.api.schemas.metrics import ProjectSummary
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import get_auth_context, get_current_organization, require_org_role
from sibyl.persistence.auth_runtime import get_member_handle, merge_user_preferences
from sibyl_core.ai.errors import AIError
from sibyl_core.ai.home_layout import (
    Conversation,
    HomeLayout,
    build_home_layout_prompt,
    home_layout_composer,
)
from sibyl_core.auth import AuthOrganization
from sibyl_core.models.entities import Entity
from sibyl_core.services.graph_records import _ENTITY_LIST_FIELDS
from sibyl_core.services.net import NetMessageRecord, read_net_feed

log = structlog.get_logger()

router = APIRouter(
    prefix="/home",
    tags=["home"],
    dependencies=[Depends(require_org_role(*contracts.READ_ROLES))],
)

PREFERENCE = "homes"
MAX_WISHES = 8
SAME_VISIT = timedelta(minutes=30)
SAVED_KINDS = frozenset(
    {"decision", "rule", "procedure", "error_pattern", "pattern", "plan", "idea"}
)
OPEN_TASKS_OF = (
    f"SELECT {_ENTITY_LIST_FIELDS} FROM entity "  # noqa: S608
    "WHERE group_id = $group_id AND entity_type = 'task' "
    "AND status IN ['doing', 'review', 'blocked', 'todo'] "
    "AND attributes.assignees CONTAINS $inbox"
)

Wish = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]


class HomeRequest(BaseModel):
    wish: Wish | None = Field(
        default=None, description="Something they want from this page, in their own words"
    )
    forget: Wish | None = Field(default=None, description="An earlier wish to drop")


class HomeResponse(BaseModel):
    layout: HomeLayout | None = Field(
        description="Null when the page should show its standard home"
    )
    wishes: list[str]
    made_at: datetime | None = None


class SavedHome(BaseModel):
    layout: HomeLayout | None = None
    wishes: list[Wish] = Field(default_factory=list)
    made_at: datetime | None = None
    made_from: str | None = None
    here_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Situation:
    """What Sibyl knows about one person's day, all of it theirs to read."""

    tasks: list[Entity]
    inbox: list[NetMessageRecord]
    threads: dict[tuple[str, str], list[NetMessageRecord]]
    projects: list[ProjectSummary]
    saved: list[Entity]
    names: Mapping[str, str]
    user_id: str

    def project_name(self, project_id: object) -> str:
        return next((p.name for p in self.projects if p.id == project_id), "no project")


def _saved_home(preferences: Mapping[str, Any] | None, organization_id: str) -> SavedHome:
    """The stored home. The person can write their own preferences, so it is checked again."""
    homes = (preferences or {}).get(PREFERENCE)
    raw = homes.get(organization_id) if isinstance(homes, Mapping) else None
    try:
        return SavedHome.model_validate(raw or {})
    except ValidationError:
        return SavedHome()


async def _their_open_tasks(group_id: str, inbox: str, scope: Any) -> list[Entity]:
    private, params = private_row_clause(scope)
    rows = await execute_surreal_graph_query(
        group_id, f"{OPEN_TASKS_OF}{private};", inbox=inbox, **params
    )
    return list(readable_entities(rows or [], scope).values())


def unanswered(
    letters: Sequence[NetMessageRecord], feed: Sequence[NetMessageRecord], user_id: str
) -> list[NetMessageRecord]:
    """Letters from other people that the reader has not replied to in the same thread."""
    replied: dict[str, datetime] = {}
    for message in feed:
        if message.author_user_id == user_id:
            replied[message.thread] = max(
                message.created_at, replied.get(message.thread, message.created_at)
            )
    return [
        letter
        for letter in letters
        if letter.author_user_id != user_id
        and not letter.thread.startswith("task:")
        and not (letter.thread in replied and replied[letter.thread] > letter.created_at)
    ]


async def read_situation(org: AuthOrganization, ctx: AuthContext, *, now: datetime) -> Situation:
    group_id, user_id = str(org.id), str(ctx.user.id)
    scope = await resolve_reader_scope(ctx, None)
    handle = await get_member_handle(organization_id=group_id, user_id=user_id)
    inbox = f"@{handle}"

    async def nothing() -> list[Entity]:
        return []

    summaries, (rows, _), tasks, mail, feed = await asyncio.gather(
        get_project_summaries(org=org, ctx=ctx),
        load_graph_rows(group_id, scope, resolve_window("7d", now=now)),
        _their_open_tasks(group_id, inbox, scope) if handle else nothing(),
        read_net_feed(
            organization_id=group_id,
            since=None,
            channels=[inbox] if handle else ["@"],
            limit=30,
        ),
        read_net_feed(organization_id=group_id, since=None, limit=120),
    )
    saved = [
        entity
        for entity in (await asyncio.to_thread(readable_entities, rows, scope)).values()
        if str(entity.entity_type) in SAVED_KINDS
    ]
    threads: dict[tuple[str, str], list[NetMessageRecord]] = {}
    for message in feed.messages:
        if message.channel.startswith("#") and message.thread:
            threads.setdefault((message.channel, message.thread), []).append(message)
    since = now - timedelta(days=7)
    letters = unanswered(
        [message for message in mail.messages if message.created_at >= since],
        feed.messages,
        user_id,
    )
    authors = await author_directory(
        {message.author_user_id for message in [*letters, *feed.messages]}
    )
    return Situation(
        tasks=tasks,
        inbox=letters,
        threads=threads,
        projects=summaries.projects_summary,
        saved=sorted(saved, key=lambda entity: str(entity.created_at), reverse=True)[:14],
        names={user: str(author.name or "someone") for user, author in authors.items()},
        user_id=user_id,
    )


def _ago(then: datetime, now: datetime) -> str:
    hours = (now - then).total_seconds() / 3600
    if hours < 1:
        return "under an hour ago"
    return f"{int(hours)} hours ago" if hours < 48 else f"{int(hours / 24)} days ago"


def describe(situation: Situation, saved: SavedHome, *, now: datetime) -> str:
    """The situation as the model reads it."""

    def said(message: NetMessageRecord) -> str:
        who = situation.names.get(message.author_user_id, "someone")
        return f"{who}, {_ago(message.created_at, now)}: {' '.join(message.body.split())[:180]}"

    def part(messages: Sequence[NetMessageRecord]) -> str:
        there = any(message.author_user_id == situation.user_id for message in messages)
        return "they take part" if there else "they are not in it"

    threads = sorted(situation.threads.items(), key=lambda kv: kv[1][-1].created_at, reverse=True)
    blocks: list[tuple[str, list[str]]] = [
        ("last here", [_ago(saved.here_at, now) if saved.here_at else "never"]),
        ("they told you", saved.wishes),
        (
            "their tasks",
            [
                f"{(task.metadata or {}).get('status')}, "
                f"{situation.project_name((task.metadata or {}).get('project_id'))}: {task.name}"
                for task in situation.tasks[:20]
            ],
        ),
        (
            "sent to them",
            [f"thread {m.thread or 'none'}, {said(m)}" for m in reversed(situation.inbox)],
        ),
        (
            "conversations",
            [
                f"{channel} thread {thread}, {len(messages)} messages, {part(messages)}. "
                f"last, {said(messages[-1])}"
                for (channel, thread), messages in threads[:8]
            ],
        ),
        (
            "projects (moving, to review, blocked, up next, done)",
            [
                f"{p.name}: {p.doing}, {p.review}, {p.blocked}, {p.todo}, {p.completed}"
                for p in situation.projects[:20]
            ],
        ),
        (
            "saved in the last week",
            [
                f"{entity.entity_type}, "
                f"{situation.project_name((entity.metadata or {}).get('project_id'))}: "
                f"{entity.name[:110]}"
                for entity in situation.saved
            ],
        ),
        (
            "their page now (keep it as it is, unless something above gives you a reason)",
            [section.model_dump_json(exclude_none=True) for section in saved.layout.sections]
            if saved.layout
            else [],
        ),
    ]
    return "\n\n".join(
        f"{title}:\n" + "\n".join(f"- {line}" for line in lines or ["nothing"])
        for title, lines in blocks
    )


def fingerprint(situation: Situation, wishes: Sequence[str], *, now: datetime) -> str:
    """Changes with a new day, and when something happened to this person.

    The rest of the team talking or saving things does not change it, so a
    busy team does not keep a language model running.
    """
    facts = [
        now.date().isoformat(),
        sorted(f"{t.id}:{(t.metadata or {}).get('status')}" for t in situation.tasks),
        sorted(message.id for message in situation.inbox),
        sorted(
            key
            for key, messages in situation.threads.items()
            if any(message.author_user_id == situation.user_id for message in messages)
        ),
        list(wishes),
    ]
    return sha256(repr(facts).encode()).hexdigest()


def only_real(layout: HomeLayout, situation: Situation) -> HomeLayout | None:
    """Drop sections about a project or a thread this person was not shown."""
    projects = {project.name for project in situation.projects}
    kept = [
        section
        for section in layout.sections
        if getattr(section, "project", None) in {None, *projects}
        and (
            not isinstance(section, Conversation)
            or (section.channel, section.thread) in situation.threads
        )
    ]
    return HomeLayout(sections=kept) if kept else None


async def _keep(
    org: AuthOrganization, ctx: AuthContext, saved: SavedHome, fields: set[str]
) -> None:
    """Store some fields and leave the rest, which another request may have just changed.

    Wishes are written before the model is asked and never after, so a layout
    that was already on its way cannot undo one.
    """
    await merge_user_preferences(
        user_id=ctx.user.id,
        preferences={PREFERENCE: {str(org.id): saved.model_dump(mode="json", include=fields)}},
        organization_id=org.id,
    )


@router.get("", response_model=HomeResponse)
async def read_home(
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> HomeResponse:
    """The caller's home as it was last laid out."""
    saved = _saved_home(ctx.user.preferences, str(org.id))
    return HomeResponse(layout=saved.layout, wishes=saved.wishes, made_at=saved.made_at)


@router.post("", response_model=HomeResponse)
async def lay_out_home(
    request: HomeRequest,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> HomeResponse:
    """Bring the caller's home up to date with what is going on, and return its layout.

    The model runs once a day, when something happened to the caller since the
    last layout, and when they say what they want.
    """
    now, organization_id = datetime.now(UTC), str(org.id)
    saved = _saved_home(ctx.user.preferences, organization_id)
    wishes = [wish for wish in saved.wishes if wish != request.forget]
    if request.wish and request.wish not in wishes:
        wishes = [*wishes, request.wish][-MAX_WISHES:]
    if wishes != saved.wishes:
        saved = saved.model_copy(update={"wishes": wishes})
        await _keep(org, ctx, saved, {"wishes"})

    changed: set[str] = set()
    situation = await read_situation(org, ctx, now=now)
    made_from = fingerprint(situation, wishes, now=now)
    if made_from != saved.made_from or saved.layout is None:
        try:
            made = await home_layout_composer().extract(
                build_home_layout_prompt(describe(situation, saved, now=now))
            )
        except AIError as exc:
            # The saved layout stays up. The next visit asks again.
            log.info("home_layout_skipped", error_type=type(exc).__name__)
        else:
            made_home = {
                "layout": only_real(made, situation),
                "made_at": now,
                "made_from": made_from,
            }
            saved = saved.model_copy(update=made_home)
            changed.update(made_home)
    if saved.here_at is None or now - saved.here_at > SAME_VISIT:
        saved = saved.model_copy(update={"here_at": now})
        changed.add("here_at")
    if changed:
        await _keep(org, ctx, saved, changed)
    return HomeResponse(layout=saved.layout, wishes=saved.wishes, made_at=saved.made_at)


__all__ = [
    "describe",
    "fingerprint",
    "lay_out_home",
    "only_real",
    "read_home",
    "read_situation",
    "router",
]
