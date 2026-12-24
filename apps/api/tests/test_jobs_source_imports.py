from __future__ import annotations

import json
import mailbox
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest

from sibyl.auth.api_key_common import ApiKeyAuth, api_key_memory_scope_key
from sibyl.jobs import source_imports
from sibyl.jobs.raw_changefeed import (
    poll_all_raw_capture_changefeeds,
    poll_raw_capture_changefeed,
)
from sibyl.jobs.raw_promotion import promote_raw_captures
from sibyl.jobs.worker import WorkerSettings
from sibyl.persistence.auth_common import SuspendedPrincipalError
from sibyl.persistence.surreal.source_import_runs import (
    SourceImportRevisionConflictError,
    SurrealSourceImportRunRepository,
)
from sibyl.services import operational_authority
from sibyl_core.auth import AuthContext, OrganizationRole, ProjectRole
from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.backends.surreal.records import SurrealQueryError
from sibyl_core.models.sources import SourceRecord
from sibyl_core.services.mailbox_adapter import IMAP_ADAPTER_NAME
from sibyl_core.services.source_adapters import (
    SourceRawMemoryWrite,
    SourceRecordImportDecision,
    clear_source_adapters,
)
from sibyl_core.services.surreal_content import MemoryScope, RawMemory
from tests.harness.auth import (
    DEFAULT_BOT_ID,
    DEFAULT_ORG_ID,
    DEFAULT_USER_ID,
    stub_auth_context,
    stub_bot_context,
)


@pytest.fixture(autouse=True)
def _clear_registry() -> Iterator[None]:
    clear_source_adapters()
    source_imports.clear_source_import_runs()
    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_dedupe_key",
            AsyncMock(return_value=None),
        ),
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
    ):
        yield
    clear_source_adapters()
    source_imports.clear_source_import_runs()


@pytest.fixture(autouse=True)
def _importer_still_holds_admission() -> Iterator[None]:
    """Every batch re-resolves its importer; by default nothing has changed.

    Most tests here use placeholder ids no real resolver accepts, so the
    current authority is a member who still holds everything the admission
    did. Tests about the lookup itself run the real one via _live_authority.
    """

    async def current_member(*, organization_id: str, actor_id: str, **_: object):
        return SimpleNamespace(
            user_id=actor_id,
            organization_id=organization_id,
            org_role=OrganizationRole.MEMBER,
            user=SimpleNamespace(is_admin=True),
            accessible_teams=frozenset(),
            accessible_delegations=frozenset(),
        )

    with (
        patch("sibyl.jobs.source_imports.current_writer_context", current_member),
        patch(
            "sibyl.jobs.source_imports.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-1"}),
        ),
    ):
        yield


def _policy_context(
    *,
    organization_id: str = "org-1",
    actor_user_id: str = "user-1",
    memory_space: str = "private",
    scope_key: str | None = None,
    is_global_admin: bool = False,
) -> dict[str, object]:
    return {
        "actor_user_id": actor_user_id,
        "organization_id": organization_id,
        "organization_role": "member",
        "is_global_admin": is_global_admin,
        "accessible_projects": [scope_key] if memory_space == "project" and scope_key else [],
        "accessible_delegations": [],
        "memory_space": memory_space,
        "scope_key": scope_key,
        "source_surface": "source_import",
    }


def _raw_memory_from_kwargs(kwargs: dict[str, object], *, raw_id: str) -> RawMemory:
    return RawMemory(
        id=raw_id,
        organization_id=str(kwargs["organization_id"]),
        source_id=str(kwargs["source_id"]),
        principal_id=str(kwargs["principal_id"]),
        memory_scope=kwargs["memory_scope"],
        scope_key=kwargs["scope_key"],
        title=str(kwargs["title"]),
        raw_content=str(kwargs["raw_content"]),
        tags=list(kwargs["tags"]),
        metadata=dict(kwargs["metadata"]),
        provenance=dict(kwargs["provenance"]),
        capture_surface=str(kwargs["capture_surface"]),
        entity_type=str(kwargs["entity_type"]),
        captured_at=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
        created_at=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
    )


def _write_mbox(
    path: Path,
    *,
    body: str = "the job path imports raw mailbox records",
) -> Path:
    message = EmailMessage()
    message["Message-ID"] = "<job-msg@example.com>"
    message["Subject"] = "Job import"
    message["Date"] = "Thu, 14 May 2026 12:34:00 -0700"
    message["From"] = "Bliss <bliss@example.com>"
    message["To"] = "Nova <nova@example.com>"
    message.set_content(body)
    message.add_attachment(
        b"job attachment",
        maintype="text",
        subtype="plain",
        filename="job.txt",
    )

    box = mailbox.mbox(path)
    try:
        box.add(message)
        box.flush()
    finally:
        box.close()
    return path


def _write_resume_mbox(path: Path) -> Path:
    first = EmailMessage()
    first["Message-ID"] = "<first@example.com>"
    first["Subject"] = "First"
    first.set_content("first body")
    second = EmailMessage()
    second["Message-ID"] = "<second@example.com>"
    second["Subject"] = "Second"
    second.set_content("second body")
    box = mailbox.mbox(path)
    try:
        box.add(first)
        box.add(second)
        box.flush()
    finally:
        box.close()
    return path


@pytest.mark.asyncio
async def test_import_source_archive_imports_mbox_with_private_scope(tmp_path: Path) -> None:
    mbox_path = _write_mbox(tmp_path / "job.mbox")
    writes: list[dict[str, object]] = []

    async def fake_remember(**kwargs: object) -> RawMemory:
        writes.append(dict(kwargs))
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=f"raw-{len(writes)}")

    with patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path):
        result = await source_imports.import_source_archive(
            {},
            str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            remember=fake_remember,
        )

    assert result["adapter_name"] == "mbox"
    assert result["imported_count"] == 1
    assert result["skipped_count"] == 0
    assert result["dedupe_count"] == 0
    assert result["attachment_count"] == 1
    assert result["extraction_pending_count"] == 1
    assert result["checkpoint"]["done"] is True
    assert result["policy"]["target_memory_scope"] == "private"
    assert result["policy"]["requires_promotion_preview"] is False
    assert writes[0]["memory_scope"] is MemoryScope.PRIVATE
    assert result["raw_memory_ids"] == ["raw-1"]
    assert str(writes[0]["source_id"]).startswith("source-record:")
    source_metadata = writes[0]["metadata"]["source_record_metadata"]
    assert source_metadata["message_id"] == "job-msg@example.com"
    assert source_metadata["from"] == ["bliss@example.com"]
    assert writes[0]["metadata"]["attachment_count"] == 1


