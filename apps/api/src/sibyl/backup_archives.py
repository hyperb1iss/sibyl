"""The configured backup archive store.

Every process that writes or serves organization backup archives (API
replicas and workers) opens the same store: the S3 prefix named by
``SIBYL_BACKUP_ARCHIVE_URL`` when set, otherwise ``SIBYL_BACKUP_DIR``, which
must then be a volume they all mount. A directory store keeps
``SIBYL_BACKUP_FREE_SPACE_RESERVE_MB`` free on that volume for its other
writers, validation receipts among them under the chart's default layout.
"""

from __future__ import annotations

from sibyl.config import settings
from sibyl_core.backends.archive_store import ArchiveStore, DirectoryArchiveStore

# What to set when the archive store is not shared, for every refusal and warning.
SHARED_ARCHIVE_STORE_REMEDIATION = (
    "Set SIBYL_BACKUP_ARCHIVE_URL to an S3 prefix, or SIBYL_BACKUP_DIR to a volume every "
    "API and worker process mounts (Helm: backend.backupArchives)."
)


def backup_archives_shared() -> bool:
    """Whether every process of this deployment writes backups to one store.

    A single process always does. Under Redis coordination the API and the
    workers run apart, usually in separate pods, and the default backup_dir
    is each one's own home directory: a worker would write archives the API
    cannot serve, onto disk a restart discards. Only an S3 archive URL or a
    backup_dir someone configured counts there.
    """
    if settings.resolved_coordination_backend != "redis":
        return True
    return bool(settings.backup_archive_url) or "backup_dir" in settings.model_fields_set


def backup_archive_store() -> ArchiveStore:
    if settings.backup_archive_url:
        from sibyl_core.backends.s3_archive_store import S3ArchiveStore, parse_s3_archive_url

        return S3ArchiveStore(parse_s3_archive_url(settings.backup_archive_url))
    return DirectoryArchiveStore(
        settings.backup_dir,
        reserve_bytes=settings.backup_free_space_reserve_mb * 1024 * 1024,
    )


__all__ = [
    "SHARED_ARCHIVE_STORE_REMEDIATION",
    "backup_archive_store",
    "backup_archives_shared",
]
