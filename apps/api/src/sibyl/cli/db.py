"""Database operations CLI commands.

Commands for backup, restore, and database management.
"""

import asyncio
import json
import signal
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Protocol

import typer

from sibyl.cli.common import (
    ELECTRIC_PURPLE,
    ERROR_RED,
    NEON_CYAN,
    SUCCESS_GREEN,
    console,
    error,
    exit_on_db_error,
    info,
    print_db_hint,
    print_json,
    run_async,
    success,
    warn,
)

if TYPE_CHECKING:
    from sibyl_core.services.embedding_sweep import OwedVectors
    from sibyl_core.tools.admin import RestoreResult

app = typer.Typer(
    name="db",
    help="Database operations",
    no_args_is_help=True,
)


def _first_count(rows: object) -> int:
    if not isinstance(rows, list) or not rows:
        return 0
    row = rows[0]
    if isinstance(row, dict):
        value = row.get("count") or row.get("deleted")
        return value if isinstance(value, int) else 0
    if isinstance(row, list | tuple) and row:
        value = row[0]
        return value if isinstance(value, int) else 0
    return 0


def _first_mapping(rows: object) -> dict[str, object]:
    if isinstance(rows, Mapping):
        return dict(rows)
    if isinstance(rows, list) and rows and isinstance(rows[0], Mapping):
        return dict(rows[0])
    return {}


def _normalize_rows(rows: object) -> list[dict[str, object]]:
    if not isinstance(rows, list):
        return []
    return [dict(row) for row in rows if isinstance(row, Mapping)]


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _extract_definitions(value: object) -> list[dict[str, str]]:
    if isinstance(value, Mapping):
        return [
            {"name": str(name), "definition": str(definition)}
            for name, definition in sorted(value.items(), key=lambda item: str(item[0]))
        ]
    if isinstance(value, list):
        definitions: list[dict[str, str]] = []
        for item in value:
            if isinstance(item, Mapping):
                name = item.get("name") or item.get("id")
                definition = item.get("definition") or item.get("sql") or item
                definitions.append({"name": str(name or ""), "definition": str(definition)})
            else:
                definitions.append({"name": "", "definition": str(item)})
        return definitions
    return []


def _extract_table_names(db_info: Mapping[str, object]) -> list[str]:
    tables = db_info.get("tables")
    if isinstance(tables, Mapping):
        return sorted(str(table) for table in tables)
    return []


async def _safe_execute(
    client: Any, query: str, **params: object
) -> tuple[object | None, str | None]:
    try:
        return await client.execute_query(query, **params), None
    except Exception as exc:  # pragma: no cover - exercised through command behavior
        return None, str(exc)


async def _collect_table_inventory(client: Any, tables: tuple[str, ...]) -> list[dict[str, object]]:
    inventory: list[dict[str, object]] = []
    for table in tables:
        count_rows, count_error = await _safe_execute(
            client,
            f"SELECT count() AS count FROM {table} GROUP ALL;",  # noqa: S608
        )
        info_rows, info_error = await _safe_execute(
            client,
            f"INFO FOR TABLE {table};",
        )
        table_info = _first_mapping(info_rows)
        entry: dict[str, object] = {
            "name": table,
            "count": None if count_error else _first_count(count_rows),
            "indexes": _extract_definitions(table_info.get("indexes")),
        }
        if count_error:
            entry["count_error"] = count_error
        if info_error:
            entry["info_error"] = info_error
        inventory.append(entry)
    return inventory


async def _collect_schema_versions(client: Any) -> list[dict[str, object]]:
    rows, error_text = await _safe_execute(
        client,
        """
        SELECT name, version, embedding_dimension, migrations
        FROM schema_version
        ORDER BY name;
        """,
    )
    if error_text:
        return [{"error": error_text}]
    return _normalize_rows(rows)


async def _collect_plane_inventory(
    client: Any,
    *,
    tables: tuple[str, ...],
) -> dict[str, object]:
    db_info_rows, error_text = await _safe_execute(client, "INFO FOR DB;")
    db_info = _first_mapping(db_info_rows)
    inventory: dict[str, object] = {
        "tables": await _collect_table_inventory(client, tables),
        "schema_versions": await _collect_schema_versions(client),
        "defined_tables": _extract_table_names(db_info),
        "table_definitions": _extract_definitions(db_info.get("tables")),
    }
    if error_text:
        inventory["info_error"] = error_text
    return inventory


async def _collect_orphan_counts(
    client: Any,
    checks: tuple[tuple[str, str], ...],
    *,
    org_id: str,
) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for name, query in checks:
        rows, error_text = await _safe_execute(client, query, org_id=org_id)
        entry: dict[str, object] = {"name": name, "count": 0 if error_text else _first_count(rows)}
        if error_text:
            entry["error"] = error_text
        results.append(entry)
    return results


def _configured_vector_indexes() -> list[dict[str, object]]:
    from sibyl_core.backends.surreal.content_schema import EMBEDDING_DIM as CONTENT_EMBEDDING_DIM
    from sibyl_core.backends.surreal.schema import (
        EMBEDDING_DIM as GRAPH_EMBEDDING_DIM,
        EMBEDDING_VECTOR_FIELDS,
    )

    vectors: list[dict[str, object]] = [
        {
            "plane": "content",
            "table": "document_chunks",
            "field": "embedding",
            "index": "idx_document_chunks_embedding",
            "dimension": CONTENT_EMBEDDING_DIM,
            "definition": (
                "DEFINE INDEX idx_document_chunks_embedding ON document_chunks FIELDS embedding "
                f"HNSW DIMENSION {CONTENT_EMBEDDING_DIM} DIST COSINE TYPE F32 EFC 150 M 12"
            ),
        }
    ]
    vectors.extend(
        {
            "plane": "graph",
            "table": vector_field.table,
            "field": vector_field.field,
            "index": vector_field.index,
            "dimension": GRAPH_EMBEDDING_DIM,
            "definition": vector_field.index_definition(GRAPH_EMBEDDING_DIM).definition,
        }
        for vector_field in EMBEDDING_VECTOR_FIELDS
    )
    return vectors


def _zero_vector(dimensions: int) -> list[float]:
    return [0.0] * max(int(dimensions), 1)


def _split_probe_values(raw: str, *, fallback: str | None = None) -> tuple[str, ...]:
    values = tuple(value.strip() for value in raw.split(",") if value.strip())
    if values:
        return values
    return (fallback,) if fallback is not None else ()


_AUTH_ORPHAN_CHECKS = (
    (
        "organization_members_missing_organization",
        """
        SELECT count() AS count FROM organization_members
        WHERE organization_id = $org_id
          AND organization_id NOT IN (SELECT VALUE uuid FROM organizations)
        GROUP ALL;
        """,
    ),
    (
        "organization_members_missing_user",
        """
        SELECT count() AS count FROM organization_members
        WHERE organization_id = $org_id
          AND user_id NOT IN (SELECT VALUE uuid FROM users)
        GROUP ALL;
        """,
    ),
    (
        "projects_missing_owner",
        """
        SELECT count() AS count FROM projects
        WHERE organization_id = $org_id
          AND owner_user_id != NONE
          AND owner_user_id NOT IN (SELECT VALUE uuid FROM users)
        GROUP ALL;
        """,
    ),
    (
        "project_members_missing_project",
        """
        SELECT count() AS count FROM project_members
        WHERE organization_id = $org_id
          AND project_id NOT IN (SELECT VALUE uuid FROM projects)
        GROUP ALL;
        """,
    ),
    (
        "project_members_missing_user",
        """
        SELECT count() AS count FROM project_members
        WHERE organization_id = $org_id
          AND user_id NOT IN (SELECT VALUE uuid FROM users)
        GROUP ALL;
        """,
    ),
)


