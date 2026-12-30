"""Entity write manager for the native graph."""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from datetime import UTC, datetime
from itertools import batched
from typing import TYPE_CHECKING, Any

import structlog

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.schema_version import SurrealExecute
from sibyl_core.embeddings.provenance import same_vector_identity
from sibyl_core.embeddings.providers import entity_embedding_text
from sibyl_core.errors import EntityNotFoundError, RevisionConflictError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.bookkeeping import ACTIVITY_FIELDS
from sibyl_core.services.graph_account_rows import private_rows_going_with
from sibyl_core.services.graph_common import (
    execute_graph_transaction as _execute_graph_transaction,
)
from sibyl_core.services.graph_embeddings import (
    _entities_with_native_embeddings,
    _entity_with_native_embedding,
    entity_left_without_a_vector,
    entity_owed_a_vector,
    withheld_entity_ids,
)
from sibyl_core.services.graph_entity_store import (
    _CONTENT_MIRRORS_DESCRIPTION_TYPES,
    ENTITY_SUMMARY,
    _complete_embedding_manifest,
    _entity_update_patch,
    _heal_metadata_snapshots_for_write,
    _heal_one_metadata_snapshot,
    _insert_entity_if_absent,
    _persisted_entity_embedding_text,
    _replace_entities_bulk,
    _replace_entity,
    _stamp_entities_owed_a_vector,
    _update_entity_embeddings_if_current,
    enforce_title_limit,
    titles_over_limit,
)
from sibyl_core.services.graph_entity_work_items import _EntityWorkItemManager
from sibyl_core.services.graph_records import (
    _entity_from_row,
    entity_from_surreal_row,
    observed_row,
    still_as_read,
)
from sibyl_core.services.graph_task_notes import NOTES_GO_ALONG
from sibyl_core.services.proof_moves import MOVE_PROOF, proof_move

if TYPE_CHECKING:
    from sibyl_core.models.experience import OperationalExperienceProjection
    from sibyl_core.services.graph_write_authority import OwnIds
    from sibyl_core.services.operational_projection import OperationalProjectionSource

log = structlog.get_logger()
# One transaction deletes at most this many rows with their links.
_DELETED_TOGETHER = 200

# Links that the server didn't draw itself.
_BY_A_PERSON = "attributes.auto_linked != true AND attributes.auto_projected != true"

# A lesson stays when somebody linked to it, wherever that link starts, except from
# what this delete was asked for and from the other lesson if that goes. The server
# draws links of its own, from the passages of the lesson and from what is alike. One
# lesson that stays can keep the next, so this runs once for each of them.
_UNUSED_LESSONS = f"""
LET $lessons = SELECT id, uuid FROM $lessons.id WHERE (SELECT VALUE id FROM <-relates_to
    WHERE source_id NOT IN array::concat($leaving, $lessons.uuid)
    AND {_BY_A_PERSON} LIMIT 1) = [];
"""

# Adds those of `$drawn` that were taken from an entry that is gone and that no other
# entry mentions. Nobody can open a name, a fact or a passage without what it
# was taken from, so an edit keeps none of them. `$gone` go in the same transaction,
# and this runs before that: the embedded engine doesn't see the links of a row when
# one of them went in the same transaction.
_LEFT_OVER = """
LET $left = SELECT VALUE id FROM $drawn WHERE attributes.projection_kind != NONE
    AND (attributes.source_entity_id IN $gone
        OR type::record(string::concat('source_states:', crypto::sha256(type::string(
            [$group_id, 'graph_entity', attributes.source_entity_id])))).deleted = true)
    AND (SELECT VALUE id FROM <-relates_to WHERE source_id NOT IN $gone AND name = 'MENTIONS'
        AND attributes.auto_projected = true LIMIT 1) = [];
LET $kept = SELECT VALUE uuid FROM $drawn
    WHERE attributes.projection_kind != NONE AND id NOT IN $left;
LET $edges = array::union($edges, array::flatten(
    (SELECT VALUE array::concat(<-relates_to, ->relates_to) FROM $left)));
LET $entities = array::union($entities, $left);
"""