@pytest.mark.asyncio
async def test_import_source_archive_surfaces_sensitive_policy(tmp_path: Path) -> None:
    mbox_path = _write_mbox(
        tmp_path / "sensitive-job.mbox",
        body="Rotate AWS key AKIAIOSFODNN7EXAMPLE before importing this archive",
    )
    writes: list[dict[str, object]] = []

    async def fake_remember(**kwargs: object) -> RawMemory:
        writes.append(dict(kwargs))
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=f"raw-{len(writes)}")

    with patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path):
        result = await source_imports.import_source_archive(
            {},
            str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            remember=fake_remember,
        )

    assert result["policy"]["privacy_class"] == "sensitive"
    assert result["sensitivity"]["contains_secret"] is True
    assert result["sensitivity"]["sensitivity_flags"] == ["api_key"]
    assert writes[0]["metadata"]["privacy_class"] == "sensitive"


@pytest.mark.asyncio
async def test_import_source_archive_resumes_from_checkpoint(tmp_path: Path) -> None:
    _write_resume_mbox(tmp_path / "resume.mbox")

    async def fake_remember(**kwargs: object) -> RawMemory:
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=str(kwargs["source_id"]))

    with patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path):
        first_result = await source_imports.import_source_archive(
            {},
            str(tmp_path / "resume.mbox"),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
            remember=fake_remember,
        )
        second_result = await source_imports.import_source_archive(
            {},
            str(tmp_path / "resume.mbox"),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            checkpoint=first_result["checkpoint"],
            batch_size=1,
            remember=fake_remember,
        )

    assert first_result["checkpoint"]["cursor"] == "1"
    assert first_result["checkpoint"]["done"] is False
    assert second_result["checkpoint"]["cursor"] is None
    assert second_result["checkpoint"]["done"] is True
    assert first_result["dedupe_keys"] != second_result["dedupe_keys"]


def _source_record(source_id: str = "msg-1") -> SourceRecord:
    return SourceRecord(
        adapter_record_id=source_id,
        source_id=source_id,
        source_type="mbox",
        content_hash=f"hash-{source_id}",
        dedupe_key=f"dedupe-{source_id}",
    )


def _raw_memory_write(
    *,
    source_id: str = "msg-1",
    principal_id: str = "user-1",
    memory_scope: MemoryScope = MemoryScope.PRIVATE,
    scope_key: str | None = None,
) -> SourceRawMemoryWrite:
    return SourceRawMemoryWrite(
        organization_id="org-1",
        principal_id=principal_id,
        source_id=source_id,
        raw_content="body",
        title="subject",
        memory_scope=memory_scope,
        scope_key=scope_key,
        tags=[],
        metadata={},
        provenance={},
    )


def _source_import_result_payload(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "adapter_name": "mbox",
        "adapter_version": "1.0",
        "source_identity": "mailbox",
        "source_uri": "memory://mailbox",
        "source_version": "v1",
        "imported_count": 1,
        "skipped_count": 0,
        "dedupe_count": 0,
        "superseded_count": 0,
        "attachment_count": 0,
        "extraction_pending_count": 0,
        "raw_memory_ids": ["raw-new"],
        "source_ids": ["msg-1"],
        "dedupe_keys": ["dedupe-msg-1"],
        "duplicate_dedupe_keys": [],
        "skipped_records": [],
        "checkpoint": {"source_version": "v1", "done": True},
        "policy": {
            "privacy_class": "personal",
            "target_memory_scope": "private",
            "target_scope_key": None,
            "requires_promotion_preview": False,
            "reasons": ["privacy_default_scope"],
            "write_reason": "same_scope_write_allowed",
        },
        "sensitivity": {
            "contains_pii": False,
            "contains_secret": False,
            "contains_sensitive": False,
            "sensitivity_flags": [],
        },
    }
    values.update(overrides)
    return values


def _source_import_run(**overrides: object) -> source_imports.SourceImportRun:
    run = source_imports.SourceImportRun(
        import_id="source_import:test",
        organization_id="org-1",
        principal_id="user-1",
        source_uri="/imports/source.mbox",
        adapter_name="mbox",
        options={},
        policy_context=_policy_context(),
        batch_size=100,
        promotion_preview_approved=False,
    )
    for field_name, value in overrides.items():
        setattr(run, field_name, value)
    return run


@pytest.mark.asyncio
async def test_source_import_repository_rejects_stale_revision() -> None:
    client = SimpleNamespace(execute_query=AsyncMock(return_value=[]))
    repository = SurrealSourceImportRunRepository(client)

    with pytest.raises(SourceImportRevisionConflictError, match="revision 4 is stale"):
        await repository.save(
            {
                "uuid": "source_import:test",
                "organization_id": "org-1",
                "revision": 5,
            },
            expected_revision=4,
        )

    query, params = client.execute_query.await_args.args[0], client.execute_query.await_args.kwargs
    assert "revision = $expected_revision" in query
    assert params["expected_revision"] == 4


@pytest.mark.asyncio
async def test_source_import_repository_propagates_checked_write_error() -> None:
    client = SimpleNamespace(
        execute_query=AsyncMock(
            return_value={"status": "ERR", "detail": "durable write unavailable"}
        )
    )
    repository = SurrealSourceImportRunRepository(client)

    with pytest.raises(SurrealQueryError, match="durable write unavailable"):
        await repository.save(
            {
                "uuid": "source_import:test",
                "organization_id": "org-1",
                "revision": 0,
            },
            expected_revision=None,
        )