_CONTENT_ORPHAN_CHECKS = (
    (
        "crawled_documents_missing_source",
        """
        SELECT count() AS count FROM crawled_documents
        WHERE source_id NOT IN (SELECT VALUE uuid FROM crawl_sources)
        GROUP ALL;
        """,
    ),
    (
        "document_chunks_missing_document",
        """
        SELECT count() AS count FROM document_chunks
        WHERE document_id NOT IN (SELECT VALUE uuid FROM crawled_documents)
        GROUP ALL;
        """,
    ),
    (
        "raw_captures_missing_source",
        """
        SELECT count() AS count FROM raw_captures
        WHERE organization_id = $org_id
          AND source_id != ''
          AND source_id NOT IN (SELECT VALUE uuid FROM crawl_sources)
        GROUP ALL;
        """,
    ),
)


_GRAPH_ORPHAN_CHECKS = (
    (
        "relates_to_missing_source",
        """
        SELECT count() AS count FROM relates_to
        WHERE group_id = $org_id
          AND in NOT IN (SELECT VALUE id FROM entity)
        GROUP ALL;
        """,
    ),
    (
        "relates_to_missing_target",
        """
        SELECT count() AS count FROM relates_to
        WHERE group_id = $org_id
          AND out NOT IN (SELECT VALUE id FROM entity)
        GROUP ALL;
        """,
    ),
    (
        "mentions_missing_episode",
        """
        SELECT count() AS count FROM mentions
        WHERE group_id = $org_id
          AND in NOT IN (SELECT VALUE id FROM episode)
        GROUP ALL;
        """,
    ),
    (
        "mentions_missing_entity",
        """
        SELECT count() AS count FROM mentions
        WHERE group_id = $org_id
          AND out NOT IN (SELECT VALUE id FROM entity)
        GROUP ALL;
        """,
    ),
)


async def collect_database_inventory(org_id: str) -> dict[str, object]:
    from sibyl.persistence.surreal.auth import build_surreal_auth_client
    from sibyl.persistence.surreal.content import build_surreal_content_client
    from sibyl_core.backends.surreal.auth_schema import AUTH_TABLES
    from sibyl_core.backends.surreal.content_schema import CONTENT_TABLES
    from sibyl_core.backends.surreal.schema import GRAPH_EDGES, GRAPH_TABLES
    from sibyl_core.services.graph import get_surreal_graph_client

    auth_client = build_surreal_auth_client()
    content_client = build_surreal_content_client()
    graph_client = None
    try:
        graph_client = await get_surreal_graph_client(org_id)
        return {
            "org_id": org_id,
            "auth": await _collect_plane_inventory(auth_client, tables=AUTH_TABLES),
            "content": await _collect_plane_inventory(content_client, tables=CONTENT_TABLES),
            "graph": await _collect_plane_inventory(
                graph_client,
                tables=(*GRAPH_TABLES, *GRAPH_EDGES),
            ),
            "orphans": {
                "auth": await _collect_orphan_counts(
                    auth_client,
                    _AUTH_ORPHAN_CHECKS,
                    org_id=org_id,
                ),
                "content": await _collect_orphan_counts(
                    content_client,
                    _CONTENT_ORPHAN_CHECKS,
                    org_id=org_id,
                ),
                "graph": await _collect_orphan_counts(
                    graph_client,
                    _GRAPH_ORPHAN_CHECKS,
                    org_id=org_id,
                ),
            },
            "vectors": _configured_vector_indexes(),
        }
    finally:
        for client in (auth_client, content_client, graph_client):
            if client is None:
                continue
            close = getattr(client, "close", None)
            if callable(close):
                await close()


async def collect_query_plan_probe_report(
    *,
    org_id: str,
    source_ids: tuple[str, ...],
    project_ids: tuple[str, ...],
    entity_types: tuple[str, ...],
    node_types: tuple[str, ...],
    query_text: str,
    limit: int,
    graph_embedding_dim: int,
    content_embedding_dim: int,
    max_executed_rows: int | None,
) -> dict[str, object]:
    from sibyl.persistence.surreal.content import build_surreal_content_client
    from sibyl_core.backends.surreal.query_plan_probes import (
        build_hot_query_plan_probes,
        run_query_plan_probes,
    )
    from sibyl_core.services.graph import get_surreal_graph_client

    content_client = build_surreal_content_client()
    graph_client = None
    try:
        graph_client = await get_surreal_graph_client(org_id)
        probes = list(
            build_hot_query_plan_probes(
                org_id=org_id,
                graph_query_embedding=_zero_vector(graph_embedding_dim),
                content_query_embedding=_zero_vector(content_embedding_dim),
                query_text=query_text,
                source_ids=source_ids,
                project_ids=project_ids,
                entity_types=entity_types,
                node_types=node_types,
                limit=limit,
            )
        )
        if max_executed_rows is not None:
            probes = [replace(probe, max_executed_rows=max_executed_rows) for probe in probes]
        results = await run_query_plan_probes(
            {"content": content_client, "graph": graph_client},
            probes,
        )
        return {
            "org_id": org_id,
            "source_ids": list(source_ids),
            "project_ids": list(project_ids),
            "query_text": query_text,
            "probes": [result.to_dict() for result in results],
        }
    finally:
        for client in (content_client, graph_client):
            if client is None:
                continue
            close = getattr(client, "close", None)
            if callable(close):
                await close()


async def _get_graph_client(org_id: str):
    from sibyl_core.services.graph import (
        get_surreal_graph_client,
        prepare_graph_schema,
    )

    client = await get_surreal_graph_client(org_id)
    await prepare_graph_schema(client)
    return client


async def _clear_native_group_data(client: Any, org_id: str) -> None:
    from sibyl_core.backends.surreal.schema import GRAPH_EDGES, GRAPH_TABLES

    for table in (*GRAPH_EDGES, *GRAPH_TABLES):
        await client.execute_query(
            f"DELETE FROM {table} WHERE group_id = $group_id;",  # noqa: S608
            group_id=org_id,
        )


def _coerce_graph_backup_data(payload: dict[str, object], org_id: str):
    """Normalize graph backup payloads from backup and export commands."""
    from sibyl_core.tools.admin import BackupData

    metadata = payload.get("metadata")
    metadata_dict = metadata if isinstance(metadata, dict) else {}

    raw_entities = payload.get("entities")
    entities = list(raw_entities) if isinstance(raw_entities, list) else []

    raw_relationships = payload.get("relationships")
    relationships = list(raw_relationships) if isinstance(raw_relationships, list) else []

    raw_episodes = payload.get("episodes")
    episodes = list(raw_episodes) if isinstance(raw_episodes, list) else []

    raw_mentions = payload.get("mentions")
    mentions = list(raw_mentions) if isinstance(raw_mentions, list) else []

    def _count(key: str, fallback: int) -> int:
        value = payload.get(key)
        if isinstance(value, int):
            return value
        meta_value = metadata_dict.get(key)
        if isinstance(meta_value, int):
            return meta_value
        return fallback

    created_at = payload.get("created_at")
    if not created_at:
        created_at = metadata_dict.get("exported_at", "")

    organization_id = payload.get("organization_id") or org_id

    return BackupData(
        version=str(payload.get("version") or "2.0"),
        created_at=str(created_at or ""),
        organization_id=str(organization_id or org_id),
        entity_count=_count("entity_count", len(entities)),
        relationship_count=_count("relationship_count", len(relationships)),
        entities=entities,
        relationships=relationships,
        episode_count=_count("episode_count", len(episodes)),
        mention_count=_count("mention_count", len(mentions)),
        episodes=episodes,
        mentions=mentions,
        source_integrity=payload.get("source_integrity"),
        lineage_validation=payload.get("lineage_validation", []),
    )


