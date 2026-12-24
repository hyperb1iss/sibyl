"""Re-embed stored vectors whose recorded model is not the configured one.

A plane is a set of tables whose vectors share one configured model: the
graph plane holds entity and relationship vectors, the document chunk plane
holds chunk vectors. Every vector carries an ``embedding_metadata`` stamp, and
the sweep's single rule is that a row whose stamp differs from what the
configured provider writes today in a field that shapes the vector (see
``VECTOR_IDENTITY_FIELDS``), or whose stamp survived its vector, gets a new
vector from the configured provider.

Rows written before Sibyl stamped vectors carry no stamp. The first pass over
a plane classifies them once and persists the verdict (see
``LegacyVectorDecision``), then stamps them either as the configured model or
as unverified, after which they follow the ordinary rule. The verdict weighs
only evidence recorded before this release first touched the store (see
``LegacyEvidence``).

Passes are bounded by a wall-clock budget, hold a lease so overlapping
lifecycle ticks never double-embed, persist their walk cursor so a restart
resumes rather than rescans, and record a receipt that status surfaces read.
A plane that finished a full pass for the configured model skips its walk
until the verify interval lapses or an import or dimension rebuild reopens it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import socket
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import uuid4

import structlog

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema_embedding_states import (
    REOPEN_EMBEDDING_STATES,
    embedding_state_key,
)
from sibyl_core.config import settings
from sibyl_core.embeddings.provenance import (
    UNVERIFIED_EMBEDDING_PROVIDER,
    UNVERIFIED_ORIGIN_LEGACY,
    UNVERIFIED_ORIGIN_OPERATOR,
    VECTOR_IDENTITY_FIELDS,
    VECTOR_SPACE_FIELDS,
    is_transient_provider_error,
    provider_error_fields,
    same_vector_identity,
    unverified_embedding_metadata,
    vector_identity_differs_from,
    vector_space,
    vector_space_predicate,
)
from sibyl_core.projection.repair import LifecycleRepairResult

log = structlog.get_logger()

SWEEP_COMPLETED = "completed"
SWEEP_PARTIAL = "partial"
SWEEP_CURRENT = "current"
SWEEP_BUSY = "busy"
SWEEP_PROVIDER_FAILING = "provider_failing"
SWEEP_STORE_FAILING = "store_failing"
SWEEP_SKIPPED_NO_PROVIDER = "skipped_no_provider"
SWEEP_SKIPPED_DIMENSION_MISMATCH = "skipped_dimension_mismatch"
SWEEP_SKIPPED_SCHEMA_PENDING = "skipped_schema_pending"
# Another process took the plane's lease while this pass still held work.
SWEEP_LEASE_LOST = "lease_lost"

_LEASE_MARGIN_SECONDS = 120.0
# Rows per adoption statement; ``slots`` statements run at once.
_ADOPT_BATCH_ROWS = 1000
# Keeps a read a table scan, which filters rows before decoding them, where
# the planner would otherwise walk the uuid index and decode every row.
_NOINDEX = " WITH NOINDEX"
# In a row write's WHERE: the pass still holds the plane's lease, re-read in
# the same statement, so a pass that lost it (or was granted it twice by an
# engine race) writes nothing.
_LEASE_HELD = (
    "(SELECT VALUE lease_owner FROM type::record($lease_key) "
    "WHERE lease_until > time::now())[0] = $owner"
)
_BACKOFF_BASE_SECONDS = 1.0
_BACKOFF_CAP_SECONDS = 20.0
# When the store, not the data, is refusing writes. A refused batch write is
# halved like a refused provider batch, so failures above a bad row prove
# nothing: before any write lands a pass tolerates this many, and after one
# lands it is single-row writes failing in a row that mark a store fault.
_WRITE_FAILURES_BEFORE_ANY_SUCCESS_LIMIT = 16
_SINGLE_ROW_WRITE_FAILURES_IN_ROW_LIMIT = 3
# "Not now" answers a pass must collect, with nothing succeeding, before it
# reports the provider down rather than merely busy.
_TRANSIENT_FAILURES_FOR_OUTAGE = 4
# Rows the provider refused, remembered per plane until their text or the
# configured model changes, so they are not re-sent every pass.
_REJECTION_MEMORY_LIMIT = 2000
# Longest a single provider request may run. A batch that times out is split,
# a single row that times out backs off like throttling, and both stay well
# inside the lease margin.
_EMBED_CALL_TIMEOUT_SECONDS = 60.0
_PROBE_TEXT = "Sibyl embedding probe"

type SweepExecute = Callable[..., Awaitable[object]]
type SweepRow = dict[str, Any]
type EmbeddingStamp = dict[str, Any]


class LegacyVectorDecision(StrEnum):
    """How a plane's vectors from before stamping are classified, once."""

    ADOPT = "adopt"
    REEMBED = "reembed"
    NONE = "none"


class LegacyVectorBasis(StrEnum):
    NO_LEGACY_ROWS = "no_legacy_rows"
    PRIOR_STAMPS_MATCH = "prior_stamps_match"
    PRIOR_STAMPS_DIFFER = "prior_stamps_differ"
    DEPLOYMENT_STAMPS_DIFFER = "deployment_stamps_differ"
    DEPLOYMENT_STAMPS_MATCH = "deployment_stamps_match"
    DEPLOYMENT_MODEL_CHANGED = "deployment_model_changed"
    OTHER_PLANE_SWITCHED = "other_plane_switched"
    NO_PRIOR_EVIDENCE = "no_prior_evidence"
    OPERATOR_ADOPT = "operator_adopt"
    OPERATOR_REEMBED = "operator_reembed"


# A plane that adopted unstamped vectors with nothing to vouch for their model
# carries this warning until an operator re-embeds it.
LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE = "adopted_without_evidence"
# A plane with no evidence of its own that adopted because other
# organizations' graph stamps name the configured model. Informational: that
# evidence is not the plane's own, and a tenant on the previous release could
# have forged the stamps behind it.
LEGACY_NOTICE_ADOPTED_ON_DEPLOYMENT_EVIDENCE = "adopted_on_deployment_evidence"
# A plane that adopted when its evidence wait ran out with some organization
# still unpublished. Provisional: each settle reweighs it, late evidence of a
# switch reopens it to re-embed, and it becomes final once every organization
# has published.
LEGACY_WARNING_ADOPTED_ON_INCOMPLETE_EVIDENCE = "adopted_on_incomplete_evidence"
# Marks the stamps a provisional adoption wrote, so a reopen can find exactly
# those rows. Not a field that shapes the vector, so no comparison sees it.
PROVISIONAL_ADOPTION_KEY = "provisional_adoption"


class EmbeddingSchemaPendingError(RuntimeError):
    """A namespace has not taken the sweep's evidence snapshot yet.

    Whoever runs the migration, nothing may read or rewrite embedding
    evidence before it: the snapshot must see the stamps the previous
    release left.
    """


@dataclass(frozen=True, slots=True)
class LegacyEvidence:
    """What predates this release says about the model behind a plane's unstamped vectors.

    ``differs`` and ``matches`` come from the stamps the plane's own rows
    carried when its schema upgraded. ``deployment_differs`` and
    ``deployment_matches`` say the same of the plane in the other
    organizations: one configuration embeds every organization's graph.
    ``model_changed`` means
    the deployment record saw this plane's configured model change since this
    release first ran. ``other_plane_switched`` means the other plane shows a
    switch: graph and content are configured separately, but a deployment
    that moved one provider has usually moved both.
    """

    differs: bool = False
    matches: bool = False
    deployment_differs: bool = False
    deployment_matches: bool = False
    model_changed: bool = False
    other_plane_switched: bool = False

    @property
    def switched(self) -> bool:
        """Whether this plane itself shows a model switch."""
        return self.differs or self.deployment_differs or self.model_changed


