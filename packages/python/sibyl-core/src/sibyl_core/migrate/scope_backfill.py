"""Give every graph row that says nothing about its readers an audience.

Rows written before scopes existed carry none, and one that names no project
either is served only to the person recorded as its writer. A row that records
nobody is served to no one until this pass has run, so the pass finds each row
the audience it was written for, in this order:

1. **The row itself**, when it names one only in the JSON copy of its metadata
   that the oldest releases kept. Statements cannot parse that copy, so the pass
   writes the audience beside it.
2. **The raw capture** it came from, when ``attributes.raw_memory_id`` still
   resolves. A capture knows whether it was private, and its values replace
   whatever the graph row carried. A capture that says nothing any reader could
   satisfy is private to the person it names.
3. **The row it belongs to.** A task's note and what was learned from the task
   are read by the people who read the task, and an entity, fact or passage
   taken out of a memory by the people who read the memory. A note in another
   project than its task names its readers by that project and keeps them. A
   task or memory whose own scope lets nobody in has no readers to pass on.
4. **The crawler** that fetched it. Its pages were never one person's, so the
   whole organization reads them. The same holds for a capture whose author
   kept it for the organization or the public.
5. **Its project**, whose members are already its readers.
6. **The person recorded as its writer**, while they are in this organization.
   ``created_by`` also holds the names of programs, and somebody who left reads
   nothing here. A bot keeps what it wrote. Many old rows record nobody, and
   the copy of a memory that the server archived beside its row still names the
   person.
7. **The organization's owner**, for what is left. An organization with several
   owners has to say which one; the pass never picks.

The capture is asked before any other row because it is the only source that can
say ``private``. Asking the project first would hand a private memory that lost
its stamp to everyone in that project.

What somebody kept private stays theirs after they have left. It never goes to
the organization's owner, so nobody reads it, and the pass counts it apart. Only
a note on a task that nobody reads stays with whoever wrote the note.

The same holds for a row that was captured and whose capture can't be found any
more. A capture was private unless its writer said otherwise, and without it
nothing tells what they said. In a project the row stays with the people who
read the project. Outside one it is its writer's.

Rows already stamped ``private`` that name no owner are readable by nobody. The
pass gives one to the person that its capture names, or else its own writer
field, or else the row it belongs to. It never reaches the organization's owner,
not even through that row: somebody marked it private, and nothing says whose it
is.

A task or epic outside every project is left as it is when a member wrote it.
It already reads as theirs, and a stamp would keep it private after it moved
into a project.

A row with a scope and an owner is never selected, so nothing can be widened or
downgraded and a second run is a no-op. Two kinds are counted apart: the rows
whose own writer said ``organization``, which every member reads, and those with
a scope that lets nobody in, because it is retired, unknown or empty, or because
it takes a key and has none. The pass doesn't guess who should read them. Nor
does it for a row whose project isn't text, or whose old copy can't be read and
names a scope or project that the row has nowhere else. Such a row was for
somebody, and nothing says for whom. It stays as it is until it is repaired, and
passes no audience on.

Every row records which rule applied, what the pass overwrote and what it left,
which lets ``reverse`` put the prior values back exactly rather than guess which
fields it created, and leave a row alone that somebody moved since.

A server may write the same rows meanwhile. Only the audience is written, and a
row that was edited or moved after the pass read it is read and decided again.
"""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

import structlog

from sibyl_core.auth.memory_policy import UNREADABLE_PROJECT_ID, stated_project_id
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.migrate.row_changes import RowChange, write_unchanged_rows
from sibyl_core.models.entities import EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.graph_common import normalize_graph_records
from sibyl_core.services.graph_records import _entity_from_row

if TYPE_CHECKING:
    from sibyl_core.models.entities import Entity
    from sibyl_core.services.graph_client import SurrealGraphClient

log = structlog.get_logger()

SCOPE_BACKFILL_SOURCE_KEY = "scope_backfill_source"
SCOPE_BACKFILL_PRIOR_KEY = "scope_backfill_prior"

# Which rule gave a row its audience, stored on the row under the source key.
SOURCE_OLD_COPY = "old_copy"
SOURCE_RAW_CAPTURE = "raw_capture"
SOURCE_TASK = "task"
SOURCE_SOURCE_MEMORY = "source_memory"
SOURCE_CRAWLER = "crawler"
SOURCE_DERIVED_PROJECT = "derived_project"
SOURCE_RECORDED_WRITER = "recorded_writer"
SOURCE_ORGANIZATION_OWNER = "organization_owner"

# Why a row was left as it is. Nobody can read a row in any of these groups.
LEFT_NEEDS_OWNER = "needs_owner"
LEFT_PRIVATE_WITHOUT_OWNER = "private_without_owner"
LEFT_PROJECT_UNREADABLE = "project_unreadable"