@app.command("backup")
def backup_db(
    output: Annotated[Path, typer.Option("--output", "-o", help="Backup file path")] = Path(
        "sibyl_backup.json"
    ),
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID (required for multi-tenant graph)"),
    ] = "",
) -> None:
    """Backup the graph database to a JSON file."""
    if not org_id:
        error("--org-id is required for graph operations")
        raise typer.Exit(code=1)

    @run_async
    async def _backup() -> None:
        from dataclasses import asdict

        from sibyl_core.tools.admin import create_backup

        result = await create_backup(organization_id=org_id)
        if not result.success or result.backup_data is None:
            error(result.message)
            print_db_hint()
            raise typer.Exit(code=1)

        try:
            # Write backup to file (sync I/O after async work is done)
            backup_dict = asdict(result.backup_data)
            with open(output, "w") as f:  # noqa: ASYNC230
                json.dump(backup_dict, f, indent=2, default=str)
        except OSError as e:
            error(f"Backup failed: could not write {output}: {e}")
            raise typer.Exit(code=1) from e

        success(f"Backup created: {output}")
        info(f"Entities: {result.entity_count}, Relationships: {result.relationship_count}")
        info(f"Duration: {result.duration_seconds:.2f}s")

    _backup()


@app.command("restore")
def restore_db(
    backup_file: Annotated[Path, typer.Argument(help="Backup or graph export file to restore")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation")] = False,
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID (required for multi-tenant graph)"),
    ] = "",
    skip_existing: Annotated[
        bool,
        typer.Option("--skip-existing/--overwrite", help="Skip entities that already exist"),
    ] = True,
) -> None:
    """Restore the graph runtime from a backup or graph export file."""
    if not org_id:
        error("--org-id is required for graph operations")
        raise typer.Exit(code=1)

    if not backup_file.exists():
        error(f"Backup file not found: {backup_file}")
        raise typer.Exit(code=1)

    if not yes:
        warn("This will add entities from the backup to the database.")
        confirm = typer.confirm("Continue?")
        if not confirm:
            info("Cancelled")
            return

    @run_async
    async def _restore() -> None:
        from sibyl.cli.migrate import _report_restore_integrity
        from sibyl_core.tools.admin import restore_backup

        try:
            # Load backup file (sync I/O before async work)
            with open(backup_file) as f:  # noqa: ASYNC230
                backup_dict = json.load(f)

            backup_data = _coerce_graph_backup_data(backup_dict, org_id)

            info(
                "Restoring "
                f"{backup_data.entity_count} entities, "
                f"{backup_data.relationship_count} relationships, "
                f"{backup_data.episode_count} episodes, "
                f"and {backup_data.mention_count} mentions..."
            )
            await _prepare_graph_runtime_async(org_id, clean=False)

            result = await restore_backup(
                backup_data,
                organization_id=org_id,
                skip_existing=skip_existing,
            )

            _report_restore_integrity(
                integrity_conflicts=result.integrity_conflicts, quarantined=result.quarantined
            )
            if result.success:
                if not warn_if_nothing_came_back(result, archived=backup_data.entity_count):
                    success("Restore complete!")
            else:
                error("Restore failed; the counts below are what landed before it stopped")

            info(
                "Restored: "
                f"{result.entities_restored} entities, "
                f"{result.relationships_restored} relationships, "
                f"{getattr(result, 'episodes_restored', 0)} episodes, "
                f"{getattr(result, 'mentions_restored', 0)} mentions"
            )
            if (
                result.entities_skipped
                or result.relationships_skipped
                or getattr(result, "episodes_skipped", 0)
                or getattr(result, "mentions_skipped", 0)
            ):
                info(
                    "Skipped: "
                    f"{result.entities_skipped} entities, "
                    f"{result.relationships_skipped} relationships, "
                    f"{getattr(result, 'episodes_skipped', 0)} episodes, "
                    f"{getattr(result, 'mentions_skipped', 0)} mentions"
                )
            info(f"Duration: {result.duration_seconds:.2f}s")

            if result.errors:
                warn(f"Errors: {len(result.errors)}")
                for err in result.errors[:5]:
                    console.print(f"  [dim]{err}[/dim]")
                if len(result.errors) > 5:
                    console.print(f"  [dim]...and {len(result.errors) - 5} more[/dim]")

        except Exception as e:
            exit_on_db_error(f"Restore failed: {e}", e)

        await warn_of_waiting_rows(org_id)
        if not result.success:
            raise typer.Exit(code=1)

    _restore()


def warn_if_nothing_came_back(result: "RestoreResult", *, archived: int) -> bool:
    """Say so when a graph restore brought nothing back, because all of it was deleted here."""
    deleted = sum(row.get("reason") == "retained_tombstone" for row in result.integrity_conflicts)
    if not deleted == archived > 0 or result.episodes_restored:
        return False
    warn(
        "Nothing of the graph was restored. This server deleted every entry of the backup, by "
        "`sibyld db clear` or one by one, and a restore keeps out what was deleted. "
        "See https://hyperb1iss.github.io/sibyl/deployment/troubleshooting.html#reset-one-organization-s-graph"
    )
    return True


async def warn_of_waiting_rows(org_id: str) -> None:
    """Say how many restored memories name no reader, and what finds them one."""
    from sibyl.services.scope_backfill_notice import scope_backfill_notice

    try:
        notice = await scope_backfill_notice(org_id)
    except Exception as exc:
        warn(f"Memories that name no reader could not be counted: {exc}")
        return
    if notice is not None:
        warn(notice)


async def _plane_schema_version(client: Any, *, name: str) -> int:
    """Read the recorded version, letting a read failure surface.

    Swallowing the failure and reporting version 0 makes an unreachable or broken
    store look like a fresh one, which then reads as a successful migration.
    `init` reads before it bootstraps, when a fresh store has no schema_version
    table yet; SurrealDB 4 fails a plain read of an undefined table, so the
    read goes through the existence-checked record query and answers 0 there.
    """
    from sibyl_core.backends.surreal.schema_version import schema_version_record_query

    rows = await client.execute_query(schema_version_record_query(name, "version"))
    first = rows[0] if isinstance(rows, list) and rows else rows
    version = first.get("version") if isinstance(first, dict) else None
    return int(version) if isinstance(version, int | float | str) else 0


async def _init_plane(
    *,
    plane: str,
    build_client: Any,
    bootstrap: Any,
    schema_name: str,
    target_version: int,
    invariant_plan: Any,
) -> dict[str, object]:
    from sibyl_core.backends.surreal.schema_invariants import ensure_schema_invariants

    entry: dict[str, object] = {"plane": plane, "target_version": target_version}
    client = build_client()
    try:
        entry["version_before"] = await _plane_schema_version(client, name=schema_name)
        try:
            await bootstrap(client)
        except Exception as exc:
            entry["error"] = str(exc)

        after = await _plane_schema_version(client, name=schema_name)
        entry["version_after"] = after
        if after != target_version and "error" not in entry:
            entry["error"] = f"schema stopped at v{after}, expected v{target_version}"

        report = await ensure_schema_invariants(client.execute_query, invariant_plan)
        entry["repaired_indexes"] = list(report.repaired_indexes)
        entry["violations"] = [violation.describe() for violation in report.violations]
        if report.violations and "error" not in entry:
            entry["error"] = f"{len(report.violations)} schema invariant(s) unmet"
    except Exception as exc:
        entry.setdefault("error", f"schema state could not be read: {exc}")
    finally:
        await client.close()
    return entry