@pytest.mark.asyncio
async def test_source_import_run_round_trips_through_bootstrapped_embedded_schema(
    tmp_path: Path,
) -> None:
    client = SurrealContentClient(url="memory://")
    repository = SurrealSourceImportRunRepository(client)
    mbox_path = _write_resume_mbox(tmp_path / "durable-resume.mbox")
    writes: list[dict[str, object]] = []

    async def load_record(
        import_id: str,
        *,
        organization_id: str,
    ) -> dict[str, object] | None:
        return await repository.load(import_id, organization_id=organization_id)

    async def save_record(
        record: dict[str, object],
        *,
        expected_revision: int | None,
    ) -> dict[str, object]:
        return await repository.save(record, expected_revision=expected_revision)

    async def fake_remember(**kwargs: object) -> RawMemory:
        writes.append(dict(kwargs))
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=f"raw-{len(writes)}")

    try:
        await bootstrap_content_schema(client, reset=True)
        table_info = await client.execute_query("INFO FOR TABLE source_imports;")
        database_info = await client.execute_query("INFO FOR DB;")
        assert isinstance(database_info, dict)
        assert "SCHEMAFULL" in str(database_info["tables"]["source_imports"])
        assert "revision" in str(table_info)
        assert "TYPE int" in str(table_info)

        with (
            patch("sibyl.jobs.source_imports.load_source_import_run_record", load_record),
            patch("sibyl.jobs.source_imports.save_source_import_run_record", save_record),
            patch("sibyl.jobs.source_imports._safe_broadcast_source_import", AsyncMock()),
            patch("sibyl.jobs.source_imports._enqueue_raw_promotion_after_import", AsyncMock()),
            patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
        ):
            created = await source_imports.start_source_import(
                source_uri=str(mbox_path),
                organization_id="org-durable",
                principal_id="user-durable",
                policy_context=_policy_context(
                    organization_id="org-durable",
                    actor_user_id="user-durable",
                ),
                batch_size=1,
            )
            created_record = await repository.load(
                str(created["import_id"]),
                organization_id="org-durable",
            )
            assert created_record is not None
            assert created_record["revision"] == 0

            paused = await source_imports.resume_source_import(
                str(created["import_id"]),
                organization_id="org-durable",
                principal_id="user-durable",
                policy_context=_policy_context(
                    organization_id="org-durable",
                    actor_user_id="user-durable",
                ),
                batch_size=1,
                remember=fake_remember,
            )
            assert paused["status"] == source_imports.SourceImportStatus.PAUSED.value
            assert paused["checkpoint"] is not None
            assert paused["checkpoint"]["done"] is False

            stale_record = dict(created_record)
            stale_record["revision"] = 1
            stale_record["status"] = source_imports.SourceImportStatus.CANCELED.value
            with pytest.raises(SourceImportRevisionConflictError):
                await repository.save(stale_record, expected_revision=0)

            source_imports.clear_source_import_runs()
            reloaded = await source_imports.get_source_import_status(
                str(created["import_id"]),
                organization_id="org-durable",
                principal_id="user-durable",
            )
            persisted = await repository.load(
                str(created["import_id"]),
                organization_id="org-durable",
            )
            assert reloaded["status"] == source_imports.SourceImportStatus.PAUSED.value
            assert reloaded["checkpoint"] == paused["checkpoint"]
            assert persisted is not None
            assert persisted["revision"] == 2
            assert persisted["checkpoint"] == paused["checkpoint"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_source_import_persistence_precedes_cache_and_broadcast() -> None:
    run = _source_import_run()
    broadcast = AsyncMock()
    with (
        patch(
            "sibyl.jobs.source_imports.save_source_import_run_record",
            AsyncMock(side_effect=RuntimeError("durable write unavailable")),
        ),
        patch("sibyl.jobs.source_imports._safe_broadcast_source_import", broadcast),
        pytest.raises(RuntimeError, match="durable write unavailable"),
    ):
        await source_imports._persist_run(run, expected_revision=None)

    assert source_imports._SOURCE_IMPORT_RUNS == {}
    broadcast.assert_not_awaited()


@pytest.mark.asyncio
async def test_source_import_load_failure_propagates_without_cache_fallback() -> None:
    source_imports._SOURCE_IMPORT_RUNS["source_import:test"] = _source_import_run()
    with (
        patch(
            "sibyl.jobs.source_imports.load_source_import_run_record",
            AsyncMock(side_effect=RuntimeError("durable read unavailable")),
        ),
        pytest.raises(RuntimeError, match="durable read unavailable"),
    ):
        await source_imports._get_run(
            "source_import:test",
            organization_id="org-1",
        )

    assert source_imports._SOURCE_IMPORT_RUNS["source_import:test"].revision == 0


@pytest.mark.asyncio
async def test_duplicate_checker_looks_up_exact_dedupe_by_org_key() -> None:
    lookup_calls: list[dict[str, object]] = []

    async def capture_lookup(**kwargs: object) -> RawMemory | None:
        lookup_calls.append(dict(kwargs))
        return None

    checker = source_imports._default_duplicate_checker(
        organization_id="org-1",
        record_dedupe_keys={},
        record_source_ids={},
    )
    with patch(
        "sibyl.jobs.source_imports.get_raw_memory_by_dedupe_key",
        AsyncMock(side_effect=capture_lookup),
    ):
        result = await checker(
            record=_source_record(),
            payload=_raw_memory_write(
                memory_scope=MemoryScope.PROJECT,
                scope_key="project-7",
            ),
        )

    assert result is None
    assert len(lookup_calls) == 1
    assert lookup_calls[0]["organization_id"] == "org-1"
    assert lookup_calls[0]["dedupe_key"] == "dedupe-msg-1"
    assert lookup_calls[0]["principal_id"] is None
    assert lookup_calls[0]["memory_scope"] is MemoryScope.PROJECT
    assert lookup_calls[0]["scope_key"] == "project-7"


@pytest.mark.asyncio
async def test_duplicate_checker_filters_private_dedupe_by_principal() -> None:
    lookup_calls: list[dict[str, object]] = []

    async def capture_lookup(**kwargs: object) -> RawMemory | None:
        lookup_calls.append(dict(kwargs))
        return None

    checker = source_imports._default_duplicate_checker(
        organization_id="org-1",
        record_dedupe_keys={},
        record_source_ids={},
    )
    with patch(
        "sibyl.jobs.source_imports.get_raw_memory_by_dedupe_key",
        AsyncMock(side_effect=capture_lookup),
    ):
        result = await checker(
            record=_source_record(),
            payload=_raw_memory_write(memory_scope=MemoryScope.PRIVATE),
        )

    assert result is None
    assert len(lookup_calls) == 1
    assert lookup_calls[0]["principal_id"] == "user-1"
    assert lookup_calls[0]["memory_scope"] is MemoryScope.PRIVATE
    assert lookup_calls[0]["scope_key"] is None


@pytest.mark.asyncio
async def test_duplicate_checker_prefers_in_run_dedupe_keys_over_db() -> None:
    async def fail_lookup(**kwargs: object) -> RawMemory | None:
        raise AssertionError("db lookup should be skipped for in-run duplicates")

    checker = source_imports._default_duplicate_checker(
        organization_id="org-1",
        record_dedupe_keys={"dedupe-msg-1": "raw-existing"},
        record_source_ids={},
    )
    with patch(
        "sibyl.jobs.source_imports.get_raw_memory_by_dedupe_key",
        AsyncMock(side_effect=fail_lookup),
    ):
        result = await checker(record=_source_record(), payload=_raw_memory_write())

    assert isinstance(result, SourceRecordImportDecision)
    assert result.duplicate_raw_memory_id == "raw-existing"
    assert result.superseded_raw_memory_id is None


@pytest.mark.asyncio
async def test_duplicate_checker_marks_same_source_changed_content_for_supersession() -> None:
    checker = source_imports._default_duplicate_checker(
        organization_id="org-1",
        record_dedupe_keys={},
        record_source_ids={},
    )
    existing = RawMemory(
        id="raw-old",
        organization_id="org-1",
        source_id="msg-1",
        principal_id="user-1",
        metadata={"content_hash": "hash-old"},
    )

    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_dedupe_key",
            AsyncMock(return_value=None),
        ),
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=existing),
        ),
    ):
        result = await checker(record=_source_record(), payload=_raw_memory_write())

    assert isinstance(result, SourceRecordImportDecision)
    assert result.duplicate_raw_memory_id is None
    assert result.superseded_raw_memory_id == "raw-old"


