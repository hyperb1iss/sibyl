"""No statement reads a client parameter named `$parent` or `$this`.

SurrealDB 4.0 plans both names as the enclosing row whatever the client
bound, so a lookup on either reads the whole table instead of an index, and
a block refuses to `LET` them. The engine's own `$parent.field` and `$this`
stay allowed.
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

RESERVED = ("parent", "this")
# The engine binds $parent to a row, so SQL that means the row reads a field.
_CLIENT_PARENT = re.compile(r"\$parent\b(?!\.)")
_QUERY_CALL = re.compile(r"query|execute", re.IGNORECASE)


def _reserved_parameters(tree: ast.AST) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _CLIENT_PARENT.search(node.value):
                yield node.lineno, "SQL reads $parent as a value"
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", "")
            if _QUERY_CALL.search(name):
                for keyword in node.keywords:
                    if keyword.arg in RESERVED:
                        yield node.lineno, f"{name} binds ${keyword.arg}"


def test_no_statement_binds_a_parameter_the_engine_reserves() -> None:
    assert len(SOURCE_ROOTS) >= 3, SOURCE_ROOTS
    offenders = [
        f"{path.relative_to(REPO_ROOT)}:{line}: {problem}"
        for root in SOURCE_ROOTS
        for path in sorted(root.rglob("*.py"))
        for line, problem in _reserved_parameters(ast.parse(path.read_text(encoding="utf-8")))
    ]
    assert offenders == []


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ('sql = "SELECT * FROM t WHERE id = $parent LIMIT 1"', 1),
        ('sql = f"SELECT fingerprints[$parent] FROM {table}"', 1),
        ("await client.execute_query(sql, parent=candidate)", 1),
        ("await _query(sql, this=candidate)", 1),
        ('sql = "SELECT (SELECT * FROM $rows WHERE uuid = $parent.uuid) FROM t"', 0),
        ('sql = "SELECT crypto::sha256(type::string($this)) FROM t"', 0),
        ('sql = "SELECT * FROM t WHERE parent_id = $parent_id"', 0),
        ('request = {"parent": candidate}; build(parent=candidate)', 0),
    ],
)
def test_the_scan_tells_a_bound_value_from_the_enclosing_row(source: str, found: int) -> None:
    assert len(list(_reserved_parameters(ast.parse(source)))) == found