@app.command("init")
def db_init(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print the result as JSON"),
    ] = False,
) -> None:
    """Apply pending auth and content schema migrations.

    Safe to run repeatedly: it never drops tables or deletes rows, and migrations
    already recorded in schema_version are skipped.
    """
    from sibyl.persistence.surreal.auth import build_surreal_auth_client
    from sibyl.persistence.surreal.content import build_surreal_content_client
    from sibyl_core.backends.surreal import bootstrap_auth_schema, bootstrap_content_schema
    from sibyl_core.backends.surreal.auth_schema import (
        AUTH_SCHEMA_CURRENT_VERSION,
        AUTH_SCHEMA_NAME,
        auth_schema_invariant_plan,
    )
    from sibyl_core.backends.surreal.content_schema import (
        CONTENT_SCHEMA_CURRENT_VERSION,
        CONTENT_SCHEMA_NAME,
        content_schema_invariant_plan,
    )

    @run_async
    async def _init() -> None:
        results = [
            await _init_plane(
                plane="auth",
                build_client=build_surreal_auth_client,
                bootstrap=bootstrap_auth_schema,
                schema_name=AUTH_SCHEMA_NAME,
                target_version=AUTH_SCHEMA_CURRENT_VERSION,
                invariant_plan=auth_schema_invariant_plan(),
            ),
            await _init_plane(
                plane="content",
                build_client=build_surreal_content_client,
                bootstrap=bootstrap_content_schema,
                schema_name=CONTENT_SCHEMA_NAME,
                target_version=CONTENT_SCHEMA_CURRENT_VERSION,
                invariant_plan=content_schema_invariant_plan(),
            ),
        ]

        failed = [entry for entry in results if entry.get("error")]
        if json_output:
            print_json({"planes": results, "ok": not failed})
        else:
            console.print(f"\n[{NEON_CYAN}]Schema init[/{NEON_CYAN}]\n")
            for entry in results:
                plane = entry["plane"]
                before = entry.get("version_before", "?")
                after = entry.get("version_after", "?")
                target = entry["target_version"]
                if entry.get("error"):
                    console.print(
                        f"  [{ERROR_RED}]{plane}[/{ERROR_RED}]: "
                        f"v{before} -> v{after} (target v{target})"
                    )
                    console.print(f"    [{ERROR_RED}]{entry['error']}[/{ERROR_RED}]")
                elif after == before:
                    console.print(
                        f"  [{ELECTRIC_PURPLE}]{plane}[/{ELECTRIC_PURPLE}]: already at v{after}"
                    )
                else:
                    console.print(
                        f"  [{SUCCESS_GREEN}]{plane}[/{SUCCESS_GREEN}]: v{before} -> v{after}"
                    )
                for repaired in _string_list(entry.get("repaired_indexes")):
                    console.print(
                        f"    [{SUCCESS_GREEN}]rebuilt index {repaired}[/{SUCCESS_GREEN}]"
                    )
                for violation in _string_list(entry.get("violations")):
                    console.print(f"    [{ERROR_RED}]unmet: {violation}[/{ERROR_RED}]")

        if failed:
            planes = ", ".join(str(entry["plane"]) for entry in failed)
            error(f"Schema init incomplete: {planes}")
            if any(_string_list(entry.get("violations")) for entry in results):
                warn(
                    "Unique indexes a migration skipped stay unenforced until the "
                    "duplicate rows are removed. Run 'sibyld db duplicates' to inventory "
                    "them, then 'sibyld db duplicates --collapse' to keep one row per "
                    "group, then re-run 'sibyld db init'."
                )
            print_db_hint()
            raise typer.Exit(code=1)

        if not json_output:
            success("Schema up to date")

    _init()


@dataclass(frozen=True, slots=True)
class _DuplicateGroup:
    table: str
    index_name: str
    key: tuple[str, ...]
    record_ids: tuple[object, ...]

    @property
    def excess(self) -> int:
        return len(self.record_ids) - 1


def _duplicate_bucket_key(
    row: Mapping[str, object],
    fields: tuple[str, ...],
) -> tuple[tuple[str, str], ...] | None:
    """Return the key a UNIQUE index would enforce over, or None if it enforces nothing.

    SurrealDB skips an index entry whose key has a missing component, so rows without a
    value for an optional column are all legitimately distinct and must never be
    collapsed. The type name rides along because the index treats 1 and '1' as separate
    entries, and stringifying alone would merge them.
    """
    key: list[tuple[str, str]] = []
    for field in fields:
        value = row.get(field)
        if value is None:
            return None
        key.append((type(value).__name__, str(value)))
    return tuple(key)


async def _duplicate_groups_for_plane(client: Any, invariant_plan: Any) -> list[_DuplicateGroup]:
    """Group rows under every UNIQUE index the schema promises but the store lacks.

    Deriving the scan from the missing indexes rather than a hardcoded table list means
    the inventory always targets whatever is actually blocking the migration.
    """
    from sibyl_core.backends.surreal.records import normalize_records
    from sibyl_core.backends.surreal.schema_invariants import (
        fetch_table_definitions,
        fetch_table_indexes,
    )
    from sibyl_core.backends.surreal.schema_version import validate_identifier

    definitions = await fetch_table_definitions(client.execute_query)
    groups: list[_DuplicateGroup] = []
    for requirement in invariant_plan.unique_indexes:
        if requirement.table not in definitions:
            continue
        if requirement.name in await fetch_table_indexes(client.execute_query, requirement.table):
            continue

        validate_identifier(requirement.table)
        for field_name in requirement.fields:
            validate_identifier(field_name)
        projection = ", ".join(requirement.fields)
        # normalize_records drops a bare `id`, so the record id has to ride an alias.
        rows = normalize_records(
            await client.execute_query(
                f"SELECT id AS duplicate_record_id, {projection} FROM {requirement.table};"  # noqa: S608
            )
        )
        buckets: dict[tuple[tuple[str, str], ...], list[object]] = {}
        for row in rows:
            record_id = row.get("duplicate_record_id")
            if record_id is None:
                continue
            key = _duplicate_bucket_key(row, requirement.fields)
            if key is None:
                continue
            buckets.setdefault(key, []).append(record_id)
        for key, record_ids in buckets.items():
            if len(record_ids) > 1:
                groups.append(
                    _DuplicateGroup(
                        table=requirement.table,
                        index_name=requirement.name,
                        key=tuple(value for _, value in key),
                        # Sorted so the surviving row is the same on every run.
                        record_ids=tuple(sorted(record_ids, key=str)),
                    )
                )
    return groups


@app.command("duplicates")
def db_duplicates(
    collapse: Annotated[
        bool,
        typer.Option("--collapse", help="Delete excess rows, keeping one per duplicate group"),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON")] = False,
) -> None:
    """Inventory rows that block a UNIQUE index the schema requires.

    Without --collapse this only reads. Collapsing deletes rows, so it stays an
    explicit operator decision and is never run as part of a migration.
    """
    from sibyl.persistence.surreal.auth import build_surreal_auth_client
    from sibyl.persistence.surreal.content import build_surreal_content_client
    from sibyl_core.backends.surreal.auth_schema import auth_schema_invariant_plan
    from sibyl_core.backends.surreal.content_schema import content_schema_invariant_plan
    from sibyl_core.backends.surreal.records import normalize_records

    @run_async
    async def _duplicates() -> None:
        planes: list[tuple[str, Any, Any]] = [
            ("auth", build_surreal_auth_client, auth_schema_invariant_plan()),
            ("content", build_surreal_content_client, content_schema_invariant_plan()),
        ]

        found: list[tuple[str, _DuplicateGroup]] = []
        for plane, build_client, plan in planes:
            client = build_client()
            try:
                found.extend(
                    (plane, group) for group in await _duplicate_groups_for_plane(client, plan)
                )
            finally:
                await client.close()

        if not found:
            if json_output:
                print_json({"groups": [], "excess_rows": 0, "collapsed": 0})
            else:
                success("No duplicate rows block any required unique index")
            return

        excess = sum(group.excess for _, group in found)
        if not json_output:
            console.print(f"\n[{NEON_CYAN}]Duplicate rows blocking unique indexes[/{NEON_CYAN}]\n")
            by_index: dict[tuple[str, str, str], list[_DuplicateGroup]] = {}
            for plane, group in found:
                by_index.setdefault((plane, group.table, group.index_name), []).append(group)
            for (plane, table, index_name), groups in by_index.items():
                console.print(
                    f"  [{ELECTRIC_PURPLE}]{plane}.{table}[/{ELECTRIC_PURPLE}] {index_name}: "
                    f"{len(groups)} duplicated key(s), "
                    f"{sum(item.excess for item in groups)} excess row(s)"
                )
                for group in groups[:5]:
                    console.print(
                        f"    [dim]{' / '.join(group.key)} x{len(group.record_ids)}[/dim]"
                    )
                if len(groups) > 5:
                    console.print(f"    [dim]...and {len(groups) - 5} more[/dim]")

        if not collapse:
            if json_output:
                print_json(
                    {
                        "groups": [
                            {
                                "plane": plane,
                                "table": group.table,
                                "index": group.index_name,
                                "key": list(group.key),
                                "copies": len(group.record_ids),
                            }
                            for plane, group in found
                        ],
                        "excess_rows": excess,
                        "collapsed": 0,
                    }
                )
            else:
                warn(f"{excess} excess row(s) would be deleted by --collapse")
            return

        if not yes:
            console.print(
                f"\n[{ERROR_RED}]This deletes {excess} row(s), keeping one per group.[/{ERROR_RED}]"
            )
            if not typer.confirm("Continue?"):
                info("Cancelled")
                return

        collapsed = 0
        for plane, build_client, _ in planes:
            doomed = [
                record_id
                for entry_plane, group in found
                if entry_plane == plane
                for record_id in group.record_ids[1:]
            ]
            if not doomed:
                continue
            client = build_client()
            try:
                for start in range(0, len(doomed), 200):
                    batch = doomed[start : start + 200]
                    # A bare DELETE returns nothing, so counting the batch size would
                    # report the request rather than the rows that were actually there.
                    removed = await client.execute_query(
                        "DELETE $ids RETURN BEFORE;",
                        ids=batch,
                    )
                    collapsed += len(normalize_records(removed))
            finally:
                await client.close()

        if json_output:
            print_json({"groups": [], "excess_rows": excess, "collapsed": collapsed})
        else:
            success(f"Deleted {collapsed} excess row(s)")
            info("Run 'sibyld db init' to rebuild the unique indexes")

    _duplicates()


@app.command("clear")
def clear_db(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation")] = False,
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID (required for graph operations)"),
    ] = "",
) -> None:
    """Clear all data from the database. USE WITH CAUTION!"""
    if not org_id:
        error("--org-id is required for graph operations")
        raise typer.Exit(code=1)

    if not yes:
        console.print(
            f"\n[{ERROR_RED}]WARNING: This will DELETE ALL DATA from the graph![/{ERROR_RED}]\n"
        )
        warn(
            "An API backup can't bring it back on this server. Make an export or a volume "
            "snapshot first, or copy the database's files while it is stopped."
        )
        confirm = typer.confirm("Are you absolutely sure?")
        if not confirm:
            info("Cancelled")
            return

        double_confirm = typer.confirm("Type 'yes' again to confirm")
        if not double_confirm:
            info("Cancelled")
            return

    @run_async
    async def _clear() -> None:
        try:
            client = await _get_graph_client(org_id)
            await _clear_native_group_data(client, org_id)

            success("Database cleared")
            warn("All data has been deleted")

        except Exception as e:
            exit_on_db_error(f"Clear failed: {e}", e)

    _clear()