@pytest.mark.asyncio
async def test_supersession_handler_links_new_and_old_raw_memories() -> None:
    saved: list[RawMemory] = []
    old = RawMemory(
        id="raw-old",
        organization_id="org-1",
        source_id="msg-1",
        principal_id="user-1",
        metadata={"content_hash": "hash-old"},
    )
    new = RawMemory(
        id="raw-new",
        organization_id="org-1",
        source_id="msg-1",
        principal_id="user-1",
        metadata={"content_hash": "hash-new"},
    )

    async def capture_save(memory: RawMemory) -> RawMemory:
        saved.append(memory)
        return memory

    handler = source_imports._default_supersession_handler(organization_id="org-1")
    with (
        patch("sibyl.jobs.source_imports.get_raw_memory", AsyncMock(return_value=old)),
        patch("sibyl.jobs.source_imports.save_raw_memory", AsyncMock(side_effect=capture_save)),
    ):
        await handler(
            record=_source_record(),
            payload=_raw_memory_write(),
            memory=new,
            superseded_raw_memory_id="raw-old",
        )

    assert [memory.id for memory in saved] == ["raw-old", "raw-new"]
    assert old.review_state == "pending"
    assert old.metadata["lifecycle_state"] == "superseded"
    assert old.metadata["memory_lifecycle"]["replacement_source_id"] == "raw-new"
    assert old.metadata["superseded_by_raw_memory_id"] == "raw-new"
    assert new.metadata["supersedes_raw_memory_id"] == "raw-old"


@pytest.mark.asyncio
async def test_import_source_archive_fails_closed_without_policy_context(tmp_path: Path) -> None:
    mbox_path = _write_mbox(tmp_path / "job.mbox")

    with (
        patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
        pytest.raises(ValueError, match="job_policy_context_missing"),
    ):
        await source_imports.import_source_archive(
            {},
            str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
        )


@pytest.mark.asyncio
async def test_import_source_archive_denies_paths_outside_import_root(tmp_path: Path) -> None:
    staged_dir = tmp_path / "staged"
    staged_dir.mkdir()
    outside_mbox = _write_mbox(tmp_path / "outside.mbox")

    with (
        patch("sibyl.jobs.source_imports.settings.source_import_dir", staged_dir),
        pytest.raises(PermissionError, match="source_import_path_denied"),
    ):
        await source_imports.import_source_archive(
            {},
            str(outside_mbox),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
        )


def test_document_url_import_bypasses_filesystem_root_resolution(tmp_path: Path) -> None:
    import_root = tmp_path / "imports"
    import_root.mkdir()
    url = "https://docs.example.com/page"

    with patch("sibyl.jobs.source_imports.settings.source_import_dir", import_root):
        resolved = source_imports._resolve_import_source_uri_for_adapter("document_url", url)

    assert resolved == url


