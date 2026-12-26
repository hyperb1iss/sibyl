"""Operational experience capture request and response models."""

from typing import Any

from pydantic import BaseModel, Field, field_validator

from sibyl_core.auth.memory_policy import require_plain_metadata
from sibyl_core.models.experience import OperationalExperience


class OperationalExperienceCaptureRequest(BaseModel):
    """Request to persist raw operational evidence and typed projections."""

    experience: OperationalExperience
    defer_embeddings: bool = Field(
        default=True,
        description="Persist lexical records first and queue embedding backfill",
    )
    note_distillation: bool = Field(
        default=True,
        description="Queue provider-backed operational note distillation",
    )

    @field_validator("experience")
    @classmethod
    def _plain_metadata(cls, value: OperationalExperience) -> OperationalExperience:
        """Its metadata goes on every entry that the capture writes."""
        require_plain_metadata(value.metadata)
        return value


class OperationalExperienceCaptureResponse(BaseModel):
    """Replay-safe operational experience write receipt."""

    source_id: str
    manifest_id: str
    content_hash: str
    written_entities: int
    written_relationships: int
    deleted_entities: int
    deleted_relationships: int
    retired_entities: int = Field(
        default=0, description="Omitted source-owned entity IDs retained as unavailable"
    )
    retired_relationships: int = Field(
        default=0, description="Omitted source-owned relationships retained as unavailable"
    )
    entity_ids: list[str] = Field(default_factory=list)
    relationship_ids: list[str] = Field(default_factory=list)
    background_jobs: dict[str, Any] = Field(default_factory=dict)
