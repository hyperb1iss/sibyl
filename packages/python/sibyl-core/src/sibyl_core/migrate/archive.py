"""Manifest-driven archives for graph/runtime migration rehearsals."""

from __future__ import annotations

import hashlib
import json
import tarfile
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

ARCHIVE_VERSION = "1.0"
MANIFEST_FILENAME = "manifest.json"
GRAPH_FILENAME = "graph.json"
AUTH_FILENAME = "auth.json"
CONTENT_FILENAME = "content.json"
BACKUP_METADATA_FILENAME = "metadata.json"


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class ArchiveFileManifest:
    """One logical file within a migration archive."""

    path: str
    sha256: str
    size_bytes: int
    kind: str = "other"
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ArchiveFileManifest:
        return cls(
            path=str(payload["path"]),
            sha256=str(payload["sha256"]),
            size_bytes=int(payload["size_bytes"]),
            kind=str(payload.get("kind", "other")),
            metadata=dict(payload.get("metadata", {})),
        )


@dataclass(frozen=True)
class ArchiveManifest:
    """Top-level archive manifest."""

    version: str
    created_at: str
    organization_id: str
    source_store: str
    files: dict[str, ArchiveFileManifest]
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["files"] = {
            name: asdict(file_manifest) for name, file_manifest in self.files.items()
        }
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ArchiveManifest:
        files = payload.get("files", {})
        return cls(
            version=str(payload.get("version") or ARCHIVE_VERSION),
            created_at=str(payload.get("created_at") or ""),
            organization_id=str(payload.get("organization_id") or ""),
            source_store=str(payload.get("source_store") or "unknown"),
            files={
                str(name): ArchiveFileManifest.from_dict(file_payload)
                for name, file_payload in files.items()
                if isinstance(file_payload, dict)
            },
            metadata=dict(payload.get("metadata", {})),
        )


@dataclass(frozen=True)
class LoadedArchive:
    """Archive contents loaded into memory for validation/import."""

    source: Path
    manifest: ArchiveManifest
    files: dict[str, bytes]


