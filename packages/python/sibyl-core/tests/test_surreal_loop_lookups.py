"""No statement searches a table for a value only a running block knows.

SurrealDB 4.0 picks its indexes before a block runs. It does not know a `FOR`
variable, a closure argument, a `LET` made inside either, or the `$before` and
`$after` of an event, so a filter on one walks the table, or every row of the
organization, once per pass. A filter on a stored record id walks it too. The
shapes that read one row are a list the client sends (`in_clumps`), a pick
from rows already read (`$rows[WHERE uuid=$entry.uuid][0]`), and a write to the
record itself (`UPDATE $row.id`). An event has no client to send a list, so it
lets a select pick the row: `UPDATE (SELECT VALUE id FROM t WHERE uuid=$uuid)`
is served from an index on `uuid` alone, once `$uuid` is a `LET` of the event.

`KNOWN` counts the statements left in that shape, with the reason. A new one
fails here, and so does a count that outlived its statement.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SOURCE_ROOTS = [
    *sorted((REPO_ROOT / "packages" / "python").glob("*/src")),
    *sorted((REPO_ROOT / "apps").glob("*/src")),
]

_SCHEMA = "an event or a migration, which only a new schema version can change"
_ARCHIVE = "archive import, export and restore, which an operator runs"
_EVAL = "the evaluation harness"
_EVAL_READ = "the evaluation harness, and a recall read that 4.0.1 serves from the uuid index"
_READ = "a read by uuid alone, which 4.0.1 serves from the index outside a writing block"
_NATIVE = "native publication cuts, which no host runs"
KNOWN = {
    "sibyl_core/backends/surreal/content_schema.py": (2, _SCHEMA),
    "sibyl_core/backends/surreal/schema_archive_phases.py": (11, _SCHEMA),
    "sibyl_core/backends/surreal/schema_source_integrity.py": (3, _SCHEMA),
    "sibyl_core/backends/surreal/schema_validation_execution.py": (6, _SCHEMA),
    "sibyl_core/backends/surreal/schemas/content/36_dream_source_checkpoints.surql": (1, _SCHEMA),
    "sibyl_core/backends/surreal/schemas/content/37_reflection_supersessions.surql": (1, _SCHEMA),
    "sibyl_core/backends/surreal/id_lookups.py": (1, _READ),
    "sibyl_core/services/validation_promotion.py": (1, _READ),
    "sibyl_core/services/ordinary_cohort.py": (1, "a background read with the organization in it"),
    "sibyl_core/services/archive_graph_compiler.py": (6, _ARCHIVE),
    "sibyl_core/services/archive_phase_store.py": (6, _ARCHIVE),
    "sibyl_core/services/archive_raw_compiler.py": (3, _ARCHIVE),
    "sibyl_core/services/source_archive_store.py": (1, _ARCHIVE),
    "sibyl_core/services/eval_publication.py": (2, _EVAL),
    "sibyl_core/services/eval_publication_guards.py": (3, _EVAL_READ),
    "sibyl_core/services/graph_publication_fence.py": (1, _NATIVE),
    "sibyl_core/services/source_state_store.py": (1, _NATIVE),
}

_HOLE = "\x00"
_FRAGMENT = "\x01"
_COMMENT = re.compile(r"--[^\n]*")
_LOOP = re.compile(r"\bFOR\s+\$(\w+)\s+IN\b[^{]*", re.IGNORECASE)
_CLOSURE = re.compile(r"\|\s*(\$\w+[^|]*)\|")
_EVENT = re.compile(r"\bDEFINE\s+EVENT\b[^{;]*\bTHEN\s*\{+", re.IGNORECASE)
_WRITE = re.compile(r"(?:UPDATE|DELETE|UPSERT)\b", re.IGNORECASE)
_LET = re.compile(r"\bLET\s+\$(\w+)\s*=", re.IGNORECASE)
_TABLE = re.compile(
    rf"(?<![$\w])(?:FROM(?:\s+ONLY)?|UPDATE(?:\s+ONLY)?|DELETE(?:\s+FROM)?|UPSERT)\s+"
    rf"(?:[a-z_]\w*|{_HOLE})(?![\w:(])",
    re.IGNORECASE,
)
_FILTER = re.compile(
    r"\bWHERE\b(.*?)(?:\bRETURN\b|\bORDER\s+BY\b|\bLIMIT\b|$)", re.IGNORECASE | re.S
)
_EVENT_ROW = re.compile(r"\$(?:before|after)\.")
_RECORD_ID = re.compile(r"(?<![\w.$])id\s*(?:=|\bIN\b)\s*\$", re.IGNORECASE)


def _spelled(node: ast.AST) -> str:
    """The text a string expression spells, marking what Python fills in.

    A constant stands for a fragment of SQL and anything else may be the name
    of a table.
    """
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else _HOLE
    if isinstance(node, ast.JoinedStr):
        return "".join(_spelled(value) for value in node.values)
    if isinstance(node, ast.FormattedValue):
        return _spelled(node.value)
    if isinstance(node, ast.Name):
        return _FRAGMENT if node.id.isupper() else _HOLE
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _spelled(node.left) + _spelled(node.right)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("replace", "strip", "rstrip", "format")
    ):
        return _spelled(node.func.value)
    return _HOLE


def _statements(tree: ast.AST) -> Iterator[str]:
    seen: set[int] = set()
    for node in ast.walk(tree):
        if id(node) not in seen and isinstance(
            node, (ast.BinOp, ast.JoinedStr, ast.Constant, ast.Call)
        ):
            text = _spelled(node)
            if "$" in text:
                seen.update(id(child) for child in ast.walk(node))
                yield text


def _end(sql: str, start: int, *, stops: str) -> int:
    """Where the expression at `start` ends: a stop beside it, or its own closing bracket."""
    depth = 0
    for index in range(start, len(sql)):
        if sql[index] in "({[":
            depth += 1
        elif sql[index] in ")}]":
            depth -= 1
            if depth < 0:
                return index
        elif depth == 0 and sql[index] in stops:
            return index
    return len(sql)


def loop_lookups(sql: str) -> list[str]:
    """The statements that filter a named table on a value bound while they run."""
    sql = _COMMENT.sub("", sql)
    scopes = []
    for opening in _LOOP.finditer(sql):
        # The body is a block, and what follows it is outside the loop.
        end = _end(sql, opening.end() + 1, stops="")
        scopes.append((opening.end(), end, {opening[1]}))
    for opening in _CLOSURE.finditer(sql):
        end = _end(sql, opening.end(), stops=",;")
        scopes.append((opening.end(), end, set(re.findall(r"\$(\w+)", opening[1]))))
    for start, end, names in scopes:
        names.update(_LET.findall(sql, start, end))
    # A write in an event also scans for what the event itself has bound.
    events = []
    for opening in _EVENT.finditer(sql):
        end = _end(sql, opening.end(), stops="")
        events.append((opening.end(), end, set(_LET.findall(sql, opening.end(), end))))
    found = []
    for read in _TABLE.finditer(sql):
        statement = sql[read.start() : _end(sql, read.end(), stops=";")]
        condition = _FILTER.search(statement)
        if condition is None:
            continue
        bound = {
            name
            for start, end, names in [*scopes, *(events if _WRITE.match(read[0]) else [])]
            if start <= read.start() < end
            for name in names
        }
        if (
            bound.intersection(re.findall(r"\$(\w+)", condition[1]))
            or _EVENT_ROW.search(condition[1])
            or _RECORD_ID.search(condition[1])
        ):
            found.append(re.sub(r"\s+", " ", statement))
    return found


def test_no_new_statement_searches_a_table_per_pass() -> None:
    assert len(SOURCE_ROOTS) >= 3, SOURCE_ROOTS
    found = {}
    for root in SOURCE_ROOTS:
        for path in sorted([*root.rglob("*.py"), *root.rglob("*.surql")]):
            text = path.read_text(encoding="utf-8")
            statements = [text] if path.suffix == ".surql" else _statements(ast.parse(text))
            if lookups := [lookup for sql in statements for lookup in loop_lookups(sql)]:
                found[path.relative_to(root).as_posix()] = lookups
    known = {path: count for path, (count, _reason) in KNOWN.items()}
    changed = {
        path: found.get(path, [])
        for path in found.keys() | known.keys()
        if len(found.get(path, [])) != known.get(path, 0)
    }
    assert changed == {}


@pytest.mark.parametrize(
    ("source", "count"),
    [
        # The publication writes, as they were.
        ('q = "FOR $e IN $es { UPDATE entity SET n=1 WHERE uuid=$e.uuid AND group_id=$org; };"', 1),
        ('q = "FOR $e IN $es { LET $u=$e.uuid; UPDATE led SET n+=1 WHERE source_id=$u; };"', 1),
        ('q = "$ids.map(|$i| (SELECT * FROM entity WHERE uuid = $i LIMIT 1)[0])"', 1),
        ('q = "$ids.map(|$i| { LET $u = $i.u; RETURN (SELECT * FROM t WHERE a=$u); })"', 1),
        ('q = "UPDATE stage SET n=1 WHERE id=$stage.id;"', 1),
        ('q = "DEFINE EVENT e ON a THEN { DELETE b WHERE a_id = $before.uuid; };"', 1),
        ('q = "DEFINE EVENT e ON a THEN { LET $u = $before.uuid; DELETE b WHERE a_id=$u; };"', 1),
        (
            'q = f"DEFINE EVENT e ON {t} WHEN true THEN {{ LET $u = 1; UPDATE b SET n=1 WHERE a=$u; }};"',
            1,
        ),
        ('q = f"FOR $e IN $es {{ DELETE {table} WHERE uuid = $e.uuid; }};"', 1),
        ('q = "FOR $e IN $es { " + GUARD + "UPDATE entity SET n=1 WHERE uuid=$e.uuid; };"', 1),
        # The shapes that read one row.
        ('q = "FOR $e IN $es { UPDATE $e.id SET n=1 WHERE group_id=$org; };"', 0),
        ('q = "FOR $e IN $es { LET $old = $rows[WHERE uuid=$e.uuid][0]; };"', 0),
        ('q = "FOR $e IN $es { UPDATE type::record($e.key) SET n+=1 WHERE uuid=$e.uuid; };"', 0),
        ('q = f"$keys.map(|$k| (SELECT * FROM {STATE_KEY} WHERE uuid = $k.id))"', 0),
        (
            'q = "SELECT * FROM entity WHERE uuid IN $ids; FOR $e IN $es { CREATE t CONTENT $e; };"',
            0,
        ),
        (
            'q = "FOR $e IN $es { CREATE t CONTENT $e; }; UPDATE entity SET n=1 WHERE uuid=$uuid;"',
            0,
        ),
        (
            'q = "DEFINE EVENT e ON a THEN { LET $u = $before.uuid;'
            ' UPDATE (SELECT VALUE id FROM b WHERE a_id = $u) SET n=1; };"',
            0,
        ),
        # Words that only look the part.
        ('q = "SELECT * FROM t WHERE n = 0 AND array::len(tags.filter(|$x| $x != NONE)) > 0;"', 0),
        ('q = "DELETE t WHERE purge_after <= $now RETURN $before.uuid AS uuid;"', 0),
        ('q = "SELECT * FROM t WHERE uuid > $after ORDER BY uuid;"', 0),
        ('q = "FOR $update IN $updates { CREATE t SET n = $update.n WHERE true; };"', 0),
    ],
)
def test_the_scan_tells_a_search_from_an_addressed_row(source: str, count: int) -> None:
    lookups = [lookup for sql in _statements(ast.parse(source)) for lookup in loop_lookups(sql)]
    assert len(lookups) == count, lookups
