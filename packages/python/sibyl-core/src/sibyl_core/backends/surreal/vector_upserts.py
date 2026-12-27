"""Upserts into a table that has a vector index.

The embedded engine keeps the index in memory. An insert that finds its row
already stored leaves the vector it brought behind in there, and the index then
aborts the whole process, at once or some saves later. So an insert brings a
vector only for a row that is new, and a stored row gets its vector from the
update clause of the same statement.
"""

from __future__ import annotations


def rows_and_vectors(field: str) -> str:
    """Statements that bind `$placed`, the rows to insert, and `$vectors` by uuid.

    They read `$rows` and `$stored`, the uuids among them that have a row. The
    insert takes `$placed`, and its update clause reads the vector of a stored
    row from `$vectors[$input.uuid]`. A uuid may be in `$rows` only once, since
    the second row would meet the first.
    """
    return f"""
LET $vectors = object::from_entries((
    SELECT VALUE [uuid, {field}] FROM $rows WHERE uuid IN $stored AND {field} != NONE
));
LET $placed = (
    SELECT *, (IF uuid IN $stored {{ NONE }} ELSE {{ {field} }}) AS {field} FROM $rows
);
"""