@app.command("stats")
def db_stats(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID (required for graph operations)"),
    ] = "",
) -> None:
    """Show detailed database statistics."""
    if not org_id:
        error("--org-id is required for graph operations")
        raise typer.Exit(code=1)

    @run_async
    async def _stats() -> None:
        from sibyl_core.backends.surreal.schema import GRAPH_EDGES, GRAPH_TABLES

        try:
            client = await _get_graph_client(org_id)

            node_count = 0
            rel_count = 0
            for table in GRAPH_TABLES:
                rows = await client.execute_query(
                    f"SELECT count() AS count FROM {table} WHERE group_id = $group_id GROUP ALL;",  # noqa: S608
                    group_id=org_id,
                )
                node_count += _first_count(rows)
            for table in GRAPH_EDGES:
                rows = await client.execute_query(
                    f"SELECT count() AS count FROM {table} WHERE group_id = $group_id GROUP ALL;",  # noqa: S608
                    group_id=org_id,
                )
                rel_count += _first_count(rows)
            type_rows = await client.execute_query(
                """
                SELECT entity_type AS type, count() AS count
                FROM entity
                WHERE group_id = $group_id
                GROUP BY entity_type
                ORDER BY count DESC;
                """,
                group_id=org_id,
            )

            console.print(f"\n[{NEON_CYAN}]Database Statistics[/{NEON_CYAN}]\n")
            console.print(f"  Total Nodes: {node_count}")
            console.print(f"  Total Relationships: {rel_count}")

            if type_rows:
                console.print("\n  [dim]By Entity Type:[/dim]")
                for row in type_rows:
                    if isinstance(row, dict):
                        row_type = row.get("type")
                        row_count = row.get("count")
                    else:
                        row_type = row[0] if row else None
                        row_count = row[1] if len(row) > 1 else 0
                    if row_type:
                        console.print(f"    {row_type}: {row_count}")

        except Exception as e:
            exit_on_db_error(f"Failed to get stats: {e}", e)

    _stats()


@app.command("inventory")
def db_inventory(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID for graph and scoped checks"),
    ] = "",
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print the inventory as JSON"),
    ] = False,
) -> None:
    """Collect a read-only schema and data inventory across Surreal stores."""
    if not org_id:
        error("--org-id is required for inventory")
        raise typer.Exit(code=1)

    @run_async
    async def _inventory() -> None:
        try:
            inventory = await collect_database_inventory(org_id)
            if json_output:
                print_json(inventory)
                return

            console.print(f"\n[{NEON_CYAN}]Database Inventory[/{NEON_CYAN}]\n")
            console.print(f"  Org: [{ELECTRIC_PURPLE}]{org_id}[/{ELECTRIC_PURPLE}]")
            for plane in ("auth", "content", "graph"):
                plane_inventory = inventory.get(plane)
                if not isinstance(plane_inventory, Mapping):
                    continue
                tables = plane_inventory.get("tables")
                table_count = len(tables) if isinstance(tables, list) else 0
                schema_versions = plane_inventory.get("schema_versions")
                console.print(f"\n  [{NEON_CYAN}]{plane}[/{NEON_CYAN}]")
                console.print(f"    Tables: {table_count}")
                if isinstance(schema_versions, list) and schema_versions:
                    console.print("    Schema versions:")
                    for row in schema_versions:
                        if isinstance(row, Mapping):
                            name = row.get("name") or plane
                            version = row.get("version", "unknown")
                            console.print(f"      {name}: v{version}")

            orphans = inventory.get("orphans")
            if isinstance(orphans, Mapping):
                console.print("\n  [dim]Orphan checks:[/dim]")
                for plane, checks in orphans.items():
                    if isinstance(checks, list):
                        total = sum(
                            int(check.get("count", 0))
                            for check in checks
                            if isinstance(check, Mapping) and isinstance(check.get("count"), int)
                        )
                        console.print(f"    {plane}: {total}")

            vectors = inventory.get("vectors")
            if isinstance(vectors, list):
                console.print("\n  [dim]Vector indexes:[/dim]")
                for vector in vectors:
                    if isinstance(vector, Mapping):
                        console.print(
                            "    "
                            f"{vector.get('plane')}.{vector.get('table')}.{vector.get('field')}: "
                            f"{vector.get('dimension')}d"
                        )
        except Exception as e:
            exit_on_db_error(f"Inventory failed: {e}", e)

    _inventory()