# The scopes read by belonging to what the scope key names: a project, a team,
# or a delegation.
_MEMBER_SCOPES = frozenset({MemoryScope.PROJECT, MemoryScope.TEAM, MemoryScope.DELEGATED})
_SCOPES_WITH_READERS = _MEMBER_SCOPES | {MemoryScope.PRIVATE, MemoryScope.ORGANIZATION}
# Scopes whose author chose the whole organization, or more.
_SCOPES_FOR_EVERYONE = frozenset({MemoryScope.ORGANIZATION, MemoryScope.PUBLIC})

_PAGE_SIZE = 500
_WRITE_BATCH = 200
# How often a batch looks at rows that keep changing. The next run gets the rest.
_LOOKS = 3
AUDIENCE_COLUMNS = ("memory_scope", "project_id")
_AUDIENCE_FIELDS = (*AUDIENCE_COLUMNS, "scope_key", "principal_id")
# A projected fact belongs to a memory, which may be a note that belongs to a
# task. Nothing stored nests deeper, and the limit keeps a damaged row that
# names itself from being followed forever.
_MAX_PARENTS = 3

# What the crawler leaves on the rows it writes: its name as their writer, or an
# id of its own.
_CRAWLER_WRITER = "crawler_graph_integration"
_CRAWLED_GUIDANCE_ID = "guidance:"

_ABSENT = "[NONE, NULL]"
_BLANK = "[NONE, NULL, '']"
_SCOPE = "(attributes.memory_scope ?? memory_scope)"
_CRAWLED = (
    f"(string::starts_with(uuid, '{_CRAWLED_GUIDANCE_ID}')"
    f" OR '{_CRAWLER_WRITER}' IN [created_by, attributes.created_by])"
)
# Rows whose own writer said the whole organization: not stamped by this pass,
# not the crawler's, and not taken out of another memory.
_SAID_ORGANIZATION = (
    f"({_SCOPE} = '{MemoryScope.ORGANIZATION.value}'"
    f" AND attributes.{SCOPE_BACKFILL_SOURCE_KEY} IN {_ABSENT}"
    f" AND attributes.source_entity_id IN {_ABSENT} AND NOT {_CRAWLED})"
)
_SCOPELESS = f"(memory_scope IN {_ABSENT} AND attributes.memory_scope IN {_ABSENT})"
_PRIVATE_WITHOUT_OWNER = (
    f"((attributes.memory_scope = '{MemoryScope.PRIVATE.value}'"
    f" OR (attributes.memory_scope IN {_ABSENT}"
    f" AND memory_scope = '{MemoryScope.PRIVATE.value}'))"
    f" AND attributes.principal_id IN {_BLANK} AND attributes.scope_key IN {_BLANK})"
)
# A statement can look into the JSON copy but not parse it. Readers merge what
# it says under the values beside it.
_PROJECT_IN_OLD_COPY = (
    "(string::contains(string::replace(<string>(attributes.metadata ?? ''), ' ', ''),"
    """ '"project_id":"'))"""
)
_NO_PROJECT = f"(project_id IN {_BLANK} AND attributes.project_id IN {_BLANK})"
# The writer is the column, or the bag when the column is empty, as for a reader.
_OWN_WORK_ITEM = (
    f"(entity_type IN ['{EntityType.TASK.value}', '{EntityType.EPIC.value}']"
    f" AND {_NO_PROJECT} AND NOT {_PROJECT_IN_OLD_COPY} AND (created_by IN $members"
    f" OR (created_by IN {_BLANK} AND attributes.created_by IN $members)))"
)
# Shared by the walk and the post-run sweep so the two cannot disagree about
# what still needs an audience. A project's own row is not work: it is read
# through its own id.
_WITHOUT_AUDIENCE = (
    f"(entity_type != '{EntityType.PROJECT.value}'"
    f" AND (({_SCOPELESS} AND NOT {_OWN_WORK_ITEM}) OR {_PRIVATE_WITHOUT_OWNER}))"
)
# The rows that a server's operator should hear about. Search looks beside the
# JSON copy and not into it, so a project named only there counts as none. A
# private row that lost its owner was hidden before this pass existed.
_WAITING = f"({_WITHOUT_AUDIENCE} AND {_SCOPELESS} AND {_NO_PROJECT})"

_STAMPED_BY_THE_PASS = f"attributes.{SCOPE_BACKFILL_SOURCE_KEY} != NONE"


class RowCaptures(Protocol):
    """What an organization's raw captures say about the rows made from them."""

    async def audience(self, raw_memory_id: str) -> tuple[str, str | None, str | None] | None:
        """A capture's scope, scope key and owner, or None when it is gone."""

    async def writer(self, entity_id: str) -> str | None:
        """The account whose memory the server archived beside this row."""