def test_imap_import_bypasses_filesystem_root_resolution(tmp_path: Path) -> None:
    import_root = tmp_path / "imports"
    import_root.mkdir()
    source_uri = "imaps://mail.example.com/INBOX"

    with patch("sibyl.jobs.source_imports.settings.source_import_dir", import_root):
        resolved = source_imports._resolve_import_source_uri_for_adapter(
            IMAP_ADAPTER_NAME,
            source_uri,
        )

    assert resolved == source_uri


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "option_name",
    [
        "access_token",
        "api_key",
        "client_secret",
        "oauth2_token",
        "password",
        "refresh_token",
        "token",
    ],
)
async def test_start_source_import_rejects_persisted_imap_secrets(option_name: str) -> None:
    with pytest.raises(
        ValueError,
        match="imap_credentials_not_allowed_in_source_import_options",
    ):
        await source_imports.start_source_import(
            source_uri="imaps://mail.example.com/INBOX",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss", option_name: "secret"},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_rejects_imap_password_env_before_persist() -> None:
    with pytest.raises(
        ValueError,
        match="imap_credentials_not_allowed_in_source_import_options",
    ):
        await source_imports.start_source_import(
            source_uri="imaps://mail.example.com/INBOX",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss", "password_env": "AWS_SECRET_ACCESS_KEY"},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_rejects_unknown_imap_options_before_persist() -> None:
    with pytest.raises(ValueError, match="imap_source_import_options_not_allowed"):
        await source_imports.start_source_import(
            source_uri="imaps://mail.example.com/INBOX",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss", "host": "other.example.com"},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_rejects_imap_private_network_override() -> None:
    with pytest.raises(
        ValueError,
        match="imap_private_network_not_allowed_in_source_import_options",
    ):
        await source_imports.start_source_import(
            source_uri="imaps://mail.example.com/INBOX",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss", "allow_private_network": True},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_rejects_document_url_private_network_override() -> None:
    with pytest.raises(ValueError, match="source_import_private_network_not_allowed"):
        await source_imports.start_source_import(
            source_uri="https://docs.example.com/page",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name="document_url",
            options={"target_scope_key": "project_123", "allow_private_network": True},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_allows_false_document_url_private_network_flag() -> None:
    payload = await source_imports.start_source_import(
        source_uri="https://docs.example.com/page",
        organization_id="org-1",
        principal_id="user-1",
        policy_context=_policy_context(),
        adapter_name="document_url",
        options={"target_scope_key": "project_123", "allow_private_network": False},
    )

    assert payload["adapter_name"] == "document_url"


@pytest.mark.asyncio
async def test_start_source_import_allows_document_url_private_network_for_global_admin() -> None:
    payload = await source_imports.start_source_import(
        source_uri="http://127.0.0.1:3337/docs",
        organization_id="org-1",
        principal_id="user-1",
        policy_context=_policy_context(is_global_admin=True),
        adapter_name="document_url",
        options={"target_scope_key": "project_123", "allow_private_network": True},
    )

    assert payload["adapter_name"] == "document_url"
    assert payload["status"] == source_imports.SourceImportStatus.PENDING.value
    run = next(iter(source_imports._SOURCE_IMPORT_RUNS.values()))
    assert run.options["allow_private_network"] is True


@pytest.mark.asyncio
async def test_start_source_import_rejects_imap_uri_password_before_persist() -> None:
    with pytest.raises(ValueError, match="imap_source_uri_must_not_include_password"):
        await source_imports.start_source_import(
            source_uri="imaps://bliss:secret@mail.example.com/INBOX",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss"},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_uri",
    [
        "imaps://mail.example.com/INBOX?password=secret",
        "imaps://mail.example.com/INBOX?refresh_token=secret",
        "imaps://mail.example.com/INBOX#token=secret",
    ],
)
async def test_start_source_import_rejects_imap_query_before_persist(source_uri: str) -> None:
    with pytest.raises(ValueError, match="imap_source_uri_must_not_include_query_or_fragment"):
        await source_imports.start_source_import(
            source_uri=source_uri,
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss"},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_rejects_encoded_imap_control_path_before_persist() -> None:
    with pytest.raises(ValueError, match="imap_source_uri_must_not_include_control_characters"):
        await source_imports.start_source_import(
            source_uri="imaps://mail.example.com/INBOX%0D%0AA999%20SELECT%20Archive",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss"},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_rejects_non_url_imap_source_before_persist() -> None:
    with pytest.raises(ValueError, match="imap_source_uri_must_use_tls"):
        await source_imports.start_source_import(
            source_uri="mail.example.com/INBOX?password=secret",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss"},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_rejects_plaintext_imap_before_persist() -> None:
    with pytest.raises(ValueError, match="imap_source_uri_must_use_tls"):
        await source_imports.start_source_import(
            source_uri="imap://mail.example.com/INBOX",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={"username": "bliss"},
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_start_source_import_rejects_tls_disabled_imap_before_persist() -> None:
    with pytest.raises(ValueError, match="imap_source_uri_must_use_tls"):
        await source_imports.start_source_import(
            source_uri="imaps://mail.example.com/INBOX",
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            adapter_name=IMAP_ADAPTER_NAME,
            options={
                "username": "bliss",
                "ssl": False,
            },
        )

    assert source_imports._SOURCE_IMPORT_RUNS == {}


@pytest.mark.asyncio
async def test_source_import_drain_resumes_from_persisted_checkpoint(
    tmp_path: Path,
) -> None:
    mbox_path = _write_resume_mbox(tmp_path / "resume.mbox")
    writes: list[dict[str, object]] = []

    async def fake_remember(**kwargs: object) -> RawMemory:
        writes.append(dict(kwargs))
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=f"raw-{len(writes)}")

    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
        patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
    ):
        first = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
        )
        completed = await source_imports.drain_source_import(
            {},
            first["import_id"],
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
            remember=fake_remember,
        )

    assert first["status"] == "pending"
    assert first["checkpoint"] is None
    assert first["progress"]["imported_count"] == 0
    assert completed["status"] == "completed"
    assert completed["checkpoint"]["done"] is True
    assert completed["progress"]["imported_count"] == 2
    assert len(writes) == 2
    assert writes[0]["source_id"] != writes[1]["source_id"]


@pytest.mark.asyncio
async def test_source_import_run_broadcasts_status_changes(tmp_path: Path) -> None:
    mbox_path = _write_resume_mbox(tmp_path / "broadcast.mbox")
    statuses: list[str] = []

    async def fake_remember(**kwargs: object) -> RawMemory:
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=str(kwargs["source_id"]))

    async def capture_status(run: source_imports.SourceImportRun) -> None:
        statuses.append(run.status.value)

    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
        patch(
            "sibyl.jobs.source_imports._safe_broadcast_source_import",
            AsyncMock(side_effect=capture_status),
        ),
        patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
    ):
        first = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
        )
        completed = await source_imports.drain_source_import(
            {},
            first["import_id"],
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
            remember=fake_remember,
        )

    assert first["status"] == "pending"
    assert completed["status"] == "completed"
    assert statuses == ["pending", "running", "paused", "running", "completed"]


def test_source_import_event_payload_is_json_ready(tmp_path: Path) -> None:
    run = source_imports.SourceImportRun(
        import_id="source_import:test",
        organization_id="org-1",
        principal_id="user-1",
        source_uri=str(tmp_path / "source.mbox"),
        adapter_name="mbox",
        options={},
        policy_context=_policy_context(),
        batch_size=100,
        promotion_preview_approved=False,
    )

    payload = source_imports._source_import_event_payload(run)

    assert payload["import_id"] == "source_import:test"
    assert isinstance(payload["created_at"], str)
    assert isinstance(payload["updated_at"], str)
    assert set(payload) == {
        "import_id",
        "status",
        "progress",
        "created_at",
        "updated_at",
        "completed_at",
    }


@pytest.mark.asyncio
async def test_source_import_run_records_dedupe_without_duplicate_write(
    tmp_path: Path,
) -> None:
    mbox_path = _write_mbox(tmp_path / "dedupe.mbox")
    writes: list[dict[str, object]] = []

    async def fake_remember(**kwargs: object) -> RawMemory:
        writes.append(dict(kwargs))
        return _raw_memory_from_kwargs(dict(kwargs), raw_id="raw-existing")

    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
        patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
    ):
        first = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
        )
        completed = await source_imports.drain_source_import(
            {},
            first["import_id"],
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
            remember=fake_remember,
        )
    assert completed["status"] == "completed"
    run = source_imports._SOURCE_IMPORT_RUNS[first["import_id"]]
    expected_revision = run.revision
    run.checkpoint = None
    run.status = source_imports.SourceImportStatus.PAUSED
    run.completed_at = None
    await source_imports._persist_run(run, expected_revision=expected_revision)

    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
        patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
    ):
        second = await source_imports.drain_source_import(
            {},
            first["import_id"],
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
            remember=fake_remember,
        )

    assert len(writes) == 1
    assert second["progress"]["dedupe_count"] == 1
    assert second["progress"]["skipped_count"] == 1
    assert second["skipped_records"][0]["reason"] == "duplicate_dedupe_key"


@pytest.mark.asyncio
async def test_cancel_source_import_blocks_resume(tmp_path: Path) -> None:
    mbox_path = _write_resume_mbox(tmp_path / "cancel.mbox")

    async def fake_remember(**kwargs: object) -> RawMemory:
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=str(kwargs["source_id"]))

    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
        patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
    ):
        first = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
        )

    canceled = await source_imports.cancel_source_import(
        first["import_id"],
        organization_id="org-1",
        principal_id="user-1",
    )

    assert canceled["status"] == "canceled"
    with pytest.raises(ValueError, match="source_import_canceled"):
        await source_imports.resume_source_import(
            first["import_id"],
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            remember=fake_remember,
        )


@pytest.mark.asyncio
async def test_cancel_source_import_retries_when_resume_wins_admission() -> None:
    import_id = "source_import:cancel-resume-race"
    paused = _source_import_run(
        import_id=import_id,
        revision=7,
        status=source_imports.SourceImportStatus.PAUSED,
    )
    running = _source_import_run(
        import_id=import_id,
        revision=8,
        status=source_imports.SourceImportStatus.RUNNING,
    )
    save = AsyncMock(
        side_effect=[
            SourceImportRevisionConflictError("resume won admission"),
            {"uuid": import_id, "revision": 9},
        ]
    )
    load = AsyncMock(side_effect=[paused, running])

    with (
        patch("sibyl.jobs.source_imports._load_persisted_run", load),
        patch("sibyl.jobs.source_imports.save_source_import_run_record", save),
        patch("sibyl.jobs.source_imports._safe_broadcast_source_import", AsyncMock()),
    ):
        result = await source_imports.cancel_source_import(
            import_id,
            organization_id="org-1",
            principal_id="user-1",
        )

    assert result["status"] == source_imports.SourceImportStatus.CANCELED.value
    assert [call.kwargs["expected_revision"] for call in save.await_args_list] == [7, 8]
    assert source_imports._SOURCE_IMPORT_RUNS[import_id].revision == 9
    assert source_imports._SOURCE_IMPORT_RUNS[import_id].status is (
        source_imports.SourceImportStatus.CANCELED
    )