@app.command("plan-probes")
def db_plan_probes(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID for graph and scoped checks"),
    ] = "",
    source_ids: Annotated[
        str,
        typer.Option(
            "--source-id",
            help="Comma-separated content source UUIDs or names used by content probes",
        ),
    ] = "",
    project_ids: Annotated[
        str,
        typer.Option("--project-id", help="Comma-separated graph project IDs used by probes"),
    ] = "",
    entity_types: Annotated[
        str,
        typer.Option("--entity-type", help="Comma-separated entity types for entity search"),
    ] = "",
    node_types: Annotated[
        str,
        typer.Option("--node-type", help="Comma-separated node types for context search"),
    ] = "task",
    query_text: Annotated[
        str,
        typer.Option("--query", help="Lexical query text used by content probes"),
    ] = "sibyl query plan probe",
    limit: Annotated[
        int,
        typer.Option("--limit", help="Requested result limit for probe query construction", min=1),
    ] = 10,
    graph_embedding_dim: Annotated[
        int,
        typer.Option(
            "--graph-embedding-dim",
            help="Graph query vector dimensions; 0 uses the configured schema dimension",
            min=0,
        ),
    ] = 0,
    content_embedding_dim: Annotated[
        int,
        typer.Option(
            "--content-embedding-dim",
            help="Content query vector dimensions; 0 uses the configured schema dimension",
            min=0,
        ),
    ] = 0,
    max_executed_rows: Annotated[
        int,
        typer.Option(
            "--max-executed-rows",
            help="Optional threshold for EXPLAIN FULL row-count warnings; 0 disables it",
            min=0,
        ),
    ] = 0,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print probe results as JSON"),
    ] = False,
) -> None:
    """Run read-only EXPLAIN FULL probes for hot graph and content searches."""
    if not org_id:
        error("--org-id is required for plan probes")
        raise typer.Exit(code=1)

    @run_async
    async def _plan_probes() -> None:
        from sibyl_core.backends.surreal.content_schema import (
            EMBEDDING_DIM as CONTENT_EMBEDDING_DIM,
        )
        from sibyl_core.backends.surreal.schema import EMBEDDING_DIM as GRAPH_EMBEDDING_DIM

        try:
            report = await collect_query_plan_probe_report(
                org_id=org_id,
                source_ids=_split_probe_values(source_ids, fallback="probe-source"),
                project_ids=_split_probe_values(project_ids, fallback="probe-project"),
                entity_types=_split_probe_values(entity_types),
                node_types=_split_probe_values(node_types, fallback="task"),
                query_text=query_text,
                limit=limit,
                graph_embedding_dim=graph_embedding_dim or GRAPH_EMBEDDING_DIM,
                content_embedding_dim=content_embedding_dim or CONTENT_EMBEDDING_DIM,
                max_executed_rows=max_executed_rows or None,
            )
            if json_output:
                print_json(report)
                return

            console.print(f"\n[{NEON_CYAN}]Query Plan Probes[/{NEON_CYAN}]\n")
            console.print(f"  Org: [{ELECTRIC_PURPLE}]{org_id}[/{ELECTRIC_PURPLE}]")
            probes = report.get("probes")
            if not isinstance(probes, list):
                return
            for probe in probes:
                if not isinstance(probe, Mapping):
                    continue
                analysis = probe.get("analysis")
                error_text = probe.get("error")
                expected = probe.get("expected_indexes")
                if error_text:
                    console.print(
                        f"  [{ERROR_RED}]check[/{ERROR_RED}] {probe.get('name')}: {error_text}"
                    )
                    continue
                uses_expected = (
                    isinstance(analysis, Mapping) and analysis.get("uses_expected_index") is True
                )
                label = "ok" if uses_expected else "check"
                color = SUCCESS_GREEN if uses_expected else ERROR_RED
                console.print(f"  [{color}]{label}[/{color}] {probe.get('name')}")
                if expected:
                    console.print(f"      expected: {expected}")
                if isinstance(analysis, Mapping):
                    console.print(f"      used: {analysis.get('used_indexes')}")
                    scan_operations = analysis.get("scan_operations")
                    if scan_operations:
                        console.print(f"      scans: {scan_operations}")
        except Exception as e:
            exit_on_db_error(f"Plan probes failed: {e}", e)

    _plan_probes()


class _BackfillOutcome(Protocol):
    success: bool
    duration_seconds: float
    errors: list[str]


def _finish_backfill(result: _BackfillOutcome) -> None:
    """Report what a backfill could not do, and exit with code 1 if it failed."""
    info(f"Duration: {result.duration_seconds:.2f}s")
    if result.errors:
        warn(f"Errors: {len(result.errors)}")
        for err in result.errors[:5]:
            console.print(f"  [dim]{err}[/dim]")
        if len(result.errors) > 5:
            console.print(f"  [dim]...and {len(result.errors) - 5} more[/dim]")
    if not result.success:
        raise typer.Exit(code=1)


@app.command("backfill-task-relationships")
def backfill_task_relationships(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID (required for multi-tenant graph)"),
    ] = "",
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview what would be done without making changes"),
    ] = False,
) -> None:
    """Backfill missing BELONGS_TO relationships between tasks and projects.

    Finds tasks with project_id in metadata but no BELONGS_TO edge to that project,
    and creates the missing relationship edges.

    Use --dry-run to preview what would be created without making changes.
    """
    if not org_id:
        error("--org-id is required for graph operations")
        raise typer.Exit(code=1)

    @run_async
    async def _backfill() -> None:
        from sibyl_core.tools.admin import backfill_task_project_relationships

        try:
            if dry_run:
                warn("DRY RUN - no changes will be made")

            result = await backfill_task_project_relationships(
                organization_id=org_id,
                dry_run=dry_run,
            )

            if result.success:
                if dry_run:
                    info(f"Would create {result.relationships_created} BELONGS_TO relationships")
                else:
                    success(f"Created {result.relationships_created} BELONGS_TO relationships")
            else:
                warn("Backfill completed with errors")

            info(f"Tasks without project_id: {result.tasks_without_project}")
            info(f"Tasks already linked: {result.tasks_already_linked}")
        except Exception as e:
            exit_on_db_error(f"Backfill failed: {e}", e)
        _finish_backfill(result)

    _backfill()


@app.command("backfill-project-ids")
def backfill_project_ids(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID (required for multi-tenant graph)"),
    ] = "",
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview what would be done without making changes"),
    ] = False,
) -> None:
    """Backfill project_id property on nodes based on BELONGS_TO relationships.

    Finds nodes that have BELONGS_TO edges to projects but are missing the
    project_id property, and sets it based on the relationship target.

    This ensures the "Unassigned" filter in the graph view works correctly.

    Use --dry-run to preview what would be updated without making changes.
    """
    if not org_id:
        error("--org-id is required for graph operations")
        raise typer.Exit(code=1)

    @run_async
    async def _backfill() -> None:
        from sibyl_core.tools.admin import backfill_project_id_from_relationships

        try:
            if dry_run:
                warn("DRY RUN - no changes will be made")

            result = await backfill_project_id_from_relationships(
                organization_id=org_id,
                dry_run=dry_run,
            )

            if result.success:
                if dry_run:
                    info(f"Would update {result.nodes_updated} nodes with project_id")
                else:
                    success(f"Updated {result.nodes_updated} nodes with project_id")
            else:
                warn("Backfill completed with errors")

            info(f"Nodes already have project_id: {result.nodes_already_set}")
            info(f"Nodes without any project relationship: {result.nodes_without_project_rel}")
        except Exception as e:
            exit_on_db_error(f"Backfill failed: {e}", e)
        _finish_backfill(result)

    _backfill()


# Nothing on a chunk tells the two apart.
_BARE_CHUNKS_NOTE = (
    "Chunks that `sibyl crawl ingest --no-embed` stored without a vector are included"
)


def _reembed_question(org_id: str, *, plane: str, missing: bool) -> str:
    vectors = {"graph": "graph", "documents": "document", "all": "graph and document"}[plane]
    if not missing:
        return (
            f"Replace every {vectors} vector of organization {org_id}? This spends embedding"
            " calls, and search by meaning misses each row until its new vector is made."
        )
    question = (
        f"Make the missing {vectors} vectors of organization {org_id}? This spends embedding"
        " calls and keeps every stored vector."
    )
    return question if plane == "graph" else f"{question} {_BARE_CHUNKS_NOTE}."


