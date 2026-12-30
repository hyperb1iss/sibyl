"""The MCP tool that runs one of the server's actions, and what to send it."""

from typing import Any

from sibyl.mcp_tools.changes import _EPIC_CHANGES, _SOURCE_CHANGES, _TASK_CHANGES
from sibyl_core.services.memory_correction import _CORRECTION_ACTION_ALIASES
from sibyl_core.tools.manage import ANALYSIS_ACTIONS

TASK_ACTIONS = frozenset(stored for stored, _takes in _TASK_CHANGES.values())
EPIC_ACTIONS = frozenset(stored for stored, _takes in _EPIC_CHANGES.values())
TASK_TOOL = {
    stored: action
    for changes in (_TASK_CHANGES, _EPIC_CHANGES)
    for action, (stored, _takes) in changes.items()
}
CORRECTION = {stored: short for short, stored in _CORRECTION_ACTION_ALIASES.items()}
RENAMED = {
    "content": "note",
    "replacement_source_id": "other_memory_id",
    "duplicate_of_source_id": "other_memory_id",
}


def as_tool(
    action: str, entity_id: str | None = None, data: dict[str, Any] | None = None, **beside: Any
) -> tuple[str, dict[str, Any]]:
    """The tool and the arguments for `action`, which is the name that the server stores."""
    asked = {**(data or {}), **beside}
    if action == "correct_memory":
        named = {} if entity_id is None else {"memory_id": entity_id}
        asked["action"] = CORRECTION.get(asked["action"], asked["action"])
        return "correct_memory", {**named, **{RENAMED.get(k, k): v for k, v in asked.items()}}
    if action in ANALYSIS_ACTIONS:
        named = {} if entity_id is None else {"entity_id": entity_id}
        return "analyze_tasks", {"question": action, **named, **asked}
    if action in _SOURCE_CHANGES:
        named = {} if entity_id is None else {"source_id": entity_id}
        return "crawl_docs", {"action": action, **named, **asked}
    named = {} if entity_id is None else {"task_id": entity_id}
    if action in {"update_task", "update_epic"}:
        kept = {k: asked.pop(k) for k in ("idempotency_key", "expected_revision") if k in asked}
        asked = {"fields": asked, **kept}
    elif action == "add_note":
        asked = {RENAMED.get(k, k): v for k, v in asked.items()}
    # Nothing else that is sent along says which task it is.
    return "change_task", {"action": TASK_TOOL[action], **asked, **named}
