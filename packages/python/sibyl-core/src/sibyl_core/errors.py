"""Core exceptions for Sibyl operations."""


class SibylError(Exception):
    """Base exception for all Sibyl errors."""

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class GraphError(SibylError):
    """Raised when a graph operation fails."""


class GraphConnectionError(GraphError):
    """Raised when unable to connect to the graph database."""


class EntityNotFoundError(SibylError, KeyError):
    """Raised when a requested entity is not found in the graph."""

    def __init__(self, entity_type: str, identifier: str) -> None:
        super().__init__(
            f"{entity_type} not found: {identifier}",
            details={"entity_type": entity_type, "identifier": identifier},
        )

    def __str__(self) -> str:
        # A KeyError prints its message in quotes.
        return self.message


class EntityCreationError(SibylError):
    """Raised when entity creation fails or cannot be verified."""

    def __init__(self, message: str, *, entity_id: str | None = None) -> None:
        super().__init__(message, details={"entity_id": entity_id})


class RevisionConflictError(SibylError):
    """Raised when a mutation targets a stale entity revision."""

    def __init__(self, identifier: str, expected_revision: int, actual_revision: int) -> None:
        super().__init__(
            f"Revision conflict for {identifier}: expected {expected_revision}, "
            f"found {actual_revision}",
            details={
                "identifier": identifier,
                "expected_revision": expected_revision,
                "actual_revision": actual_revision,
            },
        )


class SourceObservationConflictError(SibylError):
    """A source observation changed before a derived publication committed."""


class OutdatedEvidenceError(SibylError, ValueError):
    """An entry with this ID was made from an earlier state of its source."""


class ValidationError(SibylError, ValueError):
    """Input that is missing, or that cannot be read. The message says which."""


class WriteRefusedError(SibylError, ValueError):
    """A write that is turned down as asked, so sending it again changes nothing."""


class EntityExistsError(WriteRefusedError):
    """A write whose row would land on one that belongs to someone else."""


class SharedEntryError(EntityExistsError):
    """A write that would take the row at its id away from people who read it."""


class SharedByAnotherError(WriteRefusedError):
    """A move of a shared copy by somebody else than the person who shared it."""

    remediation = "Ask the person who shared it. You can still change its words, tags and status."

    def __init__(self) -> None:
        super().__init__(
            "Only the person who shared this memory can change who reads the copy, "
            "and they can share the memory with the other project instead"
        )


class SameEntryTwiceError(WriteRefusedError):
    """Two entries of one write that would be the same row, so one text would be lost."""

    def __init__(self, first: int, second: int) -> None:
        super().__init__(
            f"entities[{first}] and entities[{second}] are the same entry, "
            "and one request can save an entry only once"
        )


class SearchError(SibylError):
    """Raised when a search operation fails."""


class IngestionError(SibylError):
    """Raised when content ingestion fails."""


class InvalidTransitionError(SibylError):
    """Raised when an invalid task status transition is attempted."""

    def __init__(
        self,
        from_status: str,
        to_status: str,
        allowed: list[str] | None = None,
    ) -> None:
        allowed_str = f" Allowed: {allowed}" if allowed else ""
        super().__init__(
            f"Invalid transition: {from_status} -> {to_status}.{allowed_str}",
            details={
                "from_status": from_status,
                "to_status": to_status,
                "allowed_transitions": allowed or [],
            },
        )
