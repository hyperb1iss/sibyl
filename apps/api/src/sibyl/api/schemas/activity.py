"""Team activity response models."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ActivityWindowLabel = Literal["24h", "7d", "30d"]
ActivityKind = Literal[
    "capture",
    "task_created",
    "task_completed",
    "decision",
    "note",
    "procedure",
    "entity",
]
TeamMemberRole = Literal["owner", "admin", "member", "viewer"]
# A person, or a bot (a service principal a person sponsors).
PrincipalKindLabel = Literal["user", "service"]


class ActivityWindow(BaseModel):
    """The half-open interval ``[since, until)`` the counts cover."""

    since: datetime
    until: datetime
    label: ActivityWindowLabel


class ActivityCounts(BaseModel):
    """What one member did in the window, among rows the caller may read."""

    captures: int = 0
    tasks_created: int = 0
    tasks_completed: int = 0
    decisions: int = 0
    notes: int = 0
    procedures: int = 0
    other: int = Field(
        default=0,
        description=(
            "Items of kind `entity`: authored rows that are not tasks, decisions, "
            "notes or procedures (error patterns, epics, artifacts, plans, ...)."
        ),
    )


class TeamActivityPerson(BaseModel):
    """One organization member and their activity in the window."""

    user_id: str
    name: str
    email: str | None = None
    avatar_url: str | None = None
    role: TeamMemberRole
    kind: PrincipalKindLabel = Field(
        default="user", description="`service` for a bot, which a person sponsors"
    )
    sponsor_user_id: str | None = Field(default=None, description="Set for a bot: its sponsor")
    counts: ActivityCounts = Field(default_factory=ActivityCounts)
    last_active_at: datetime | None = None


class TeamActivityItem(BaseModel):
    """One readable event in the window, attributed to a member."""

    kind: ActivityKind
    id: str
    title: str
    entity_type: str | None = None
    project_id: str | None = None
    actor_id: str
    actor_name: str | None = Field(
        default=None, description="The member's display name, as the member list shows it"
    )
    actor_avatar_url: str | None = None
    actor_kind: PrincipalKindLabel = Field(
        default="user", description="`service` when a bot did this"
    )
    project_name: str | None = Field(
        default=None, description="Set when project_id names a project the caller can read"
    )
    at: datetime
    href: str


class ActivityProjectTotal(BaseModel):
    """How many readable events one project had in the window."""

    project_id: str | None = Field(
        default=None, description="Null for events that belong to no project"
    )
    events: int


class TeamActivityResponse(BaseModel):
    """Per-member activity for the caller's current organization."""

    window: ActivityWindow
    project_id: str | None = Field(
        default=None, description="The project filter when exactly one project was requested"
    )
    project_ids: list[str] | None = Field(
        default=None, description="Every requested project; activity in any of them counts"
    )
    actor_id: str | None = Field(
        default=None, description="When set, `recent` holds only this member's events"
    )
    people: list[TeamActivityPerson]
    recent: list[TeamActivityItem]
    project_totals: list[ActivityProjectTotal] = Field(
        default_factory=list,
        description=(
            "Every project with events in the window, listed in `recent` or not;"
            " with `actor_id`, that member's events"
        ),
    )
    truncated: bool = Field(default=False, description="More events existed than `recent` holds")