@dataclass(frozen=True, slots=True)
class ScopeBackfillResult:
    """Outcome of one organization's scope backfill, counted by entity type."""

    success: bool
    organization_id: str
    dry_run: bool
    scanned: int = 0
    # Rows stamped, or that a dry run would stamp: rule, then entity type.
    stamped_by_rule: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    # What a dry run would write, by row id: the values of the row's audience.
    planned: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # Why each row was left as it is, by row id.
    left: Mapping[str, str] = field(default_factory=dict)
    # Rows stamped private to a bot, by entity type. Also counted by rule.
    kept_by_bots: Mapping[str, int] = field(default_factory=dict)
    # Rows a reverse run put back as they were, or that its dry run would.
    reverted: int = 0
    # Rows a reverse run left alone, because somebody moved them since the stamp.
    moved_since: int = 0
    # Rows stamped private that had lost their owner. Also counted by rule.
    repaired: int = 0
    # Rows that already named the organization, by entity type. The pass leaves
    # them alone.
    said_organization: Mapping[str, int] = field(default_factory=dict)
    remaining: int = 0
    duration_seconds: float = 0.0
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def stamped(self) -> int:
        return sum(sum(by_type.values()) for by_type in self.stamped_by_rule.values())

    @property
    def needs_owner(self) -> int:
        """Rows waiting for the organization to say which owner takes them."""
        return sum(reason == LEFT_NEEDS_OWNER for reason in self.left.values())

    @property
    def outstanding(self) -> int:
        """Rows this pass could stamp but did not reach.

        Counted from a sweep after the run, because ``scanned`` only knows what
        the cursor walked past. A row inserted behind the cursor, made scopeless
        again by a concurrent upsert, or edited between its read and its write
        would otherwise leave the pass reporting a completion it did not achieve.
        Non-zero means run again against a quiet graph, not that anything broke.

        A dry run writes nothing, so every row it would have stamped is still
        there afterwards and none of it is outstanding work.
        """
        if self.dry_run:
            return 0
        return max(0, self.remaining - len(self.left))


async def backfill_entity_scope_in_org(
    client: SurrealGraphClient,
    *,
    group_id: str,
    captures: RowCaptures,
    members: Collection[str],
    bots: Collection[str],
    owner: str | None = None,
    dry_run: bool = True,
    reverse: bool = False,
) -> ScopeBackfillResult:
    """Stamp, or unstamp, one organization's rows that name no audience.

    ``dry_run`` counts what would change and writes nothing. ``reverse`` clears
    only the rows this pass stamped, identified by the marker it wrote, so an
    unrelated stamp is never disturbed. A row that somebody moved since then
    keeps its readers.

    ``captures`` and ``members`` have no default, because idempotence does not
    undo a wrong answer: a private memory stamped for its project without asking
    its capture is scoped from then on, so a corrected re-run does not select
    it. ``members`` holds the id of every account in this organization; a
    ``created_by`` outside it names a program, or somebody who reads nothing
    here any more. ``bots`` says which of them are no person.

    ``owner`` takes the rows nothing else claims. Without it they are counted
    and left alone. ``reverse`` ignores all four.
    """
    started = time.time()
    log.info(
        "scope_backfill_start",
        organization_id=group_id,
        dry_run=dry_run,
        reverse=reverse,
    )
    # Owned out here so a failure can still report the batches that landed.
    # Writes commit per batch, so an abort mid-run leaves the org partially
    # migrated; a result that zeroed those counts would describe the run as
    # having done nothing when it did not.
    counts = _Counts()
    errors: tuple[str, ...] = ()
    remaining = 0
    said_organization: Mapping[str, int] = {}
    try:
        if reverse:
            await _reverse_in_org(client, group_id=group_id, dry_run=dry_run, counts=counts)
            remaining = await _count_rows(
                client, group_id=group_id, members=(), predicate=_STAMPED_BY_THE_PASS
            )
        else:
            await _forward_in_org(
                client,
                group_id=group_id,
                audiences=_Audiences(
                    client,
                    group_id=group_id,
                    captures=captures,
                    members=frozenset(members),
                    owner=owner,
                ),
                bots=frozenset(bots),
                dry_run=dry_run,
                counts=counts,
            )
            # Counted after the walk rather than inferred from it: the cursor
            # cannot see a row that became scopeless behind it.
            remaining = await _count_rows(
                client, group_id=group_id, members=members, predicate=_WITHOUT_AUDIENCE
            )
            said_organization = await _count_by_type(
                client, group_id=group_id, members=members, predicate=_SAID_ORGANIZATION
            )
    except Exception as exc:
        log.exception(
            "scope_backfill_failed",
            organization_id=group_id,
            error_type=type(exc).__name__,
        )
        errors = (str(exc),)

    result = ScopeBackfillResult(
        success=not errors,
        organization_id=group_id,
        dry_run=dry_run,
        scanned=counts.scanned,
        stamped_by_rule={rule: dict(by_type) for rule, by_type in counts.stamped.items()},
        planned=counts.planned,
        left=counts.left,
        kept_by_bots=dict(counts.kept_by_bots),
        reverted=counts.reverted,
        moved_since=counts.moved_since,
        repaired=counts.repaired,
        said_organization=dict(said_organization),
        remaining=remaining,
        duration_seconds=time.time() - started,
        errors=errors,
    )
    log.info(
        "scope_backfill_finished",
        organization_id=group_id,
        success=result.success,
        dry_run=dry_run,
        reverse=reverse,
        scanned=result.scanned,
        stamped=result.stamped_by_rule,
        left=dict(Counter(result.left.values())),
        kept_by_bots=result.kept_by_bots,
        reverted=result.reverted,
        moved_since=result.moved_since,
        repaired=result.repaired,
        said_organization=result.said_organization,
        remaining=remaining,
        duration=result.duration_seconds,
    )
    return result


