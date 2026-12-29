"""Versioned identities for immutable reflection evidence and assertions."""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from sibyl_core.errors import OutdatedEvidenceError
from sibyl_core.models.entities import Entity

IDENTITY_KEY = "reflection_identity"
SOURCE_SNAPSHOT_KEY = "source_snapshot_sha256"
# Which state of its sources a copy was shared from, when an earlier one has a copy too.
SHARED_STATE_KEY = "share_source_generations"
# What can change in a copy. Its ID stays the one of the evidence it was made with.
_CHANGES_IN_A_COPY = frozenset({"kind", "title", "content_sha256", "domain"})


def reflection_identity(
    entity: Entity, *, version: Literal[2, 3] | None = None
) -> dict[str, object]:
    """Bind full evidence to its authoritative ownership and provenance.

    Title whitespace follows graph read normalization; content is byte-exact. Extraction
    UUIDs, timestamps and lifecycle decisions are deliberately not identities.
    Legacy title-derived IDs remain readable and are never rewritten here.
    """
    metadata = entity.metadata
    version = version or (3 if metadata.get(SOURCE_SNAPSHOT_KEY) else 2)
    source_ids = {
        str(value)
        for key in ("raw_source_ids", "source_ids")
        for value in metadata.get(key, [])
        if value
    }
    if entity.source_file:
        source_ids.add(entity.source_file)
    identity = {
        "version": version,
        SOURCE_SNAPSHOT_KEY: metadata.get(SOURCE_SNAPSHOT_KEY) if version == 3 else None,
        "purpose": "source" if metadata.get("reflection_source") is True else "candidate",
        "kind": entity.entity_type.value,
        "title": entity.name.strip(),
        "content_sha256": hashlib.sha256(entity.content.encode("utf-8")).hexdigest(),
        "organization_id": entity.organization_id,
        "principal_id": metadata.get("principal_id"),
        "created_by": entity.created_by,
        "memory_scope": metadata.get("memory_scope"),
        "scope_key": metadata.get("scope_key"),
        "project_id": metadata.get("project_id"),
        "domain": metadata.get("category") or None,
        "primary_source_id": entity.source_file,
        "source_ids": sorted(source_ids),
        "review_capture_id": metadata.get("review_capture_id"),
        "imported_capture_id": metadata.get("imported_capture_id"),
        SHARED_STATE_KEY: metadata.get(SHARED_STATE_KEY),
    }
    # Surreal NONE removes object keys. Canonical absence must therefore be
    # identical before serialization and after reading the stored evidence.
    return {key: value for key, value in identity.items() if value is not None}


def reflection_entity_id(entity: Entity, *, version: Literal[2, 3] | None = None) -> str:
    identity = reflection_identity(entity, version=version)
    payload = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"{entity.entity_type.value}_v{identity['version']}_{digest}"


def verify_reflection_identity(expected: Entity, stored: Entity, *, created: bool = True) -> None:
    """Do not trust a stored fingerprint without checking its actual fields.

    A protected copy may have been edited since. Its association vouches for its
    kind and its words, so only the rest has to be as it was published. One that
    was there before (not ``created``) and says otherwise can't stand for the memory.
    """
    identity = reflection_identity(expected)
    found = reflection_identity(stored)
    changes = _CHANGES_IN_A_COPY if stored.derivation_required else frozenset()
    if (
        expected.id != stored.id
        or (expected.content != stored.content and not changes)
        or stored.metadata.get(IDENTITY_KEY) != identity
        or any(
            found.get(key) != identity.get(key) for key in {*found, *identity} if key not in changes
        )
    ):
        replaced = stored.derivation_required and not created
        error = OutdatedEvidenceError if replaced else ValueError
        raise error("reflection identity conflict; existing evidence was not modified")