@dataclass(frozen=True, slots=True)
class EmbeddingSweepResult(LifecycleRepairResult):
    """One pass over one plane.

    ``recovered`` counts re-embedded rows and ``pending`` the rows still
    awaiting a vector from the configured model when the pass ended.
    """

    plane: str = ""
    status: str = SWEEP_COMPLETED
    adopted: int = 0
    skipped: int = 0
    rejected: int = 0
    # Rows whose text was kept here because readers are not served them.
    withheld: int = 0
    legacy_decision: str | None = None
    warning: str | None = None
    notice: str | None = None
    # The model's vector space and, after a partial pass, how many of the
    # plane's vectors are already in it; vector lanes read both.
    space: dict[str, Any] | None = None
    in_model: int | None = None
    # Rows a provisional adoption stamped that still hold their original
    # vector, for instance because the provider refused them.
    provisional_rows: int | None = None
    provider_dimensions: int | None = None
    schema_dimensions: int | None = None
    elapsed_ms: float = 0.0

    @property
    def reembedded(self) -> int:
        return self.recovered

    def receipt(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class SweepTable:
    """One table whose vectors a plane sweeps.

    ``projection`` lists the columns the embed text and the write fence need;
    ``fence`` compares those columns on the stored row against the values the
    vector was computed from, reached through ``$rows_by_uuid[uuid]``.
    """

    name: str
    scope_field: str
    vector_field: str
    metadata_path: str
    projection: str
    fence: str
    dimensions: int
    # The projected column that alone makes an embed text, for the probe.
    text_column: str
    # Which rows that carry neither a vector nor a stamp should have had one.
    # No pass looks for them; an operator's re-embed or repair takes them up.
    stranded: str = "false"

    # The predicates below are plain comparisons of a field with a value, and
    # each query keeps them in one WHERE. SurrealDB 4 tests such a WHERE on a
    # table scan before it decodes a row, at a few microseconds a row; a `??`
    # or a function in it makes the scan decode every row, vector included,
    # which is what a settled plane's hourly check used to cost three times
    # per table (about 2 s each at 20,000 rows).
    #
    # A stored NULL counts as no stamp: the previous release could keep a
    # client's null, and NULL never equals NONE in SurrealQL.
    def _unstamped(self) -> str:
        return f"{self.metadata_path} IN [NONE, NULL]"

    def _candidate_predicate(self, stamp: Mapping[str, Any]) -> str:
        """Rows owed a vector for ``stamp``, the mapping ``$stamp`` is bound to."""
        differs = vector_identity_differs_from(self.metadata_path, "stamp", stamp)
        return (
            f"{self.metadata_path} != NONE AND {self.metadata_path} != NULL "
            f"AND ({self.vector_field} = NONE OR {differs})"
        )

    # Pages start at their cursor inclusively and callers drop the cursor
    # row: the embedded engine's index range scan for ``uuid > $cursor``
    # skips a row, where ``>=`` returns every one on both engines.
    #
    # The same page two ways. By default the uuid index hands the rows over
    # in order and the read stops at a full page, which is what a table full
    # of owed rows needs: a page costs the rows it returns. With ``scan`` the
    # table is scanned and only owed rows are decoded and sorted, which is
    # what a table with at most a page of them needs: through the index that
    # read decodes every row to find the few. ``owed_scan_query`` tells which.
    def walk_query(self, stamp: Mapping[str, Any], *, scan: bool = False) -> str:
        return (
            f"SELECT uuid, {self.projection} FROM {self.name}{_NOINDEX if scan else ''} "
            f"WHERE {self.scope_field} = $scope AND uuid >= $cursor "
            f"AND {self._candidate_predicate(stamp)} "
            "ORDER BY uuid ASC LIMIT $limit;"
        )

    # Any ``$limit`` rows a scan of the table cannot pass over for this
    # scope: its owed rows, and every row of another scope. The scan stops as
    # soon as it has them and reads the whole table only when it holds fewer
    # (see ``scan_saw_everything``). Of another scope's row it returns only
    # that it is one (see ``scan_projection``).
    def owed_scan_query(self, stamp: Mapping[str, Any]) -> str:
        return (
            f"SELECT {scan_projection(self.scope_field, 'scope')} "
            f"FROM {self.name}{_NOINDEX} "
            f"WHERE {self.scope_field} != $scope OR ({self._candidate_predicate(stamp)}) "
            "LIMIT $limit;"
        )

    # With ``scan`` the rows come in no order, so nothing is sorted: the
    # caller only asks whether each is a remembered refusal.
    def probe_query(self, stamp: Mapping[str, Any], *, scan: bool = False) -> str:
        return (
            f"SELECT uuid FROM {self.name}{_NOINDEX if scan else ''} "
            f"WHERE {self.scope_field} = $scope AND {self._candidate_predicate(stamp)} "
            f"{'' if scan else 'ORDER BY uuid ASC '}LIMIT $limit;"
        )

    def pending_query(self, stamp: Mapping[str, Any]) -> str:
        return (
            f"SELECT count() AS count FROM {self.name} "
            f"WHERE {self.scope_field} = $scope AND $settled CONTAINSNOT uuid AND ("
            f"({self.vector_field} != NONE AND {self._unstamped()}) "
            f"OR ({self._candidate_predicate(stamp)})) GROUP ALL;"
        )

    def remembered_query(self, stamp: Mapping[str, Any]) -> str:
        return (
            f"SELECT uuid FROM {self.name} "
            f"WHERE {self.scope_field} = $scope AND $remembered CONTAINS uuid "
            f"AND {self._candidate_predicate(stamp)};"
        )

    def legacy_probe_query(self) -> str:
        return (
            f"SELECT uuid FROM {self.name} "
            f"WHERE {self.scope_field} = $scope AND {self.vector_field} != NONE "
            f"AND {self._unstamped()} LIMIT 1;"
        )

    def _legacy_rows(self, *, reopened: bool) -> str:
        """Vectors the plane's verdict stamps: unstamped ones, and after a reopened
        provisional adoption also the ones that adoption stamped."""
        if not reopened:
            return self._unstamped()
        return f"({self._unstamped()} OR {self.metadata_path}.{PROVISIONAL_ADOPTION_KEY} = true)"

    def legacy_page_query(self, *, reopened: bool = False) -> str:
        return (
            f"SELECT uuid FROM {self.name} "
            f"WHERE {self.scope_field} = $scope AND uuid >= $cursor "
            f"AND {self.vector_field} != NONE AND {self._legacy_rows(reopened=reopened)} "
            "ORDER BY uuid ASC LIMIT $limit;"
        )

    # ``owed_scan_query`` for the rows the plane's verdict stamps.
    def legacy_scan_query(self, *, reopened: bool = False) -> str:
        return (
            f"SELECT {scan_projection(self.scope_field, 'scope')} "
            f"FROM {self.name}{_NOINDEX} "
            f"WHERE {self.scope_field} != $scope "
            f"OR ({self.vector_field} != NONE AND {self._legacy_rows(reopened=reopened)}) "
            "LIMIT $limit;"
        )

    # Row writes find their rows by uuid alone and check the scope and every
    # fence on the rows found. Given a scope beside the uuid, a 3.x server
    # plans an UPDATE through the scope's index and walks the whole
    # organization for each statement; by uuid alone it uses the unique index.
    def _rows_by_uuid(self) -> str:
        return f"(SELECT VALUE id FROM {self.name} WHERE uuid IN $uuids)"

    def adopt_query(self, *, reopened: bool = False) -> str:
        # Fenced on the lease like every vector write: a pass that no longer
        # holds the plane stamps nothing.
        return (
            f"UPDATE {self._rows_by_uuid()} SET {self.metadata_path} = $legacy "
            f"WHERE {self.scope_field} = $scope AND {_LEASE_HELD} "
            f"AND {self.vector_field} != NONE "
            f"AND {self._legacy_rows(reopened=reopened)} RETURN uuid;"
        )

    def in_model_count_query(self) -> str:
        return (
            f"SELECT count() AS count FROM {self.name} "
            f"WHERE {self.scope_field} = $scope AND {self.vector_field} != NONE "
            f"AND {self.metadata_path} != NONE AND "
            + vector_space_predicate(self.metadata_path, "stamp")
            + " GROUP ALL;"
        )

    def reembed_page_query(self) -> str:
        """Rows an operator re-embed would hand the sweep."""
        return (
            f"SELECT uuid FROM {self.name} WHERE uuid >= $cursor "
            f"AND {self._reembed_predicate()} ORDER BY uuid ASC LIMIT $limit;"
        )

    def _reembed_predicate(self) -> str:
        return (
            f"{self.scope_field} = $scope AND ({self.vector_field} != NONE "
            f"OR {self.metadata_path} != NONE OR {self.stranded})"
        )

    def _unverify_predicate(self) -> str:
        return (
            f"{self._reembed_predicate()} AND ({self.metadata_path} = NONE "
            f"OR {self.metadata_path}.provider != $unverified)"
        )

    def unverify_page_query(self) -> str:
        return (
            f"SELECT uuid FROM {self.name} WHERE uuid >= $cursor "
            f"AND {self._unverify_predicate()} ORDER BY uuid ASC LIMIT $limit;"
        )

    def unverify_query(self) -> str:
        return (
            f"UPDATE {self._rows_by_uuid()} SET {self.metadata_path} = $marker "
            f"WHERE {self._unverify_predicate()} RETURN uuid;"
        )

    def _missing_predicate(self) -> str:
        return (
            f"{self.scope_field} = $scope AND {self.vector_field} = NONE "
            f"AND {self._unstamped()} AND ({self.stranded})"
        )

    def missing_page_query(self) -> str:
        return (
            f"SELECT uuid FROM {self.name} WHERE uuid >= $cursor "
            f"AND {self._missing_predicate()} ORDER BY uuid ASC LIMIT $limit;"
        )

    def claim_missing_query(self) -> str:
        return (
            f"UPDATE {self._rows_by_uuid()} SET {self.metadata_path} = $marker "
            f"WHERE {self._missing_predicate()} RETURN uuid;"
        )

    def current_query(self) -> str:
        """The walked columns of ``$uuids`` as they are stored now."""
        return (
            f"SELECT uuid, {self.projection} FROM {self.name} "
            f"WHERE uuid IN $uuids AND {self.scope_field} = $scope"
        )

    def write_query(self) -> str:
        # Only the vector and its provenance move: no revision or updated_at
        # bump, because a sweep is not an edit and recency ranks on updated_at.
        # Every row write re-reads the plane's lease in the same statement, so
        # a pass that lost its lease to another process writes nothing.
        return (
            f"UPDATE {self._rows_by_uuid()} SET "
            f"{self.vector_field} = <array<float, {self.dimensions}>>"
            "$rows_by_uuid[uuid].embedding, "
            f"{self.metadata_path} = $rows_by_uuid[uuid].embedding_metadata "
            f"WHERE {self.scope_field} = $scope AND {_LEASE_HELD} "
            f"AND {self.fence} AND ({self.vector_field} = NONE "
            f"OR {self.metadata_path} != $rows_by_uuid[uuid].embedding_metadata) "
            "RETURN uuid;"
        )


class EmbedRows(Protocol):
    """Embed one batch of walked rows with the configured provider.

    Returns one vector per row and the stamp the provider writes, resolved in
    the same call so a configuration change mid-pass cannot mislabel a vector.
    """

    async def __call__(
        self, table: SweepTable, rows: Sequence[SweepRow], /
    ) -> tuple[list[list[float]], EmbeddingStamp]: ...


class RetiredRows(Protocol):
    """The uuids of ``rows`` that readers are not served, whatever the reason.

    Reads nothing of a row but its ``uuid``.
    """

    async def __call__(self, table: SweepTable, rows: Sequence[SweepRow], /) -> set[str]: ...


@dataclass(frozen=True, slots=True)
class SweepPlane:
    name: str
    organization_id: str
    execute: SweepExecute
    tables: tuple[SweepTable, ...]
    stamp: EmbeddingStamp
    embed: EmbedRows
    provider_dimensions: int
    schema_dimensions: int
    evidence: Callable[[], Awaitable[LegacyEvidence]]
    retired: RetiredRows

    @property
    def state_key(self) -> str:
        return embedding_state_key(self.organization_id, self.name)


@dataclass(slots=True)
class _Counts:
    checked: int = 0
    recovered: int = 0
    failed: int = 0
    skipped: int = 0
    adopted: int = 0
    rejected: int = 0
    successes: int = 0
    write_successes: int = 0
    write_failures_before_success: int = 0
    single_row_write_failures_in_row: int = 0
    transient_failures: int = 0
    backoff_exhausted: int = 0
    seen: set[str] = field(default_factory=set)
    withheld: set[str] = field(default_factory=set)
    # The provider turned down a text it was never shown before, so it is the
    # provider that is failing and not the rows (see ``_provider_serves``).
    provider_failing: bool = False
    rejections: dict[str, str] = field(default_factory=dict)
    owner: str = ""
    lease_lost: bool = False

    @property
    def store_failing(self) -> bool:
        if self.write_successes == 0:
            return self.write_failures_before_success >= _WRITE_FAILURES_BEFORE_ANY_SUCCESS_LIMIT
        return self.single_row_write_failures_in_row >= _SINGLE_ROW_WRITE_FAILURES_IN_ROW_LIMIT

    @property
    def provider_unavailable(self) -> bool:
        return (
            self.successes == 0
            and self.backoff_exhausted > 0
            and self.transient_failures >= _TRANSIENT_FAILURES_FOR_OUTAGE
        )

    def write_failed(self, *, rows: int) -> None:
        if self.write_successes == 0:
            self.write_failures_before_success += 1
        if rows == 1:
            self.single_row_write_failures_in_row += 1

    def write_succeeded(self) -> None:
        self.write_successes += 1
        self.single_row_write_failures_in_row = 0

    def remembered_uuids(self, table: SweepTable) -> list[str]:
        prefix = f"{table.name}:"
        return [key.removeprefix(prefix) for key in self.rejections if key.startswith(prefix)]

    def settled_uuids(self, table: SweepTable) -> list[str]:
        """Candidates this pass is done with: refused by the provider, or withheld from it."""
        prefix = f"{table.name}:"
        withheld = (key.removeprefix(prefix) for key in self.withheld if key.startswith(prefix))
        return list({*self.remembered_uuids(table), *withheld})

    def keep_rejections(self, table: SweepTable, uuids: set[str]) -> None:
        prefix = f"{table.name}:"
        self.rejections = {
            key: digest
            for key, digest in self.rejections.items()
            if not key.startswith(prefix) or key.removeprefix(prefix) in uuids
        }

    def remember_rejection(self, table: SweepTable, row: SweepRow) -> None:
        if len(self.rejections) < _REJECTION_MEMORY_LIMIT:
            self.rejections[_row_key(table, row)] = _row_digest(row)

    def known_rejection(self, table: SweepTable, row: SweepRow) -> bool:
        return self.rejections.get(_row_key(table, row)) == _row_digest(row)


def _row_key(table: SweepTable, row: SweepRow) -> str:
    return f"{table.name}:{row['uuid']}"


def _row_digest(row: SweepRow) -> str:
    """What the provider was shown: every walked column except the identity."""
    material = {key: value for key, value in row.items() if key != "uuid"}
    return hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode()).hexdigest()[
        :32
    ]


