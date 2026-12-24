"""Invariant checks that validate a schema plane independently of its recorded version.

`execute_schema_statement` swallows a `DEFINE INDEX ... UNIQUE` that fails because the
table already holds duplicate rows, and `apply_schema_migrations` then records the
migration as applied. Nothing ever retries the index, so a plane can sit at its target
version with deduplication permanently unenforced. These checks re-derive what the
migrations promised and compare it against what the database actually has, so a missing
guarantee is reported instead of assumed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema_version import SchemaMigration, SurrealExecute

_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"

# `COLUMNS` is a synonym for `FIELDS` that SurrealDB normalizes away on read, so a
# migration written either way defines the same index and both spellings must parse.
_DEFINE_INDEX_RE = re.compile(
    rf"^\s*DEFINE\s+INDEX\s+(?:IF\s+NOT\s+EXISTS\s+|OVERWRITE\s+)?"
    rf"(?P<name>{_IDENTIFIER})\s+ON\s+(?:TABLE\s+)?"
    rf"(?P<table>{_IDENTIFIER})\s+(?:FIELDS|COLUMNS)\s+(?P<body>.+?)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_REMOVE_INDEX_RE = re.compile(
    rf"^\s*REMOVE\s+INDEX\s+(?:IF\s+EXISTS\s+)?"
    rf"(?P<name>{_IDENTIFIER})\s+ON\s+(?:TABLE\s+)?"
    rf"(?P<table>{_IDENTIFIER})\s*;?\s*$",
    re.IGNORECASE,
)
# UNIQUE is a modifier, not necessarily the last token: `... FIELDS uuid UNIQUE
# CONCURRENTLY;` is valid, so anchoring at the end would read it as non-unique.
_UNIQUE_RE = re.compile(r"\bUNIQUE\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class UniqueIndexRequirement:
    """A `UNIQUE` index the migrations promise, plus the statement that rebuilds it."""

    name: str
    table: str
    fields: tuple[str, ...]
    statement: str


@dataclass(frozen=True, slots=True)
class SchemaInvariantViolation:
    kind: str
    table: str
    detail: str

    def describe(self) -> str:
        return f"{self.table}: {self.detail}"


@dataclass(frozen=True, slots=True)
class SchemaInvariantPlan:
    """What a schema plane must look like once its migrations have all landed."""

    schemafull_tables: tuple[str, ...] = ()
    relation_tables: tuple[str, ...] = ()
    unique_indexes: tuple[UniqueIndexRequirement, ...] = ()


@dataclass(frozen=True, slots=True)
class SchemaInvariantReport:
    violations: tuple[SchemaInvariantViolation, ...] = ()
    repaired_indexes: tuple[str, ...] = ()
    unrepairable_indexes: tuple[tuple[str, str], ...] = ()
    skipped_tables: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return not self.violations


def expected_unique_indexes(
    migrations: Sequence[SchemaMigration],
) -> tuple[UniqueIndexRequirement, ...]:
    """Replay the migration statements to derive the surviving set of UNIQUE indexes.

    Replay order matters: several migrations drop a unique index and redefine it over
    different fields, so only the last definition of a name counts.
    """
    surviving: dict[tuple[str, str], UniqueIndexRequirement] = {}
    for migration in sorted(migrations, key=lambda item: item.version):
        for statement in migration.statements:
            removal = _REMOVE_INDEX_RE.match(statement)
            if removal is not None:
                surviving.pop(
                    (removal.group("table").lower(), removal.group("name").lower()),
                    None,
                )
                continue
            definition = _DEFINE_INDEX_RE.match(statement)
            if definition is None:
                continue
            key = (definition.group("table").lower(), definition.group("name").lower())
            requirement = _unique_requirement(definition, statement)
            if requirement is None:
                # A redefinition that is no longer UNIQUE retires the guarantee.
                surviving.pop(key, None)
                continue
            surviving[key] = requirement
    return tuple(surviving.values())


def _unique_requirement(
    definition: re.Match[str],
    statement: str,
) -> UniqueIndexRequirement | None:
    body = definition.group("body")
    unique = _UNIQUE_RE.search(body)
    if unique is None:
        return None
    fields = tuple(part.strip() for part in body[: unique.start()].split(",") if part.strip())
    if not fields:
        return None
    return UniqueIndexRequirement(
        name=definition.group("name"),
        table=definition.group("table"),
        fields=fields,
        statement=statement,
    )


async def fetch_table_definitions(execute_query: SurrealExecute) -> dict[str, str]:
    result = await execute_query("INFO FOR DB;")
    info = _as_mapping(result)
    tables = info.get("tables") if info else None
    if not isinstance(tables, Mapping):
        return {}
    typed = cast(Mapping[str, object], tables)
    return {str(name): str(definition) for name, definition in typed.items()}


async def any_table_has_rows(execute_query: SurrealExecute, tables: Sequence[str]) -> bool:
    """Whether any of ``tables`` holds a row; a server fails a read of an undefined one."""
    defined = await fetch_table_definitions(execute_query)
    for table in tables:
        if table in defined and normalize_records(
            await execute_query(f"SELECT id FROM {table} LIMIT 1;")
        ):
            return True
    return False


async def fetch_table_indexes(execute_query: SurrealExecute, table: str) -> dict[str, str]:
    result = await execute_query(f"INFO FOR TABLE {table};")
    info = _as_mapping(result)
    indexes = info.get("indexes") if info else None
    if not isinstance(indexes, Mapping):
        return {}
    typed = cast(Mapping[str, object], indexes)
    return {str(name): str(definition) for name, definition in typed.items()}


_VECTOR_FIELD_SIZE = re.compile(r"array\s*<\s*float\s*,\s*(\d+)\s*>", re.IGNORECASE)


async def fetch_vector_field_dimension(
    execute_query: SurrealExecute, table: str, field: str
) -> int | None:
    """The size a stored vector field's type admits, read from the database.

    The declared type is what a write must satisfy, whatever the process's own
    configuration says. None when the table or field is missing or untyped.
    """
    result = await execute_query(f"INFO FOR TABLE {table};")
    info = _as_mapping(result)
    fields = info.get("fields") if info else None
    if not isinstance(fields, Mapping):
        return None
    definition = cast(Mapping[str, object], fields).get(field)
    match = _VECTOR_FIELD_SIZE.search(str(definition)) if definition is not None else None
    return int(match.group(1)) if match else None


async def fetch_declared_fields(execute_query: SurrealExecute, table: str) -> frozenset[str]:
    """Return the top-level field names a table declares.

    Nested declarations (`errors.*`, `metadata.foo`) are folded into their top-level
    parent because a declared `object FLEXIBLE` field accepts arbitrary keys beneath it,
    so only the top level of an incoming record needs checking. An empty result means the
    table declares nothing and therefore constrains nothing.
    """
    result = await execute_query(f"INFO FOR TABLE {table};")
    info = _as_mapping(result)
    fields = info.get("fields") if info else None
    if not isinstance(fields, Mapping):
        return frozenset()
    typed = cast(Mapping[str, object], fields)
    return frozenset(str(name).split(".", 1)[0] for name in typed)


_FIELD_TYPE = re.compile(
    r"\bTYPE\s+(.+?)(?=\s+(?:DEFAULT|VALUE|ASSERT|READONLY|PERMISSIONS|COMMENT|REFERENCE"
    r"|FLEXIBLE|COMPUTED)\b|;|$)",
    re.IGNORECASE | re.DOTALL,
)
_DATETIME_TYPE = re.compile(r"\bdatetime\b", re.IGNORECASE)


async def fetch_datetime_fields(execute_query: SurrealExecute, table: str) -> frozenset[str]:
    """Return the field paths a table declares as datetimes.

    The schema is the only authority on which archived values are instants:
    an archive stores every datetime as ISO text, beside text that merely
    reads like one. ``option<datetime>`` and arrays of datetimes count;
    nested paths keep their declared form (``a.b``, ``a[*]``, ``a.*``).
    """
    _, datetimes = await fetch_restore_fields(execute_query, table)
    return datetimes


async def fetch_restore_fields(
    execute_query: SurrealExecute, table: str
) -> tuple[frozenset[str], frozenset[str]]:
    """A table's top-level declared fields and its datetime paths, from one schema read."""
    result = await execute_query(f"INFO FOR TABLE {table};")
    info = _as_mapping(result)
    fields = info.get("fields") if info else None
    if not isinstance(fields, Mapping):
        return frozenset(), frozenset()
    typed = cast(Mapping[str, object], fields)
    datetimes: set[str] = set()
    for name, definition in typed.items():
        match = _FIELD_TYPE.search(str(definition))
        if match is not None and _DATETIME_TYPE.search(match.group(1)):
            datetimes.add(str(name))
    return frozenset(str(name).split(".", 1)[0] for name in typed), frozenset(datetimes)