class EntityManager(_EntityWorkItemManager):
    supports_bounded_entity_list = True
    supports_lightweight_entity_list = True

    async def publish_operational_entities(
        self, source: OperationalProjectionSource, *, retired_ids: tuple[str, ...] = ()
    ) -> OperationalExperienceProjection:
        """Write source-bound entities with a pending manifest, without edges."""
        from sibyl_core.services.graph_entity_store import _publish_operational_entities

        return await _publish_operational_entities(
            self._client, source, group_id=self._group_id, retired_ids=retired_ids
        )

    async def publish_operational_manifest(
        self, source: OperationalProjectionSource, *, embedding_pending: bool
    ) -> str:
        """Commit the source-bound inventory after its entity and edge writes."""
        from sibyl_core.projection.experience import operational_experience_manifest_with_state

        projection = await source.projection()
        expected = operational_experience_manifest_with_state(projection, "complete")
        if not embedding_pending and self._embedding_provider is None:
            raise RuntimeError("embedding manifest requires a configured provider")
        return await _complete_embedding_manifest(
            self._client,
            expected,
            group_id=self._group_id,
            embedding_metadata=(
                self._embedding_provider.metadata.to_dict()
                if self._embedding_provider
                else {"dimensions": 0}
            ),
            complete=True,
            operational_source=source,
            embedding_pending=embedding_pending,
        )

    async def create_direct_if_absent(
        self,
        entity: Entity,
        *,
        derivation: Mapping[str, object] | None = None,
        execute_query: SurrealExecute | None = None,
        generate_embedding: bool = False,
    ) -> tuple[Entity, bool]:
        """Insert once, returning the stored row and whether this call created it."""
        if generate_embedding:
            entity = await self._prepared(entity, generate_embedding=True)
        row, created = await _insert_entity_if_absent(
            self._client,
            entity,
            group_id=self._group_id,
            derivation=derivation,
            **({"execute_query": execute_query} if execute_query is not None else {}),
        )
        return _entity_from_row(row), created

    async def create_direct(
        self,
        entity: Entity,
        *,
        generate_embedding: bool = True,
        made_from: Entity | None = None,
    ) -> str:
        """Store an entity, new or over the one that has its id.

        With ``made_from``, an entry as it was read, only while that row is stored.
        A delete of it that runs at the same time comes before this or after it.

        Raises:
            EntityNotFoundError: If the row of ``made_from`` is gone.
        """
        entity = await self._prepared(entity, generate_embedding=generate_embedding)
        await _replace_entity(self._client, entity, group_id=self._group_id, made_from=made_from)
        return entity.id

    async def _prepared(self, entity: Entity, *, generate_embedding: bool) -> Entity:
        if generate_embedding:
            return await _entity_with_native_embedding(entity, self._embedding_provider)
        return entity_left_without_a_vector(entity, self._embedding_provider)

    async def create_direct_bulk_authorized(
        self,
        entities: Sequence[Entity],
        *,
        own_ids: OwnIds,
    ) -> list[Entity]:
        """Persist writes in one commit, each under an ID that is its writer's when it commits.

        They are stored without vectors. What a save leaves on a row is known
        when it commits, and only the text that is stored has a vector: see
        ``embed_stored``.
        """
        from sibyl_core.services.graph_write_authority import replace_authorized_entities

        return await replace_authorized_entities(
            self._client,
            await self.prepare_entities_for_write(
                [entity.model_copy(update={"embedding": None}) for entity in entities]
            ),
            group_id=self._group_id,
            own_ids=own_ids,
        )

    async def embed_stored(self, entities: Sequence[Entity]) -> None:
        """Give stored rows the vectors they are owed. It never fails the save they are from."""
        try:
            await self.backfill_embeddings_if_current(entities)
        except Exception as exc:
            # A row names the vector that it is owed, so the embedding sweep finds it.
            log.warning(
                "stored_entities_not_embedded",
                entity_ids=[entity.id for entity in entities],
                error=str(exc),
            )

    async def load_projection_source(self, source_id: str):
        from sibyl_core.services.graph_derivations import load_graph_projection_source

        return await load_graph_projection_source(
            self._client, organization_id=self._group_id, source_id=source_id
        )

    async def create_direct_bulk(
        self,
        entities: Sequence[Entity],
        *,
        generate_embeddings: bool = False,
        embedding_batch_size: int = 64,
        write_batch_size: int = 128,
        projection_source=None,
    ) -> list[str]:
        prepared_entities = await self.prepare_entities_for_write(
            entities,
            generate_embeddings=generate_embeddings,
            embedding_batch_size=embedding_batch_size,
        )
        if not prepared_entities:
            return []

        created_ids: list[str] = []
        batch_size = max(int(write_batch_size), 1)
        for index in range(0, len(prepared_entities), batch_size):
            batch = prepared_entities[index : index + batch_size]
            await _replace_entities_bulk(
                self._client, batch, group_id=self._group_id, projection_source=projection_source
            )
            created_ids.extend(entity.id for entity in batch)
        return created_ids

    async def prepare_entities_for_write(
        self,
        entities: Sequence[Entity],
        *,
        generate_embeddings: bool = False,
        embedding_batch_size: int = 64,
    ) -> list[Entity]:
        if generate_embeddings:
            return await _entities_with_native_embeddings(
                entities,
                self._embedding_provider,
                batch_size=embedding_batch_size,
            )
        return [
            entity_left_without_a_vector(entity, self._embedding_provider) for entity in entities
        ]

    async def backfill_embeddings_if_current(
        self,
        entities: Sequence[Entity],
        *,
        embedding_batch_size: int = 64,
        operational_source: OperationalProjectionSource | None = None,
    ) -> list[str]:
        if operational_source is not None:
            projection = await operational_source.projection()
            expected = {entity.id: entity for entity in projection.entities}
            if any(
                entity.id not in expected
                or entity_embedding_text(entity) != entity_embedding_text(expected[entity.id])
                for entity in entities
            ):
                raise ValueError("operational embedding input differs from retained source")
        rows_by_id = {
            str(row["uuid"]): row
            for row in await self._get_many_rows([entity.id for entity in entities])
        }

        # Stored text can differ from the canonical read form by whitespace the
        # read path strips, so currency, ancestry and publication checks stay on
        # the canonical entity every other reader sees, and only the fenced
        # write carries the exact bytes on disk.
        stored_text_by_id: dict[str, dict[str, str]] = {}

        def load_matching_entity(expected: Entity) -> Entity | None:
            row = rows_by_id.get(expected.id)
            if row is None:
                return None
            hydrated = entity_from_surreal_row(row)
            if (
                operational_source is None
                and hydrated.derivation_required
                and hydrated.metadata.get("operational_source_id")
            ):
                return None
            hydrated_text = entity_embedding_text(hydrated)
            if hydrated_text not in {
                entity_embedding_text(expected),
                _persisted_entity_embedding_text(expected),
            }:
                return None
            stored_text_by_id[hydrated.id] = {
                "name": str(row.get("name") or ""),
                "description": str(row.get("description") or ""),
                "content": str(row.get("content") or ""),
            }
            return hydrated

        def stored_write_form(entity: Entity) -> Entity:
            """Fence the write against the stored row, not its normalized read."""
            stored = stored_text_by_id.get(entity.id)
            return entity if stored is None else entity.model_copy(update=stored)

        loaded = [load_matching_entity(entity) for entity in entities]
        rows_by_id.clear()
        current_entities = [entity for entity in loaded if entity is not None]
        initial_snapshot = None
        if operational_source is None:
            protected_ids = [entity.id for entity in current_entities if entity.derivation_required]
            if protected_ids:
                from sibyl_core.services.operational_relationships import _snapshot

                initial_snapshot = await _snapshot(
                    self._client,
                    organization_id=self._group_id,
                    ids=protected_ids,
                    relationship_ids=[],
                )
            current_entities = await self._available_embedding_targets(current_entities)
        provider_metadata = (
            self._embedding_provider.metadata.to_dict() if self._embedding_provider else None
        )
        ready_ids = {
            entity.id
            for entity in current_entities
            if entity.embedding
            and (
                provider_metadata is None
                or same_vector_identity(
                    entity.metadata.get("embedding_metadata"), provider_metadata
                )
            )
        }
        pending_entities = [
            entity.model_copy(update={"embedding": None})
            for entity in current_entities
            if entity.id not in ready_ids
        ]
        prepared: list[Entity] = []
        batch_size = max(int(embedding_batch_size), 1)
        for index in range(0, len(pending_entities), batch_size):
            batch = pending_entities[index : index + batch_size]
            if operational_source is not None:
                await operational_source.current()
            elif self._embedding_provider is not None:
                # The job may have been queued before a correction retired the
                # row. It stays owed a vector, for the sweep to make if the
                # row is restored.
                withheld = await withheld_entity_ids(
                    self._client, [entity.id for entity in batch], group_id=self._group_id
                )
                prepared.extend(
                    entity_owed_a_vector(entity, self._embedding_provider)
                    for entity in batch
                    if entity.id in withheld
                )
                batch = [entity for entity in batch if entity.id not in withheld]
            prepared.extend(
                await self.prepare_entities_for_write(
                    batch, generate_embeddings=True, embedding_batch_size=batch_size
                )
            )
        if operational_source is None:
            # The provider refused these, or they were withheld from it. A
            # manifest tracks its own rows; any other row waits for the
            # embedding sweep once it is stamped.
            await _stamp_entities_owed_a_vector(
                self._client,
                [entity for entity in prepared if not entity.embedding],
                group_id=self._group_id,
            )
        written_ids: set[str] = set()
        for index in range(0, len(prepared), batch_size):
            if operational_source is not None:
                await operational_source.current()
            batch = prepared[index : index + batch_size]
            snapshot = None
            if operational_source is None and any(entity.derivation_required for entity in batch):
                from sibyl_core.services.operational_relationships import _snapshot

                protected_ids = [entity.id for entity in batch if entity.derivation_required]
                snapshot = await _snapshot(
                    self._client,
                    organization_id=self._group_id,
                    ids=protected_ids,
                    relationship_ids=[],
                )
                if initial_snapshot is None:
                    raise RuntimeError("protected embedding lacks its initial source snapshot")
                unchanged = {
                    entity_id
                    for entity_id in protected_ids
                    if all(
                        [row for row in initial_snapshot[kind] if row[id_key] == entity_id]
                        == [row for row in snapshot[kind] if row[id_key] == entity_id]
                        for kind, id_key in (("associations", "target_id"), ("states", "source_id"))
                    )
                }
                batch = [
                    entity
                    for entity in batch
                    if not entity.derivation_required or entity.id in unchanged
                ]
                batch = await self._available_embedding_targets(batch)
                # Bind exactly the graph snapshot whose current ancestry was checked.
                captured = {
                    row["uuid"]: entity_from_surreal_row(row) for row in snapshot["targets"]
                }
                batch = [
                    entity
                    for entity in batch
                    if not entity.derivation_required
                    or (
                        entity.id in captured
                        and entity_embedding_text(entity)
                        == entity_embedding_text(captured[entity.id])
                    )
                ]
            written_ids.update(
                await _update_entity_embeddings_if_current(
                    self._client,
                    [stored_write_form(entity) for entity in batch],
                    group_id=self._group_id,
                    **({"derivation_snapshot": snapshot} if snapshot is not None else {}),
                )
            )
        if operational_source is not None:
            await operational_source.current()
        ready_ids.update(written_ids)
        return [entity.id for entity in current_entities if entity.id in ready_ids]

    async def _available_embedding_targets(self, entities: Sequence[Entity]) -> list[Entity]:
        """Revalidate protected publications without adopting changed queued evidence."""
        from sibyl_core.services.eval_publication_guards import available_graph_entity_rows
        from sibyl_core.services.graph_derivations import graph_target_digest

        protected = [entity for entity in entities if entity.derivation_required]
        if not protected:
            return list(entities)
        ids = {entity.id for entity in protected}
        current = {
            entity.id: entity for entity in await self.get_many(list(ids)) if entity.id in ids
        }
        available = await available_graph_entity_rows(
            self._group_id, current, graph_client=self._client
        )
        return [
            entity
            for entity in entities
            if not entity.derivation_required
            or (
                entity.id in available
                and graph_target_digest(entity) == graph_target_digest(available[entity.id])
            )
        ]

    async def complete_embedding_manifest(self, expected: Entity, *, complete: bool = True) -> str:
        if self._embedding_provider is None:
            raise RuntimeError("embedding manifest requires a configured provider")
        return await _complete_embedding_manifest(
            self._client,
            expected,
            group_id=self._group_id,
            embedding_metadata=self._embedding_provider.metadata.to_dict(),
            complete=complete,
        )

    async def create(self, entity: Entity) -> str:
        return await self.create_direct(entity)

    async def delete(self, entity_id: str) -> bool:
        return entity_id in await self.delete_many([entity_id])

    async def delete_many(
        self,
        entity_ids: Sequence[str],
        *,
        at_revision: tuple[str, int] | None = None,
        as_read: Sequence[Mapping[str, object]] | None = None,
        made_from: str | None = None,
        lessons: Sequence[str] = (),
    ) -> set[str]:
        """Delete several entities and their links in one transaction.

        ``at_revision`` names one of them and the revision it has to be stored
        at. If it is stored at another one, nothing is deleted, and
        ``RevisionConflictError`` says which. ``as_read`` names the stored rows
        that they were read from (see `observed_row`). If one of the ids has
        another row by now, or a row changed, nothing is deleted.

        ``made_from`` names one of them whose names, facts and passages go
        along, except those that another entry mentions as well. ``lessons``
        are the ids of what that one taught, if it is a task. They go along
        with their own names, facts and passages, except a lesson that somebody
        edited or that another entry links to. Two entries that share a name can
        be deleted at the same time, and each delete still sees the other entry.
        So the names that were kept are looked at once more after the commit,
        and so is what a job stored for the entry in the meantime. If that
        fails, it is logged, and the delete is done all the same.

        Returns the ids that existed. The links and rows are looked up by index
        first, in clumps the planner serves (see `in_clumps`), and deleted by
        record id. A filter that joins the group to `source_id = x OR target_id
        = x` reads every edge of the organization for each id instead.

        The database drops the links of a deleted record itself, `mentions`
        among them. Only the embedded engine needs the lookup of `relates_to`:
        it stops at a link that already went in the same transaction, and
        leaves the record's other ones.
        """
        wanted = [entity_id for entity_id in dict.fromkeys(entity_ids) if entity_id]
        if not wanted:
            return set()
        params: dict[str, Any] = {}

        def ids_from(
            table: str, column: str, name: str = "ids", values: Sequence[str] = wanted
        ) -> str:
            lookup, clumps = clumped(
                f"SELECT VALUE id FROM {table} WHERE {column} IN ${name}", name, values
            )
            params.update(clumps)
            return lookup

        guard = ""
        if at_revision is not None:
            params["guarded"], params["expected"] = at_revision
            guard = """
            LET $actual = (SELECT VALUE revision FROM entity
                WHERE uuid = $guarded AND group_id = $group_id)[0];
            IF $actual != NONE AND $actual != $expected { RETURN {actual: $actual}; };
            """
        entities = ids_from("entity", "uuid")
        if as_read is not None:
            params["as_read"] = as_read
            # The index can lead to one row of an id that is stored twice.
            guard += f"""
            LET $rows = array::union({entities}, $as_read.record);
            LET $changed = (SELECT VALUE id FROM $rows
                WHERE {{record: id, revision: (revision ?? 1)}} NOT IN $as_read);
            IF $changed != [] {{ RETURN {{deleted: []}}; }};
            """
            entities = "$rows"
        made = ""
        sources = [made_from, *lessons] if made_from is not None else []
        if sources:
            params["leaving"] = wanted
            taught = ids_from("entity", "uuid", "taught", lessons)
            made = f"""
            LET $lessons = SELECT id, uuid FROM {taught} WHERE modified_by = NONE;
            {_UNUSED_LESSONS * len(lessons)}
            LET $gone = array::concat($leaving, $lessons.uuid);
            LET $entities = array::union($entities, $lessons.id);
            LET $edges = array::union($edges, array::flatten(
                (SELECT VALUE array::concat(<-relates_to, ->relates_to) FROM $lessons.id)));
            LET $drawn = array::union(
                {ids_from("entity", "attributes.source_entity_id", "sources", sources)},
                (SELECT VALUE out FROM $edges WHERE name = 'MENTIONS'));
            {_LEFT_OVER}
            """
        edges = f"""array::union(
                {ids_from("relates_to", "source_id")},
                {ids_from("relates_to", "target_id")})"""

        result = await self._delete_at_once(guard, edges, entities, made, params)
        actual, deleted = result.get("actual"), result.get("deleted")
        if at_revision is not None and isinstance(actual, int):
            raise RevisionConflictError(*at_revision, actual)
        if not isinstance(deleted, list):
            raise RuntimeError("Delete returned no transaction receipt")
        if sources:
            params = {"leaving": sources}
            by_source = ids_from("entity", "attributes.source_entity_id", "sources", sources)
            by_id = ids_from("entity", "uuid", "kept", result.get("kept") or [])
            made = f"""
            LET $gone = array::complement($leaving,
                (SELECT VALUE uuid FROM {ids_from("entity", "uuid", "again", sources)}));
            LET $edges = SELECT VALUE id FROM $edges WHERE source_id IN $gone;
            LET $drawn = array::union({by_source}, {by_id});
            {_LEFT_OVER}
            """
            edges = ids_from("relates_to", "source_id", "late", sources)
            try:
                deleted += (await self._delete_at_once("", edges, "[]", made, params))["deleted"]
            except Exception as exc:
                # The entries are deleted by now, and the caller has to know that.
                log.warning("delete_left_names", entity_id=made_from, error_type=type(exc).__name__)
        return {str(entity_id) for entity_id in deleted}

    async def delete_outdated(self, entry_id: str, rows: Sequence[Entity]) -> set[str]:
        """Delete names and facts that were drawn from an older text of an entry.

        One that another entry mentions as well stays, and so does one that has
        changed since it was read: a job has written it again by then. The new text
        can have the same name, so one that a person linked to stays too.
        """
        if not rows:
            return set()
        lookup, clumps = clumped(
            "SELECT VALUE id FROM entity WHERE uuid IN $ids", "ids", [row.id for row in rows]
        )
        made = f"""
        LET $drawn = SELECT VALUE id FROM {lookup}
            WHERE {{record: id, revision: (revision ?? 1)}} IN $as_read
            AND (SELECT VALUE id FROM <->relates_to WHERE {_BY_A_PERSON} LIMIT 1) = [];
        {_LEFT_OVER}
        """
        params = {**clumps, "gone": [entry_id], "as_read": [observed_row(row) for row in rows]}
        return {*(await self._delete_at_once("", "[]", "[]", made, params))["deleted"]}

    async def _delete_at_once(
        self, guard: str, edges: str, entities: str, made: str, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Delete these links and rows, and what `made` adds to them, in one transaction."""
        [result] = await _execute_graph_transaction(
            self._client,
            f"""
            BEGIN TRANSACTION;
            LET $result = {{
            {guard}
            LET $edges = {edges};
            LET $entities = {entities};
            {made}
            DELETE $edges WHERE group_id = $group_id;
            LET $deleted = (DELETE $entities WHERE group_id = $group_id RETURN BEFORE).uuid;
            RETURN {{deleted: $deleted, kept: $kept}};
            }};
            RETURN $result;
            COMMIT TRANSACTION;
            """,
            group_id=self._group_id,
            **params,
        )
        return result

    async def delete_private_rows_of(self, accounts: Set[str]) -> tuple[int, list[str]]:
        """Delete what is private to these accounts and written by them, with its links.

        Passages, facts, names and results of a reflection are rows of their own
        in the same private scope, so they go as well. Returns how many went,
        and the ids of those that wait for the next run.

        A row that changed since it was read waits. So does what it needs as its
        proof that it belongs to the account (see `graph_account_rows`).
        """
        going = await private_rows_going_with(self._client, accounts, group_id=self._group_id)
        deleted = 0
        waiting: list[str] = []
        needed: set[str] = set()

        async def delete(ids: Sequence[str]) -> int:
            as_read = [row for uuid in ids for row in going[uuid].as_read]
            return len(await self.delete_many(ids, as_read=as_read))

        for together in batched(going, _DELETED_TOGETHER, strict=False):
            if needed.isdisjoint(together) and (went := await delete(together)):
                deleted += went
                continue
            for uuid in together:
                if uuid not in needed and (went := await delete([uuid])):
                    deleted += went
                else:
                    waiting.append(uuid)
                    needed |= going[uuid].needs
        return deleted, waiting

    async def _readers_outside_projects(
        self, entity_id: str, changes: Mapping[str, Any]
    ) -> dict[str, Any]:
        """The audience a task leaves on its notes once ``changes`` put it in no project."""
        from sibyl_core.tasks.notes import task_note_audience

        try:
            row = await self.get(entity_id)
        except EntityNotFoundError:
            return {}
        metadata = {**row.metadata, **changes}
        return task_note_audience(row.model_copy(update={"project_id": None, "metadata": metadata}))

    async def update(
        self,
        entity_id: str,
        updates: dict[str, Any],
        *,
        expected_revision: int | None = None,
        expected_row: Entity | None = None,
        replace_metadata_keys: Sequence[str] = (),
    ) -> Entity | None:
        """Write these fields onto a stored entity, and answer it as it is then.

        With ``expected_revision``, only at that revision. With ``expected_row``,
        an entity as it was read, only onto that very row, unchanged since.

        A shared copy stays open to the people who have it, see `proof_moves`.

        Raises:
            RevisionConflictError: If the stored row is another one, or changed.
        """
        if not updates:
            return await self.get(entity_id)
        if expected_revision is not None and expected_revision < 1:
            raise ValueError("expected_revision must be at least 1")

        await self._refuse_long_title(entity_id, updates)
        patch = _entity_update_patch(updates, updated_at=datetime.now(UTC))
        # A patch removes a key by writing it as NONE, which Surreal drops, so on
        # a pre-flattening row the snapshot would answer for the empty slot and
        # undo the removal. Healed before this write rather than after it.
        patch_attributes = patch.get("attributes")
        moves = "project_id" in patch
        readers: dict[str, Any] = {}
        if isinstance(patch_attributes, Mapping):
            await _heal_metadata_snapshots_for_write(
                self._client,
                {entity_id: patch_attributes},
                group_id=self._group_id,
            )
            if moves:
                # The notes that go along are found by the project they share with
                # the row, and a statement can't read that from the snapshot.
                await _heal_one_metadata_snapshot(self._client, entity_id, group_id=self._group_id)
                if patch["project_id"] is None:
                    readers = await self._readers_outside_projects(entity_id, patch_attributes)
        mirror_content = "description" in updates and "content" not in updates
        # An `$expected_revision = NONE OR ...` disjunct makes 3.2.4 plan this
        # write as a table scan; the guard is spelled only when it applies.
        guard, expected = "", expected_revision
        if expected_revision is not None:
            guard = "AND revision = $expected_revision"
        if expected_row is not None:
            guard += f" AND {still_as_read('$expected_row')}"
            expected = expected_row.revision
        proof = None
        if expected_row is None or expected_row.derivation_required:
            proof = await proof_move(
                self._client, entity_id, patch, group_id=self._group_id, mirrors=mirror_content
            )
        if proof is not None:
            guard += f" AND {still_as_read('$proof.row')}"
        rows = await _execute_graph_transaction(
            self._client,
            """
                BEGIN TRANSACTION;
                LET $before = (SELECT name, description, content,
                    attributes.summary AS embedding_summary,
                    attributes.project_id ?? project_id AS project_id FROM entity
                    WHERE group_id = $group_id AND uuid = $uuid LIMIT 1)[0];
                LET $updated = (
                    UPDATE entity MERGE $patch
                    WHERE group_id = $group_id
                        AND uuid = $uuid
                        __REVISION_GUARD__
                    RETURN AFTER
                );
                UPDATE $updated SET
                    attributes = IF $metadata_replacements = {} THEN
                        attributes
                    ELSE
                        object::from_entries(array::concat(
                            object::entries(attributes ?? {}),
                            object::entries($metadata_replacements)
                        ))
                    END,
                    summary = __SUMMARY__,
                    content = IF $mirror_content
                        AND entity_type IN $content_mirror_types THEN
                        description
                    ELSE
                        content
                    END,
                    revision += 1
                RETURN NONE;
                -- The stamp stays: a stamp without a vector is what the
                -- embedding sweep looks for.
                UPDATE $updated SET name_embedding = NONE
                WHERE name != $before.name
                    OR description != $before.description
                    OR content != $before.content
                    OR attributes.summary != $before.embedding_summary
                RETURN NONE;
                __NOTES_GO_ALONG__
                __MOVE_PROOF__
                SELECT * FROM entity WHERE group_id = $group_id AND uuid = $uuid
                    AND array::len($updated) > 0 LIMIT 1;
                COMMIT TRANSACTION;
            """.replace("__REVISION_GUARD__", guard)
            .replace("__SUMMARY__", ENTITY_SUMMARY)
            .replace("__NOTES_GO_ALONG__", NOTES_GO_ALONG if moves else "")
            .replace("__MOVE_PROOF__", MOVE_PROOF if proof is not None else ""),
            group_id=self._group_id,
            uuid=entity_id,
            patch=patch,
            expected_revision=expected_revision,
            expected_row=observed_row(expected_row) if expected_row is not None else None,
            readers=readers,
            proof=proof,
            mirror_content=mirror_content,
            content_mirror_types=list(_CONTENT_MIRRORS_DESCRIPTION_TYPES),
            metadata_replacements={
                key: patch_attributes[key]
                for key in replace_metadata_keys
                if isinstance(patch_attributes, Mapping) and key in patch_attributes
            },
        )
        if not rows and expected is not None:
            try:
                current = await self.get(entity_id)
            except KeyError:
                return None
            raise RevisionConflictError(entity_id, expected, current.revision)
        if not rows and proof is not None:
            # Somebody else changed it since its proof was read.
            return await self.update(
                entity_id, updates, replace_metadata_keys=replace_metadata_keys
            )
        if not rows:
            return None
        return _entity_from_row(rows[0])

    async def _refuse_long_title(self, entity_id: str, updates: Mapping[str, Any]) -> None:
        """Hold a new title to the limit, and let a stored one be sent back as it is."""
        metadata = updates.get("metadata")
        too_long = titles_over_limit(
            updates.get("name"),
            updates.get("title"),
            metadata.get("title") if isinstance(metadata, Mapping) else None,
        )
        if not too_long:
            return
        try:
            stored = await self.get(entity_id)
        except KeyError:
            return
        if stored.entity_type == EntityType.TASK:
            known = (stored.name, (stored.metadata or {}).get("title"))
            enforce_title_limit(*(title for title in too_long if title not in known))

    async def write_bookkeeping(self, entity_id: str, fields: Mapping[str, object]) -> None:
        """Merge bookkeeping values onto a row without bumping its revision.

        Activity timestamps and progress counters describe what happened
        around an entity, not an edit of it. Writing them through update()
        cost a pre-read, a snapshot probe and a three-statement transaction
        ending in revision += 1 on a row every task in the project contends
        for, and that bump fenced out whoever was editing the project itself.
        One MERGE lands the values and updated_at and leaves revision alone.
        Readers know these fields by name, so any other would pass unnoticed.
        """
        if unlisted := fields.keys() - ACTIVITY_FIELDS:
            raise ValueError(f"not bookkeeping: {', '.join(sorted(unlisted))}")
        if not fields:
            return
        now = datetime.now(UTC)
        attributes: dict[str, object] = {str(key): value for key, value in fields.items()}
        attributes["updated_at"] = now
        await self._client.execute_query(
            """
            UPDATE entity MERGE { updated_at: $updated_at, attributes: $attributes }
            WHERE group_id = $group_id AND uuid = $uuid
            RETURN NONE;
            """,
            group_id=self._group_id,
            uuid=entity_id,
            updated_at=now,
            attributes=attributes,
            # Bookkeeping only: the graph caches stay warm (BOOKKEEPING_QUERY_LABELS).
            _query_label="entity.bookkeeping",
        )


__all__ = ["EntityManager"]