@pytest.mark.asyncio
async def test_cancel_source_import_does_not_retry_without_revision_progress() -> None:
    import_id = "source_import:cancel-stalled-race"
    paused = _source_import_run(
        import_id=import_id,
        revision=7,
        status=source_imports.SourceImportStatus.PAUSED,
    )
    save = AsyncMock(side_effect=SourceImportRevisionConflictError("stale write"))
    load = AsyncMock(side_effect=[paused, paused])

    with (
        patch("sibyl.jobs.source_imports._load_persisted_run", load),
        patch("sibyl.jobs.source_imports.save_source_import_run_record", save),
        patch("sibyl.jobs.source_imports._safe_broadcast_source_import", AsyncMock()),
        pytest.raises(SourceImportRevisionConflictError, match="stale write"),
    ):
        await source_imports.cancel_source_import(
            import_id,
            organization_id="org-1",
            principal_id="user-1",
        )

    assert save.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "terminal_status",
    [
        source_imports.SourceImportStatus.COMPLETED,
        source_imports.SourceImportStatus.CANCELED,
    ],
)
async def test_cancel_source_import_preserves_terminal_state(
    terminal_status: source_imports.SourceImportStatus,
) -> None:
    terminal = _source_import_run(
        revision=11,
        status=terminal_status,
        completed_at=datetime.now(UTC),
    )
    save = AsyncMock()

    with (
        patch("sibyl.jobs.source_imports._load_persisted_run", AsyncMock(return_value=terminal)),
        patch("sibyl.jobs.source_imports.save_source_import_run_record", save),
    ):
        result = await source_imports.cancel_source_import(
            terminal.import_id,
            organization_id="org-1",
            principal_id="user-1",
        )

    assert result["status"] == terminal_status.value
    save.assert_not_awaited()


@pytest.mark.asyncio
async def test_resume_source_import_preserves_external_cancel_after_batch(
    tmp_path: Path,
) -> None:
    mbox_path = _write_mbox(tmp_path / "cancel-during-batch.mbox")

    with patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path):
        first = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
        )

    canceled = source_imports.SourceImportRun(
        import_id=str(first["import_id"]),
        organization_id="org-1",
        principal_id="user-1",
        source_uri=str(mbox_path),
        adapter_name="mbox",
        options={},
        policy_context=_policy_context(),
        batch_size=1,
        promotion_preview_approved=False,
        status=source_imports.SourceImportStatus.CANCELED,
        completed_at=datetime.now(UTC),
    )

    persisted = source_imports._SOURCE_IMPORT_RUNS[str(first["import_id"])]
    load_count = 0

    async def load_state(import_id: str, *, organization_id: str):
        nonlocal load_count
        assert import_id == first["import_id"]
        assert organization_id == "org-1"
        load_count += 1
        if load_count == 1:
            return persisted
        source_imports._SOURCE_IMPORT_RUNS[import_id] = canceled
        return canceled

    with (
        patch(
            "sibyl.jobs.source_imports.import_source_archive",
            AsyncMock(return_value=_source_import_result_payload()),
        ),
        patch(
            "sibyl.jobs.source_imports._load_persisted_run",
            AsyncMock(side_effect=load_state),
        ),
    ):
        result = await source_imports.resume_source_import(
            str(first["import_id"]),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
        )

    assert result["status"] == "canceled"
    assert result["progress"]["imported_count"] == 0
    assert source_imports._SOURCE_IMPORT_RUNS[str(first["import_id"])].status == (
        source_imports.SourceImportStatus.CANCELED
    )


@pytest.mark.asyncio
async def test_resume_source_import_cannot_overwrite_cancel_after_checkpoint_check() -> None:
    import_id = "source_import:revision-race"
    initial = _source_import_run(
        import_id=import_id,
        revision=7,
        status=source_imports.SourceImportStatus.PAUSED,
    )
    source_imports._SOURCE_IMPORT_RUNS[import_id] = initial
    still_running = _source_import_run(
        import_id=import_id,
        revision=8,
        status=source_imports.SourceImportStatus.RUNNING,
    )
    canceled = _source_import_run(
        import_id=import_id,
        revision=9,
        status=source_imports.SourceImportStatus.CANCELED,
        completed_at=datetime.now(UTC),
    )
    save = AsyncMock(
        side_effect=[
            {"uuid": import_id, "revision": 8},
            SourceImportRevisionConflictError("checkpoint lost cancellation race"),
        ]
    )
    load = AsyncMock(side_effect=[initial, still_running, canceled])
    enqueue = AsyncMock()

    with (
        patch(
            "sibyl.jobs.source_imports.import_source_archive",
            AsyncMock(return_value=_source_import_result_payload()),
        ),
        patch("sibyl.jobs.source_imports.save_source_import_run_record", save),
        patch("sibyl.jobs.source_imports._load_persisted_run", load),
        patch("sibyl.jobs.source_imports._safe_broadcast_source_import", AsyncMock()),
        patch("sibyl.jobs.source_imports._enqueue_raw_promotion_after_import", enqueue),
    ):
        result = await source_imports.resume_source_import(
            import_id,
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
        )

    assert result["status"] == source_imports.SourceImportStatus.CANCELED.value
    assert [call.kwargs["expected_revision"] for call in save.await_args_list] == [7, 8]
    cached = source_imports._SOURCE_IMPORT_RUNS[import_id]
    assert cached.status is source_imports.SourceImportStatus.RUNNING
    assert cached.revision == 8
    assert cached.checkpoint is None
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_resume_source_import_enqueues_raw_promotion_after_batch(tmp_path: Path) -> None:
    mbox_path = _write_mbox(tmp_path / "promote-after-batch.mbox")

    with patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path):
        first = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
        )

    enqueue_raw_promotion = AsyncMock(return_value="raw_promotion:job")
    with (
        patch(
            "sibyl.jobs.source_imports.import_source_archive",
            AsyncMock(return_value=_source_import_result_payload(raw_memory_ids=["raw-new"])),
        ),
        patch("sibyl.jobs.queue.enqueue_raw_promotion", enqueue_raw_promotion),
    ):
        result = await source_imports.resume_source_import(
            str(first["import_id"]),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
        )

    assert result["status"] == "completed"
    enqueue_raw_promotion.assert_awaited_once_with(
        "org-1",
        raw_memory_ids=["raw-new"],
    )