def _stamp_digest(stamp: EmbeddingStamp) -> str:
    identity = {field: stamp.get(field) for field in VECTOR_IDENTITY_FIELDS}
    return hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()[
        :32
    ]


def _load_rejections(state: Mapping[str, Any], stamp: EmbeddingStamp) -> dict[str, str]:
    memory = state.get("rejections")
    if not isinstance(memory, Mapping) or memory.get("stamp") != _stamp_digest(stamp):
        return {}
    rows = memory.get("rows")
    if not isinstance(rows, Mapping):
        return {}
    return {str(key): str(value) for key, value in rows.items()}


class _AdaptiveLimiter:
    """Concurrency that halves on throttling and climbs back one step at a time."""

    def __init__(self, maximum: int) -> None:
        self._maximum = max(1, maximum)
        self._limit = self._maximum
        self._active = 0
        self._successes = 0
        self._condition = asyncio.Condition()

    @property
    def limit(self) -> int:
        return self._limit

    async def __aenter__(self) -> None:
        async with self._condition:
            await self._condition.wait_for(lambda: self._active < self._limit)
            self._active += 1

    async def __aexit__(self, *_exc: object) -> None:
        async with self._condition:
            self._active -= 1
            self._condition.notify_all()

    def throttled(self) -> None:
        self._limit = max(1, self._limit // 2)
        self._successes = 0

    async def succeeded(self) -> None:
        self._successes += 1
        if self._limit < self._maximum and self._successes >= self._limit:
            self._limit += 1
            self._successes = 0
            async with self._condition:
                self._condition.notify_all()


class _BudgetExhaustedError(Exception):
    """A throttled batch could not be retried inside the pass budget."""


class _DeadlineReachedError(Exception):
    """The pass budget is spent (or the lease lost); no further provider call may start."""


class _StoreReadError(Exception):
    """The rows could not be read again before a call, which says nothing about the provider."""


class _SplitRequiredError(Exception):
    """A multi-row request ran past the call timeout; smaller requests may fit."""


def configured_legacy_vector_policy() -> str:
    raw = os.getenv("SIBYL_EMBEDDING_LEGACY_VECTORS", "").strip().lower()
    return raw or settings.embedding_legacy_vectors


def decide_legacy_vectors(
    *, legacy_rows: bool, evidence: LegacyEvidence | None, policy: str
) -> tuple[LegacyVectorDecision, LegacyVectorBasis]:
    """Classify a plane's unstamped vectors.

    An operator policy wins. Otherwise any evidence of a switch wins over any
    evidence of continuity, because re-embedding a plane that did not change
    costs provider calls while adopting one that did corrupts search: the
    plane's own pre-upgrade stamps naming another model, then another
    organization's, then the deployment record, then the other plane. With
    no switch in sight, stamps that name the configured model (the plane's
    own, then another organization's) adopt the vectors as what the unchanged
    configuration produced. Only with no evidence anywhere are they adopted
    with a warning.
    """
    if not legacy_rows:
        return LegacyVectorDecision.NONE, LegacyVectorBasis.NO_LEGACY_ROWS
    if policy == "adopt":
        return LegacyVectorDecision.ADOPT, LegacyVectorBasis.OPERATOR_ADOPT
    if policy == "reembed":
        return LegacyVectorDecision.REEMBED, LegacyVectorBasis.OPERATOR_REEMBED
    evidence = evidence or LegacyEvidence()
    if evidence.differs:
        return LegacyVectorDecision.REEMBED, LegacyVectorBasis.PRIOR_STAMPS_DIFFER
    if evidence.deployment_differs:
        return LegacyVectorDecision.REEMBED, LegacyVectorBasis.DEPLOYMENT_STAMPS_DIFFER
    if evidence.model_changed:
        return LegacyVectorDecision.REEMBED, LegacyVectorBasis.DEPLOYMENT_MODEL_CHANGED
    if evidence.other_plane_switched:
        return LegacyVectorDecision.REEMBED, LegacyVectorBasis.OTHER_PLANE_SWITCHED
    if evidence.matches:
        return LegacyVectorDecision.ADOPT, LegacyVectorBasis.PRIOR_STAMPS_MATCH
    if evidence.deployment_matches:
        return LegacyVectorDecision.ADOPT, LegacyVectorBasis.DEPLOYMENT_STAMPS_MATCH
    return LegacyVectorDecision.ADOPT, LegacyVectorBasis.NO_PRIOR_EVIDENCE


async def ensure_legacy_decision(
    plane: SweepPlane,
    *,
    defer_unproven: bool = False,
    defer_limit_seconds: float | None = None,
    evidence_complete: bool = True,
    reweigh_provisional: bool = False,
) -> dict[str, Any]:
    """Persist the plane's legacy verdict if no pass has recorded one yet.

    The first writer wins, so a racing pass reads the same verdict back.
    With ``defer_unproven``, a verdict that would adopt with no evidence at
    all is not recorded, and neither is any evidence-based adoption while
    ``evidence_complete`` is false: an organization that has not published
    its graph evidence yet may hold the stamps that show a switch, and a
    re-embed verdict needs no such wait. The returned state carries
    ``legacy_deferred`` so the caller can settle it once more of the
    deployment has been read. The first deferral is persisted, and once
    ``defer_limit_seconds`` have passed since it the verdict is recorded on
    the evidence at hand.

    An adoption recorded that way, with evidence still incomplete, is
    provisional: it carries the ``adopted_on_incomplete_evidence`` warning, its
    stamps carry a marker, and with ``reweigh_provisional`` every later settle
    weighs it again. Late evidence of a switch reopens it to re-embed, which
    takes back the rows it stamped; once every organization has published it
    becomes final. A timeout never forces a re-embed on its own, so one slow
    organization cannot cost a plain upgrade a full re-embed.
    """
    state = await _ensure_state(plane)
    if state.get("legacy_decision"):
        if reweigh_provisional and state.get("legacy_provisional"):
            return await _reweigh_provisional(plane, evidence_complete=evidence_complete)
        return state
    legacy_rows = False
    for table in plane.tables:
        if await _rows(plane, table.legacy_probe_query()):
            legacy_rows = True
            break
    evidence = await plane.evidence() if legacy_rows else None
    decision, basis = decide_legacy_vectors(
        legacy_rows=legacy_rows,
        evidence=evidence,
        policy=configured_legacy_vector_policy(),
    )
    unproven = basis is LegacyVectorBasis.NO_PRIOR_EVIDENCE
    early = (
        not evidence_complete
        and decision is LegacyVectorDecision.ADOPT
        and basis is not LegacyVectorBasis.OPERATOR_ADOPT
    )
    legacy = (
        dict(plane.stamp)
        if decision is LegacyVectorDecision.ADOPT
        else unverified_embedding_metadata(UNVERIFIED_ORIGIN_LEGACY)
    )
    if early:
        legacy[PROVISIONAL_ADOPTION_KEY] = True
    if (unproven or early) and defer_unproven:
        deferred = normalize_records(
            await plane.execute(
                "UPDATE type::record($key) SET legacy_deferred_at = "
                "legacy_deferred_at ?? time::now(), updated_at = time::now() "
                "WHERE legacy_decision = NONE RETURN legacy_deferred_at, "
                "duration::secs(time::now() - legacy_deferred_at) AS deferred_age_seconds;",
                key=plane.state_key,
            )
        )
        age = deferred[0].get("deferred_age_seconds") if deferred else None
        waited = isinstance(age, int | float) and (
            defer_limit_seconds is not None and age >= defer_limit_seconds
        )
        if not deferred:
            return await _settled_by_another(plane, evidence_complete=evidence_complete)
        if not waited:
            return {**state, **deferred[0], "legacy_deferred": True}
    rows = normalize_records(
        await plane.execute(
            "UPDATE type::record($key) SET legacy_decision = $decision, "
            "legacy_basis = $basis, legacy_metadata = $legacy, legacy_warning = $warning, "
            "legacy_notice = $notice, legacy_provisional = $provisional, "
            "legacy_deferred_at = NONE, decided_at = time::now(), "
            "updated_at = time::now() WHERE legacy_decision = NONE RETURN AFTER;",
            key=plane.state_key,
            decision=decision.value,
            basis=basis.value,
            legacy=legacy,
            provisional=True if early else None,
            warning=(
                LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE
                if unproven
                else LEGACY_WARNING_ADOPTED_ON_INCOMPLETE_EVIDENCE
                if early
                else None
            ),
            notice=(
                LEGACY_NOTICE_ADOPTED_ON_DEPLOYMENT_EVIDENCE
                if basis is LegacyVectorBasis.DEPLOYMENT_STAMPS_MATCH
                else None
            ),
        )
    )
    if rows:
        fields = {
            "organization_id": plane.organization_id,
            "plane": plane.name,
            "decision": decision.value,
            "basis": basis.value,
            "provider": plane.stamp.get("provider"),
            "model": plane.stamp.get("model"),
            "dimensions": plane.stamp.get("dimensions"),
        }
        if early:
            log.warning(
                "embedding_legacy_vectors_adopted_on_incomplete_evidence",
                **fields,
                detail=(
                    "some organization had not published its graph evidence when the wait "
                    "ran out; the verdict is provisional and is weighed again every pass"
                ),
            )
        if unproven:
            log.warning(
                "embedding_legacy_vectors_adopted_without_evidence",
                **fields,
                remediation=(
                    "if the embedding model changed in this deploy, run "
                    "`sibyld db reembed --org-id <org> --plane "
                    f"{'graph' if plane.name == 'graph' else 'documents'} --yes`"
                ),
            )
        elif not early:
            log.info("embedding_legacy_vectors_decided", **fields)
        return rows[0]
    return await _settled_by_another(plane, evidence_complete=evidence_complete)


async def _settled_by_another(plane: SweepPlane, *, evidence_complete: bool) -> dict[str, Any]:
    """The verdict another process recorded first.

    A provisional one is weighed again on this process's evidence rather than
    taken on trust: during a rolling deploy the two processes can disagree,
    and this one may know of a switch the other did not.
    """
    winner = await _read_state(plane)
    if winner.get("legacy_provisional"):
        return await _reweigh_provisional(plane, evidence_complete=evidence_complete)
    return winner


async def _reweigh_provisional(plane: SweepPlane, *, evidence_complete: bool) -> dict[str, Any]:
    """Weigh a provisional adoption again on the evidence published by now."""
    evidence = await plane.evidence()
    decision, basis = decide_legacy_vectors(
        legacy_rows=True, evidence=evidence, policy=configured_legacy_vector_policy()
    )
    fields = {
        "organization_id": plane.organization_id,
        "plane": plane.name,
        "decision": decision.value,
        "basis": basis.value,
    }
    if decision is LegacyVectorDecision.REEMBED:
        # The rows the adoption stamped are taken back by the next pass, under
        # the lease (see ``_stamp_legacy_rows``); the generation keeps a pass
        # already running from recording itself complete.
        rows = normalize_records(
            await plane.execute(
                "UPDATE type::record($key) SET legacy_decision = $decision, "
                "legacy_basis = $basis, legacy_metadata = $legacy, legacy_warning = NONE, "
                "legacy_notice = NONE, legacy_provisional = NONE, decided_at = time::now(), "
                "complete_metadata = NONE, complete_at = NONE, rejections = {}, "
                "generation = (generation ?? 0) + 1, updated_at = time::now() "
                "WHERE legacy_provisional = true RETURN AFTER;",
                key=plane.state_key,
                decision=decision.value,
                basis=basis.value,
                legacy=unverified_embedding_metadata(UNVERIFIED_ORIGIN_LEGACY),
            )
        )
        if rows:
            log.warning("embedding_legacy_vectors_reopened_for_reembed", **fields)
            return rows[0]
        return await _read_state(plane)
    if not evidence_complete:
        return await _read_state(plane)
    unproven = basis is LegacyVectorBasis.NO_PRIOR_EVIDENCE
    rows = normalize_records(
        await plane.execute(
            "UPDATE type::record($key) SET legacy_basis = $basis, legacy_metadata = $legacy, "
            "legacy_warning = $warning, legacy_notice = $notice, legacy_provisional = NONE, "
            "updated_at = time::now() WHERE legacy_provisional = true RETURN AFTER;",
            key=plane.state_key,
            basis=basis.value,
            legacy=dict(plane.stamp),
            warning=LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE if unproven else None,
            notice=(
                LEGACY_NOTICE_ADOPTED_ON_DEPLOYMENT_EVIDENCE
                if basis is LegacyVectorBasis.DEPLOYMENT_STAMPS_MATCH
                else None
            ),
        )
    )
    if rows:
        log.info("embedding_legacy_vectors_confirmed", **fields)
        return rows[0]
    return await _read_state(plane)


async def run_embedding_sweep(
    plane: SweepPlane,
    *,
    budget_seconds: float | None = None,
    page_size: int | None = None,
    batch_size: int | None = None,
    concurrency: int | None = None,
    verify_interval_seconds: float | None = None,
) -> EmbeddingSweepResult:
    """Adopt or re-embed one plane's vectors within a wall-clock budget."""
    started = time.monotonic()
    budget = settings.embedding_sweep_budget_seconds if budget_seconds is None else budget_seconds
    deadline = started + max(budget, 0.0)
    batch = max(1, batch_size or settings.embedding_sweep_batch_size)
    slots = max(1, concurrency or settings.embedding_sweep_concurrency)
    page = max(page_size or settings.embedding_sweep_page_size, batch * slots)
    verify_interval = (
        settings.embedding_sweep_verify_interval_seconds
        if verify_interval_seconds is None
        else verify_interval_seconds
    )

    def result(**fields: Any) -> EmbeddingSweepResult:
        return EmbeddingSweepResult(
            plane=plane.name,
            space=vector_space(plane.stamp),
            provider_dimensions=plane.provider_dimensions,
            schema_dimensions=plane.schema_dimensions,
            **fields,
        )

    if plane.provider_dimensions != plane.schema_dimensions:
        log.warning(
            "embedding_sweep_dimension_mismatch",
            organization_id=plane.organization_id,
            plane=plane.name,
            provider=plane.stamp.get("provider"),
            model=plane.stamp.get("model"),
            provider_dimensions=plane.provider_dimensions,
            schema_dimensions=plane.schema_dimensions,
        )
        skipped = result(status=SWEEP_SKIPPED_DIMENSION_MISMATCH)
        await _record_skip(plane, skipped)
        return skipped

    owner = f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:12]}"
    state = await ensure_legacy_decision(plane)
    decision = state.get("legacy_decision")
    legacy_decision = str(decision) if decision else None
    warning = state.get("legacy_warning") or None
    notice = state.get("legacy_notice") or None
    if _plane_current(state, plane.stamp, verify_interval):
        return result(
            status=SWEEP_CURRENT, legacy_decision=legacy_decision, warning=warning, notice=notice
        )
    if not await _acquire_lease(plane, owner=owner, budget=budget):
        return result(
            status=SWEEP_BUSY, legacy_decision=legacy_decision, warning=warning, notice=notice
        )

    counts = _Counts(rejections=_load_rejections(state, plane.stamp), owner=owner)
    limiter = _AdaptiveLimiter(slots)
    status = SWEEP_PARTIAL
    cursors = _cursor_map(state.get("cursors"))
    generation = state.get("generation") or 0
    complete = False
    try:
        legacy = state.get("legacy_metadata")
        adopted_all = True
        if isinstance(legacy, Mapping):
            adopted_all = await _stamp_legacy_rows(
                plane, dict(legacy), counts=counts, owner=owner, budget=budget, slots=slots
            )
            if counts.lease_lost:
                status = SWEEP_LEASE_LOST
        finished: set[str] = set()
        clean: set[str] = set()
        walkers = {
            table.name: _TableWalk(table=table, cursor=cursors.get(table.name, ""))
            for table in plane.tables
        }
        while adopted_all and len(finished) < len(walkers) and time.monotonic() < deadline:
            for walk in walkers.values():
                if walk.table.name in finished or time.monotonic() >= deadline:
                    continue
                table_done = await _advance(
                    plane,
                    walk,
                    counts=counts,
                    limiter=limiter,
                    deadline=deadline,
                    page=page,
                    batch=batch,
                )
                cursors[walk.table.name] = walk.cursor
                if table_done is not None:
                    finished.add(walk.table.name)
                    if table_done:
                        clean.add(walk.table.name)
                if counts.provider_failing:
                    status = SWEEP_PROVIDER_FAILING
                    break
                if counts.store_failing:
                    status = SWEEP_STORE_FAILING
                    break
                if counts.lease_lost:
                    status = SWEEP_LEASE_LOST
                    break
            if status in {SWEEP_PROVIDER_FAILING, SWEEP_STORE_FAILING, SWEEP_LEASE_LOST}:
                break
            await _save_cursors(plane, owner=owner, cursors=cursors, budget=budget)
        complete = adopted_all and clean == set(walkers) and not counts.lease_lost
        if complete:
            status = SWEEP_COMPLETED
        elif status == SWEEP_PARTIAL and counts.provider_unavailable:
            # Every attempt this pass was told "not now" until the budget ran out.
            status = SWEEP_PROVIDER_FAILING
        await _forget_settled_rejections(plane, counts)
        pending = 0 if complete else await _pending(plane, counts)
        in_model = None if complete else await _in_model(plane)
        provisional_rows = (
            await _provisional_rows(plane) if state.get("legacy_provisional") else None
        )
    except BaseException:
        await _release(
            plane,
            owner=owner,
            cursors=cursors,
            receipt=None,
            complete=None,
            generation=generation,
            rejections=counts.rejections,
        )
        raise
    outcome = result(
        legacy_decision=legacy_decision,
        warning=warning,
        notice=notice,
        in_model=in_model,
        provisional_rows=provisional_rows,
        status=status,
        checked=counts.checked,
        recovered=counts.recovered,
        pending=pending,
        failed=counts.failed,
        adopted=counts.adopted,
        skipped=counts.skipped,
        rejected=counts.rejected,
        withheld=len(counts.withheld),
        elapsed_ms=round((time.monotonic() - started) * 1000, 2),
    )
    await _release(
        plane,
        owner=owner,
        cursors=cursors,
        receipt=outcome.receipt(),
        complete=dict(plane.stamp) if complete else None,
        generation=generation,
        rejections=counts.rejections,
        provisional_rows=provisional_rows or 0,
    )
    log.info(
        "embedding_sweep_pass",
        organization_id=plane.organization_id,
        plane=plane.name,
        status=status,
        checked=counts.checked,
        reembedded=counts.recovered,
        adopted=counts.adopted,
        pending=pending,
        skipped=counts.skipped,
        rejected=counts.rejected,
        withheld=len(counts.withheld),
        failed=counts.failed,
        concurrency=limiter.limit,
        warning=warning,
        elapsed_ms=outcome.elapsed_ms,
    )
    return outcome