def convert_declared_fields(
    record: Mapping[str, object],
    paths: frozenset[str],
    convert: Callable[[object], object],
) -> dict[str, object]:
    """Apply ``convert`` at each declared path and leave every other value as it is.

    A path segment ``*`` (or ``[*]``) applies to every element of a list or
    every value of an object; a path missing from the record is skipped.
    """

    def walk(node: object, segments: tuple[str, ...]) -> object:
        if not segments:
            return convert(node)
        head, rest = segments[0], segments[1:]
        if head == "*":
            if isinstance(node, list):
                return [walk(item, rest) for item in node]
            if isinstance(node, dict):
                return {key: walk(item, rest) for key, item in node.items()}
            return node
        if isinstance(node, dict) and head in node:
            return {**node, head: walk(node[head], rest)}
        return node

    converted: object = dict(record)
    for path in sorted(paths):
        segments = tuple(part for part in path.replace("[*]", ".*").split(".") if part)
        converted = walk(converted, segments)
    return cast(dict[str, object], converted)


_IMPLICIT_FIELDS = frozenset({"id", "in", "out"})


def drop_undeclared_fields(
    record: Mapping[str, object],
    declared: frozenset[str],
) -> tuple[dict[str, object], tuple[str, ...]]:
    """Conform a record to a SCHEMAFULL table, returning it with the names it shed.

    A SCHEMAFULL table hard-errors on any undeclared key, and the error names one field
    at a time, so a record carrying historical drift can never be written. Shedding the
    unmapped keys loses strictly less than losing the whole row, which is what a restore
    would otherwise do. The caller is expected to report the names.
    """
    if not declared:
        return dict(record), ()
    keep = declared | _IMPLICIT_FIELDS
    kept = {key: value for key, value in record.items() if key in keep}
    dropped = tuple(sorted(key for key in record if key not in keep))
    return kept, dropped