@pytest.mark.asyncio
async def test_source_import_controls_are_principal_bound(tmp_path: Path) -> None:
    mbox_path = _write_resume_mbox(tmp_path / "principal.mbox")

    async def fake_remember(**kwargs: object) -> RawMemory:
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=str(kwargs["source_id"]))

    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
        patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
    ):
        first = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(),
            batch_size=1,
        )

    with pytest.raises(PermissionError, match="source_import_forbidden"):
        await source_imports.resume_source_import(
            first["import_id"],
            organization_id="org-1",
            principal_id="user-2",
            policy_context=_policy_context(actor_user_id="user-2"),
            remember=fake_remember,
        )
    with pytest.raises(PermissionError, match="source_import_forbidden"):
        await source_imports.cancel_source_import(
            first["import_id"],
            organization_id="org-1",
            principal_id="user-2",
        )


@pytest.mark.asyncio
async def test_resume_source_import_rechecks_current_policy_context(tmp_path: Path) -> None:
    mbox_path = _write_resume_mbox(tmp_path / "project.mbox")

    async def fake_remember(**kwargs: object) -> RawMemory:
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=str(kwargs["source_id"]))

    with (
        patch(
            "sibyl.jobs.source_imports.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
        patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path),
    ):
        first = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id="org-1",
            principal_id="user-1",
            policy_context=_policy_context(memory_space="project", scope_key="project-1"),
            options={
                "target_memory_scope": "project",
                "target_scope_key": "project-1",
            },
            batch_size=1,
            promotion_preview_approved=True,
        )

        stale_context = _policy_context(memory_space="project", scope_key="project-1")
        stale_context["accessible_projects"] = []
        with pytest.raises(ValueError, match="unverified_membership"):
            await source_imports.resume_source_import(
                first["import_id"],
                organization_id="org-1",
                principal_id="user-1",
                policy_context=stale_context,
                promotion_preview_approved=True,
                remember=fake_remember,
            )


_ORG = str(DEFAULT_ORG_ID)
_USER = str(DEFAULT_USER_ID)
_KEY_ID = "00000000-0000-0000-0000-00000000d00d"


def _admission(
    *,
    principal_id: str = _USER,
    memory_space: str = "project",
    credential: str | None = "session",
) -> dict[str, object]:
    payload = _policy_context(
        organization_id=_ORG,
        actor_user_id=principal_id,
        memory_space=memory_space,
        scope_key="project-1" if memory_space == "project" else None,
    )
    if credential is not None:
        payload["credential"] = credential
        payload["api_key_id"] = _KEY_ID if credential == "api_key" else None
    return payload


def _import_key(*, scopes: tuple[str, ...] = ("api:write",)) -> ApiKeyAuth:
    return ApiKeyAuth(
        api_key_id=UUID(_KEY_ID),
        user_id=DEFAULT_USER_ID,
        organization_id=DEFAULT_ORG_ID,
        scopes=list(scopes),
    )


def _keyed_context(*, bound_project: str | None = None) -> AuthContext:
    return stub_auth_context(
        scopes=frozenset({"api:write"}),
        api_key_id=_KEY_ID,
        api_key_memory_scope_keys=(
            None if bound_project is None else {api_key_memory_scope_key("project", bound_project)}
        ),
    )


@contextmanager
def _live_authority(*, resolve: AsyncMock, key: AsyncMock | None = None) -> Iterator[AsyncMock]:
    """Run the real credential-aware lookup over stubbed auth storage."""
    key = key or AsyncMock(return_value=None)
    with (
        patch(
            "sibyl.jobs.source_imports.current_writer_context",
            operational_authority.current_writer_context,
        ),
        patch("sibyl.services.operational_authority.resolve_auth_context", resolve),
        patch("sibyl.services.operational_authority.resolve_api_key_authority", key),
    ):
        yield key


async def _drain_two_records(
    tmp_path: Path,
    admitted: dict[str, object],
) -> tuple[list[dict[str, object]], dict[str, Any]]:
    """Drain a two-record import one record per batch; a refusal stops it."""
    principal_id = str(admitted["actor_user_id"])
    options = {
        "target_memory_scope": admitted["memory_space"],
        "target_scope_key": admitted["scope_key"],
    }
    writes: list[dict[str, object]] = []

    async def fake_remember(**kwargs: object) -> RawMemory:
        writes.append(dict(kwargs))
        return _raw_memory_from_kwargs(dict(kwargs), raw_id=f"raw-{len(writes)}")

    mbox_path = _write_resume_mbox(tmp_path / "authority.mbox")
    with patch("sibyl.jobs.source_imports.settings.source_import_dir", tmp_path):
        started = await source_imports.start_source_import(
            source_uri=str(mbox_path),
            organization_id=_ORG,
            principal_id=principal_id,
            policy_context=admitted,
            options=options,
            batch_size=1,
            promotion_preview_approved=True,
        )
        try:
            await source_imports.drain_source_import(
                {},
                started["import_id"],
                organization_id=_ORG,
                principal_id=principal_id,
                policy_context=admitted,
                batch_size=1,
                promotion_preview_approved=True,
                remember=fake_remember,
            )
        except source_imports.SourceImportRefusedError:
            pass
        status = await source_imports.get_source_import_status(
            started["import_id"],
            organization_id=_ORG,
            principal_id=principal_id,
        )
    return writes, status


def _assert_refused_after_first_batch(
    writes: list[dict[str, object]], status: dict[str, Any], reason: str
) -> None:
    assert len(writes) == 1
    assert status["status"] == "failed"
    assert status["progress"]["imported_count"] == 1
    assert status["checkpoint"]["done"] is False
    assert status["errors"][-1]["type"] == "SourceImportRefusedError"
    assert status["errors"][-1]["message"] == reason


