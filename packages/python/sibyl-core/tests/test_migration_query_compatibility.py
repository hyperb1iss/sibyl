"""The migration that keeps the checkpoint of an older content store."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from sibyl_core.backends.surreal import content_schema


async def test_content_bootstrap_has_the_checkpoint_migration(monkeypatch):
    client = SimpleNamespace(_url="memory://", execute_query=AsyncMock())
    apply = AsyncMock()
    monkeypatch.setattr(content_schema, "_assert_content_migrations_safe", AsyncMock())
    monkeypatch.setattr(content_schema, "apply_schema_migrations", apply)

    await content_schema.bootstrap_content_schema(client)

    migrations = apply.await_args.args[1]
    assert migrations[0].version == 1
    checkpoint = next(migration for migration in migrations if migration.version == 27)
    definition, backfill = checkpoint.statements
    assert definition.startswith("-- A checkpoint")
    assert "DEFINE FIELD OVERWRITE legacy_content_checkpoint" in definition
    assert "LET $checkpoint_rows = (SELECT id, revision, metadata" in backfill
    assert "FOR $row IN $checkpoint_rows {" in backfill
    assert "LET $capture_id = $row.id;" in backfill
    assert "UPDATE $capture_id MERGE" in backfill