async def check_schema_invariants(
    execute_query: SurrealExecute,
    plan: SchemaInvariantPlan,
) -> tuple[SchemaInvariantViolation, ...]:
    definitions = await fetch_table_definitions(execute_query)
    violations: list[SchemaInvariantViolation] = []

    for table in plan.schemafull_tables:
        definition = definitions.get(table)
        if definition is None:
            continue
        if "SCHEMAFULL" not in definition.upper():
            violations.append(
                SchemaInvariantViolation(
                    kind="table_mode",
                    table=table,
                    detail="table is SCHEMALESS but the schema declares it SCHEMAFULL",
                )
            )

    for table in plan.relation_tables:
        definition = definitions.get(table)
        if definition is None:
            continue
        if "TYPE RELATION" not in definition.upper():
            violations.append(
                SchemaInvariantViolation(
                    kind="table_type",
                    table=table,
                    detail="edge table is missing TYPE RELATION metadata",
                )
            )

    index_cache: dict[str, dict[str, str]] = {}
    for requirement in plan.unique_indexes:
        if requirement.table not in definitions:
            continue
        if requirement.table not in index_cache:
            index_cache[requirement.table] = await fetch_table_indexes(
                execute_query,
                requirement.table,
            )
        if requirement.name not in index_cache[requirement.table]:
            violations.append(
                SchemaInvariantViolation(
                    kind="unique_index",
                    table=requirement.table,
                    detail=(
                        f"missing UNIQUE index {requirement.name} on "
                        f"({', '.join(requirement.fields)})"
                    ),
                )
            )
    return tuple(violations)


async def ensure_schema_invariants(
    execute_query: SurrealExecute,
    plan: SchemaInvariantPlan,
) -> SchemaInvariantReport:
    """Rebuild any missing UNIQUE index, then report what is still unmet.

    Rebuilding is safe to attempt unconditionally: creating an index never deletes rows,
    and a table that still holds duplicates simply refuses again and stays a violation.
    """
    repaired: list[str] = []
    unrepairable: list[tuple[str, str]] = []

    definitions = await fetch_table_definitions(execute_query)
    for requirement in plan.unique_indexes:
        if requirement.table not in definitions:
            continue
        existing = await fetch_table_indexes(execute_query, requirement.table)
        if requirement.name in existing:
            continue
        try:
            await execute_query(requirement.statement)
        except Exception as exc:
            unrepairable.append((requirement.name, str(exc)))
            continue
        repaired.append(requirement.name)

    violations = await check_schema_invariants(execute_query, plan)
    return SchemaInvariantReport(
        violations=violations,
        repaired_indexes=tuple(repaired),
        unrepairable_indexes=tuple(unrepairable),
    )


def _as_mapping(result: object) -> Mapping[str, object] | None:
    if isinstance(result, Mapping):
        return cast(Mapping[str, object], result)
    if isinstance(result, list) and result:
        first = result[0]
        if isinstance(first, Mapping):
            return cast(Mapping[str, object], first)
    return None


__all__ = [
    "SchemaInvariantPlan",
    "SchemaInvariantReport",
    "SchemaInvariantViolation",
    "UniqueIndexRequirement",
    "any_table_has_rows",
    "check_schema_invariants",
    "convert_declared_fields",
    "drop_undeclared_fields",
    "ensure_schema_invariants",
    "expected_unique_indexes",
    "fetch_datetime_fields",
    "fetch_declared_fields",
    "fetch_restore_fields",
    "fetch_table_definitions",
    "fetch_table_indexes",
]