@dataclass(slots=True)
class _TableWalk:
    table: SweepTable
    cursor: str
    started_at_beginning: bool = field(init=False)
    wrapped: bool = False
    # Whether the table held at most a page of owed rows when this pass first
    # read it, so its pages scan the table instead of walking the uuid index.
    scan: bool | None = None

    def __post_init__(self) -> None:
        self.started_at_beginning = self.cursor == ""


def scan_projection(scope_field: str, scope_param: str) -> str:
    """What a scan returns of a row: whether it is this scope's, and its uuid only if it is.

    The scans match other scopes' rows on purpose (see
    ``scan_saw_everything``), and tenants are kept apart by the application
    in the tables organizations share. So nothing that identifies another
    scope's row leaves the database: not its uuid, not its scope.
    """
    in_scope = f"{scope_field} = ${scope_param}"
    return f"IF {in_scope} THEN uuid ELSE NONE END AS uuid, ({in_scope}) AS in_scope"


def scan_saw_everything(rows: Sequence[Mapping[str, Any]], limit: int) -> bool:
    """Whether a scan for ``limit + 1`` rows returned every row a scope is owed.

    The scans (``SweepTable.owed_scan_query``) skip a settled row before
    decoding it, so one that comes back short has read the whole table for a
    few microseconds a row and its rows are all there are. They also match
    every row of another scope, which comes back with ``in_scope`` false and
    nothing else. In a table one scope owns, a graph namespace or the content
    store of a deployment with one organization, there are none. In a table
    organizations share they fill the limit at once, so the scan stops after
    a few hundred rows and the caller reads through its scope's index as
    before: a scan there would pay for every organization's rows on each
    one's behalf. A row that does not say it is in scope counts as foreign.
    """
    return len(rows) <= limit and all(row.get("in_scope") is True for row in rows)


