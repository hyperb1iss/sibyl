"""Count the stored rows that nobody in an organization can open.

Rows that already named the whole organization are counted by who opens them, as
their project or what they were made from can still keep members out.

A row opens for somebody only when its own audience, its project, its raw
capture and the memory it was taken from all let them in, and the last two are
still there. The server decides that on every read. This asks the code that the
server asks, once for each reader, so the count is what people can open and not
what a scope backfill meant them to.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from sibyl_core.auth.memory_policy import UNREADABLE_PROJECT_ID, stated_project_id
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.migrate.scope_backfill import (
    AUDIENCE_COLUMNS,
    LEFT_PROJECT_UNREADABLE,
    ScopeBackfillResult,
    name_of_closed_scope,
    said_organization,
)
from sibyl_core.models.entities import Entity
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.graph_capture_availability import available_capture_projection_rows
from sibyl_core.services.graph_records import entities_from_rows
from sibyl_core.services.graph_visibility import ReaderByOneRule, graph_row_only_reader

if TYPE_CHECKING:
    from sibyl_core.services.graph_client import SurrealGraphClient

# Why nobody opens a row that the backfill gave an audience, or never touched.
# A row it left without one keeps the reason it was left for.
READER_GONE = "reader_gone"
NOBODY_IN_SCOPE = "nobody_in_scope"
SOURCE_CLOSED = "source_closed"

# Who opens a row that already named the organization.
EVERY_MEMBER = "every_member"
SOME_MEMBERS = "some_members"
NO_MEMBER = "no_member"

_PAGE_SIZE = 500

ReadRule = Callable[[Entity], bool]


class RowReader(Protocol):
    """One account, and what the server lets it read."""

    @property
    def account(self) -> str: ...

    def rule_for(self, row: Entity) -> ReadRule | None:
        """The rule that decides this row and its sources, or None for a closed project."""


@dataclass(frozen=True, slots=True)
class UnopenedRows:
    # Reason, then entity type. A scope with nobody in it counts by scope.
    by_reason: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    # Rows that were corrected, replaced or hidden, by entity type. Nobody opens
    # those on purpose.
    retired: Mapping[str, int] = field(default_factory=dict)
    # Rows that named the organization before any run: who opens them, then
    # entity type. Those that nobody opens are in the counts above as well.
    said_organization: Mapping[str, Mapping[str, int]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(sum(counts.values()) for counts in self.by_reason.values())


async def count_unopened_rows(
    client: SurrealGraphClient,
    *,
    group_id: str,
    readers: Sequence[RowReader],
    backfill: ScopeBackfillResult,
) -> UnopenedRows:
    """Count what nobody opens after a run, or what nobody would after a dry one.

    Raises SourceLookupError when the database didn't answer for a row's
    sources. The server hides such a row for the moment, but here it would
    count as one that stays unreadable.
    """
    by_reason: defaultdict[str, Counter[str]] = defaultdict(Counter)
    retired: Counter[str] = Counter()
    said: defaultdict[str, Counter[str]] = defaultdict(Counter)
    after = _AfterTheRun(client, backfill.planned)
    async for rows in _pages(after, group_id=group_id):
        admitted: set[str] = set()
        # One reader is enough to see that a row can be opened. These are put to
        # all of them.
        for_all = {name: row for name, row in rows.items() if said_organization(row)}
        opening: Counter[str] = Counter()
        for reader in readers:
            if not (ask := rows | for_all):
                break
            for opened in await _opened(
                after, ask, reader=reader, group_id=group_id, admitted=admitted
            ):
                rows.pop(opened, None)
                opening[opened] += 1
        for name, row in for_all.items():
            who = NO_MEMBER
            if opening[name]:
                who = EVERY_MEMBER if opening[name] == len(readers) else SOME_MEMBERS
            said[who][row.entity_type.value] += 1
        for row in rows.values():
            entity_type = row.entity_type.value
            if reason := backfill.left.get(row.id):
                by_reason[reason][entity_type] += 1
            elif not graph_metadata_recallable(row.metadata):
                retired[entity_type] += 1
            elif row.id in admitted:
                by_reason[SOURCE_CLOSED][entity_type] += 1
            elif graph_row_only_reader(row) is not None:
                by_reason[READER_GONE][entity_type] += 1
            elif _closed_by_its_project(row):
                by_reason[LEFT_PROJECT_UNREADABLE][entity_type] += 1
            else:
                by_reason[NOBODY_IN_SCOPE][name_of_closed_scope(row)] += 1
    return UnopenedRows(by_reason=dict(by_reason), retired=retired, said_organization=dict(said))


def _closed_by_its_project(row: Entity) -> bool:
    """Whether a row is for the members of its project, and the project isn't text."""
    metadata = row.metadata or {}
    return stated_project_id(metadata) == UNREADABLE_PROJECT_ID and metadata.get(
        "memory_scope"
    ) in (None, MemoryScope.ORGANIZATION.value)