@dataclass
class _Counts:
    scanned: int = 0
    reverted: int = 0
    moved_since: int = 0
    repaired: int = 0
    stamped: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    planned: dict[str, dict[str, Any]] = field(default_factory=dict)
    left: dict[str, str] = field(default_factory=dict)
    kept_by_bots: Counter[str] = field(default_factory=Counter)


async def count_waiting_rows(
    client: SurrealGraphClient,
    *,
    group_id: str,
    captures: RowCaptures,
    members: Collection[str],
) -> int:
    """Rows that name neither a scope nor a project, and that a run would change.

    A row that waits for the choice of an owner is one of them. One that no run
    can help is not, or an operator would be told to run the command for ever.
    """
    audiences = _Audiences(
        client, group_id=group_id, captures=captures, members=frozenset(members), owner=None
    )
    waiting = 0
    async for entity in _iter_entities_matching(
        client, group_id=group_id, predicate=_WAITING, members=audiences.members
    ):
        audience = await audiences.of(entity)
        waiting += not isinstance(audience, str) or audience == LEFT_NEEDS_OWNER
    return waiting


async def _count_rows(
    client: SurrealGraphClient, *, group_id: str, members: Collection[str], predicate: str
) -> int:
    return (
        await _count_by_type(client, group_id=group_id, members=members, predicate=predicate)
    ).total()


async def _count_by_type(
    client: SurrealGraphClient, *, group_id: str, members: Collection[str], predicate: str
) -> Counter[str]:
    rows = normalize_graph_records(
        await client.execute_query(
            "SELECT entity_type, count() AS n FROM entity"
            f" WHERE group_id = $group_id AND {predicate} GROUP BY entity_type;",
            group_id=group_id,
            members=sorted(members),
        )
    )
    return Counter({str(row["entity_type"]): _number(row["n"]) for row in rows})


def _number(counted: object) -> int:
    return int(counted) if isinstance(counted, int | float | str) else 0


async def _forward_in_org(
    client: SurrealGraphClient,
    *,
    group_id: str,
    audiences: _Audiences,
    bots: frozenset[str],
    dry_run: bool,
    counts: _Counts,
) -> None:
    pending: list[RowChange] = []
    found: dict[str, _Audience] = {}

    async def decide(entity: Entity) -> RowChange | None:
        audience = await audiences.of(entity)
        if isinstance(audience, str):
            counts.left[entity.id] = audience
            return None
        found[entity.id] = audience
        return _stamped(entity, audience)

    async def read_again(ids: Sequence[str]) -> list[Entity]:
        return await _still_matching(
            client,
            ids,
            group_id=group_id,
            predicate=_WITHOUT_AUDIENCE,
            members=audiences.members,
        )

    async def write_pending() -> None:
        for change in await _write(
            client,
            pending,
            group_id=group_id,
            operation="forward",
            dry_run=dry_run,
            read_again=read_again,
            decide=decide,
        ):
            audience, entity_type = found[change.row.id], change.row.entity_type.value
            counts.stamped[audience.rule][entity_type] += 1
            if audience.only_reader in bots:
                counts.kept_by_bots[entity_type] += 1
            if dry_run:
                counts.planned[change.row.id] = change.metadata
            counts.repaired += _lost_its_owner(change.row)
        pending.clear()
        found.clear()

    async for entity in _iter_entities_matching(
        client, group_id=group_id, predicate=_WITHOUT_AUDIENCE, members=audiences.members
    ):
        counts.scanned += 1
        if (change := await decide(entity)) is not None:
            pending.append(change)
        if len(pending) >= _WRITE_BATCH:
            await write_pending()
    await write_pending()