def page_after_cursor(
    fetched: Sequence[dict[str, Any]], cursor: str, page: int
) -> tuple[list[dict[str, Any]], bool]:
    """Up to ``page`` rows after ``cursor`` from a ``uuid >= $cursor`` read of ``page + 1``.

    Returns the rows and whether the table may hold more past them. Pages
    read inclusively because the embedded engine's index range scan for
    ``uuid > $cursor`` skips a row; reading one extra keeps a page full when
    the cursor row itself comes back.
    """
    rows = [row for row in fetched if row.get("uuid") and (not cursor or row["uuid"] != cursor)]
    return rows[:page], len(fetched) > page


async def _advance(
    plane: SweepPlane,
    walk: _TableWalk,
    *,
    counts: _Counts,
    limiter: _AdaptiveLimiter,
    deadline: float,
    page: int,
    batch: int,
) -> bool | None:
    """Process one page. Returns None to continue, else whether the table is clean.

    A table is clean only when a probe from the start of the key space finds
    nothing left, so a pass that resumed mid-table never declares victory for
    rows behind its cursor.

    The first read of a table in a pass scans it for up to a page of owed
    rows. A settled table has none, and is clean for that one scan, which
    decodes no row. Otherwise the scan says how the pages should be read: by
    scan while a page holds everything owed, through the uuid index when
    there is more or the table is shared (see ``SweepTable.walk_query`` and
    ``scan_saw_everything``).
    """
    scan = walk.scan
    if scan is None:
        owed = await _rows(plane, walk.table.owed_scan_query(plane.stamp), limit=page + 1)
        scan = walk.scan = scan_saw_everything(owed, page)
        if scan and not owed:
            walk.cursor = ""
            return True
    rows, more = page_after_cursor(
        await _rows(
            plane,
            walk.table.walk_query(plane.stamp, scan=scan),
            cursor=walk.cursor,
            limit=page + 1,
        ),
        walk.cursor,
        page,
    )
    if rows:
        walk.cursor = str(rows[-1]["uuid"])
        await _process_page(
            plane, walk.table, rows, counts=counts, limiter=limiter, deadline=deadline, batch=batch
        )
    if more:
        return None
    if not (walk.started_at_beginning or walk.wrapped):
        walk.cursor = ""
        walk.wrapped = True
        return None
    walk.cursor = ""
    # Refused and withheld rows stay candidates; one more row than there are
    # of them is enough to prove whether anything else is left.
    settled = set(counts.settled_uuids(walk.table))
    leftover = await _rows(
        plane, walk.table.probe_query(plane.stamp, scan=scan), limit=len(settled) + 1
    )
    return all(row.get("uuid") in settled for row in leftover)


async def _process_page(
    plane: SweepPlane,
    table: SweepTable,
    rows: Sequence[SweepRow],
    *,
    counts: _Counts,
    limiter: _AdaptiveLimiter,
    deadline: float,
    batch: int,
) -> None:
    fresh: list[SweepRow] = []
    for row in rows:
        key = _row_key(table, row)
        if key not in counts.seen:
            counts.seen.add(key)
            counts.checked += 1
        if counts.known_rejection(table, row):
            counts.rejected += 1
        else:
            fresh.append(row)
    batches = [list(fresh[start : start + batch]) for start in range(0, len(fresh), batch)]
    outcomes = await asyncio.gather(
        *(
            _embed_and_write(plane, table, chunk, counts=counts, limiter=limiter, deadline=deadline)
            for chunk in batches
        ),
        return_exceptions=True,
    )
    for chunk, outcome in zip(batches, outcomes, strict=True):
        if isinstance(outcome, asyncio.CancelledError):
            raise outcome
        if isinstance(outcome, BaseException):
            # The store failed: the read before the call, or the write after it.
            counts.failed += len(chunk)
            log.warning(
                "embedding_sweep_write_failed",
                organization_id=plane.organization_id,
                plane=plane.name,
                table=table.name,
                rows=len(chunk),
                error_type=type(outcome).__name__,
            )
            continue
        counts.recovered += outcome.written
        counts.failed += outcome.failed
        counts.skipped += outcome.skipped


@dataclass(frozen=True, slots=True)
class _BatchOutcome:
    written: int = 0
    failed: int = 0
    skipped: int = 0

    def __add__(self, other: _BatchOutcome) -> _BatchOutcome:
        return _BatchOutcome(
            self.written + other.written,
            self.failed + other.failed,
            self.skipped + other.skipped,
        )