async def _rows_for_new_vectors(
    organization: str, name: str, *, missing: bool, dry_run: bool
) -> "OwedVectors":
    """Queue, or with ``dry_run`` count, one plane's rows that are to get a new vector.

    Raises ``EmbeddingSchemaPendingError`` when the store has yet to be
    upgraded. A real run upgrades the graph itself; a dry run writes nothing.
    """
    from sibyl.persistence.surreal.content import surreal_content_client
    from sibyl_core.services.document_embedding_sweep import (
        count_document_chunk_embeddings_for_reembed,
        mark_document_chunk_embeddings_for_reembed,
        repair_missing_document_chunk_embeddings,
    )
    from sibyl_core.services.graph import get_surreal_graph_client
    from sibyl_core.services.graph_embedding_sweep import (
        count_graph_embeddings_for_reembed,
        mark_graph_embeddings_for_reembed,
        repair_missing_graph_embeddings,
        require_graph_sweep_schema,
    )

    if name == "graph":
        if dry_run:
            client = await get_surreal_graph_client(organization)
            await require_graph_sweep_schema(client)
        else:
            client = await _get_graph_client(organization)
        if missing:
            return await repair_missing_graph_embeddings(client, dry_run=dry_run)
        if dry_run:
            return await count_graph_embeddings_for_reembed(client)
        return await mark_graph_embeddings_for_reembed(client)
    async with surreal_content_client() as content:
        if missing:
            return await repair_missing_document_chunk_embeddings(
                organization, client=content, dry_run=dry_run
            )
        if dry_run:
            return await count_document_chunk_embeddings_for_reembed(organization, client=content)
        return await mark_document_chunk_embeddings_for_reembed(organization, client=content)


@run_async
async def _reembed(org_id: str, *, plane: str, missing: bool, dry_run: bool) -> None:
    from sibyl.core_runtime_ports import install_core_runtime_ports
    from sibyl.persistence.organization_runtime import list_org_ids
    from sibyl_core.services.embedding_sweep import EmbeddingSchemaPendingError

    # Whether readers are served a row can rest on who may still read its source.
    install_core_runtime_ports()
    totals = dict.fromkeys(("graph", "documents") if plane == "all" else (plane,), 0)
    not_counted: set[str] = set()
    if missing:
        outcome = "without a vector " + ("would get one" if dry_run else "will get one")
    else:
        outcome = "would be re-embedded" if dry_run else "will be re-embedded"
    try:
        organizations = [org_id] if org_id else [str(item) for item in await list_org_ids()]
        for organization in organizations:
            for name in totals:
                try:
                    rows = await _rows_for_new_vectors(
                        organization, name, missing=missing, dry_run=dry_run
                    )
                except EmbeddingSchemaPendingError:
                    if not dry_run:
                        raise
                    not_counted.add(organization)
                    warn(
                        f"{organization}: {name} not counted, because its schema upgrade has not"
                        " run yet. A running server does that by itself"
                    )
                    continue
                totals[name] += rows.owed
                info(f"{organization}: {name} {rows.owed:,} rows {outcome}")
                if rows.withheld:
                    info(
                        f"{organization}: {name} {rows.withheld:,} more are not shown to readers"
                        " and get no new vector until they are"
                    )
        if missing and dry_run and totals.get("documents"):
            info(f"{_BARE_CHUNKS_NOTE}; use --plane graph to leave them alone")
        summary = ", ".join(f"{name} {count:,}" for name, count in totals.items())
        if not dry_run:
            success(f"Queued: {summary}. `sibyl debug status` shows progress")
            return
        incomplete = f", {len(not_counted)} not counted in full" if not_counted else ""
        success(
            f"Dry run over {len(organizations)} organization(s){incomplete}: {summary};"
            " nothing changed"
        )
    except Exception as exc:
        exit_on_db_error(f"Re-embed failed: {exc}", exc)


@app.command("reembed")
def reembed_embeddings(
    org_id: Annotated[
        str,
        typer.Option(
            "--org-id",
            help="Organization UUID whose vectors to replace (optional with --dry-run)",
        ),
    ] = "",
    plane: Annotated[
        str,
        typer.Option(
            "--plane",
            help="graph (entities and relationships), documents (chunks), or all",
        ),
    ] = "all",
    missing: Annotated[
        bool,
        typer.Option(
            "--missing",
            help="Only make the vectors that are missing; keep every stored vector",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Print how many rows each organization and plane would re-embed; change nothing",
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Skip the confirmation prompt"),
    ] = False,
) -> None:
    """Mark stored vectors as unverified so the embedding sweep replaces them.

    The lifecycle sweep re-embeds on its own when a vector's recorded model
    differs from the configured one. Use this when vectors are recorded as
    the configured model but were produced by another one, for example when
    a plane adopted unstamped vectors with no evidence of their model (it
    shows adopted_without_evidence in `sibyl debug status`) across a provider
    switch. Every row is embedded again, and search by meaning misses each
    one until its turn.

    With --missing, only rows that should have a vector and have none are
    taken up, and every stored vector stays. Use it for the rows Sibyl 1.7.0
    and earlier left without a vector, and not while the embedding model is
    being changed: the added rows can switch search by meaning off again
    until the sweep is done.

    Only metadata is written here; the sweep does the embedding on its next
    passes, along with any rows that were already waiting for it, and
    `sibyl debug status` shows progress. With --dry-run, nothing is written
    and every organization is counted unless --org-id names one.
    """
    if not org_id and not dry_run:
        error("--org-id is required")
        raise typer.Exit(code=1)
    if plane not in {"graph", "documents", "all"}:
        error("--plane must be graph, documents, or all")
        raise typer.Exit(code=1)
    if (
        not dry_run
        and not yes
        and not typer.confirm(_reembed_question(org_id, plane=plane, missing=missing))
    ):
        raise typer.Exit(code=1)

    _reembed(org_id, plane=plane, missing=missing, dry_run=dry_run)


@app.command("backfill-denormalized-fields")
def backfill_denormalized_fields_cmd(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID (required for multi-tenant graph)"),
    ] = "",
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview what would be done without making changes"),
    ] = False,
) -> None:
    """Re-save entity rows so denormalized fields match metadata.

    Older task/epic rows have filter fields (project_id, epic_id, status, etc.)
    only inside attributes.metadata. The optimized SurrealDB list query filters
    on top-level columns, so those rows never show up in `sibyl task list` until
    they get touched. This walks every entity in the org and re-saves any row
    where metadata has a denormalized field that the row column is missing.

    Use --dry-run to preview without making changes.
    """
    if not org_id:
        error("--org-id is required for graph operations")
        raise typer.Exit(code=1)

    @run_async
    async def _backfill() -> None:
        from sibyl_core.tools.admin import backfill_denormalized_fields

        try:
            if dry_run:
                warn("DRY RUN - no changes will be made")

            result = await backfill_denormalized_fields(
                organization_id=org_id,
                dry_run=dry_run,
            )

            if result.success:
                if dry_run:
                    info(f"Would re-save {result.entities_updated} entities")
                else:
                    success(f"Re-saved {result.entities_updated} entities")
            else:
                warn("Backfill completed with errors")

            info(f"Entities scanned: {result.entities_scanned}")
            info(f"Entities already denormalized: {result.entities_already_set}")
        except Exception as e:
            exit_on_db_error(f"Backfill failed: {e}", e)
        _finish_backfill(result)

    _backfill()


@app.command("backfill-episode-relationships")
def backfill_episode_relationships(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID (required for multi-tenant graph)"),
    ] = "",
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview what would be done without making changes"),
    ] = False,
) -> None:
    """Backfill RELATED_TO relationships from episodes to their referenced tasks.

    Finds episode nodes that have task_id in metadata but no relationship edge
    to that task, and creates RELATED_TO edges.

    This ensures episode nodes appear connected to their tasks in the graph view.

    Use --dry-run to preview what would be created without making changes.
    """
    if not org_id:
        error("--org-id is required for graph operations")
        raise typer.Exit(code=1)

    @run_async
    async def _backfill() -> None:
        from sibyl_core.tools.admin import backfill_episode_task_relationships

        try:
            if dry_run:
                warn("DRY RUN - no changes will be made")

            result = await backfill_episode_task_relationships(
                organization_id=org_id,
                dry_run=dry_run,
            )

            if result.success:
                if dry_run:
                    info(f"Would create {result.relationships_created} RELATED_TO relationships")
                else:
                    success(f"Created {result.relationships_created} RELATED_TO relationships")
            else:
                warn("Backfill completed with errors")

            info(f"Episodes already linked: {result.episodes_already_linked}")
            info(f"Episodes without valid task: {result.episodes_without_task}")
        except Exception as e:
            exit_on_db_error(f"Backfill failed: {e}", e)
        _finish_backfill(result)

    _backfill()