@dataclass(frozen=True, slots=True)
class _Audience:
    """Who reads a row, and the rule that says so."""

    rule: str
    memory_scope: str
    scope_key: str | None = None
    # The owner of a private row. On any other it is only authorship.
    principal_id: str | None = None
    project_id: str | None = None

    @property
    def only_reader(self) -> str | None:
        """The one account that a private audience names."""
        if self.memory_scope != MemoryScope.PRIVATE:
            return None
        return self.principal_id or self.scope_key

    @property
    def lets_nobody_in(self) -> bool:
        """Whether the read rule never answers yes to this scope, whoever asks."""
        if self.memory_scope in _MEMBER_SCOPES:
            return self.scope_key is None
        return self.memory_scope not in _SCOPES_WITH_READERS


def _private_to(person: str, *, rule: str) -> _Audience:
    return _Audience(rule, MemoryScope.PRIVATE.value, principal_id=person)


def _person_named(audience: _Audience | str | None) -> str | None:
    """Whose an audience says a row is, unless it only fell to the owner."""
    if not isinstance(audience, _Audience) or audience.rule == SOURCE_ORGANIZATION_OWNER:
        return None
    return audience.principal_id


class _Audiences:
    """Finds the audience a row was written for, or the reason it has none."""

    def __init__(
        self,
        client: SurrealGraphClient,
        *,
        group_id: str,
        captures: RowCaptures,
        members: frozenset[str],
        owner: str | None,
    ) -> None:
        self._client = client
        self._group_id = group_id
        self._captures = captures
        self.members = members
        self._owner = owner

    async def of(self, entity: Entity, *, depth: int = 0) -> _Audience | str:
        if (stated := _own_audience(entity)) is not None:
            return stated
        # Whatever can't be read may also say whose a private row is.
        if stated_project_id(entity.metadata) == UNREADABLE_PROJECT_ID:
            return LEFT_PROJECT_UNREADABLE
        if _lost_its_owner(entity):
            return await self._traced_person(entity, depth=depth)
        if (captured := await self._captured(entity)) is not None:
            return captured
        lost_its_capture = _was_captured(entity)
        inherited = await self._inherited(entity, depth=depth)
        if (
            inherited is not None
            and not _lets_nobody_in(inherited)
            and not (lost_its_capture and _is_for_the_owner(inherited))
        ):
            return inherited
        if _crawled(entity):
            return _Audience(SOURCE_CRAWLER, MemoryScope.ORGANIZATION.value)
        if project_id := _text((entity.metadata or {}).get("project_id")):
            return _Audience(
                SOURCE_DERIVED_PROJECT,
                MemoryScope.PROJECT.value,
                scope_key=project_id,
                project_id=project_id,
            )
        writer = await self._account(entity)
        if writer in self.members or (writer and lost_its_capture):
            return _private_to(writer, rule=SOURCE_RECORDED_WRITER)
        return LEFT_PRIVATE_WITHOUT_OWNER if lost_its_capture else self._for_the_owner()

    async def _traced_person(self, entity: Entity, *, depth: int) -> _Audience | str:
        """The person a private row without an owner can be traced to, and nobody wider.

        An audience that ended with the organization's owner names no such person.
        """
        if person := _person_named(await self._captured(entity)):
            return _private_to(person, rule=SOURCE_RAW_CAPTURE)
        if writer := await self._account(entity):
            return _private_to(writer, rule=SOURCE_RECORDED_WRITER)
        inherited = await self._inherited(entity, depth=depth)
        if isinstance(inherited, _Audience) and (person := _person_named(inherited)):
            return _private_to(person, rule=inherited.rule)
        return LEFT_PRIVATE_WITHOUT_OWNER

    async def _captured(self, entity: Entity) -> _Audience | str | None:
        """What the raw capture says, or None when the row has none any more."""
        raw_memory_id = _text((entity.metadata or {}).get("raw_memory_id"))
        capture = await self._captures.audience(raw_memory_id) if raw_memory_id else None
        return None if capture is None else self._kept_by_capture(entity, *capture)

    async def _inherited(self, entity: Entity, *, depth: int) -> _Audience | str | None:
        """The audience of the row this one is part of, or None when it is part of none."""
        parent = _parent(entity.metadata or {}, entity)
        if parent is None or depth >= _MAX_PARENTS:
            return None
        rule, parent_id = parent
        row = await self._row(parent_id)
        if row is None or (rule == SOURCE_TASK and _in_another_project(entity, row)):
            return None
        inherited = await self.of(row, depth=depth + 1)
        if (
            rule == SOURCE_TASK
            and self.private_to_nobody_here(inherited)
            and (writer := self._writer(entity))
        ):
            return _private_to(writer, rule=SOURCE_RECORDED_WRITER)
        if isinstance(inherited, str) or inherited.rule == SOURCE_ORGANIZATION_OWNER:
            return inherited
        return replace(inherited, rule=rule)

    def _for_the_owner(self) -> _Audience | str:
        if self._owner is None:
            return LEFT_NEEDS_OWNER
        return _private_to(self._owner, rule=SOURCE_ORGANIZATION_OWNER)

    def private_to_nobody_here(self, audience: _Audience | str) -> bool:
        """Whether an audience is one person who left, or one that nothing names any more."""
        if isinstance(audience, str):
            return audience == LEFT_PRIVATE_WITHOUT_OWNER
        return audience.only_reader is not None and audience.only_reader not in self.members

    def _kept_by_capture(
        self, entity: Entity, scope: str, scope_key: str | None, principal_id: str | None
    ) -> _Audience | str:
        """A capture's own audience, which replaces whatever the row carries.

        A stale or forged ``principal_id`` winning over the capture's would lock
        the real owner out and hand a private row to whoever the stale value
        names. A capture kept for a scope nobody can be a member of is private
        to its writer, or the owner's once that person is gone, and never falls
        through to a wider rule. One kept private stays that person's.
        """
        person = _text(principal_id) or self._writer(entity) or _account_recorded(entity)
        if scope in _SCOPES_FOR_EVERYONE:
            return _Audience(
                SOURCE_RAW_CAPTURE, MemoryScope.ORGANIZATION.value, principal_id=person
            )
        if scope in _MEMBER_SCOPES and (key := _text(scope_key)):
            return _Audience(SOURCE_RAW_CAPTURE, scope, scope_key=key, principal_id=person)
        if scope != MemoryScope.PRIVATE and person not in self.members:
            return self._for_the_owner()
        if person is None:
            return LEFT_PRIVATE_WITHOUT_OWNER
        return _private_to(person, rule=SOURCE_RAW_CAPTURE)

    def _writer(self, entity: Entity) -> str | None:
        """The member recorded as this row's writer; a program's name is nobody."""
        return next((who for who in _recorded(entity) if who in self.members), None)

    async def _account(self, entity: Entity) -> str | None:
        """Whoever wrote this row, whether or not they still read here."""
        return (
            self._writer(entity)
            or _account_recorded(entity)
            or await self._captures.writer(entity.id)
        )

    async def _row(self, entity_id: str) -> Entity | None:
        rows = normalize_graph_records(
            await self._client.execute_query(
                "SELECT * FROM entity WHERE group_id = $group_id AND uuid = $uuid LIMIT 1;",
                group_id=self._group_id,
                uuid=entity_id,
            )
        )
        return _entity_from_row(rows[0]) if rows else None