async def _embed_and_write(
    plane: SweepPlane,
    table: SweepTable,
    rows: list[SweepRow],
    *,
    counts: _Counts,
    limiter: _AdaptiveLimiter,
    deadline: float,
) -> _BatchOutcome:
    """Embed and store one batch, isolating rows the provider rejects.

    A rejected batch is split in half and each half retried, down to single
    rows, so one text the provider refuses cannot keep the other rows of its
    batch stale forever; a batch that times out is split the same way. Only a
    single row the provider refuses counts as failed. Rows left unattempted
    (budget spent, provider judged down) are skipped and stay pending.
    """
    if counts.provider_failing or counts.store_failing or counts.lease_lost:
        return _BatchOutcome(skipped=len(rows))
    offered = rows
    try:
        rows, vectors, stamp = await _embed_with_backoff(
            plane, table, rows, counts=counts, limiter=limiter, deadline=deadline
        )
    except _DeadlineReachedError:
        return _BatchOutcome(skipped=len(rows))
    except _BudgetExhaustedError:
        counts.backoff_exhausted += 1
        return _BatchOutcome(skipped=len(rows))
    except _SplitRequiredError:
        return await _bisect(plane, table, rows, counts=counts, limiter=limiter, deadline=deadline)
    except (asyncio.CancelledError, _StoreReadError):
        raise
    except Exception as exc:
        # Until a call succeeds nothing says the provider is up, so the first
        # refusals ask before halving a page of rows to find out.
        serves = (len(rows) > 1 and counts.successes > 0) or await _provider_serves(
            plane, table, counts=counts, limiter=limiter, deadline=deadline
        )
        if len(rows) == 1:
            if serves:
                counts.remember_rejection(table, rows[0])
            log.warning(
                "embedding_sweep_row_rejected",
                organization_id=plane.organization_id,
                plane=plane.name,
                table=table.name,
                row=str(rows[0].get("uuid")),
                remembered=serves,
                **provider_error_fields(exc),
            )
            return _BatchOutcome(failed=1)
        if counts.provider_failing:
            return _BatchOutcome(skipped=len(rows))
        return await _bisect(plane, table, rows, counts=counts, limiter=limiter, deadline=deadline)
    sent = {row["uuid"] for row in rows}
    unsent = _BatchOutcome(
        skipped=sum(
            row["uuid"] not in sent and _row_key(table, row) not in counts.withheld
            for row in offered
        )
    )
    if not rows:
        return unsent
    counts.successes += 1
    rows_by_uuid = {
        str(row["uuid"]): {
            **row,
            "embedding": [float(value) for value in vector],
            "embedding_metadata": dict(stamp),
        }
        for row, vector in zip(rows, vectors, strict=True)
    }
    return unsent + await _write_vectors(plane, table, rows_by_uuid, counts=counts)


async def _sendable(
    plane: SweepPlane, table: SweepTable, rows: list[SweepRow], *, counts: _Counts
) -> list[SweepRow]:
    """The rows whose text may still go to the provider, read again before every call.

    A batch can wait out a pass's budget between its read and its call. A row
    edited or removed meanwhile is left to the next read of the table, and a
    row readers are not served is withheld: a correction hides a row without
    clearing its text. A withheld row keeps its stamp, which is how a restored
    one is found again, and counts as settled for this pass.
    """
    lookup, clumps = clumped(table.current_query(), "uuids", [str(row["uuid"]) for row in rows])
    current = {
        str(row["uuid"]): _row_digest(row)
        for row in await _rows(plane, f"RETURN {lookup};", **clumps)
    }
    unchanged = [row for row in rows if current.get(str(row["uuid"])) == _row_digest(row)]
    if not unchanged:
        return unchanged
    retired = await plane.retired(table, unchanged)
    counts.withheld.update(f"{table.name}:{uuid}" for uuid in retired)
    return [row for row in unchanged if str(row["uuid"]) not in retired]


async def _provider_serves(
    plane: SweepPlane,
    table: SweepTable,
    *,
    counts: _Counts,
    limiter: _AdaptiveLimiter,
    deadline: float,
) -> bool:
    """Whether the provider embeds a fresh text right now.

    Asked after it turned down a lone row, and after it turned down a batch
    before serving anything. If it serves this text, the refusal was about the
    text it was sent. If it turns this one down too, nothing was learned about
    the rows and the pass stops. The text is new every time, so a caching
    provider cannot answer it from memory during an outage.
    """
    async with limiter:
        if time.monotonic() >= deadline or counts.lease_lost or counts.provider_failing:
            return False
        probe = {"uuid": "embedding-probe", table.text_column: f"{_PROBE_TEXT} {uuid4().hex}"}
        try:
            await _embed_once(plane, table, [probe])
        except Exception as exc:
            if is_transient_provider_error(exc):
                counts.transient_failures += 1
            else:
                counts.provider_failing = True
            log.warning(
                "embedding_sweep_probe_failed",
                organization_id=plane.organization_id,
                plane=plane.name,
                table=table.name,
                **provider_error_fields(exc),
            )
            return False
    counts.successes += 1
    return True


async def _write_vectors(
    plane: SweepPlane,
    table: SweepTable,
    rows_by_uuid: dict[str, dict[str, Any]],
    *,
    counts: _Counts,
) -> _BatchOutcome:
    """Store computed vectors, halving a refused write to find the row it refuses.

    The vectors are already paid for, so isolating a row the store rejects
    (an older row the current schema no longer accepts) costs writes only.
    """
    if counts.store_failing or counts.lease_lost:
        return _BatchOutcome(skipped=len(rows_by_uuid))
    try:
        written = await _rows(
            plane,
            table.write_query(),
            uuids=list(rows_by_uuid),
            rows_by_uuid=rows_by_uuid,
            lease_key=plane.state_key,
            owner=counts.owner,
        )
    except Exception as exc:
        counts.write_failed(rows=len(rows_by_uuid))
        if len(rows_by_uuid) == 1:
            log.warning(
                "embedding_sweep_write_failed",
                organization_id=plane.organization_id,
                plane=plane.name,
                table=table.name,
                row=next(iter(rows_by_uuid)),
                error_type=type(exc).__name__,
            )
            return _BatchOutcome(failed=1)
        if counts.store_failing:
            return _BatchOutcome(skipped=len(rows_by_uuid))
        keys = list(rows_by_uuid)
        middle = len(keys) // 2
        left = await _write_vectors(
            plane, table, {key: rows_by_uuid[key] for key in keys[:middle]}, counts=counts
        )
        right = await _write_vectors(
            plane, table, {key: rows_by_uuid[key] for key in keys[middle:]}, counts=counts
        )
        return left + right
    if len(written) < len(rows_by_uuid) and not await _lease_held(plane, counts.owner):
        # Rows also drop out when their text moved under the vector; only a
        # lost lease stops the pass.
        counts.lease_lost = True
        log.warning(
            "embedding_sweep_lease_lost",
            organization_id=plane.organization_id,
            plane=plane.name,
            table=table.name,
            unwritten=len(rows_by_uuid) - len(written),
        )
    counts.write_succeeded()
    return _BatchOutcome(written=len(written), skipped=len(rows_by_uuid) - len(written))


async def _lease_held(plane: SweepPlane, owner: str) -> bool:
    rows = await _rows(
        plane,
        "SELECT lease_owner FROM type::record($key) WHERE lease_until > time::now();",
        key=plane.state_key,
    )
    return bool(rows) and rows[0].get("lease_owner") == owner


async def _bisect(
    plane: SweepPlane,
    table: SweepTable,
    rows: list[SweepRow],
    *,
    counts: _Counts,
    limiter: _AdaptiveLimiter,
    deadline: float,
) -> _BatchOutcome:
    middle = len(rows) // 2
    left, right = await asyncio.gather(
        _embed_and_write(
            plane, table, rows[:middle], counts=counts, limiter=limiter, deadline=deadline
        ),
        _embed_and_write(
            plane, table, rows[middle:], counts=counts, limiter=limiter, deadline=deadline
        ),
    )
    return left + right


async def _embed_with_backoff(
    plane: SweepPlane,
    table: SweepTable,
    rows: list[SweepRow],
    *,
    counts: _Counts,
    limiter: _AdaptiveLimiter,
    deadline: float,
) -> tuple[list[SweepRow], list[list[float]], EmbeddingStamp]:
    """One provider call, retried with backoff while the provider signals capacity.

    Returns the rows that were sent, which are fewer than were given when some
    may no longer be (see ``_sendable``), with their vectors.

    No call starts once the pass budget is spent, including a call that waited
    for a concurrency slot and the halves of a split batch, so a pass always
    ends well inside its lease.
    """
    attempt = 0
    while True:
        if time.monotonic() >= deadline or counts.lease_lost:
            raise _DeadlineReachedError
        async with limiter:
            if time.monotonic() >= deadline or counts.lease_lost:
                raise _DeadlineReachedError
            try:
                rows = await _sendable(plane, table, rows, counts=counts)
            except Exception as exc:
                raise _StoreReadError(type(exc).__name__) from exc
            if not rows:
                return [], [], plane.stamp
            try:
                vectors, stamp = await _embed_once(plane, table, rows)
            except TimeoutError as exc:
                limiter.throttled()
                counts.transient_failures += 1
                if len(rows) > 1:
                    raise _SplitRequiredError from exc
                log.info(
                    "embedding_sweep_throttled",
                    organization_id=plane.organization_id,
                    plane=plane.name,
                    table=table.name,
                    concurrency=limiter.limit,
                    error_type=type(exc).__name__,
                )
            except Exception as exc:
                if not is_transient_provider_error(exc):
                    raise
                limiter.throttled()
                counts.transient_failures += 1
                log.info(
                    "embedding_sweep_throttled",
                    organization_id=plane.organization_id,
                    plane=plane.name,
                    table=table.name,
                    concurrency=limiter.limit,
                    error_type=type(exc).__name__,
                )
            else:
                await limiter.succeeded()
                break
        attempt += 1
        delay = min(_BACKOFF_CAP_SECONDS, _BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))
        delay *= 0.5 + random.random()
        if time.monotonic() + delay >= deadline:
            raise _BudgetExhaustedError
        await asyncio.sleep(delay)
    return rows, vectors, stamp


async def _embed_once(
    plane: SweepPlane, table: SweepTable, rows: Sequence[SweepRow]
) -> tuple[list[list[float]], EmbeddingStamp]:
    """One provider call, refused here when its vectors cannot be stored."""
    vectors, stamp = await asyncio.wait_for(
        plane.embed(table, rows), timeout=_EMBED_CALL_TIMEOUT_SECONDS
    )
    if len(vectors) != len(rows):
        raise ValueError(f"embedding provider returned {len(vectors)} vectors for {len(rows)} rows")
    if stamp.get("dimensions") != table.dimensions or any(
        len(vector) != table.dimensions for vector in vectors
    ):
        raise ValueError(
            f"embedding provider vectors do not fit the {table.dimensions}-dimension field"
        )
    return vectors, stamp