@contextmanager
def _stop_requested() -> Generator[Callable[[], bool]]:
    """Turn Ctrl-C and SIGTERM into a question that a running backfill can ask."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    caught = []
    for number in (signal.SIGINT, signal.SIGTERM):
        # Windows can't do this, and there Ctrl-C ends the run at once.
        with suppress(NotImplementedError):
            loop.add_signal_handler(number, stop.set)
            caught.append(number)
    try:
        yield stop.is_set
    finally:
        for number in caught:
            loop.remove_signal_handler(number)


async def _update_revised_entries(org_id: str, *, dry_run: bool) -> bool:
    """Run the backfill over the chosen organizations, and say whether all of it was done."""
    from sibyl.cli.migrate import _graph_to_migrate, _org_ids_to_migrate
    from sibyl.core_runtime_ports import install_core_runtime_ports
    from sibyl.services.settings import load_api_keys_from_db
    from sibyl_core.migrate.revised_entries import update_revised_entries
    from sibyl_core.services.graph import get_surreal_graph_runtime

    install_core_runtime_ports()
    if not dry_run:
        # The new passages get their vectors from the model that the server uses.
        await load_api_keys_from_db()
    updated = recut = waiting = kept = not_reached = failed = 0
    with _stop_requested() as stopped:
        for group_id in await _org_ids_to_migrate(org_id):
            if stopped():
                warn(f"  {group_id}: not reached")
                not_reached += 1
                continue
            if await _graph_to_migrate(group_id, dry_run=dry_run) is None:
                continue
            runtime = await get_surreal_graph_runtime(group_id, ensure_schema=False)
            result = await update_revised_entries(runtime, dry_run=dry_run, stopped=stopped)
            if not result.scopes:
                info(f"  {group_id}: no revised memories")
            for scope, counts in sorted(result.scopes.items()):
                found = {
                    "revised memories": counts.memories,
                    "entries to update" if dry_run else "entries updated": counts.updated,
                    "entries with missing passages": counts.recut,
                    "hidden copies": counts.waiting,
                    "entries that stay as they are": counts.kept,
                }
                told = ", ".join(f"{what} {count:,}" for what, count in found.items() if count)
                info(f"  {group_id}: {scope}: {told}")
                updated += counts.updated
                recut += counts.recut
                waiting += counts.waiting
                kept += counts.kept
            for issue in result.failed[:5]:
                warn(f"  {group_id}: failed: {issue}")
            if len(result.failed) > 5:
                warn(f"  {group_id}: failed: {len(result.failed) - 5:,} more")
            if result.not_reached:
                warn(f"  {group_id}: memories not reached: {result.not_reached:,}")
            failed += len(result.failed)
            not_reached += result.not_reached

    if kept:
        info(
            "Entries that were edited or moved, or never had their memory's text, stay as they are "
            "and hidden. To show the new text to the readers of the memory, share the memory with "
            "its own scope and key: `sibyl admin memory share <id> --scope project --scope-key "
            "<project-id> --apply`. A private one has no key"
        )
    if waiting:
        info(
            "Hidden copies were promoted or shared. They stay hidden. Sharing the memory again "
            "publishes the new text to the readers that you name: `sibyl admin memory share <id> "
            "--scope <scope> --scope-key <key>`"
        )
    if kept or waiting:
        info("Name the key, because without one the command takes the project of your directory")
    if dry_run:
        info(
            f"Would update entries: {updated:,}. Each gets the new text, with new passages and "
            "links, and loses the links that were drawn from its old text"
        )
        info(f"Would make missing passages for entries: {recut:,}")
    else:
        success(f"Updated entries: {updated:,}. Made missing passages for entries: {recut:,}")
        if updated:
            info("A running server adds their vectors within about an hour")
    if failed:
        warn(f"Memories that failed: {failed:,}. The reasons are above")
    if not_reached:
        warn("Stopped early. Run it again to do the rest")
    return not failed and not not_reached


@app.command("backfill-revised-entries")
def backfill_revised_entries(
    org_id: Annotated[
        str,
        typer.Option("--org-id", help="Organization UUID; omit to sweep every org"),
    ] = "",
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run/--apply",
            help="Report counts without writing (default); --apply writes the new text",
        ),
    ] = True,
) -> None:
    """Give entries the text that their memory was revised to.

    An entry gets the new text when its memory is revised. An entry whose
    memory was revised on an earlier version still has the text from before,
    and stays hidden until the next correction of that memory. This updates
    all of them at once, in the same way: the new text, its passages and the
    facts drawn from it, while the ID, the title and the readers stay. A
    running server adds the entry's vector, within about an hour.

    Copies that were promoted or shared are only counted, because somebody has
    to decide who can read the new text. So are entries that somebody edited or
    moved: they stay as they are, because an edited text is nowhere else. Runs
    as a dry run by default; pass --apply to write. It is safe to run again,
    also while the server is running, and after Ctrl-C it finishes the memory
    at hand and stops.
    """
    from sibyl.cli.migrate import _no_server_on_an_embedded_store

    if dry_run:
        warn("DRY RUN - no changes will be made (pass --apply to write)")
    try:
        with _no_server_on_an_embedded_store(writes=not dry_run):
            finished = run_async(_update_revised_entries)(org_id, dry_run=dry_run)
    except typer.Exit:
        raise
    except Exception as e:
        exit_on_db_error(f"Backfill failed: {e}", e)
    if not finished:
        raise typer.Exit(code=1)


@app.command("rebuild-search")
def rebuild_search() -> None:
    """Build the search indexes of an embedded database again.

    Sibyl 1.9.0 and earlier damaged them: search misses entries, and saving one
    can fail. A server repairs a small database by itself when it starts. For a
    large one it logs embedded_search_incomplete with this command, because the
    server can't answer in the meantime. Stop it first. Ctrl-C is safe: the next
    run goes on with the rest. Until then, search finds less.

    A database that needs no repair stays as it is.
    """
    from sibyl.cli.migrate import _no_server_on_an_embedded_store
    from sibyl.config import settings
    from sibyl.embedded import default_embedded_data_dir
    from sibyl_core.backends.surreal.embedded_indexes import (
        rebuild_command,
        repair_embedded_database,
    )
    from sibyl_core.backends.surreal.url_schemes import is_memory_surreal_url

    url = settings.resolved_surreal_url
    with _no_server_on_an_embedded_store(writes=False) as folder:
        if is_memory_surreal_url(url):
            error("No database is configured. For the one of `sibyl serve`, run")
            command = rebuild_command(default_embedded_data_dir())
            console.print(f"  {command}", soft_wrap=True, markup=False, highlight=False)
            raise typer.Exit(code=1)
        if folder is None:
            success("Nothing to rebuild. Only an embedded database can need it, not a server's")
            return
        outcome = repair_embedded_database(url, folder, say=info, up_to=None)
    if outcome == "failed":
        error("The repair is not finished. Run this again to do the rest")
        raise typer.Exit(code=1)
    if outcome == "nothing":
        success(f"Nothing to rebuild. The search indexes in {folder} are whole")


# =============================================================================
# Graph runtime restore helpers
# =============================================================================


async def _prepare_graph_runtime_async(org_id: str, *, clean: bool) -> None:
    """Ensure the target graph runtime is ready for restore."""
    from sibyl_core.backends.surreal.schema import bootstrap_schema
    from sibyl_core.services.graph import get_surreal_graph_client

    client = await get_surreal_graph_client(org_id)

    # Bootstrap the SCHEMAFULL tables + indexes. With reset=True, this also
    # drops existing tables. With reset=False, IF NOT EXISTS lets it run
    # idempotently.
    await bootstrap_schema(client, reset=clean)

    if clean:
        await _clear_native_group_data(client, org_id)
        return


def _prepare_graph_runtime(org_id: str, *, clean: bool) -> None:
    """Ensure the target graph runtime is ready for restore."""

    @run_async
    async def _prepare() -> None:
        await _prepare_graph_runtime_async(org_id, clean=clean)

    _prepare()
