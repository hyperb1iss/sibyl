"""Helpers for filtering bounded audit payloads."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import cast

from sibyl_core.models.entities import EntityType, RelationshipType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.memory_correction import CORRECTION_ACTIONS

_CORRECTION = "memory.correction."
_SCOPES = frozenset({*MemoryScope, "mixed"})
# Memory actions whose ``source_surface`` is a name that the client gave itself.
_CLIENT_NAMED = frozenset({"memory.cite", "memory.misled", "memory.remember"})
# Memory actions whose ``source_ids`` may be the name that a memory was saved with.
_NAMED_SOURCES = frozenset(
    {"memory.blame", "memory.context_pack", "memory.inspect", "memory.recall", "memory.remember"}
)
# Who asked, and whose access was looked at. They go by names of their own.
_WHO = frozenset({"agent_id", "target_principal_id"})
# The details that hold words: Sibyl's own, and those names.
_CODES = frozenset(
    {
        *_WHO,
        "archive_reasons",
        "as_of",
        "deleted_at",
        "exception_reasons",
        "expires_at",
        "intent",
        "job",
        "layer",
        "memory_scope",
        "occurred_after",
        "occurred_before",
        "outcome",
        "policy_action",
        "policy_reason",
        "purge_after",
        "purged_at",
        "recommended_action",
        "required_project_role",
        "review_state",
        "route_action",
        "run_id",
        "scope_resolution",
        "source_policy_surface",
        "source_surface",
        "target_lifecycle_flags",
        "target_lifecycle_state",
        "target_policy_reason",
        "target_principal_type",
        "target_scope",
        "updated_review_state",
    }
)
_CODE = re.compile(r"[\w.:+,-]{1,500}", re.ASCII)
# The details that hold more details.
_PARTS = frozenset({"details", "recall_impact", "synthesis_impact", "usage"})
# The words in an ID: what kind of record it is, and how two records are linked.
_WORD = "|".join(
    [
        *EntityType,
        *(link.lower() for link in RelationshipType),
        "duplicate_of|finding|guidance|inherit|proj|raw_capture|raw_memory|rel|v2|v3",
    ]
)
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_HASH = "(?:[0-9a-f]{64}|[0-9a-f]{32}|[0-9a-f]{16}|[0-9a-f]{12})"
_ID = rf"(?:(?:{_WORD})_)*(?:(?:(?:{_WORD}):)?{_UUID}|(?<=_){_HASH})"
_RECORD_ID = re.compile(rf"{_ID}(?:_{_ID})?(?:_procedure)?")
# A name can look like a shorter ID, such as "person_" and a phone number.
_SOURCE_ID = re.compile(rf"{_UUID}|(?:{_WORD})_v[23]_[0-9a-f]{{64}}")


def audit_event_action(row: Mapping[str, object]) -> str:
    """What was done. A correction by a name that Sibyl doesn't have is unknown."""
    action = str(row.get("action") or "")
    name = action.removeprefix(_CORRECTION)
    if name == action or name.removesuffix(".preview") in CORRECTION_ACTIONS:
        return action
    return f"{_CORRECTION}unknown"


def audit_event_details(row: Mapping[str, object]) -> dict[str, object]:
    """An event's details, as the audit log keeps and shows them.

    A memory event names memories and doesn't quote them. It has what Sibyl itself
    makes, numbers, record IDs and codes, and the names in ``_WHO``, if they are
    one word. The exception is the ``metadata`` of a correction in a project.
    """
    details = row.get("details")
    if not isinstance(details, Mapping):
        return {}
    kept = {str(key): value for key, value in cast("Mapping[str, object]", details).items()}
    action = audit_event_action(row)
    if not action.startswith("memory."):
        return kept
    codes = _CODES
    if action in _CLIENT_NAMED:
        codes -= {"source_surface"}
    corrected = action.startswith(_CORRECTION)
    if corrected and kept.get("policy_allowed") is not False:
        # Only a refusal has a rule. Any other reason is what the author wrote.
        codes -= {"policy_reason"}
    if action in _NAMED_SOURCES and isinstance(ids := kept.get("source_ids"), list):
        kept["source_ids"] = [item for item in ids if _SOURCE_ID.fullmatch(str(item))]
    in_project = corrected and kept.get("memory_scope") == MemoryScope.PROJECT
    return _made_by_sibyl(kept, codes, whole="metadata" if in_project else None)


def _made_by_sibyl(
    details: Mapping[str, object], codes: frozenset[str], *, whole: str | None
) -> dict[str, object]:
    shown: dict[str, object] = {}
    for key, value in details.items():
        if key == whole or value is None or isinstance(value, bool | int | float | datetime):
            shown[key] = value
        elif isinstance(value, Mapping):
            if key in _PARTS:
                part = cast("Mapping[str, object]", value)
                shown[key] = _made_by_sibyl(part, codes, whole=whole)
        elif isinstance(value, list | tuple):
            items = [item for item in value if _is_own(key, item, codes)]
            if items or not value:
                shown[key] = items
        elif _is_own(key, value, codes):
            shown[key] = value
    return shown


def _is_own(key: str, value: object, codes: frozenset[str]) -> bool:
    if not isinstance(value, str):
        return False
    if key == "memory_scope":
        return value in _SCOPES
    if key in _WHO and len(value) > 100:
        return False
    return bool(_RECORD_ID.fullmatch(value) or (key in codes and _CODE.fullmatch(value)))


def _string(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def audit_event_resource(row: Mapping[str, object]) -> str | None:
    details = audit_event_details(row)
    for key in ("resource", "resource_id", "project_id", "memory_scope", "scope_key"):
        if resource := _string(details.get(key)):
            return resource
    source_ids = details.get("source_ids")
    if isinstance(source_ids, list) and source_ids:
        return _string(source_ids[0])
    derived_ids = details.get("derived_ids")
    if isinstance(derived_ids, list) and derived_ids:
        return _string(derived_ids[0])
    return None


def audit_event_matches_resource(row: Mapping[str, object], resource: str | None) -> bool:
    needle = (resource or "").strip().lower()
    if not needle:
        return True

    fields = [
        row.get("uuid"),
        row.get("user_id"),
        row.get("organization_id"),
        audit_event_action(row),
        json.dumps(audit_event_details(row), sort_keys=True, default=str, ensure_ascii=False),
    ]
    return needle in " ".join(value for item in fields if (value := _string(item))).lower()
