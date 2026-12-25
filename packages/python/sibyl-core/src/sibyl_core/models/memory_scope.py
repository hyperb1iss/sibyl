"""Shared memory-scope model."""

from __future__ import annotations

from enum import StrEnum


class MemoryScope(StrEnum):
    PRIVATE = "private"
    DELEGATED = "delegated"
    PROJECT = "project"
    TEAM = "team"
    ORGANIZATION = "organization"
    SHARED = "shared"
    PUBLIC = "public"


# Scopes a project may name as the landing place for captures that declare
# none. Team needs a team key and reaches the graph through reviewed promotion,
# so it is never a default.
PROJECT_DEFAULT_MEMORY_SCOPES = (MemoryScope.PRIVATE, MemoryScope.PROJECT)


# How a correction's reason ends when the memory it names has fewer readers.
FEWER_READERS = "_has_fewer_readers"


def correction_refusal(reason: str) -> str:
    """Why a correction was refused, with what to do instead where only the reason says little."""
    if not reason.endswith(FEWER_READERS):
        return reason
    return (
        f"{reason}. Somebody who can read this memory can't read that one. "
        "Name one with the same readers, or revise this one"
    )
