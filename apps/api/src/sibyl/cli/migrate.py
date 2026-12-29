"""Operator-facing migration archive commands."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Generator, Mapping, Set
from contextlib import contextmanager
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
from rich.markup import escape

from sibyl.cli.common import console, error, get_version, info, run_async, success, warn
from sibyl.config import settings
from sibyl.persistence.auth_archive import (
    export_auth_archive_payload,
    restore_auth_archive_payload,
)
from sibyl.persistence.content_archive import (
    export_content_archive_payload,
    restore_content_archive_payload,
)
from sibyl_core.migrate.archive import (
    AUTH_FILENAME,
    CONTENT_FILENAME,
    GRAPH_FILENAME,
    auth_payload_from_archive,
    build_manifest,
    content_payload_from_archive,
    effective_graph_counts,
    graph_payload_from_archive,
    load_archive,
    validate_archive,
    write_archive,
)

if TYPE_CHECKING:
    from sibyl.persistence.row_owners import RowOwners
    from sibyl_core.migrate.scope_backfill import ScopeBackfillResult
    from sibyl_core.migrate.unopened_rows import UnopenedRows
    from sibyl_core.services.graph import SurrealGraphClient
    from sibyl_core.tools.admin import WhatStays


def _archive_json_default(value: object) -> str:
    """Canonical JSON fallback for archive payloads.

    Live stores hand back values the stdlib encoder refuses: Surreal
    record links arrive as RecordID objects whose str() form is already
    the canonical table:id, and datetimes want ISO 8601. Anything else
    falls back to str so an export of a real store never dies on a type
    the SDK grows next release (#459).
    """
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value)


app = typer.Typer(
    name="migrate",
    help="Export, import and verify a server's archives",
    no_args_is_help=True,
)


async def verify_graph_archive(*args: Any, **kwargs: Any) -> Any:
    from sibyl_core.migrate.verify import verify_graph_archive as _verify_graph_archive

    return await _verify_graph_archive(*args, **kwargs)


class ArchiveSourceType(StrEnum):
    surreal_archive = "surreal-archive"


class ArchiveTargetMode(StrEnum):
    surreal = "surreal"


def _load_valid_archive(source: Path):
    try:
        archive = load_archive(source)
    except Exception as exc:
        error(f"Archive load failed: {exc}")
        raise typer.Exit(code=1) from exc

    errors = validate_archive(archive)
    if errors:
        for issue in errors:
            warn(issue)
        error("Archive validation failed")
        raise typer.Exit(code=1)

    return archive


def _resolve_org_id(requested_org_id: str, archive_org_id: str) -> str:
    effective_org_id = requested_org_id or archive_org_id
    if not effective_org_id:
        error("Operation requires --org-id or an archive manifest organization_id")
        raise typer.Exit(code=1)
    return effective_org_id


async def _refuse_unknown_org(org_id: str, *, needs_accounts: bool = False) -> None:
    """Stop at a mistyped id, because opening its graph would set one up.

    A server that holds no accounts at all can still save or check a graph.
    """
    from sibyl.persistence import organization_runtime

    org_ids = await organization_runtime.list_org_ids()
    if org_id not in org_ids and (org_ids or needs_accounts):
        error(f"There is no organization {org_id} on this server")
        raise typer.Exit(code=1)


def _resolve_export_org_id(requested_org_id: str) -> str:
    if requested_org_id:
        run_async(_refuse_unknown_org)(requested_org_id)
        return requested_org_id

    from sibyl.persistence import organization_runtime

    @run_async
    async def _list_org_ids() -> list[str]:
        return await organization_runtime.list_org_ids()

    org_ids = _list_org_ids()
    if len(org_ids) == 1:
        org_id = org_ids[0]
        info(f"No --org-id supplied; using the only organization: {org_id}")
        return org_id

    if not org_ids:
        error("No organizations found in the active auth runtime")
        info("Create an organization first, or pass --org-id if the graph exists elsewhere")
        raise typer.Exit(code=1)

    error("Multiple organizations found; pass --org-id to choose one")
    for org_id in org_ids[:10]:
        console.print(f"  [dim]{org_id}[/dim]")
    if len(org_ids) > 10:
        console.print(f"  [dim]... and {len(org_ids) - 10} more[/dim]")
    info("Rerun the export with --org-id ORG_UUID")
    raise typer.Exit(code=1)


def _print_verify_summary(result: object) -> None:
    expected_entities = getattr(result, "expected_entities", 0)
    actual_entities = getattr(result, "actual_entities", 0)
    expected_relationships = getattr(result, "expected_relationships", 0)
    actual_relationships = getattr(result, "actual_relationships", 0)
    expected_episodes = getattr(result, "expected_episodes", 0)
    actual_episodes = getattr(result, "actual_episodes", 0)
    expected_mentions = getattr(result, "expected_mentions", 0)
    actual_mentions = getattr(result, "actual_mentions", 0)
    validated_entity_ids = list(getattr(result, "validated_entity_ids", []))
    validated_episode_ids = list(getattr(result, "validated_episode_ids", []))
    errors = list(getattr(result, "errors", []))

    info(f"Entities: expected {expected_entities}, actual {actual_entities}")
    info(f"Relationships: expected {expected_relationships}, actual {actual_relationships}")
    info(f"Episodes: expected {expected_episodes}, actual {actual_episodes}")
    info(f"Mentions: expected {expected_mentions}, actual {actual_mentions}")
    if validated_entity_ids:
        info(f"Sampled entities: {len(validated_entity_ids)}")
    if validated_episode_ids:
        info(f"Sampled episodes: {len(validated_episode_ids)}")
    if errors:
        warn(f"Verification failed with {len(errors)} issue(s)")
        for issue in errors:
            console.print(f"  [dim]{issue}[/dim]")
        raise typer.Exit(code=1)


def _warn_if_auth_payload_skipped(*, archive: object, restore_auth: bool) -> None:
    archive_files = getattr(archive, "files", {})
    if AUTH_FILENAME not in archive_files:
        return
    if not restore_auth:
        warn("Archive includes auth.json, but auth restore is disabled")
        info("Pass --restore-auth when you want the Surreal auth snapshot imported")
        return


def _warn_if_content_payload_skipped(*, archive: object, restore_content: bool) -> None:
    archive_files = getattr(archive, "files", {})
    if CONTENT_FILENAME not in archive_files:
        return
    if not restore_content:
        warn("Archive includes content.json, but content restore is disabled")
        info("Pass --restore-content when you want the Surreal content snapshot imported")
        return


def _payload_decision(*, present: bool, enabled: bool) -> str:
    if not present:
        return "missing"
    if not enabled:
        return "ignored"
    return "restore"


def _unsupported_payload_names(archive: object) -> list[str]:
    manifest = getattr(archive, "manifest", None)
    files = getattr(manifest, "files", {}) if manifest is not None else {}
    supported_kinds = {"auth", "content", "graph"}
    supported_names = {AUTH_FILENAME, CONTENT_FILENAME, GRAPH_FILENAME}
    unsupported: list[str] = []
    for name, file_manifest in files.items():
        kind = getattr(file_manifest, "kind", "other")
        if name not in supported_names or kind not in supported_kinds:
            unsupported.append(name)
    return sorted(unsupported)


def _print_archive_restore_review(
    *,
    archive: object,
    source_type: ArchiveSourceType,
    target_mode: ArchiveTargetMode,
    restore_graph: bool,
    restore_auth: bool,
    restore_content: bool,
) -> None:
    archive_files = getattr(archive, "files", {})
    manifest = getattr(archive, "manifest", None)
    manifest_source_store = getattr(manifest, "source_store", "unknown")
    source_path = getattr(archive, "source", "unknown")

    info("Archive restore review:")
    info(f"  source: {source_path}")
    info(f"  manifest source store: {manifest_source_store}")
    info(f"  declared source type: {source_type.value}")
    info(f"  target mode: {target_mode.value}")
    info(
        "  graph.json: "
        + _payload_decision(present=GRAPH_FILENAME in archive_files, enabled=restore_graph)
    )
    info(
        "  auth.json: "
        + _payload_decision(present=AUTH_FILENAME in archive_files, enabled=restore_auth)
    )
    info(
        "  content.json: "
        + _payload_decision(present=CONTENT_FILENAME in archive_files, enabled=restore_content)
    )
    unsupported = _unsupported_payload_names(archive)
    if unsupported:
        warn("Unsupported archive payloads will be ignored: " + ", ".join(unsupported))


def _load_graph_export(org_id: str) -> tuple[dict[str, object], bytes]:
    from dataclasses import asdict

    from sibyl_core.tools.admin import create_backup

    @run_async
    async def _export() -> tuple[dict[str, object], bytes]:
        result = await create_backup(organization_id=org_id)
        if not result.success or result.backup_data is None:
            msg = result.message or "graph export failed"
            raise RuntimeError(msg)
        payload = asdict(result.backup_data)
        encoded = json.dumps(payload, indent=2, default=_archive_json_default).encode("utf-8")
        return payload, encoded

    return _export()


def _load_auth_export() -> tuple[dict[str, object], bytes]:
    @run_async
    async def _export() -> tuple[dict[str, object], bytes]:
        payload = await export_auth_archive_payload()
        encoded = json.dumps(
            payload, indent=2, sort_keys=True, default=_archive_json_default
        ).encode("utf-8")
        return payload, encoded

    return _export()


def _load_content_export(org_id: str | None = None) -> tuple[dict[str, object], bytes]:
    @run_async
    async def _export() -> tuple[dict[str, object], bytes]:
        payload = await export_content_archive_payload(organization_id=org_id)
        encoded = json.dumps(
            payload, indent=2, sort_keys=True, default=_archive_json_default
        ).encode("utf-8")
        return payload, encoded

    return _export()


def _load_runtime_exports(
    *,
    org_id: str | None = None,
    include_auth: bool,
    include_content: bool,
) -> tuple[
    tuple[dict[str, object], bytes] | None,
    tuple[dict[str, object], bytes] | None,
]:
    @run_async
    async def _export() -> tuple[
        tuple[dict[str, object], bytes] | None,
        tuple[dict[str, object], bytes] | None,
    ]:
        auth_export: tuple[dict[str, object], bytes] | None = None
        content_export: tuple[dict[str, object], bytes] | None = None

        if include_auth:
            payload = await export_auth_archive_payload()
            auth_export = (
                payload,
                json.dumps(payload, indent=2, sort_keys=True, default=_archive_json_default).encode(
                    "utf-8"
                ),
            )

        if include_content:
            payload = await export_content_archive_payload(organization_id=org_id)
            content_export = (
                payload,
                json.dumps(payload, indent=2, sort_keys=True, default=_archive_json_default).encode(
                    "utf-8"
                ),
            )

        return auth_export, content_export

    return _export()


def _restore_auth_payload(payload: dict[str, object], *, clean: bool) -> bool:
    @run_async
    async def _restore() -> bool:
        try:
            result = await restore_auth_archive_payload(payload, clean=clean)
            if result.success:
                success(
                    f"  Auth restored: {result.rows_restored} rows across {result.tables_restored} tables"
                )
                for table, count in sorted(result.skipped_credential_rows.items()):
                    info(
                        f"  Skipped {count} {table} rows: scoped backups do not restore credentials"
                    )
            else:
                warn(f"  Auth restore completed with errors: {len(result.errors)}")
                for issue in result.errors[:10]:
                    console.print(f"  [dim]{issue}[/dim]")
            return result.success
        except Exception as exc:
            error(f"  Auth restore failed: {exc}")
            return False

    return _restore()


def _report_restore_integrity(
    *, integrity_conflicts: list[dict[str, str]], quarantined: list[dict[str, str]]
) -> None:
    """Summarize restore decisions without echoing archive-controlled text or identities."""
    reasons = {
        "retained_tombstone": "deleted on this server, and stay deleted",
        "retained_high_water": "retained source generation",
        "retained_source_revocation": "retained source visibility restriction",
        "retained_source_authority": "retained source audience",
        "existing_source_preserved": "existing source preserved",
        "incoming_lineage_not_adopted": "incoming lineage not adopted",
        "captured_dependency_mismatch": "source evidence changed",
        "external_dependency_omitted": "source dependency absent",
        "unverifiable_legacy_lineage": "unverifiable legacy lineage",
    }
    for records, summary in (
        (integrity_conflicts, "destination source histories preserved instead of replaced"),
        (quarantined, "memories quarantined with content retained"),
    ):
        if not records:
            continue
        warn(f"  {summary.capitalize()}: {len(records)}.")
        counts = Counter(
            reasons.get(row.get("reason", ""), "unspecified reason") for row in records
        )
        for reason, count in sorted(counts.items()):
            info(f"    {reason}: {count}")
    if quarantined:
        info(
            "  Reauthor reviewed content through POST /api/memory/raw with a new source_id; "
            "the original remains quarantined."
        )


def _what_stays(
    graph: dict[str, object] | None, org_id: str, content_org_id: str | None
) -> tuple[WhatStays | None, set[str]]:
    """What --clean leaves as it is, asked before anything is written.

    That is an answer for the entries of a graph that is restored, and the raw
    memories behind every entry that stays. Those of an organization whose content
    is restored without its graph all stay. Without one, it's every organization.
    """

    @run_async
    async def _ask() -> tuple[WhatStays | None, set[str]]:
        from sibyl.cli.db import _coerce_graph_backup_data, _prepare_graph_runtime_async
        from sibyl_core.services.content_client import close_shared_surreal_content_client
        from sibyl_core.services.graph_client import close_graph_clients
        from sibyl_core.tools.admin import (
            behind_every_entry,
            organizations_with_raw_memories,
            what_stays,
        )

        stays = None
        captures: set[str] = set()
        try:
            if graph is not None:
                await _prepare_graph_runtime_async(org_id, clean=False)
                stays = await what_stays(
                    _coerce_graph_backup_data(graph, org_id), organization_id=org_id
                )
                captures |= stays.captures
            found = [content_org_id] if content_org_id else await organizations_with_raw_memories()
            for organization in found:
                if graph is None or organization != org_id:
                    await _prepare_graph_runtime_async(organization, clean=False)
                    captures |= await behind_every_entry(organization)
            return stays, captures
        finally:
            # Each step has an event loop of its own, and a connection stays with its loop.
            await close_graph_clients()
            await close_shared_surreal_content_client()

    return _ask()


def _restore_content_payload(
    payload: dict[str, object],
    *,
    clean: bool,
    global_scope: bool = False,
    left_alone: Set[str] = frozenset(),
) -> bool:
    @run_async
    async def _restore() -> bool:
        try:
            result = await restore_content_archive_payload(
                payload,
                clean=clean,
                global_scope=global_scope,
                left_alone=left_alone,
            )
            _report_restore_integrity(
                integrity_conflicts=result.integrity_conflicts, quarantined=result.quarantined
            )
            if result.success:
                success(
                    "  Content writes applied: "
                    f"{result.rows_restored} rows across {result.tables_restored} tables"
                )
            else:
                warn(f"  Content restore completed with errors: {len(result.errors)}")
                for issue in result.errors[:10]:
                    console.print(f"  [dim]{issue}[/dim]")
            return result.success
        except Exception as exc:
            error(f"  Content restore failed: {exc}")
            return False

    return _restore()


def _restore_graph_payload(
    backup_dict: dict[str, object], org_id: str, *, clean: bool, stays: WhatStays | None = None
) -> bool:
    """Restore graph data from a decoded archive payload."""

    @run_async
    async def _restore() -> bool:
        from sibyl.cli.db import (
            _coerce_graph_backup_data,
            _prepare_graph_runtime_async,
            report_what_was_skipped,
            warn_if_nothing_came_back,
            warn_of_waiting_rows,
        )
        from sibyl_core.tools.admin import restore_backup

        try:
            backup_data = _coerce_graph_backup_data(backup_dict, org_id)
            await _prepare_graph_runtime_async(org_id, clean=False)

            result = await restore_backup(
                backup_data,
                organization_id=org_id,
                skip_existing=not clean,
                clean=clean,
                stays=stays,
            )

            _report_restore_integrity(
                integrity_conflicts=result.integrity_conflicts, quarantined=result.quarantined
            )
            if result.success:
                if not warn_if_nothing_came_back(result, archived=backup_data.entity_count):
                    success(
                        f"  Graph writes applied: {result.entities_restored} entities, "
                        f"{result.relationships_restored} relationships"
                    )
            else:
                warn(f"  Graph restore completed with errors: {len(result.errors)}")
                for issue in result.errors[:10]:
                    console.print(f"  [dim]{escape(issue)}[/dim]")

            report_what_was_skipped(result)
            await warn_of_waiting_rows(org_id)
            return result.success
        except Exception as exc:
            error(f"  Graph restore failed: {exc}")
            return False

    return _restore()


def _bootstrap_surreal_runtimes() -> None:
    """Bootstrap SCHEMAFULL tables + indexes in surreal auth and content namespaces.

    Runs unconditionally during import so namespaces are queryable even when the
    archive carries no auth or content payload to restore. Without this, surreal
    lazily creates SCHEMALESS tables on first insert and search surfaces fail
    with "table does not exist" or return zero results.
    """
    from sibyl.persistence.surreal.auth import build_surreal_auth_client
    from sibyl.persistence.surreal.content import build_surreal_content_client
    from sibyl_core.backends.surreal import bootstrap_auth_schema, bootstrap_content_schema

    @run_async
    async def _bootstrap() -> None:
        info("Bootstrapping Surreal auth schema...")
        await bootstrap_auth_schema(build_surreal_auth_client(), reset=False)
        info("Bootstrapping Surreal content schema...")
        await bootstrap_content_schema(build_surreal_content_client(), reset=False)

    _bootstrap()


@app.command("check")
def check_archive(
    source: Annotated[Path, typer.Argument(help="Archive .tar.gz or directory to inspect")],
) -> None:
    """Validate an archive and print its manifest summary."""
    archive = _load_valid_archive(source)

    manifest = archive.manifest
    info(f"Archive: {source}")
    info(f"Version: {manifest.version}")
    info(f"Source store: {manifest.source_store}")
    info(f"Organization: {manifest.organization_id or 'unknown'}")
    info(f"Created: {manifest.created_at or 'unknown'}")

    for name, file_manifest in sorted(manifest.files.items()):
        info(
            f"  {name} ({file_manifest.kind}, {file_manifest.size_bytes} bytes, {file_manifest.sha256[:12]})"
        )

    graph_payload = graph_payload_from_archive(archive)
    if graph_payload is not None:
        effective_counts = effective_graph_counts(graph_payload)
        info(
            "Graph counts: "
            f"{graph_payload.get('entity_count', len(graph_payload.get('entities', [])))} entities, "
            f"{graph_payload.get('relationship_count', len(graph_payload.get('relationships', [])))} relationships, "
            f"{graph_payload.get('episode_count', len(graph_payload.get('episodes', [])))} episodes, "
            f"{graph_payload.get('mention_count', len(graph_payload.get('mentions', [])))} mentions"
        )
        if effective_counts["relationship_count"] != int(
            graph_payload.get("relationship_count", len(graph_payload.get("relationships", [])))
        ) or effective_counts["mention_count"] != int(
            graph_payload.get("mention_count", len(graph_payload.get("mentions", [])))
        ):
            info(
                "Effective restore counts: "
                f"{effective_counts['entity_count']} entities, "
                f"{effective_counts['relationship_count']} relationships, "
                f"{effective_counts['episode_count']} episodes, "
                f"{effective_counts['mention_count']} mentions"
            )

    auth_payload = auth_payload_from_archive(archive)
    if auth_payload is not None:
        row_counts = auth_payload.get("row_counts", {})
        total_rows = int(auth_payload.get("total_rows") or sum(int(v) for v in row_counts.values()))
        info(f"Auth tables: {len(row_counts)} tables, {total_rows} rows")

    content_payload = content_payload_from_archive(archive)
    if content_payload is not None:
        row_counts = content_payload.get("row_counts", {})
        total_rows = int(
            content_payload.get("total_rows") or sum(int(v) for v in row_counts.values())
        )
        info(f"Content tables: {len(row_counts)} tables, {total_rows} rows")
    success("Archive validation passed")


@app.command("export")
def export_archive(
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="Output archive path"),
    ] = Path("sibyl_migration.tar.gz"),
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID for graph export"),
    ] = "",
    include_database_dump: Annotated[
        bool,
        typer.Option(
            "--include-database-dump/--no-include-database-dump",
            "--include-postgres/--no-include-postgres",
            help="Deprecated no-op; retained postgres.sql payloads are import-only",
        ),
    ] = False,
    include_graph: Annotated[
        bool,
        typer.Option("--include-graph/--skip-graph", help="Include graph runtime export"),
    ] = True,
    include_auth: Annotated[
        bool,
        typer.Option("--include-auth/--skip-auth", help="Include auth/RBAC snapshot"),
    ] = True,
    include_content: Annotated[
        bool,
        typer.Option(
            "--include-content/--skip-content", help="Include content/operations snapshot"
        ),
    ] = True,
    allow_empty: Annotated[
        bool,
        typer.Option(
            "--allow-empty",
            help="Permit an archive whose included payloads contain zero rows "
            "and zero entities (the default refuses, because an empty export "
            "usually means the CLI is pointed at the wrong store)",
        ),
    ] = False,
) -> None:
    """Export a manifest-driven migration archive from the active store."""
    del include_database_dump

    if not include_graph and not include_auth and not include_content:
        error(
            "Select at least one supported payload: "
            "--include-graph, --include-auth, or --include-content"
        )
        raise typer.Exit(code=1)

    if include_graph:
        org_id = _resolve_export_org_id(org_id)

    files: dict[str, bytes] = {}
    file_metadata: dict[str, dict[str, object]] = {}
    archive_metadata: dict[str, object] = {}

    if include_graph:
        info(f"Exporting graph runtime from {settings.store} store...")
        graph_payload, graph_bytes = _load_graph_export(org_id)
        effective_counts = effective_graph_counts(graph_payload)
        files[GRAPH_FILENAME] = graph_bytes
        file_metadata[GRAPH_FILENAME] = {
            "kind": "graph",
            "entity_count": int(graph_payload.get("entity_count", 0)),
            "relationship_count": int(graph_payload.get("relationship_count", 0)),
            "episode_count": int(graph_payload.get("episode_count", 0)),
            "mention_count": int(graph_payload.get("mention_count", 0)),
            "effective_relationship_count": effective_counts["relationship_count"],
            "effective_mention_count": effective_counts["mention_count"],
        }
        archive_metadata["graph_entity_count"] = int(graph_payload.get("entity_count", 0))
        archive_metadata["graph_relationship_count"] = int(
            graph_payload.get("relationship_count", 0)
        )
        archive_metadata["graph_episode_count"] = int(graph_payload.get("episode_count", 0))
        archive_metadata["graph_mention_count"] = int(graph_payload.get("mention_count", 0))
        archive_metadata["graph_effective_relationship_count"] = effective_counts[
            "relationship_count"
        ]
        archive_metadata["graph_effective_mention_count"] = effective_counts["mention_count"]

    auth_export: tuple[dict[str, object], bytes] | None = None
    content_export: tuple[dict[str, object], bytes] | None = None
    if include_auth and include_content:
        auth_export, content_export = _load_runtime_exports(
            org_id=org_id or None,
            include_auth=True,
            include_content=True,
        )

    if include_auth:
        info(f"Exporting auth/RBAC snapshot from {settings.auth_store} auth runtime...")
        if auth_export is None:
            auth_export = _load_auth_export()
        auth_payload, auth_bytes = auth_export
        row_counts = dict(auth_payload.get("row_counts", {}))
        files[AUTH_FILENAME] = auth_bytes
        file_metadata[AUTH_FILENAME] = {
            "kind": "auth",
            "table_count": len(row_counts),
            "total_rows": int(auth_payload.get("total_rows", 0)),
        }
        archive_metadata["auth_table_count"] = len(row_counts)
        archive_metadata["auth_total_rows"] = int(auth_payload.get("total_rows", 0))

    if include_content:
        info(f"Exporting content/operations snapshot from {settings.store} content runtime...")
        if content_export is None:
            content_export = _load_content_export(org_id or None)
        content_payload, content_bytes = content_export
        row_counts = dict(content_payload.get("row_counts", {}))
        files[CONTENT_FILENAME] = content_bytes
        file_metadata[CONTENT_FILENAME] = {
            "kind": "content",
            "table_count": len(row_counts),
            "total_rows": int(content_payload.get("total_rows", 0)),
        }
        archive_metadata["content_table_count"] = len(row_counts)
        archive_metadata["content_total_rows"] = int(content_payload.get("total_rows", 0))

    exported_total = (
        int(archive_metadata.get("graph_entity_count", 0))
        + int(archive_metadata.get("auth_total_rows", 0))
        + int(archive_metadata.get("content_total_rows", 0))
    )
    if exported_total == 0 and not allow_empty:
        error(
            "Export produced zero entities and zero rows across every included "
            "payload. This almost always means the CLI resolved an empty or "
            "wrong store (check SIBYL_SURREAL_URL and credentials match the "
            "running server). Pass --allow-empty to export anyway."
        )
        raise typer.Exit(code=1)

    from sibyl_core.migrate.archive_lineage import seal_archive_lineage

    sealed_graph, sealed_content, lineage_report = seal_archive_lineage(
        json.loads(files[GRAPH_FILENAME]) if GRAPH_FILENAME in files else None,
        json.loads(files[CONTENT_FILENAME]) if CONTENT_FILENAME in files else None,
    )
    for name, sealed_payload in (
        (GRAPH_FILENAME, sealed_graph),
        (CONTENT_FILENAME, sealed_content),
    ):
        if sealed_payload is not None:
            files[name] = (json.dumps(sealed_payload, indent=2, default=str) + "\n").encode()
    archive_metadata["lineage_validation"] = lineage_report

    manifest = build_manifest(
        organization_id=org_id,
        source_store=settings.store,
        files=files,
        file_metadata=file_metadata,
        metadata=archive_metadata,
    )
    write_archive(output, manifest=manifest, files=files)

    success(f"Migration archive written to {output}")


@app.command("import")
def import_archive(
    source: Annotated[Path, typer.Argument(help="Archive .tar.gz or directory to import")],
    source_type: Annotated[
        ArchiveSourceType,
        typer.Option("--source-type", help="Required archive source type for restore policy"),
    ],
    target_mode: Annotated[
        ArchiveTargetMode,
        typer.Option("--target-mode", help="Required restore target mode for policy checks"),
    ],
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID override"),
    ] = "",
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation")] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print the restore review without writing data"),
    ] = False,
    clean: Annotated[
        bool,
        typer.Option("--clean", help="Clear the target graph before import"),
    ] = False,
    restore_graph: Annotated[
        bool,
        typer.Option("--restore-graph/--skip-graph", help="Restore graph payload"),
    ] = True,
    restore_auth: Annotated[
        bool,
        typer.Option(
            "--restore-auth/--skip-auth", help="Restore auth payload into Surreal auth storage"
        ),
    ] = True,
    restore_content: Annotated[
        bool,
        typer.Option(
            "--restore-content/--skip-content",
            help="Restore content payload into Surreal content storage",
        ),
    ] = True,
    global_content_scope: Annotated[
        bool,
        typer.Option(
            "--global-content-scope",
            help="Explicitly permit restoring all organizations in the content namespace",
        ),
    ] = False,
) -> None:
    """Import a manifest archive or API backup into the active store."""
    archive = _load_valid_archive(source)
    if (
        "backup_metadata" in archive.manifest.metadata
        and org_id
        and org_id != archive.manifest.organization_id
    ):
        error("API backup restore cannot override its organization")
        raise typer.Exit(code=1)
    effective_org_id = (
        _resolve_org_id(org_id, archive.manifest.organization_id) if restore_graph else ""
    )

    if restore_graph and GRAPH_FILENAME not in archive.files:
        error("Archive does not contain graph.json")
        raise typer.Exit(code=1)
    _warn_if_auth_payload_skipped(archive=archive, restore_auth=restore_auth)
    _warn_if_content_payload_skipped(archive=archive, restore_content=restore_content)
    _print_archive_restore_review(
        archive=archive,
        source_type=source_type,
        target_mode=target_mode,
        restore_graph=restore_graph,
        restore_auth=restore_auth,
        restore_content=restore_content,
    )

    if dry_run:
        success("Archive import dry run complete")
        return

    if not yes:
        warn("This will import archive data into the active runtime.")
        if not typer.confirm("Continue?"):
            info("Cancelled")
            return

    _bootstrap_surreal_runtimes()

    restore_content = restore_content and CONTENT_FILENAME in archive.files
    content = content_payload_from_archive(archive) if restore_content else None
    stays: WhatStays | None = None
    left_alone: set[str] = set()
    if clean and content is not None:
        graph = json.loads(archive.files[GRAPH_FILENAME]) if restore_graph else None
        try:
            stays, left_alone = _what_stays(
                graph, effective_org_id, content_org_id=content.get("organization_id")
            )
        except Exception as exc:
            error(f"Import failed before anything was written: {exc}")
            raise typer.Exit(code=1) from exc

    if restore_auth and AUTH_FILENAME in archive.files:
        info("Restoring auth payload into Surreal auth storage...")
        payload = auth_payload_from_archive(archive)
        if payload is None or not _restore_auth_payload(payload, clean=clean):
            error("Auth import failed")
            raise typer.Exit(code=1)

    if restore_content:
        info("Restoring content payload into Surreal content storage...")
        if content is None or not _restore_content_payload(
            content, clean=clean, global_scope=global_content_scope, left_alone=left_alone
        ):
            error("Content import failed")
            raise typer.Exit(code=1)

    if restore_graph:
        info(f"Restoring graph payload into {settings.store} store...")
        payload = json.loads(archive.files[GRAPH_FILENAME].decode("utf-8"))
        if not _restore_graph_payload(payload, effective_org_id, clean=clean, stays=stays):
            error("Graph import failed")
            raise typer.Exit(code=1)

    success("Archive import complete")


@app.command("verify")
def verify_archive(
    source: Annotated[Path, typer.Argument(help="Archive .tar.gz or directory to verify")],
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID override"),
    ] = "",
    sample_size: Annotated[
        int,
        typer.Option("--sample-size", help="How many entity IDs to spot-check"),
    ] = 10,
) -> None:
    """Verify an archive against the active runtime."""
    archive = _load_valid_archive(source)
    effective_org_id = _resolve_org_id(org_id, archive.manifest.organization_id)

    @run_async
    async def _verify() -> None:
        if org_id:
            await _refuse_unknown_org(org_id)
        result = await verify_graph_archive(
            archive,
            organization_id=effective_org_id,
            sample_size=sample_size,
        )
        _print_verify_summary(result)
        success("Archive verification passed")

    _verify()


async def _org_ids_to_migrate(requested_org_id: str) -> list[str]:
    """Resolve a data migration's org scope: one explicit org, or all of them.

    Unlike the archive commands, a data migration is meant to sweep every org,
    so an omitted ``--org-id`` fans out across the whole auth runtime instead of
    forcing a single choice.

    Awaited inside the migration's own event loop. The shared auth client keeps
    its sockets on the loop that opened them, so a list read in a loop of its
    own would leave the migration a client it cannot use.
    """
    if requested_org_id:
        await _refuse_unknown_org(requested_org_id, needs_accounts=True)
        return [requested_org_id]

    from sibyl.persistence import organization_runtime

    org_ids = await organization_runtime.list_org_ids()
    if not org_ids:
        error("No organizations found in the active auth runtime")
        raise typer.Exit(code=1)
    info(f"No --org-id supplied; sweeping all {len(org_ids)} organization(s)")
    return org_ids


@contextmanager
def _no_server_on_an_embedded_store(*, writes: bool) -> Generator[Path | None]:
    """Refuse to work on the files of an embedded database that a server has open.

    Gives the folder of the files, or None for a database behind a server. A
    migration that writes is also refused while an earlier version's damage to
    the search indexes is there, because it can fail halfway at a broken one.
    """
    from sibyl.embedded import EmbeddedStoreInUseError, embedded_store_lock
    from sibyl_core.backends.surreal.embedded_indexes import rebuild_command, repair_is_due

    try:
        with embedded_store_lock(settings.resolved_surreal_url) as folder:
            if writes and folder is not None and repair_is_due(folder):
                error(
                    "Sibyl 1.9.0 or earlier damaged the search indexes, and this could stop "
                    "halfway at one of them, so repair them first:"
                )
                console.print(
                    f"  {rebuild_command(folder)}", soft_wrap=True, markup=False, highlight=False
                )
                raise typer.Exit(code=1)
            yield folder
    except EmbeddedStoreInUseError as refused:
        error(str(refused))
        raise typer.Exit(code=1) from None


async def _graph_to_migrate(group_id: str, *, dry_run: bool) -> SurrealGraphClient | None:
    """One organization's graph, or None when a dry run finds that it has none.

    Only a run that writes prepares the schema. A dry run leaves the store as it
    is, so an operator can count with a new version what a server that is still
    on an older one has stored.
    """
    from sibyl_core.backends.surreal.schema_invariants import fetch_table_definitions
    from sibyl_core.services.graph import get_surreal_graph_client, prepare_graph_schema

    client = await get_surreal_graph_client(group_id)
    if not dry_run:
        await prepare_graph_schema(client)
    elif "entity" not in await fetch_table_definitions(client.execute_query):
        info(f"  {group_id}: nothing stored yet")
        return None
    return client


@app.command("collapse-epics")
def collapse_epics(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID; omit to sweep every org"),
    ] = "",
    reverse: Annotated[
        bool,
        typer.Option("--reverse", help="Restore epics from previously converted tasks"),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run/--apply",
            help="Report counts without writing (default); --apply performs the migration",
        ),
    ] = True,
) -> None:
    """Collapse standalone epics into the task tree (W14), or reverse it.

    Forward rewrites each ``epic`` entity into a ``task`` in place (same record
    id), maps its status, stashes the original epic status for reversibility,
    and repoints every child task onto ``parent_task_id`` while keeping
    ``epic_id`` intact. ``--reverse`` restores the epics and clears the child
    parent pointers. Both directions are idempotent and atomic per org. An epic
    that somebody changes during the run is left for the next one.

    Runs as a dry run by default; pass ``--apply`` to write changes.
    """
    from sibyl_core.migrate.collapse_epics import collapse_epics_in_org

    if dry_run:
        warn("DRY RUN - no changes will be made (pass --apply to write)")
    direction = "reverse (tasks -> epics)" if reverse else "forward (epics -> tasks)"
    info(f"Collapse-epics direction: {direction}")

    @run_async
    async def _collapse() -> bool:
        total_epics = 0
        total_children = 0
        any_error = False
        for group_id in await _org_ids_to_migrate(org_id):
            client = await _graph_to_migrate(group_id, dry_run=dry_run)
            if client is None:
                continue
            result = await collapse_epics_in_org(
                client,
                group_id=group_id,
                reverse=reverse,
                dry_run=dry_run,
            )
            verb = "would change" if dry_run else "changed"
            if result.success:
                info(
                    f"  {group_id}: {verb} {result.epics_converted} "
                    f"{'tasks' if reverse else 'epics'}, "
                    f"{result.children_repointed} children"
                )
            else:
                any_error = True
                warn(f"  {group_id}: failed")
                for issue in result.errors[:5]:
                    console.print(f"    [dim]{issue}[/dim]")
            if result.epics_left:
                warn(f"  {group_id}: {result.epics_left} epic(s) were not reached; run it again")
            total_epics += result.epics_converted
            total_children += result.children_repointed

        noun = "tasks restored to epics" if reverse else "epics collapsed to tasks"
        if dry_run:
            info(f"Would convert {total_epics} {noun}; repoint {total_children} children")
        else:
            success(f"Converted {total_epics} {noun}; repointed {total_children} children")
        return not any_error

    with _no_server_on_an_embedded_store(writes=not dry_run):
        finished = _collapse()
    if not finished:
        raise typer.Exit(code=1)


def _breakdown(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))


def _how_to_get_an_owner(slug: str) -> str:
    return (
        "    This organization has no owner. Make a member its owner and run this again: "
        f"sibyld bootstrap org --name <name> --slug {slug} --owner-email <their email> "
        "--skip-memory-space. That also makes them an administrator of this server"
    )


def _print_what_runs(*, reverse: bool, dry_run: bool) -> None:
    """Say which version of the scope backfill runs, and what it will do."""
    # Beside an older server it is easy to run that one's command by mistake.
    info(f"sibyld {get_version()}")
    if dry_run:
        warn("DRY RUN - no changes will be made (pass --apply to write)")
    else:
        warn("APPLYING - this rewrites the access-control field on real rows")
    info(f"Scope backfill direction: {'reverse (unstamp)' if reverse else 'forward (stamp)'}")


def _print_audiences(group_id: str, result: ScopeBackfillResult) -> None:
    """Say who reads the rows that a scope backfill found."""
    from sibyl_core.migrate import scope_backfill as backfill

    rules = {
        backfill.SOURCE_OLD_COPY: "the audience they named in the oldest format",
        backfill.SOURCE_RAW_CAPTURE: "the audience of their raw capture",
        backfill.SOURCE_TASK: "the audience of their task",
        backfill.SOURCE_SOURCE_MEMORY: "the audience of the memory they came from",
        backfill.SOURCE_CRAWLER: "the whole organization, as crawled pages",
        backfill.SOURCE_DERIVED_PROJECT: "their project's members",
        backfill.SOURCE_RECORDED_WRITER: "the person who wrote them",
        backfill.SOURCE_ORGANIZATION_OWNER: "the organization's owner",
    }
    info(f"  {group_id}: {'would stamp' if result.dry_run else 'stamped'} {result.stamped} row(s)")
    for rule, label in rules.items():
        if by_type := result.stamped_by_rule.get(rule):
            info(f"    {sum(by_type.values())} for {label} ({_breakdown(by_type)})")
    if result.repaired:
        info(f"    {result.repaired} of them were private with no owner on the row")
    if by_type := result.kept_by_bots:
        info(
            f"    {sum(by_type.values())} of them go to the bot that wrote them, "
            f"and no person reads those ({_breakdown(by_type)})"
        )


def _print_opened(group_id: str, counted: UnopenedRows, *, dry_run: bool) -> None:
    """Say what the members can open once a scope backfill has run, and why not the rest."""
    from sibyl_core.migrate import scope_backfill as backfill, unopened_rows

    readers = {
        unopened_rows.EVERY_MEMBER: "read by every member",
        unopened_rows.SOME_MEMBERS: "read only by members who can open their project and "
        "what they came from",
        unopened_rows.NO_MEMBER: "read by nobody, and part of the counts below",
    }
    if said := counted.said_organization:
        total = sum(sum(by_type.values()) for by_type in said.values())
        info(f"  {group_id}: {total} row(s) already said organization")
        for who, label in readers.items():
            if by_type := said.get(who):
                info(f"    {sum(by_type.values())} {label} ({_breakdown(by_type)})")
    reasons = {
        backfill.LEFT_NEEDS_OWNER: "no writer, and no owner chosen to take them",
        backfill.LEFT_PRIVATE_WITHOUT_OWNER: "kept private, and nothing says by whom",
        backfill.LEFT_PROJECT_UNREADABLE: "what says who reads them is damaged: a project_id "
        "that is not text, or an old copy of their data that can't be read",
        unopened_rows.READER_GONE: "private to somebody who can't open them any more, "
        "and still theirs",
        unopened_rows.NOBODY_IN_SCOPE: "a scope that lets nobody in",
        unopened_rows.SOURCE_CLOSED: "the capture or memory they came from is gone, "
        "retired, or closed to their readers",
    }
    would_stay = "would stay" if dry_run else "stay"
    info(f"  {group_id}: {counted.total} row(s) {would_stay} unreadable")
    for reason, label in reasons.items():
        if by_type := counted.by_reason.get(reason):
            warn(f"    {sum(by_type.values())}: {label} ({_breakdown(by_type)})")
    if by_type := counted.retired:
        info(
            f"  {group_id}: {sum(by_type.values())} more row(s) were corrected or replaced, "
            f"and are hidden for that ({_breakdown(by_type)})"
        )


def _print_uncounted(group_id: str, problem: Exception, *, dry_run: bool) -> None:
    """Say that the count of unreadable rows broke off, and what that leaves to do."""
    reason = escape(str(problem) or type(problem).__name__)
    if dry_run:
        error(f"  {group_id}: could not count the rows that would stay unreadable: {reason}")
        error("    Nothing was written. Run it again")
    else:
        warn(f"  {group_id}: could not count the rows that stay unreadable: {reason}")
        warn("    The migration is done, and every row counted above was written")
        warn(f"    To count again: sibyld migrate scope-backfill --org-id {group_id}")


@app.command("scope-backfill")
def scope_backfill(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID; omit to sweep every org"),
    ] = "",
    owner: Annotated[
        str,
        typer.Option(
            "--owner",
            help="User ID of the owner who gets rows nobody else can be found for; "
            "needed when an organization has several owners",
        ),
    ] = "",
    reverse: Annotated[
        bool,
        typer.Option("--reverse", help="Undo the stamps this migration wrote"),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run/--apply",
            help="Report counts without writing (default); --apply performs the migration",
        ),
    ] = True,
) -> None:
    """Give every graph row that says nothing about its readers an audience.

    A row with neither a scope nor a project is served only to the person
    recorded as its writer, and to nobody when no person is recorded. This finds
    the audience each one was written for: its raw capture's, then the audience
    of the task or memory it belongs to, the whole organization for a crawled
    page, its project's members, its writer, and last the organization's owner.
    A writer counts while they are in the organization. What somebody kept
    private never goes to the owner, and neither does a memory whose capture is
    gone: once its writer has left, nobody reads it, and the count says so.

    Nothing is deleted, and --reverse puts the earlier values back, except on a
    row that somebody moved since. Runs as a dry run by default; pass --apply to
    write changes.
    """
    from sibyl.core_runtime_ports import install_core_runtime_ports
    from sibyl.persistence.row_captures import StoredRowCaptures
    from sibyl.persistence.row_owners import resolve_row_owners
    from sibyl.services.row_readers import member_readers
    from sibyl_core.backends.surreal.schema_invariants import fetch_table_definitions
    from sibyl_core.migrate import scope_backfill as backfill
    from sibyl_core.migrate.unopened_rows import count_unopened_rows

    if owner and not org_id:
        raise typer.BadParameter("--owner names one organization's owner; pass --org-id with it")
    # What the server derived from a capture opens only while its author may
    # still read that capture, and this is what looks the author up.
    install_core_runtime_ports()
    _print_what_runs(reverse=reverse, dry_run=dry_run)

    async def _count_unopened(
        client: SurrealGraphClient, group_id: str, who: RowOwners, result: ScopeBackfillResult
    ) -> None:
        if "memory_derivations" not in await fetch_table_definitions(client.execute_query):
            # Only a dry run gets here, and the server can't open a derived row
            # without this table, so every one of them would count as unreadable.
            warn(
                f"  {group_id}: this graph is older than 1.4. Start the new version on it "
                "before you count which rows stay unreadable"
            )
            return
        counted = await count_unopened_rows(
            client,
            group_id=group_id,
            readers=await member_readers(group_id, who),
            backfill=result,
        )
        _print_opened(group_id, counted, dry_run=dry_run)

    async def _backfill_org(group_id: str) -> bool:
        who = await resolve_row_owners(group_id)
        if owner and owner not in who.owners:
            error(f"  {group_id}: {owner} is not an owner of this organization")
            if not who.owners:
                warn(_how_to_get_an_owner(who.slug))
            return False
        taker = owner or (who.owners[0] if len(who.owners) == 1 else None)
        client = await _graph_to_migrate(group_id, dry_run=dry_run)
        if client is None:
            return True
        result = await backfill.backfill_entity_scope_in_org(
            client,
            group_id=group_id,
            captures=StoredRowCaptures(group_id),
            members=who.members,
            bots=who.bots,
            owner=taker,
            dry_run=dry_run,
            reverse=reverse,
        )
        if not result.success:
            warn(f"  {group_id}: failed after {result.scanned} row(s)")
            for issue in result.errors[:5]:
                console.print(f"    [dim]{issue}[/dim]")
            # Writes commit per batch, so a failure is not a no-op.
            if not dry_run:
                warn("    batches written before the failure stand; run it again")
            return False
        if result.outstanding:
            warn(f"  {group_id}: {result.outstanding} row(s) were not reached; run it again")
        if reverse:
            info(f"  {group_id}: {'would revert' if dry_run else 'reverted'} {result.reverted}")
            if moved := result.moved_since:
                info(f"  {group_id}: {moved} row(s) were moved since and keep their readers")
            return True

        _print_audiences(group_id, result)
        try:
            await _count_unopened(client, group_id, who, result)
        except Exception as exc:
            # The run stands without its count, so only a dry run fails with it.
            _print_uncounted(group_id, exc, dry_run=dry_run)
            finished = not dry_run
        else:
            finished = True
        if not result.needs_owner:
            return finished
        if who.owners:
            warn(f"    This organization's owners are: {', '.join(who.owners)}")
            warn(f"    Choose who takes them: --org-id {group_id} --owner <user ID>")
        else:
            warn(_how_to_get_an_owner(who.slug))
        return finished and dry_run

    @run_async
    async def _backfill() -> bool:
        finished = [await _backfill_org(group_id) for group_id in await _org_ids_to_migrate(org_id)]
        return all(finished)

    with _no_server_on_an_embedded_store(writes=not dry_run):
        finished = _backfill()
    if not finished:
        raise typer.Exit(code=1)


@app.command("retire-shared")
def retire_shared(
    org_id: Annotated[str, typer.Option("--org-id", help="Organization UUID")],
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run/--apply", help="Preview by default; apply verified team mappings"),
    ] = True,
) -> None:
    """Map legacy shared captures to verified teams and tombstone exceptions.

    Scope keys must already be canonical same-organization team UUIDs. The
    retained capture principal must have current organization and team access
    (organization owners and admins have team access). Captures without that
    proof are retained as tombstones; their IDs, raw bytes and provenance stay
    intact. The JSON receipt records every decision and revision conflict.
    """
    from dataclasses import asdict
    from uuid import UUID

    from sibyl.persistence.shared_scope_retirement import resolve_shared_scope_retirement_authority
    from sibyl_core.migrate.shared_scope_retirement import retire_shared_captures

    try:
        organization_id = str(UUID(org_id))
    except ValueError as exc:
        raise typer.BadParameter("org-id must be a UUID") from exc

    async def authority():
        return await resolve_shared_scope_retirement_authority(organization_id)

    @run_async
    async def _retire() -> bool:
        receipt = await retire_shared_captures(
            organization_id=organization_id,
            authority_provider=authority,
            dry_run=dry_run,
        )
        console.print_json(data={"success": receipt.success, **asdict(receipt)})
        return receipt.success

    if not _retire():
        raise typer.Exit(code=1)