async def _opened(
    client: SurrealGraphClient | _AfterTheRun,
    rows: Mapping[str, Entity],
    *,
    reader: RowReader,
    group_id: str,
    admitted: set[str],
) -> set[str]:
    """The rows this reader opens. Adds those whose own audience they are in to `admitted`."""
    by_rule: defaultdict[ReadRule, dict[str, Entity]] = defaultdict(dict)
    for row in rows.values():
        # Most private rows are somebody else's, and that is quick to see.
        if (person := graph_row_only_reader(row)) is not None and person != reader.account:
            continue
        if (rule := reader.rule_for(row)) is not None and rule(row):
            by_rule[rule][row.id] = row
            admitted.add(row.id)
    opened: set[str] = set()
    for rule, admitting in by_rule.items():
        opened |= (
            await available_capture_projection_rows(
                group_id, admitting, graph_client=client, reader=ReaderByOneRule(rule), strict=True
            )
        ).keys()
    return opened


async def _pages(
    client: SurrealGraphClient | _AfterTheRun, *, group_id: str
) -> AsyncIterator[dict[str, Entity]]:
    cursor = ""
    while True:
        rows = normalize_records(
            await client.execute_query(
                "SELECT * OMIT content, embedding, name_embedding, attributes.content FROM entity"
                " WHERE group_id = $group_id AND uuid > $cursor ORDER BY uuid LIMIT $limit;",
                group_id=group_id,
                cursor=cursor,
                limit=_PAGE_SIZE,
            )
        )
        if not rows:
            return
        cursor = str(rows[-1]["uuid"])
        yield {row.id: row for row in entities_from_rows(rows)}


class _AfterTheRun:
    """A graph whose rows read as a dry run would have left them."""

    def __init__(
        self, client: SurrealGraphClient, planned: Mapping[str, Mapping[str, Any]]
    ) -> None:
        self._client = client
        self._planned = planned

    async def execute_query(self, query: str, **params: Any) -> Any:
        result = await self._client.execute_query(query, **params)
        return self._stamped(result) if self._planned else result

    def _stamped(self, value: Any) -> Any:
        if isinstance(value, list):
            return [self._stamped(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "uuid" not in value:
            return {key: self._stamped(item) for key, item in value.items()}
        if (audience := self._planned.get(str(value["uuid"]))) is None:
            return value
        columns = {name: audience[name] for name in AUDIENCE_COLUMNS if name in audience}
        return value | columns | {"attributes": {**(value.get("attributes") or {}), **audience}}


__all__ = [
    "EVERY_MEMBER",
    "NOBODY_IN_SCOPE",
    "NO_MEMBER",
    "READER_GONE",
    "SOME_MEMBERS",
    "SOURCE_CLOSED",
    "ReadRule",
    "RowReader",
    "UnopenedRows",
    "count_unopened_rows",
]