async def _stamp_legacy_rows(
    plane: SweepPlane,
    legacy: EmbeddingStamp,
    *,
    counts: _Counts,
    owner: str,
    budget: float,
    slots: int,
) -> bool:
    """Stamp every unstamped vector with the plane's persisted legacy verdict.

    Metadata-only writes that cost no provider call, so they are not held to
    the pass budget: a plane adopts all of its vectors in the pass that first
    sees the verdict, and until then its vector lanes count unstamped vectors
    as the adopted model (see ``embedding_lane_readiness``). The server
    re-validates every field of a row it updates, which keeps one statement
    near 600 rows a second on the entity table, so disjoint batches run
    ``slots`` at a time, the concurrency the sweep already uses against the
    store. The lease is renewed after every statement, not every round: an
    embedded engine serves one connection, so a round's statements queue
    and a round can outlast the lease. A pass that lost it stops. Returns
    False only then.
    """
    limit = _ADOPT_BATCH_ROWS * slots
    in_flight = asyncio.Semaphore(slots)
    # A re-embed verdict also takes back what a reopened provisional adoption
    # stamped. This runs under the plane's lease, so no pass that read the
    # adoption before the reopen can stamp more of those rows meanwhile.
    reopened = legacy.get("provider") == UNVERIFIED_EMBEDDING_PROVIDER

    async def adopt(table: SweepTable, uuids: Sequence[str]) -> list[dict[str, Any]]:
        async with in_flight:
            if counts.lease_lost:
                return []
            stamped = await _rows(
                plane,
                table.adopt_query(reopened=reopened),
                legacy=legacy,
                uuids=list(uuids),
                lease_key=plane.state_key,
                owner=owner,
            )
            if not await _renew_lease(plane, owner=owner, budget=budget):
                counts.lease_lost = True
            return stamped

    async def stamp(table: SweepTable, uuids: Sequence[str]) -> None:
        stamped = await asyncio.gather(
            *(
                adopt(table, uuids[start : start + _ADOPT_BATCH_ROWS])
                for start in range(0, len(uuids), _ADOPT_BATCH_ROWS)
            )
        )
        if legacy.get("provider") != UNVERIFIED_EMBEDDING_PROVIDER:
            counts.adopted += sum(len(rows) for rows in stamped)

    for table in plane.tables:
        # One scan that decodes only legacy rows, for up to a round of them.
        # A plane stamped long ago has none, and this read is all its verdict
        # costs each pass; walking the uuid index for them decoded every row
        # of the table to say so.
        scanned = await _rows(plane, table.legacy_scan_query(reopened=reopened), limit=limit + 1)
        if scan_saw_everything(scanned, limit):
            found = sorted(str(row["uuid"]) for row in scanned if row.get("uuid"))
            if found:
                await stamp(table, found)
                if counts.lease_lost:
                    return False
            continue
        # More than a round, or a table organizations share: page through
        # them in uuid order, where a page costs the rows it returns.
        cursor = ""
        while True:
            rows, more = page_after_cursor(
                await _rows(
                    plane,
                    table.legacy_page_query(reopened=reopened),
                    cursor=cursor,
                    limit=limit + 1,
                ),
                cursor,
                limit,
            )
            uuids = [str(row["uuid"]) for row in rows]
            if not uuids:
                break
            await stamp(table, uuids)
            if counts.lease_lost:
                return False
            if not more:
                break
            cursor = uuids[-1]
    return True


async def _renew_lease(plane: SweepPlane, *, owner: str, budget: float) -> bool:
    rows = await _rows(
        plane,
        "UPDATE type::record($key) SET lease_until = time::now() + <duration>$lease, "
        "updated_at = time::now() WHERE lease_owner = $owner AND lease_until > time::now() "
        "RETURN lease_owner;",
        key=plane.state_key,
        owner=owner,
        lease=f"{int(budget + _LEASE_MARGIN_SECONDS)}s",
    )
    return any(row.get("lease_owner") == owner for row in rows)


async def _pending(plane: SweepPlane, counts: _Counts) -> int:
    """Rows still owed a vector, not counting rows refused by the provider or withheld from it."""
    total = 0
    for table in plane.tables:
        rows = await _rows(
            plane, table.pending_query(plane.stamp), settled=counts.settled_uuids(table)
        )
        total += int(rows[0].get("count") or 0) if rows else 0
    return total


async def _in_model(plane: SweepPlane) -> int:
    """Vectors already in the configured model's space, for the vector lanes' readiness."""
    total = 0
    for table in plane.tables:
        rows = await _rows(plane, table.in_model_count_query())
        count = rows[0].get("count") if rows else None
        total += count if isinstance(count, int) else 0
    return total


async def _provisional_rows(plane: SweepPlane) -> int:
    """Rows a provisional adoption stamped that no pass has replaced yet."""
    total = 0
    for table in plane.tables:
        rows = await _rows(
            plane,
            f"SELECT count() AS count FROM {table.name} "
            f"WHERE {table.scope_field} = $scope "
            f"AND {table.metadata_path}.{PROVISIONAL_ADOPTION_KEY} = true GROUP ALL;",
        )
        count = rows[0].get("count") if rows else None
        total += count if isinstance(count, int) else 0
    return total


async def _forget_settled_rejections(plane: SweepPlane, counts: _Counts) -> None:
    """Drop remembered refusals whose rows were deleted, edited away or embedded."""
    for table in plane.tables:
        remembered = counts.remembered_uuids(table)
        if not remembered:
            continue
        rows = await _rows(plane, table.remembered_query(plane.stamp), remembered=remembered)
        counts.keep_rejections(table, {str(row.get("uuid")) for row in rows})


def plane_current(state: Mapping[str, Any], stamp: EmbeddingStamp, interval: float) -> bool:
    """Whether a plane state row (read with ``STATE_PROJECTION``) needs no walk right now.

    A plane is current when a full pass finished for exactly this stamp less
    than ``interval`` seconds ago. A reopen clears ``complete_metadata``, so
    rows handed over by an import or a rebuild never hide behind this.
    """
    if interval <= 0 or not same_vector_identity(state.get("complete_metadata"), stamp):
        return False
    completed = state.get("complete_age_seconds")
    return isinstance(completed, int | float) and completed < interval


_plane_current = plane_current