def _lets_nobody_in(audience: _Audience | str) -> bool:
    if isinstance(audience, str):
        return audience == LEFT_PROJECT_UNREADABLE
    return audience.lets_nobody_in


def _is_for_the_owner(audience: _Audience | str) -> bool:
    if isinstance(audience, str):
        return audience == LEFT_NEEDS_OWNER
    return audience.rule == SOURCE_ORGANIZATION_OWNER


def _was_captured(entity: Entity) -> bool:
    """Whether this row was made from a raw capture, even one it no longer names.

    Servers from 1.3 on dropped the capture's id when an older client sent it,
    and kept the reason the capture was allowed.
    """
    metadata = entity.metadata or {}
    return any(_text(metadata.get(key)) for key in ("raw_memory_id", "raw_policy_reason"))


def _recorded(entity: Entity) -> list[str]:
    recorded = (entity.created_by, (entity.metadata or {}).get("created_by"))
    return [text for who in recorded if (text := _text(who))]


def _account_recorded(entity: Entity) -> str | None:
    """The account recorded as this row's writer, whether or not it still reads here."""
    return next(filter(_names_an_account, _recorded(entity)), None)


def _names_an_account(who: str) -> bool:
    """Accounts have a UUID, and the programs that write rows have a name."""
    try:
        UUID(who)
    except ValueError:
        return False
    return True


def _parent(metadata: Mapping[str, Any], entity: Entity) -> tuple[str, str] | None:
    """The rule and id of the row this one is part of, when it is part of one."""
    task_id = _text(metadata.get("task_id"))
    if task_id and (
        entity.entity_type is EntityType.NOTE
        or entity.id in (f"episode_{task_id}", f"procedure_{task_id}")
    ):
        return SOURCE_TASK, task_id
    if source_id := _text(metadata.get("source_entity_id")):
        return SOURCE_SOURCE_MEMORY, source_id
    return None


def _in_another_project(note: Entity, task: Entity) -> bool:
    own, its = (_text((row.metadata or {}).get("project_id")) for row in (note, task))
    return own is not None and own != its


