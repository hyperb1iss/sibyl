"""Whether a memory may take the place of another one for everybody who reads it."""

from dataclasses import replace

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.memory_policy import _replacement_keeps_readers
from sibyl_core.services.surreal_content import MemoryScope, RawMemory

_ANYBODY = RawMemory(
    id="memory",
    organization_id="org",
    source_id="memory",
    principal_id="ada",
    memory_scope=MemoryScope.PRIVATE,
    raw_content="Words",
)


def memory(scope: str, key: str | None = None, project: str | None = None) -> RawMemory:
    return replace(_ANYBODY, memory_scope=MemoryScope(scope), scope_key=key, project_id=project)


PRIVATE = memory("private")
PRIVATE_IN_A_PROJECT = memory("private", None, "project_a")
PROJECT = memory("project", "project_a", "project_a")
TEAM = memory("team", "team_a")
EVERYBODY = memory("organization")


@pytest.mark.parametrize(
    ("old", "new", "kept"),
    [
        (PROJECT, PROJECT, True),
        (PROJECT, memory("project", "project_a"), True),
        (PROJECT, EVERYBODY, True),
        (PROJECT, PRIVATE, False),
        (PROJECT, PRIVATE_IN_A_PROJECT, False),
        (PROJECT, memory("project", "project_b", "project_b"), False),
        (PROJECT, TEAM, False),
        (TEAM, TEAM, True),
        (TEAM, EVERYBODY, True),
        (TEAM, PROJECT, False),
        (TEAM, memory("team", "team_b"), False),
        # Those of the team who aren't in the project couldn't open it.
        (TEAM, memory("team", "team_a", "project_a"), False),
        (memory("team", "team_a", "project_a"), TEAM, True),
        (EVERYBODY, PROJECT, False),
        (EVERYBODY, memory("organization", None, "project_a"), False),
        (PRIVATE, PRIVATE, True),
        (PRIVATE, PROJECT, True),
        (PRIVATE_IN_A_PROJECT, TEAM, True),
    ],
)
def test_a_replacement_keeps_everybody_who_reads_the_old_memory(
    old: RawMemory, new: RawMemory, kept: bool
) -> None:
    assert _replacement_keeps_readers(new, old, principal_id="ada") is kept
    as_entity = Entity(
        id="entry",
        entity_type=EntityType.DECISION,
        name="Entry",
        created_by="ada",
        metadata={
            "memory_scope": new.memory_scope.value,
            "scope_key": new.scope_key,
            "project_id": new.project_id,
        },
    )
    assert _replacement_keeps_readers(as_entity, old, principal_id="ada") is kept


@pytest.mark.parametrize(("scope", "key"), [("team", "team_a"), ("organization", None)])
def test_an_entry_is_kept_from_those_outside_its_project_and_a_text_is_not(
    scope: str, key: str | None
) -> None:
    """Everybody in a team can recall its texts, whichever project one names."""
    text = memory(scope, key, "project_a")
    audience = {"memory_scope": scope, "scope_key": key, "project_id": "project_a"}
    entry = Entity(id="entry", entity_type=EntityType.DECISION, name="Entry", metadata=audience)
    assert _replacement_keeps_readers(text, text, principal_id="ada")
    assert _replacement_keeps_readers(entry, entry, principal_id="ada")
    assert _replacement_keeps_readers(text, entry, principal_id="ada")
    assert not _replacement_keeps_readers(entry, text, principal_id="ada")


@pytest.mark.parametrize("new", [PRIVATE, PROJECT, EVERYBODY])
def test_only_its_reader_replaces_a_private_memory(new: RawMemory) -> None:
    """Whether they can read what somebody else puts in its place isn't known."""
    assert not _replacement_keeps_readers(new, PRIVATE, principal_id="grace")
