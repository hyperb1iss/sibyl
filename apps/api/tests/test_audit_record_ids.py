"""The audit log recognizes every ID that Sibyl gives a record."""

from __future__ import annotations

import ast
from pathlib import Path
from uuid import uuid4

import sibyl
import sibyl_core
from sibyl.crawler.graph_integration import guide_entity_id
from sibyl_core.ai.operational_distillation import operational_distilled_note_id
from sibyl_core.audit import audit_event_details
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.reflection import ClaimRecord, ReflectionFinding
from sibyl_core.projection.experience import _stable_id
from sibyl_core.services.memory_identity import reflection_entity_id
from sibyl_core.tools.helpers import _generate_id
from sibyl_core.tools.manage import _note_id

# The edges that the graph page draws. They aren't stored.
_NOT_STORED = {"{relationship.source_id}-{relationship.target_id}"}


def _hidden(record_ids: list[str]) -> list[str]:
    details = {"derived_ids": record_ids}
    shown = audit_event_details({"action": "memory.recall", "details": details})
    return sorted(set(record_ids) - set(shown.get("derived_ids", [])))


def _made_in_place() -> set[str]:
    """The f-strings that the code gives to a record as its ``id``."""
    made: set[str] = set()
    for package in (sibyl, sibyl_core):
        for file in Path(package.__file__).parent.rglob("*.py"):
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                values: list[ast.expr] = []
                if isinstance(node, ast.keyword) and node.arg == "id":
                    values = [node.value]
                elif isinstance(node, ast.Dict):
                    pairs = zip(node.keys, node.values, strict=True)
                    values = [
                        v for k, v in pairs if isinstance(k, ast.Constant) and k.value == "id"
                    ]
                made |= {ast.unparse(v)[2:-1] for v in values if isinstance(v, ast.JoinedStr)}
    return made - _NOT_STORED


def _filled_in(template: str, record_id: str) -> str:
    filled = ""
    for part in ast.parse(f"f{template!r}", mode="eval").body.values:  # type: ignore[attr-defined]
        if isinstance(part, ast.Constant):
            filled += str(part.value)
            continue
        name = ast.unparse(part.value)
        if name == "uuid4().hex":
            filled += uuid4().hex
        elif "relationship_type" in name:
            filled += "related_to"
        elif "entity_type" in name:
            filled += "person"
        else:
            filled += str(uuid4()) if filled.endswith(":") else record_id
    return filled


def test_the_ids_that_the_makers_return() -> None:
    entity = Entity(id="", entity_type=EntityType.DECISION, name="Queue", content="One worker.")

    assert (
        _hidden(
            [
                *(_generate_id(kind, "Queue") for kind in (*EntityType, "rel")),
                *(_stable_id(kind, "Queue") for kind in ("session", "error_pattern", "rel")),
                *(reflection_entity_id(entity, version=version) for version in (2, 3)),
                guide_entity_id(uuid4()),
                operational_distilled_note_id("source", "decision"),
                _note_id("task", {}),
                _note_id("task", {"idempotency_key": "key"}),
                ClaimRecord(content="", source_ids=[], confidence=1).id,
                ReflectionFinding(kind="promotion", target_source_id="", reason="").id,
                # Migration 0008 made these: "proj_" and half of a UUID.
                f"proj_{uuid4().hex[:16]}",
            ]
        )
        == []
    )


def test_the_ids_that_are_made_in_place() -> None:
    templates = _made_in_place()
    records = [
        str(uuid4()),
        f"person:{uuid4()}",
        _generate_id("task", "Queue"),
        f"episode_task_{uuid4()}",
    ]

    assert len(templates) > 20
    assert _hidden([_filled_in(made, record) for made in templates for record in records]) == []