def _own_audience(row: Entity) -> _Audience | None:
    """The audience a row already states, or None when this pass has to find it.

    One that an earlier run gave to the organization's owner still says so, for
    the rows that are part of it.
    """
    metadata = row.metadata or {}
    scope = metadata.get("memory_scope")
    if scope is None or _lost_its_owner(row):
        return None
    fell_to_owner = metadata.get(SCOPE_BACKFILL_SOURCE_KEY) == SOURCE_ORGANIZATION_OWNER
    project_id = stated_project_id(metadata)
    return _Audience(
        rule=SOURCE_ORGANIZATION_OWNER if fell_to_owner else SOURCE_OLD_COPY,
        memory_scope=str(scope),
        scope_key=_text(metadata.get("scope_key")),
        principal_id=_text(metadata.get("principal_id")),
        # What stands for a project that isn't text is never written to a row.
        project_id=None if project_id == UNREADABLE_PROJECT_ID else _text(project_id),
    )


def name_of_closed_scope(row: Entity) -> str:
    """How to name the scope of a row whose audience has nobody in it."""
    audience = _own_audience(row)
    if audience is None:
        return "none"
    if audience.memory_scope not in _MEMBER_SCOPES:
        return audience.memory_scope or "empty"
    return f"{audience.memory_scope} {'without a key' if audience.lets_nobody_in else 'with nobody in it'}"


def _lost_its_owner(entity: Entity) -> bool:
    """Whether a row is stamped private and names nobody it is private to."""
    metadata = entity.metadata or {}
    return metadata.get("memory_scope") == MemoryScope.PRIVATE.value and not (
        _text(metadata.get("principal_id")) or _text(metadata.get("scope_key"))
    )


def _crawled(entity: Entity) -> bool:
    metadata = entity.metadata or {}
    return entity.id.startswith(_CRAWLED_GUIDANCE_ID) or _CRAWLER_WRITER in (
        entity.created_by,
        metadata.get("created_by"),
    )


def _change(entity: Entity, values: dict[str, Any]) -> RowChange:
    """Audience values for one row; its scope and project are columns too."""
    return RowChange(
        entity, values, {name: values[name] for name in AUDIENCE_COLUMNS if name in values}
    )


def _audience_fields(metadata: Mapping[str, Any]) -> dict[str, str]:
    """Everything that decides who reads a row, without what is empty."""
    return {key: value for key in _AUDIENCE_FIELDS if (value := _text(metadata.get(key)))}


def _stamped(entity: Entity, audience: _Audience) -> RowChange:
    """Write an audience onto a row, recording what it replaced."""
    metadata = entity.metadata or {}
    values: dict[str, Any] = {"memory_scope": audience.memory_scope}
    # A stale key beside a private scope would name a second owner.
    if audience.scope_key is not None or metadata.get("scope_key") is not None:
        values["scope_key"] = audience.scope_key
    if audience.principal_id is not None:
        values["principal_id"] = audience.principal_id
    if audience.project_id is not None:
        values["project_id"] = _text(metadata.get("project_id")) or audience.project_id
    prior = {key: value for key in values if (value := metadata.get(key)) is not None}
    # Reverse needs all three facts, and none implies another: which fields the
    # pass wrote, what they held first, and the audience it left. Without the
    # first it would leave a field written where nothing was, or clear one that
    # was never touched. Without the last it would undo a later move.
    provenance = {
        SCOPE_BACKFILL_PRIOR_KEY: {
            "touched": list(values),
            "prior": prior,
            "left": _audience_fields(metadata | values),
        },
        SCOPE_BACKFILL_SOURCE_KEY: audience.rule,
    }
    return _change(entity, values | provenance)


def _put_back(entity: Entity) -> RowChange:
    """Restore what the forward pass recorded, without guessing which fields it introduced.

    Anything it overwrote comes back with its original value; anything it
    created is removed. Guessing is how a pre-existing scope_key gets deleted by
    a rollback that was supposed to be a no-op for it.
    """
    raw_record = (entity.metadata or {}).get(SCOPE_BACKFILL_PRIOR_KEY)
    record: dict[Any, Any] = raw_record if isinstance(raw_record, dict) else {}
    raw_prior = record.get("prior")
    prior: dict[Any, Any] = raw_prior if isinstance(raw_prior, dict) else {}
    touched = record.get("touched")
    values: dict[str, Any] = {SCOPE_BACKFILL_SOURCE_KEY: None, SCOPE_BACKFILL_PRIOR_KEY: None}
    # Somebody who moved the row since then decided who reads it. Releases
    # up to 1.7 did not record what they left, so their stamps go back.
    now = _audience_fields(entity.metadata or {})
    moved = record.get("left", now) != now
    for key in touched if isinstance(touched, list) and not moved else ():
        values[str(key)] = prior.get(key)
    return _change(entity, values)


