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


# How a correction's reason ends when the memory it names can't take the place of this one.
FEWER_READERS = "_has_fewer_readers"
RUNS_OUT = "_runs_out"
_INSTEAD = {
    FEWER_READERS: "Somebody who can read this memory can't read that one. "
    "Name one with the same readers, or revise this one",
    RUNS_OUT: "That memory expires, or was made from one that does, and this mark would stay. "
    "Link the two entries instead, with supersedes:<id> in related_to, which ends when it expires",
}


def correction_refusal(reason: str) -> str:
    """Why a correction was refused, with what to do instead where only the reason says little."""
    return next(
        (f"{reason}. {instead}" for end, instead in _INSTEAD.items() if reason.endswith(end)),
        reason,
    )