def build_manifest(
    *,
    organization_id: str,
    source_store: str,
    files: dict[str, bytes],
    file_metadata: dict[str, dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
) -> ArchiveManifest:
    file_metadata = file_metadata or {}
    return ArchiveManifest(
        version=ARCHIVE_VERSION,
        created_at=datetime.now(UTC).isoformat(),
        organization_id=organization_id,
        source_store=source_store,
        files={
            name: ArchiveFileManifest(
                path=name,
                sha256=_sha256_bytes(payload),
                size_bytes=len(payload),
                kind=file_metadata.get(name, {}).get("kind", "other"),
                metadata=dict(file_metadata.get(name, {})),
            )
            for name, payload in files.items()
        },
        metadata=dict(metadata or {}),
    )


def write_archive(
    output: Path,
    *,
    manifest: ArchiveManifest,
    files: dict[str, bytes],
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="sibyl_migrate_") as tmpdir:
        tmp_path = Path(tmpdir)
        manifest_path = tmp_path / MANIFEST_FILENAME
        manifest_path.write_text(
            json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        for name, payload in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)

        with tarfile.open(output, "w:gz", compresslevel=6) as tar:
            tar.add(manifest_path, arcname=MANIFEST_FILENAME)
            for name in sorted(files):
                tar.add(tmp_path / name, arcname=name)


def _load_archive_bytes(source: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}

    if source.is_dir():
        for path in source.rglob("*"):
            if path.is_symlink():
                raise ValueError("Archive directory contains a symlink")
            if path.is_file():
                files[path.relative_to(source).as_posix()] = path.read_bytes()
        return files

    if source.is_file() and (source.name.endswith(".tar.gz") or source.name.endswith(".tgz")):
        with tarfile.open(source, "r:gz") as tar:
            for member in tar.getmembers():
                path = PurePosixPath(member.name)
                if member.isdir():
                    continue
                if (
                    not member.isfile()
                    or path.is_absolute()
                    or ".." in path.parts
                    or member.name in files
                ):
                    raise ValueError("Archive contains an unsafe or duplicate member")
                extracted = tar.extractfile(member)
                if extracted is None:
                    continue
                files[member.name] = extracted.read()
        return files

    msg = f"Unsupported archive source: {source}"
    raise ValueError(msg)


def load_archive(source: Path) -> LoadedArchive:
    files = _load_archive_bytes(source)
    manifest_bytes = files.pop(MANIFEST_FILENAME, None)
    if manifest_bytes is None:
        from sibyl_core.migrate.backup_envelope import load_backup_archive

        return load_backup_archive(source, files)
    if BACKUP_METADATA_FILENAME in files:
        raise ValueError("Archive contains ambiguous manifest and backup metadata")
    manifest = ArchiveManifest.from_dict(json.loads(manifest_bytes.decode("utf-8")))
    return LoadedArchive(source=source, manifest=manifest, files=files)


def _validate_tabular_archive_payload(
    *,
    filename: str,
    payload: dict[str, Any],
    errors: list[str],
) -> None:
    tables = payload.get("tables")
    row_counts = payload.get("row_counts", {})
    if not isinstance(row_counts, dict):
        errors.append(f"{filename} row_counts must be a JSON object")
        row_counts = {}
    if not isinstance(tables, dict):
        errors.append(f"{filename} tables must be a JSON object")
        return

    actual_total_rows = 0
    for table_name, rows in tables.items():
        if not isinstance(rows, list):
            errors.append(f"{filename} table {table_name} must be a JSON array")
            continue
        actual_total_rows += len(rows)
        declared_row_count = row_counts.get(table_name)
        if declared_row_count is None:
            continue
        try:
            normalized_row_count = int(declared_row_count)
        except (TypeError, ValueError):
            errors.append(
                f"{filename} {table_name} row_count must be an integer, got {declared_row_count!r}"
            )
            continue
        if normalized_row_count != len(rows):
            errors.append(
                f"{filename} {table_name} row_count mismatch: "
                f"declared {normalized_row_count}, found {len(rows)} rows"
            )

    declared_total_rows = payload.get("total_rows")
    if declared_total_rows is None:
        return
    try:
        normalized_total_rows = int(declared_total_rows)
    except (TypeError, ValueError):
        errors.append(f"{filename} total_rows must be an integer, got {declared_total_rows!r}")
        return
    if normalized_total_rows != actual_total_rows:
        errors.append(
            f"{filename} total_rows mismatch: "
            f"declared {normalized_total_rows}, found {actual_total_rows} rows"
        )


def validate_archive(archive: LoadedArchive) -> list[str]:
    errors: list[str] = []

    if not archive.manifest.files:
        errors.append("manifest does not declare any files")

    for name, file_manifest in archive.manifest.files.items():
        payload = archive.files.get(name)
        if payload is None:
            errors.append(f"missing archive file: {name}")
            continue

        actual_sha = _sha256_bytes(payload)
        if actual_sha != file_manifest.sha256:
            errors.append(
                f"checksum mismatch for {name}: expected {file_manifest.sha256}, got {actual_sha}"
            )

        if len(payload) != file_manifest.size_bytes:
            errors.append(
                f"size mismatch for {name}: expected {file_manifest.size_bytes}, got {len(payload)}"
            )

    for unexpected in sorted(set(archive.files) - set(archive.manifest.files)):
        errors.append(f"unexpected archive file not listed in manifest: {unexpected}")

    graph_bytes = archive.files.get(GRAPH_FILENAME)
    if graph_bytes is not None:
        try:
            graph_payload = json.loads(graph_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"graph.json is not valid UTF-8 JSON: {exc}")
        else:
            declared_entities = graph_payload.get("entity_count")
            declared_relationships = graph_payload.get("relationship_count")
            declared_episodes = graph_payload.get("episode_count")
            declared_mentions = graph_payload.get("mention_count")
            entities = graph_payload.get("entities", [])
            relationships = graph_payload.get("relationships", [])
            episodes = graph_payload.get("episodes", [])
            mentions = graph_payload.get("mentions", [])

            if isinstance(declared_entities, int) and declared_entities != len(entities):
                errors.append(
                    "graph.json entity_count mismatch: "
                    f"declared {declared_entities}, found {len(entities)} entities"
                )
            if isinstance(declared_relationships, int) and declared_relationships != len(
                relationships
            ):
                errors.append(
                    "graph.json relationship_count mismatch: "
                    f"declared {declared_relationships}, found {len(relationships)} relationships"
                )
            if isinstance(declared_episodes, int) and declared_episodes != len(episodes):
                errors.append(
                    "graph.json episode_count mismatch: "
                    f"declared {declared_episodes}, found {len(episodes)} episodes"
                )
            if isinstance(declared_mentions, int) and declared_mentions != len(mentions):
                errors.append(
                    "graph.json mention_count mismatch: "
                    f"declared {declared_mentions}, found {len(mentions)} mentions"
                )

            payload_org_id = str(graph_payload.get("organization_id") or "")
            manifest_org_id = archive.manifest.organization_id
            if payload_org_id and manifest_org_id and payload_org_id != manifest_org_id:
                errors.append(
                    "graph.json organization_id mismatch: "
                    f"manifest {manifest_org_id}, payload {payload_org_id}"
                )

    auth_bytes = archive.files.get(AUTH_FILENAME)
    if auth_bytes is not None:
        try:
            auth_payload = json.loads(auth_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"auth.json is not valid UTF-8 JSON: {exc}")
        else:
            _validate_tabular_archive_payload(
                filename=AUTH_FILENAME,
                payload=auth_payload,
                errors=errors,
            )

    content_bytes = archive.files.get(CONTENT_FILENAME)
    if content_bytes is not None:
        try:
            content_payload = json.loads(content_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"content.json is not valid UTF-8 JSON: {exc}")
        else:
            _validate_tabular_archive_payload(
                filename=CONTENT_FILENAME,
                payload=content_payload,
                errors=errors,
            )
            if isinstance(content_payload, dict):
                from sibyl_core.migrate.validation_receipt_archive import prepare_payload

                try:
                    prepare_payload(content_payload)
                except (ValueError, TypeError, KeyError) as exc:
                    errors.append(f"content.json validation receipts are invalid: {exc}")

    if not errors:
        try:
            _sealed_memory_payloads(archive)
        except (ValueError, TypeError, KeyError, RuntimeError) as exc:
            errors.append(f"archive source integrity validation failed: {exc}")
    return errors


def _sealed_memory_payloads(archive: LoadedArchive):
    from sibyl_core.migrate.archive_lineage import seal_archive_lineage

    graph = archive.files.get(GRAPH_FILENAME)
    content = archive.files.get(CONTENT_FILENAME)
    return seal_archive_lineage(
        json.loads(graph.decode("utf-8")) if graph is not None else None,
        json.loads(content.decode("utf-8")) if content is not None else None,
    )


def graph_payload_from_archive(archive: LoadedArchive) -> dict[str, Any] | None:
    graph, _, _ = _sealed_memory_payloads(archive)
    return graph


def auth_payload_from_archive(archive: LoadedArchive) -> dict[str, Any] | None:
    payload = archive.files.get(AUTH_FILENAME)
    if payload is None:
        return None
    return json.loads(payload.decode("utf-8"))


def content_payload_from_archive(archive: LoadedArchive) -> dict[str, Any] | None:
    _, content, _ = _sealed_memory_payloads(archive)
    return content


def normalize_relationship_payloads(
    relationships: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize legacy relationship rows to the effective restore shape.

    Restore semantics currently preserve the first unique
    ``(source_id, relationship_type, target_id)`` triplet, then let later
    duplicate UUIDs overwrite earlier rows because the active runtime uses a
    delete-by-uuid upsert. Verification has to model the same behavior or it
    will fail on legacy archives that contain duplicate edge rows.
    """

    deduped_by_triplet: list[dict[str, Any]] = []
    seen_triplets: set[tuple[str, str, str]] = set()

    for payload in relationships:
        source_id = str(payload.get("source_id") or payload.get("source_node_uuid") or "")
        relationship_type = str(
            payload.get("relationship_type") or payload.get("rel_type") or payload.get("name") or ""
        )
        target_id = str(payload.get("target_id") or payload.get("target_node_uuid") or "")
        triplet = (source_id, relationship_type, target_id)

        if all(triplet) and triplet in seen_triplets:
            continue
        if all(triplet):
            seen_triplets.add(triplet)
        deduped_by_triplet.append(payload)

    deduped_by_id: dict[str, dict[str, Any]] = {}
    passthrough: list[dict[str, Any]] = []
    for payload in deduped_by_triplet:
        relationship_id = str(payload.get("id") or payload.get("uuid") or "").strip()
        if not relationship_id:
            passthrough.append(payload)
            continue
        deduped_by_id[relationship_id] = payload

    return [*passthrough, *deduped_by_id.values()]


def normalize_mention_payloads(
    mentions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize legacy mention rows to the effective restore shape."""

    deduped_by_id: dict[str, dict[str, Any]] = {}
    passthrough: list[dict[str, Any]] = []

    for payload in mentions:
        mention_id = str(payload.get("uuid") or "").strip()
        if not mention_id:
            passthrough.append(payload)
            continue
        deduped_by_id[mention_id] = payload

    return [*passthrough, *deduped_by_id.values()]


def effective_graph_counts(graph_payload: dict[str, Any]) -> dict[str, int]:
    """Return the effective graph counts after restore normalization.

    A restore leaves out a link when one of its ends isn't there.
    """

    entities = list(graph_payload.get("entities", []))
    episodes = list(graph_payload.get("episodes", []))
    entity_ids = {str(row.get("id")) for row in entities}
    episode_ids = {str(row.get("uuid")) for row in episodes}

    def linked(rows: list[dict[str, Any]], sources: set[str]) -> list[dict[str, Any]]:
        return [
            row
            for row in rows
            if str(row.get("source_id") or row.get("source_node_uuid")) in sources
            and str(row.get("target_id") or row.get("target_node_uuid")) in entity_ids
        ]

    relationships = linked(graph_payload.get("relationships", []), entity_ids)
    mentions = linked(graph_payload.get("mentions", []), episode_ids)
    return {
        "entity_count": int(graph_payload.get("entity_count") or len(entities)),
        "relationship_count": int(
            graph_payload.get("effective_relationship_count")
            or len(normalize_relationship_payloads(relationships))
        ),
        "episode_count": int(graph_payload.get("episode_count") or len(episodes)),
        "mention_count": int(
            graph_payload.get("effective_mention_count")
            or len(normalize_mention_payloads(mentions))
        ),
    }


__all__ = [
    "ARCHIVE_VERSION",
    "AUTH_FILENAME",
    "CONTENT_FILENAME",
    "GRAPH_FILENAME",
    "MANIFEST_FILENAME",
    "ArchiveFileManifest",
    "ArchiveManifest",
    "LoadedArchive",
    "auth_payload_from_archive",
    "build_manifest",
    "content_payload_from_archive",
    "effective_graph_counts",
    "graph_payload_from_archive",
    "load_archive",
    "normalize_mention_payloads",
    "normalize_relationship_payloads",
    "validate_archive",
    "write_archive",
]