async def _reverse_in_org(
    client: SurrealGraphClient,
    *,
    group_id: str,
    dry_run: bool,
    counts: _Counts,
) -> None:
    pending: list[RowChange] = []

    async def decide(entity: Entity) -> RowChange:
        return _put_back(entity)

    async def read_again(ids: Sequence[str]) -> list[Entity]:
        return await _still_matching(client, ids, group_id=group_id, predicate=_STAMPED_BY_THE_PASS)

    async def write_pending() -> None:
        for change in await _write(
            client,
            pending,
            group_id=group_id,
            operation="reverse",
            dry_run=dry_run,
            read_again=read_again,
            decide=decide,
        ):
            put_back = "memory_scope" in change.metadata
            counts.reverted += put_back
            counts.moved_since += not put_back
        pending.clear()

    async for entity in _iter_backfilled_entities(client, group_id=group_id):
        counts.scanned += 1
        pending.append(_put_back(entity))
        if len(pending) >= _WRITE_BATCH:
            await write_pending()
    await write_pending()


async def _iter_entities_matching(
    client: SurrealGraphClient,
    *,
    group_id: str,
    predicate: str,
    members: Collection[str] = (),
) -> Any:
    """Page rows matching a predicate this pass is about to falsify.

    Paging by uuid cursor rather than by offset is load-bearing here. Both
    passes select on the very field they then write, so each stamped page
    leaves the result set and every remaining row slides down into offsets
    already consumed. ``START`` would skip exactly as many rows as the last
    page stamped, and the short-page check would never fire, so the loop
    exited reporting success with the tail silently untouched. A cursor is
    stable under that mutation, and it keeps the dry run terminating too:
    there the set never shrinks, so a fixed ``START 0`` would spin forever.
    """
    cursor = ""
    while True:
        rows = normalize_graph_records(
            await client.execute_query(
                f"""
                SELECT *
                FROM entity
                WHERE group_id = $group_id
                    AND uuid > $cursor
                    AND {predicate}
                ORDER BY uuid
                LIMIT $limit;
                """,
                group_id=group_id,
                members=sorted(members),
                cursor=cursor,
                limit=_PAGE_SIZE,
            )
        )
        if not rows:
            return
        for row in rows:
            yield _entity_from_row(row)
        if len(rows) < _PAGE_SIZE:
            return
        cursor = str(rows[-1]["uuid"])


def _iter_backfilled_entities(
    client: SurrealGraphClient,
    *,
    group_id: str,
) -> Any:
    return _iter_entities_matching(
        client,
        group_id=group_id,
        predicate=_STAMPED_BY_THE_PASS,
    )


async def _still_matching(
    client: SurrealGraphClient,
    ids: Sequence[str],
    *,
    group_id: str,
    predicate: str,
    members: Collection[str] = (),
) -> list[Entity]:
    """These rows as they are now, without the ones that need no change any more."""
    statement, lookups = clumped(
        f"SELECT * FROM entity WHERE group_id = $group_id AND uuid IN $uuids AND {predicate}",
        "uuids",
        ids,
    )
    rows = await client.execute_query(
        f"RETURN {statement};", group_id=group_id, members=sorted(members), **lookups
    )
    return [_entity_from_row(row) for row in normalize_graph_records(rows)]


async def _write(
    client: SurrealGraphClient,
    changes: Sequence[RowChange],
    *,
    group_id: str,
    operation: str,
    dry_run: bool,
    read_again: Callable[[Sequence[str]], Awaitable[list[Entity]]],
    decide: Callable[[Entity], Awaitable[RowChange | None]],
) -> list[RowChange]:
    """Write one batch and return what it changed, or would change in a dry run.

    What changed on a row since it was read may be what decides its readers, as
    when somebody moved it. So such a row is read and decided again.
    """
    if dry_run:
        return list(changes)
    done: list[RowChange] = []
    for _ in range(_LOOKS):
        written = await write_unchanged_rows(
            client,
            [[change] for change in changes],
            group_id=group_id,
            operation=f"scope_backfill:{operation}",
        )
        done += [change for change in changes if change.row.id in written]
        missed = [change.row.id for change in changes if change.row.id not in written]
        if not missed:
            break
        decided = [await decide(row) for row in await read_again(missed)]
        changes = [change for change in decided if change is not None]
    return done


def _text(value: object | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "AUDIENCE_COLUMNS",
    "LEFT_NEEDS_OWNER",
    "LEFT_PRIVATE_WITHOUT_OWNER",
    "LEFT_PROJECT_UNREADABLE",
    "SCOPE_BACKFILL_PRIOR_KEY",
    "SCOPE_BACKFILL_SOURCE_KEY",
    "SOURCE_CRAWLER",
    "SOURCE_DERIVED_PROJECT",
    "SOURCE_OLD_COPY",
    "SOURCE_ORGANIZATION_OWNER",
    "SOURCE_RAW_CAPTURE",
    "SOURCE_RECORDED_WRITER",
    "SOURCE_SOURCE_MEMORY",
    "SOURCE_TASK",
    "RowCaptures",
    "ScopeBackfillResult",
    "backfill_entity_scope_in_org",
    "count_waiting_rows",
    "name_of_closed_scope",
]