_MEMBERSHIP_ENDINGS = {
    "member_removed_from_org": (_USER, "private", replace(stub_auth_context(), org_role=None)),
    "bot_sponsor_left": (
        str(DEFAULT_BOT_ID),
        "private",
        SuspendedPrincipalError("Bot is suspended: its sponsor is not an active member"),
    ),
    "member_demoted_to_org_viewer": (
        _USER,
        "private",
        stub_auth_context(org_role=OrganizationRole.VIEWER),
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", list(_MEMBERSHIP_ENDINGS))
async def test_drain_stops_when_importer_membership_ends_between_batches(
    tmp_path: Path,
    ending: str,
) -> None:
    principal_id, scope, after = _MEMBERSHIP_ENDINGS[ending]
    before = stub_bot_context() if principal_id == str(DEFAULT_BOT_ID) else stub_auth_context()
    resolve = AsyncMock(side_effect=[before, after])

    with _live_authority(resolve=resolve) as key:
        writes, status = await _drain_two_records(
            tmp_path, _admission(principal_id=principal_id, memory_space=scope)
        )

    _assert_refused_after_first_batch(writes, status, "importer_authority_revoked")
    assert resolve.await_count == 2
    resolve.assert_awaited_with(claims={"sub": principal_id, "org": _ORG})
    key.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_team_import_lands_until_the_importer_leaves_the_team(tmp_path: Path) -> None:
    """A team target travels with the queue the way a project one does."""
    member = replace(stub_auth_context(), accessible_teams=frozenset({"team-1"}))
    admitted = json.loads(
        json.dumps(
            source_imports.admission_policy_payload(
                member,
                member.to_memory_policy_context(
                    memory_space="team", scope_key="team-1", source_surface="source_import"
                ),
            )
        )
    )

    with _live_authority(resolve=AsyncMock(return_value=member)):
        writes, status = await _drain_two_records(tmp_path, admitted)
    assert status["status"] == "completed", status["errors"]
    assert [(write["memory_scope"], write["scope_key"]) for write in writes] == [
        ("team", "team-1"),
        ("team", "team-1"),
    ]

    source_imports.clear_source_import_runs()
    with _live_authority(resolve=AsyncMock(side_effect=[member, stub_auth_context()])):
        writes, status = await _drain_two_records(tmp_path, admitted)
    _assert_refused_after_first_batch(writes, status, "unverified_membership")


@pytest.mark.asyncio
async def test_drain_stops_when_project_contributor_drops_to_viewer(tmp_path: Path) -> None:
    resolve = AsyncMock(return_value=stub_auth_context())
    with (
        _live_authority(resolve=resolve),
        patch(
            "sibyl.jobs.source_imports.list_accessible_project_graph_ids",
            AsyncMock(side_effect=[{"project-1"}, set()]),
        ),
    ):
        writes, status = await _drain_two_records(tmp_path, _admission())

    _assert_refused_after_first_batch(writes, status, "unverified_membership")


_KEY_ENDINGS = {
    "revoked_or_expired": ([_import_key(), None], [_keyed_context()]),
    "lost_write_scope": (
        [_import_key(), _import_key(scopes=("api:read",))],
        [_keyed_context()],
    ),
    "unbound_from_project_memory_space": (
        [_import_key(), _import_key()],
        [_keyed_context(), _keyed_context(bound_project="project-2")],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", list(_KEY_ENDINGS))
async def test_drain_stops_when_the_import_key_stops_authorizing(
    tmp_path: Path,
    ending: str,
) -> None:
    keys, contexts = _KEY_ENDINGS[ending]
    resolve = AsyncMock(side_effect=contexts)

    with _live_authority(resolve=resolve, key=AsyncMock(side_effect=keys)) as key:
        writes, status = await _drain_two_records(tmp_path, _admission(credential="api_key"))

    _assert_refused_after_first_batch(writes, status, "importer_authority_revoked")
    assert key.await_count == 2
    key.assert_awaited_with(
        api_key_id=UUID(_KEY_ID), organization_id=DEFAULT_ORG_ID, user_id=DEFAULT_USER_ID
    )
    assert resolve.await_args_list[0].kwargs["claims"]["api_key_id"] == _KEY_ID


@pytest.mark.asyncio
async def test_a_still_valid_import_key_carries_every_batch(tmp_path: Path) -> None:
    resolve = AsyncMock(return_value=_keyed_context(bound_project="project-1"))

    with _live_authority(resolve=resolve, key=AsyncMock(return_value=_import_key())) as key:
        writes, status = await _drain_two_records(tmp_path, _admission(credential="api_key"))

    assert status["status"] == "completed"
    assert len(writes) == 2
    assert key.await_count == 2
    assert all(call.kwargs["claims"]["api_key_id"] == _KEY_ID for call in resolve.await_args_list)


@pytest.mark.asyncio
async def test_legacy_snapshot_without_credential_is_checked_as_the_user(tmp_path: Path) -> None:
    admitted = _admission(credential=None)
    assert "credential" not in admitted
    resolve = AsyncMock(return_value=stub_auth_context())

    with _live_authority(resolve=resolve) as key:
        writes, status = await _drain_two_records(tmp_path, admitted)

    assert status["status"] == "completed"
    assert len(writes) == 2
    key.assert_not_awaited()
    assert resolve.await_count == 2
    resolve.assert_awaited_with(claims={"sub": _USER, "org": _ORG})


@pytest.mark.asyncio
async def test_queued_viewer_admission_is_refused_before_its_first_write(
    tmp_path: Path,
) -> None:
    # Imports queued before admission took contributor carry a viewer's
    # project in their snapshot; the live contributor check still stops them.
    with (
        _live_authority(resolve=AsyncMock(return_value=stub_auth_context())),
        patch(
            "sibyl.jobs.source_imports.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ) as writable,
    ):
        writes, status = await _drain_two_records(tmp_path, _admission(credential=None))

    assert writable.await_args.kwargs == {"required_role": ProjectRole.CONTRIBUTOR}
    assert writes == []
    assert status["status"] == "failed"
    assert status["errors"][-1]["message"] == "unverified_membership"


def test_worker_settings_registers_source_import_job() -> None:
    assert source_imports.import_source_archive in WorkerSettings.functions
    assert source_imports.drain_source_import in WorkerSettings.functions
    assert promote_raw_captures in WorkerSettings.functions
    assert poll_raw_capture_changefeed in WorkerSettings.functions
    assert poll_all_raw_capture_changefeeds in WorkerSettings.functions


@pytest.mark.asyncio
async def test_supersession_handler_refuses_cross_principal_or_scope_targets() -> None:
    saved: list[RawMemory] = []
    victim = RawMemory(
        id="raw-victim",
        organization_id="org-1",
        source_id="msg-1",
        principal_id="victim-user",
        memory_scope=MemoryScope.PRIVATE,
        metadata={"content_hash": "hash-old"},
        review_state="accepted",
    )
    attacker = RawMemory(
        id="raw-attacker",
        organization_id="org-1",
        source_id="msg-1",
        principal_id="attacker-user",
        memory_scope=MemoryScope.PRIVATE,
        metadata={"content_hash": "hash-new"},
    )

    async def capture_save(memory: RawMemory) -> RawMemory:
        saved.append(memory)
        return memory

    handler = source_imports._default_supersession_handler(organization_id="org-1")
    with (
        patch("sibyl.jobs.source_imports.get_raw_memory", AsyncMock(return_value=victim)),
        patch("sibyl.jobs.source_imports.save_raw_memory", AsyncMock(side_effect=capture_save)),
    ):
        superseded = await handler(
            record=_source_record(),
            payload=_raw_memory_write(principal_id="attacker-user"),
            memory=attacker,
            superseded_raw_memory_id="raw-victim",
        )

    assert superseded is False
    assert saved == []
    assert victim.review_state == "accepted"
    assert "superseded_by_raw_memory_id" not in victim.metadata
    assert "supersedes_raw_memory_id" not in attacker.metadata
