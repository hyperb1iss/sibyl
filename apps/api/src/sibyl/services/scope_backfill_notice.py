"""Tell an operator which graph rows wait for `sibyld migrate scope-backfill`.

A row that says neither a scope nor a project is hidden from everybody but the
member who wrote it until that command has found its readers. The command never runs
on its own, so the server says how many rows are waiting and what to run: once
at startup, and after a restore, which can bring such rows back.
"""

import structlog

from sibyl.persistence.organization_runtime import list_org_ids
from sibyl.persistence.row_captures import StoredRowCaptures
from sibyl.persistence.row_owners import resolve_row_owners
from sibyl_core.backends.surreal.schema_helpers import is_missing_table_error
from sibyl_core.migrate.scope_backfill import count_waiting_rows
from sibyl_core.services.graph_client import background_graph_client

log = structlog.get_logger()


async def scope_backfill_notice(organization_id: str) -> str | None:
    """What to tell the operator, or None when no row is waiting."""
    members = (await resolve_row_owners(organization_id)).members
    async with background_graph_client(organization_id) as client:
        try:
            waiting = await count_waiting_rows(
                client,
                group_id=organization_id,
                captures=StoredRowCaptures(organization_id),
                members=members,
            )
        except Exception as exc:
            # An organization that stored nothing yet has no graph tables.
            if is_missing_table_error(exc):
                return None
            raise
    if not waiting:
        return None
    return (
        f"{waiting} stored memories name no reader. Each is shown only to the member who "
        "wrote it, and to nobody when no member did. Nothing was deleted. To find their "
        f"readers, run: sibyld migrate scope-backfill --org-id {organization_id}"
    )


async def log_scope_backfill_notice(organization_id: str) -> None:
    """Log one organization's notice. A count that fails never fails its caller."""
    try:
        notice = await scope_backfill_notice(organization_id)
    except Exception as exc:
        log.warning(
            "Memories that name no reader could not be counted",
            organization_id=organization_id,
            error=str(exc),
        )
        return
    if notice is not None:
        log.warning(notice, organization_id=organization_id)


async def log_scope_backfill_notices() -> None:
    try:
        organization_ids = await list_org_ids()
    except Exception as exc:
        log.warning("Memories that name no reader could not be counted", error=str(exc))
        return
    for organization_id in organization_ids:
        await log_scope_backfill_notice(organization_id)
