"""WebSocket event type constants.

Centralizes event names to prevent typos causing silent failures.
Frontend types in apps/web/src/lib/websocket.ts must stay in sync.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Any


class WSEvent(StrEnum):
    """WebSocket event types published by the backend."""

    ENTITY_CREATED = "entity_created"
    ENTITY_UPDATED = "entity_updated"
    ENTITY_DELETED = "entity_deleted"
    SEARCH_COMPLETE = "search_complete"
    CRAWL_STARTED = "crawl_started"
    CRAWL_PROGRESS = "crawl_progress"
    CRAWL_COMPLETE = "crawl_complete"
    HEALTH_UPDATE = "health_update"
    PERMISSION_CHANGED = "permission_changed"
    NOTE_CREATED = "note_created"
    NOTE_PENDING = "note_pending"
    BACKUP_STARTED = "backup_started"
    BACKUP_COMPLETE = "backup_complete"
    BACKUP_FAILED = "backup_failed"
    CRAWL_SYNC_COMPLETE = "crawl_sync_complete"
    GRAPH_UPDATED = "graph_updated"
    ENTITY_PENDING = "entity_pending"
    QUESTION_ANSWERED = "question_answered"
    SOURCE_IMPORT_UPDATED = "source_import_updated"
    RAW_CAPTURE_CHANGED = "raw_capture_changed"
    NET_MESSAGE_POSTED = "net_message_posted"


_ENTITY_CHANGE = frozenset({"id", "entity_type", "action", "status", "revision", "fields"})
_NOTE = frozenset({"id", "task_id", "op_id", "author_type"})
_SOURCE = frozenset({"source_id"})
_BACKUP = frozenset({"backup_id", "organization_id", "job_id"})
_NOTHING: frozenset[str] = frozenset()

# What each event may tell a browser. An event reaches every connection of the
# organization, and a connection is known by its organization rather than its
# reader, so nobody can check who may see what. An event therefore says which
# row moved, never what the row says: clients fetch that over REST, which
# checks each reader. Two things here are readable by every member as they are:
# the address a crawl has reached, and the channel a message was posted to.
EVENT_FIELDS: Mapping[str, frozenset[str]] = {
    WSEvent.ENTITY_CREATED: _ENTITY_CHANGE,
    WSEvent.ENTITY_UPDATED: _ENTITY_CHANGE,
    WSEvent.ENTITY_DELETED: _ENTITY_CHANGE,
    WSEvent.ENTITY_PENDING: _ENTITY_CHANGE,
    WSEvent.NOTE_CREATED: _NOTE,
    WSEvent.NOTE_PENDING: _NOTE,
    WSEvent.GRAPH_UPDATED: frozenset({"chunks_processed", "new_entities_created"}),
    WSEvent.CRAWL_STARTED: _SOURCE,
    WSEvent.CRAWL_PROGRESS: frozenset(
        {
            "source_id",
            "pages_crawled",
            "max_pages",
            "current_url",
            "percentage",
            "documents_crawled",
            "documents_stored",
            "chunks_created",
            "chunks_added",
            "errors",
        }
    ),
    WSEvent.CRAWL_COMPLETE: _SOURCE,
    WSEvent.CRAWL_SYNC_COMPLETE: _SOURCE,
    WSEvent.SOURCE_IMPORT_UPDATED: frozenset(
        {"import_id", "status", "progress", "created_at", "updated_at", "completed_at"}
    ),
    WSEvent.RAW_CAPTURE_CHANGED: frozenset(
        {
            "organization_id",
            "raw_memory_ids",
            "promotion_job_id",
            "rows_seen",
            "previous_versionstamp",
            "next_versionstamp",
        }
    ),
    WSEvent.BACKUP_STARTED: _BACKUP,
    WSEvent.BACKUP_COMPLETE: _BACKUP,
    WSEvent.BACKUP_FAILED: _BACKUP,
    WSEvent.PERMISSION_CHANGED: frozenset({"user_id", "change_type", "org_role"}),
    WSEvent.NET_MESSAGE_POSTED: frozenset({"organization_id", "channel", "thread", "message_id"}),
    WSEvent.SEARCH_COMPLETE: _NOTHING,
    WSEvent.HEALTH_UPDATE: _NOTHING,
    WSEvent.QUESTION_ANSWERED: _NOTHING,
}


def client_payload(event: str, data: Mapping[str, Any]) -> dict[str, Any]:
    """The part of an event's data that may leave for a browser."""
    allowed = EVENT_FIELDS.get(event, _NOTHING)
    return {key: value for key, value in data.items() if key in allowed}
