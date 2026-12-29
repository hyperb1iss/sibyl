"""Names that Sibyl drew from notes. Every project has a row of its own for each."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

DRAWN_NAME_CATEGORY = "memory_projection"
NO_DRAWN_NAMES = f"attributes.category != '{DRAWN_NAME_CATEGORY}'"


def is_drawn_name(metadata: Mapping[str, Any]) -> bool:
    """Whether a row is a name that notes mention. It says which ones, and nothing of its own."""
    return metadata.get("category") == DRAWN_NAME_CATEGORY


def copies_of_names(rows: Iterable[Any]) -> list[bool]:
    """Which of these rows repeat a drawn name that came before."""
    seen: set[str] = set()
    copies = []
    for row in rows:
        drawn = is_drawn_name(getattr(row, "metadata", None) or {})
        name = str(getattr(row, "name", "")).casefold() if drawn else ""
        copies.append(name in seen)
        if name:
            seen.add(name)
    return copies


def copies_last[Row](rows: Iterable[Row]) -> list[Row]:
    """The rows in their order, with each further copy of a name behind the others.

    Over many projects, one name can match best in each of them.
    """
    rows = list(rows)
    copies = copies_of_names(rows)
    return [row for row, copy in zip(rows, copies, strict=True) if not copy] + [
        row for row, copy in zip(rows, copies, strict=True) if copy
    ]