def _cursor_map(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    return {str(key): str(item) for key, item in value.items() if isinstance(item, str)}


async def _rows(plane: SweepPlane, query: str, **params: object) -> list[dict[str, Any]]:
    return normalize_records(
        await plane.execute(
            query,
            scope=plane.organization_id,
            stamp=plane.stamp,
            unverified=UNVERIFIED_EMBEDDING_PROVIDER,
            **params,
        )
    )


# A plane state row with the ages ``plane_current`` and the deferral wait read.
STATE_PROJECTION = (
    "*, IF complete_at = NONE THEN NONE "
    "ELSE duration::secs(time::now() - complete_at) END AS complete_age_seconds, "
    "IF legacy_deferred_at = NONE THEN NONE "
    "ELSE duration::secs(time::now() - legacy_deferred_at) END AS deferred_age_seconds"
)
_STATE_PROJECTION = STATE_PROJECTION


async def _ensure_state(plane: SweepPlane) -> dict[str, Any]:
    state = await _read_state(plane)
    if state:
        return state
    await plane.execute(
        "UPSERT type::record($key) SET organization_id = $organization_id, "
        "plane = $plane, updated_at = time::now() RETURN NONE;",
        key=plane.state_key,
        organization_id=plane.organization_id,
        plane=plane.name,
    )
    return await _read_state(plane)


async def _record_skip(plane: SweepPlane, skipped: EmbeddingSweepResult) -> None:
    """Leave a receipt for a pass refused before it could start, for status surfaces."""
    await _ensure_state(plane)
    await plane.execute(
        "UPDATE type::record($key) SET active_metadata = $stamp, last_run = $receipt, "
        "updated_at = time::now() RETURN NONE;",
        key=plane.state_key,
        stamp=plane.stamp,
        receipt={**skipped.receipt(), "finished_at": datetime.now(UTC)},
    )


async def _read_state(plane: SweepPlane) -> dict[str, Any]:
    rows = normalize_records(
        await plane.execute(
            f"SELECT {_STATE_PROJECTION} FROM type::record($key);",
            key=plane.state_key,
        )
    )
    return rows[0] if rows else {}


async def _acquire_lease(plane: SweepPlane, *, owner: str, budget: float) -> bool:
    lease = f"{int(budget + _LEASE_MARGIN_SECONDS)}s"
    rows = normalize_records(
        await plane.execute(
            "UPDATE type::record($key) SET lease_owner = $owner, "
            "lease_until = time::now() + <duration>$lease, "
            "active_metadata = $stamp, updated_at = time::now() "
            "WHERE lease_until = NONE OR lease_until < time::now() RETURN uuid, lease_owner;",
            key=plane.state_key,
            owner=owner,
            lease=lease,
            stamp=plane.stamp,
        )
    )
    if not any(row.get("lease_owner") == owner for row in rows):
        return False
    # Read the lease back before trusting the grant: an engine that let two
    # conditional updates both succeed (SurrealDB's memory storage does, under
    # contention) leaves only the last writer as the owner.
    held = await _rows(
        plane,
        "SELECT lease_owner FROM type::record($key) WHERE lease_until > time::now();",
        key=plane.state_key,
    )
    return bool(held) and held[0].get("lease_owner") == owner


async def _save_cursors(
    plane: SweepPlane, *, owner: str, cursors: Mapping[str, str], budget: float
) -> None:
    # Saving progress also renews the lease, so a pass still working is never
    # mistaken for a dead one by the next tick.
    await plane.execute(
        "UPDATE type::record($key) SET cursors = $cursors, "
        "lease_until = time::now() + <duration>$lease, updated_at = time::now() "
        "WHERE lease_owner = $owner RETURN NONE;",
        key=plane.state_key,
        owner=owner,
        cursors=dict(cursors),
        lease=f"{int(budget + _LEASE_MARGIN_SECONDS)}s",
    )


# A full pass for another model than the one legacy vectors were adopted as,
# with none of a provisional adoption's rows left holding their original
# vector: a row the provider refused keeps its marker, and a remembered
# refusal is no proof the row was replaced.
_REPLACED_ADOPTION = (
    "$complete != NONE AND (generation ?? 0) = $generation AND legacy_metadata != NONE "
    "AND $provisional_rows = 0 AND ("
    + " OR ".join(f"legacy_metadata.{field} != $complete.{field}" for field in VECTOR_SPACE_FIELDS)
    + ")"
)


async def _release(
    plane: SweepPlane,
    *,
    owner: str,
    cursors: Mapping[str, str],
    receipt: Mapping[str, Any] | None,
    complete: EmbeddingStamp | None,
    generation: int,
    rejections: Mapping[str, str],
    provisional_rows: int = 0,
) -> None:
    try:
        await plane.execute(
            # A reopen during this pass forgot the plane's refusals on purpose;
            # the generation it moved keeps this pass from writing them back.
            "UPDATE type::record($key) SET cursors = $cursors, "
            "rejections = IF (generation ?? 0) = $generation THEN $rejections "
            "ELSE rejections END, "
            "last_run = IF $receipt = NONE THEN last_run ELSE $receipt END, "
            "complete_metadata = IF $complete != NONE AND (generation ?? 0) = $generation "
            "THEN $complete ELSE complete_metadata END, "
            "complete_at = IF $complete != NONE AND (generation ?? 0) = $generation "
            "THEN time::now() ELSE complete_at END, "
            # Once every vector the adoption stamped was replaced, its warning,
            # notice and provisional flag describe nothing stored.
            f"legacy_warning = IF {_REPLACED_ADOPTION} THEN NONE ELSE legacy_warning END, "
            f"legacy_notice = IF {_REPLACED_ADOPTION} THEN NONE ELSE legacy_notice END, "
            f"legacy_provisional = IF {_REPLACED_ADOPTION} THEN NONE ELSE legacy_provisional END, "
            "lease_owner = NONE, lease_until = NONE, updated_at = time::now() "
            "WHERE lease_owner = $owner RETURN NONE;",
            key=plane.state_key,
            owner=owner,
            cursors=dict(cursors),
            receipt=(
                {**dict(receipt), "finished_at": datetime.now(UTC)} if receipt is not None else None
            ),
            complete=complete,
            generation=generation,
            rejections={"stamp": _stamp_digest(plane.stamp), "rows": dict(rejections)},
            provisional_rows=provisional_rows,
        )
    except Exception as exc:
        # The lease expires on its own; a lost release only delays the next pass.
        log.warning(
            "embedding_sweep_release_failed",
            organization_id=plane.organization_id,
            plane=plane.name,
            error_type=type(exc).__name__,
        )


async def _uuid_pages(
    execute: SweepExecute, query: str, *, page_size: int, **params: object
) -> AsyncGenerator[list[str]]:
    """The uuids an ``uuid >= $cursor`` page query finds, a page at a time."""
    cursor = ""
    while True:
        page, more = page_after_cursor(
            normalize_records(await execute(query, cursor=cursor, limit=page_size + 1, **params)),
            cursor,
            page_size,
        )
        uuids = [str(row["uuid"]) for row in page]
        if uuids:
            yield uuids
        if not more or not uuids:
            return
        cursor = uuids[-1]


@dataclass(frozen=True, slots=True)
class OwedVectors:
    """Rows an operator asks the sweep to make a vector for."""

    # Readers are served these, so the next passes embed them.
    owed: int = 0
    # Readers are not served these, so they get none for as long as that holds.
    withheld: int = 0


async def _owed_vectors(
    tables: Sequence[SweepTable],
    *,
    execute: SweepExecute,
    page_query: Callable[[SweepTable], str],
    claim_query: Callable[[SweepTable], str] | None,
    retired: RetiredRows,
    page_size: int,
    **params: object,
) -> OwedVectors:
    """Count the rows a page query finds, or those of them the claim still takes.

    A withheld row is claimed too: the sweep keeps its text here, and the
    stamp is how a restored one is found again.
    """
    marker = unverified_embedding_metadata(UNVERIFIED_ORIGIN_OPERATOR)
    owed = withheld = 0
    for table in tables:
        async for uuids in _uuid_pages(execute, page_query(table), page_size=page_size, **params):
            found = set(uuids)
            if claim_query is not None:
                claimed = await execute(claim_query(table), marker=marker, uuids=uuids, **params)
                found = {str(row["uuid"]) for row in normalize_records(claimed)}
            if found:
                hidden = await retired(table, [{"uuid": uuid} for uuid in found])
                owed += len(found - hidden)
                withheld += len(found & hidden)
    return OwedVectors(owed=owed, withheld=withheld)


async def mark_plane_for_reembed(
    *,
    plane: str,
    organization_id: str,
    execute: SweepExecute,
    tables: Sequence[SweepTable],
    retired: RetiredRows,
    page_size: int = 1000,
) -> OwedVectors:
    """Stamp every vector in a plane as unverified so the sweep replaces it.

    The operator escape hatch for vectors the plane's verdict trusted but the
    operator knows came from another model, and for rows that lost their
    vector and stamp together. Metadata-only writes, paged, and
    idempotent: already-unverified rows are skipped. Returns rows marked.
    """
    marked = await _owed_vectors(
        tables,
        execute=execute,
        page_query=SweepTable.unverify_page_query,
        claim_query=SweepTable.unverify_query,
        retired=retired,
        page_size=page_size,
        scope=organization_id,
        unverified=UNVERIFIED_EMBEDDING_PROVIDER,
    )
    # The operator has now vouched for nothing in this plane being trusted
    # blindly, so an adoption warning no longer applies.
    await execute(
        REOPEN_EMBEDDING_STATES.replace(
            "updated_at = time::now()",
            "legacy_warning = NONE, legacy_notice = NONE, legacy_provisional = NONE, "
            "updated_at = time::now()",
        ).replace(
            "WHERE $organizations CONTAINS organization_id",
            "WHERE $organizations CONTAINS organization_id AND plane = $plane",
        ),
        organizations=[organization_id],
        plane=plane,
    )
    return marked


async def count_plane_reembed(
    *,
    organization_id: str,
    execute: SweepExecute,
    tables: Sequence[SweepTable],
    retired: RetiredRows,
    page_size: int = 1000,
) -> OwedVectors:
    """How many rows ``mark_plane_for_reembed`` would send through the sweep."""
    return await _owed_vectors(
        tables,
        execute=execute,
        page_query=SweepTable.reembed_page_query,
        claim_query=None,
        retired=retired,
        page_size=page_size,
        scope=organization_id,
    )


async def repair_missing_vectors(
    *,
    plane: str,
    organization_id: str,
    execute: SweepExecute,
    tables: Sequence[SweepTable],
    retired: RetiredRows,
    dry_run: bool = False,
    page_size: int = 1000,
) -> OwedVectors:
    """Hand the sweep the rows it cannot see, and touch no row that has a vector."""
    found = await _owed_vectors(
        tables,
        execute=execute,
        page_query=SweepTable.missing_page_query,
        claim_query=None if dry_run else SweepTable.claim_missing_query,
        retired=retired,
        page_size=page_size,
        scope=organization_id,
    )
    if not dry_run:
        # The next pass has to walk a plane that finished a moment ago, and a
        # pass already running may not call it finished. Also when no row was
        # found: an earlier run may have stopped between marking its last row
        # and this. ``complete_metadata`` stays: every stored vector is still
        # the model's, and without it the vector lanes read the plane as one
        # that has only begun to switch models and stand aside.
        await execute(
            "UPDATE type::record($key) SET complete_at = NONE, "
            "generation = (generation ?? 0) + 1, updated_at = time::now() RETURN NONE;",
            key=embedding_state_key(organization_id, plane),
        )
    return found


async def read_embedding_sweep_state(
    plane: str, organization_id: str, execute: SweepExecute
) -> dict[str, Any]:
    """Return a plane's persisted state for status surfaces, or an empty dict."""
    rows = normalize_records(
        await execute(
            f"SELECT {_STATE_PROJECTION} FROM type::record($key);",
            key=embedding_state_key(organization_id, plane),
        )
    )
    return rows[0] if rows else {}


__all__ = [
    "LEGACY_NOTICE_ADOPTED_ON_DEPLOYMENT_EVIDENCE",
    "LEGACY_WARNING_ADOPTED_ON_INCOMPLETE_EVIDENCE",
    "LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE",
    "PROVISIONAL_ADOPTION_KEY",
    "STATE_PROJECTION",
    "SWEEP_BUSY",
    "SWEEP_COMPLETED",
    "SWEEP_CURRENT",
    "SWEEP_LEASE_LOST",
    "SWEEP_PARTIAL",
    "SWEEP_PROVIDER_FAILING",
    "SWEEP_SKIPPED_DIMENSION_MISMATCH",
    "SWEEP_SKIPPED_NO_PROVIDER",
    "SWEEP_SKIPPED_SCHEMA_PENDING",
    "SWEEP_STORE_FAILING",
    "EmbedRows",
    "EmbeddingSchemaPendingError",
    "EmbeddingSweepResult",
    "LegacyEvidence",
    "LegacyVectorBasis",
    "LegacyVectorDecision",
    "OwedVectors",
    "RetiredRows",
    "SweepPlane",
    "SweepTable",
    "configured_legacy_vector_policy",
    "count_plane_reembed",
    "decide_legacy_vectors",
    "embedding_state_key",
    "ensure_legacy_decision",
    "mark_plane_for_reembed",
    "page_after_cursor",
    "plane_current",
    "read_embedding_sweep_state",
    "repair_missing_vectors",
    "run_embedding_sweep",
    "scan_projection",
    "scan_saw_everything",
]
