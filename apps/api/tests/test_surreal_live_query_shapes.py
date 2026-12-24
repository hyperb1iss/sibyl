"""Statements a SurrealDB server refuses outright or quietly answers wrong.

SurrealDB refuses an ORDER BY on a field missing from a non-star projection
at parse time ("Missing order idiom"), on 3.2 servers and on the embedded
engine alike, so each read here projects every field it orders by. The
cleanup tests pin deletes whose IN list lands on a field of a UNIQUE index
key other than its last. The agent memory test pins a range read that a planner
could answer by walking the whole organization. Every test runs on the embedded engine and, when
SIBYL_LIVE_SURREAL_TESTS=1 names a server, on that server too.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from sibyl.persistence import auth_archive
from sibyl.persistence.surreal import organization_runtime
from sibyl.persistence.surreal.auth_runtime import _common as auth_common, projects
from sibyl_core.backends.surreal import (
    SurrealAuthClient,
    SurrealContentClient,
    bootstrap_auth_schema,
)
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.config import settings
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.experience import OperationalExperience
from sibyl_core.services import (
    content_client,
    graph_community_clusters,
    operational_projection,
)
from sibyl_core.services.content_models import RawMemory
from sibyl_core.services.content_raw_persistence import remember_raw_memory
from sibyl_core.services.graph import EntityManager, SurrealGraphClient, normalize_records
from sibyl_core.services.graph_client import prepare_graph_schema
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.operational_capture import OperationalSourceWrite, canonical_experience
from sibyl_core.services.operational_projection import (
    OperationalProjectionSource,
    load_operational_projection_source,
)
from sibyl_core.services.operational_relationships import target_snapshot_statement
from sibyl_core.services.surreal_content import list_principal_raw_memory_digests
from sibyl_core.tools import admin

CREDENTIALS = {
    "username": os.environ.get("SIBYL_SURREAL_USERNAME", "root"),
    "password": os.environ.get("SIBYL_SURREAL_PASSWORD", "root"),
}


def engine_url(engine: str) -> str:
    if engine == "embedded":
        return "memory://"
    if os.environ.get("SIBYL_LIVE_SURREAL_TESTS") != "1":
        pytest.skip("live SurrealDB tests are disabled")
    url = os.environ.get("SIBYL_SURREAL_URL", "")
    if not url or is_embedded_surreal_url(url):
        pytest.skip("live SurrealDB tests require SIBYL_SURREAL_URL to point at a server")
    return url


@pytest.fixture(params=["embedded", "live"])
async def auth(request, monkeypatch) -> AsyncIterator[SurrealAuthClient]:
    client = SurrealAuthClient(
        url=engine_url(request.param),
        namespace=f"verify_query_shapes_{uuid4().hex}",
        **CREDENTIALS,
    )
    await bootstrap_auth_schema(client)

    @asynccontextmanager
    async def auth_scope():
        yield client

    monkeypatch.setattr(auth_common, "surreal_auth_client_scope", auth_scope)
    try:
        yield client
    finally:
        if request.param == "live":
            with suppress(Exception):
                await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {client.namespace};")
        await client.close()


@pytest.fixture(params=["embedded", "live"])
async def graph(request) -> AsyncIterator[SimpleNamespace]:
    group_id = str(uuid4())
    client = SurrealGraphClient(
        group_id=group_id,
        url=engine_url(request.param),
        namespace_prefix="verify_query_shapes_",
        database="graph",
        **CREDENTIALS,
    )
    try:
        await prepare_graph_schema(client)
        yield SimpleNamespace(
            group_id=group_id,
            client=client,
            manager=EntityManager(client, group_id=group_id),
        )
    finally:
        if request.param == "live":
            with suppress(Exception):
                await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {client.namespace};")
        await client.close()


@pytest.fixture(params=["embedded", "live"])
async def content(request, monkeypatch) -> AsyncIterator[SurrealContentClient]:
    client = SurrealContentClient(
        url=engine_url(request.param),
        namespace=f"verify_query_shapes_{uuid4().hex}",
        **CREDENTIALS,
    )
    await bootstrap_content_schema(client)

    async def shared_client() -> SurrealContentClient:
        return client

    monkeypatch.setattr(content_client, "get_shared_surreal_content_client", shared_client)
    try:
        yield client
    finally:
        if request.param == "live":
            with suppress(Exception):
                await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {client.namespace};")
        await client.close()


async def _create_entity(
    graph: SimpleNamespace,
    *,
    entity_type: EntityType,
    name: str,
    metadata: dict[str, object] | None = None,
) -> str:
    entity_id = f"{entity_type.value}-{uuid4().hex[:12]}"
    await graph.manager.create_direct(
        Entity(
            id=entity_id,
            entity_type=entity_type,
            name=name,
            description=name,
            organization_id=graph.group_id,
            metadata=metadata or {},
        )
    )
    return entity_id


async def test_team_list_reads_each_team_with_its_memory_space(auth) -> None:
    organization_id = uuid4()
    creator = uuid4()
    first = await projects.create_team_record(
        organization_id=organization_id, created_by_user_id=creator, name="Platform"
    )
    second = await projects.create_team_record(
        organization_id=organization_id, created_by_user_id=creator, name="Research"
    )

    teams = await projects.list_team_records(organization_id=organization_id)

    assert [team.id for team in teams] == [first.id, second.id]
    assert {team.id: team.memory_space_id for team in teams} == {
        first.id: first.memory_space_id,
        second.id: second.memory_space_id,
    }
    assert all(isinstance(team.memory_space_id, UUID) for team in teams)


async def test_denormalized_field_backfill_scans_the_organization(graph, monkeypatch) -> None:
    task_id = await _create_entity(graph, entity_type=EntityType.TASK, name="Backfill me")
    # An older row: the filter column lives only in attributes.metadata.
    await graph.client.execute_query(
        "UPDATE entity SET project_id = NONE, attributes.metadata = $metadata WHERE uuid = $uuid;",
        uuid=task_id,
        metadata={"project_id": "project-backfill"},
    )

    async def runtime(_group_id: str) -> SimpleNamespace:
        return SimpleNamespace(client=graph.client, entity_manager=graph.manager)

    monkeypatch.setattr(admin, "get_graph_runtime", runtime)
    result = await admin.backfill_denormalized_fields(organization_id=graph.group_id)

    assert result.errors == []
    assert result.success
    assert result.entities_updated == 1
    rows = normalize_records(
        await graph.client.execute_query(
            "SELECT project_id FROM entity WHERE uuid = $uuid;", uuid=task_id
        )
    )
    assert rows == [{"project_id": "project-backfill"}]


async def test_type_clusters_sample_members_on_the_native_path(graph) -> None:
    older = await _create_entity(graph, entity_type=EntityType.PATTERN, name="older")
    newer = await _create_entity(graph, entity_type=EntityType.PATTERN, name="newer")
    await graph.client.execute_query(
        "UPDATE entity SET updated_at = time::now() - 1h WHERE uuid = $uuid;", uuid=older
    )

    clusters = await graph_community_clusters._native_type_based_clusters(
        graph.client, graph.group_id
    )

    assert clusters is not None
    by_type = {cluster.dominant_type: cluster for cluster in clusters}
    assert by_type[EntityType.PATTERN.value].member_ids == [newer, older]


async def test_entity_publication_finds_the_rows_it_replaces_by_index(graph) -> None:
    if is_embedded_surreal_url(graph.client._url):
        pytest.skip("the embedded engine plans IN lists its own way")
    statement, params = target_snapshot_statement(
        graph.group_id, [f"target-{index:03d}" for index in range(40)]
    )
    explained, lookups = re.subn(r"(IN \$\w+)\)", r"\1 EXPLAIN)", statement)
    assert lookups == 4

    plans = json.dumps(
        await graph.client.execute_query(
            "RETURN {" + explained + "RETURN [$targets, $associations]; };",
            org=graph.group_id,
            **params,
        ),
        default=str,
    )

    assert '"index": "idx_entity_uuid"' in plans, plans[:400]
    assert '"index": "memory_derivation_target_id"' in plans, plans[:400]
    assert "TableScan" not in plans, plans[:400]


async def _operational_source(
    group_id: str, *, observations: int, previous: RawMemory | None = None
) -> tuple[RawMemory, OperationalProjectionSource]:
    """Retain an experience the way a client does and bind its projection to it."""
    authority = SourceReadAuthority("owner", projects=frozenset({"project-a"}))
    experience = OperationalExperience.model_validate(
        {
            "source_id": "operation",
            "project_id": "project-a",
            "goal": "inspect",
            "outcome": "failed",
            "observations": [
                {
                    "id": f"state-{index}",
                    "ordinal": index,
                    "evidence": [{"id": "text", "content": "The page is unchanged."}],
                }
                for index in range(observations)
            ],
        }
    )
    memory = await remember_raw_memory(
        organization_id=group_id,
        principal_id="owner",
        source_id="operation",
        raw_content=canonical_experience(experience),
        memory_scope="project",
        scope_key="project-a",
        metadata={"project_id": "project-a"},
        capture_surface="operational_experience",
        embedding_provider=None,
        operational_write=OperationalSourceWrite(
            group_id, "operation", "owner", "project-a", previous and previous.revision
        ),
    )
    return memory, await load_operational_projection_source(
        SourceIdentity(group_id, SourceKind.RAW_CAPTURE, memory.id), authority
    )


@pytest.mark.parametrize(("graph", "content"), [("live", "live")], indirect=True)
async def test_entity_publication_writes_every_row_by_its_record_id(
    graph, content, monkeypatch
) -> None:
    """No write in the publication's loops searches for the row it changes.

    Each write leaves its own plan in a scratch table right before it runs. A
    write by record id plans as a bare write. One that filters on a loop
    variable shows a scan above it, and an index does not redeem it: the
    server can only match the organization, so the scan walks all of its rows.
    """

    async def resolve(organization_id: str, principal_id: str) -> SourceReadAuthority:
        return SourceReadAuthority(principal_id, projects=frozenset({"project-a"}))

    monkeypatch.setattr(operational_projection, "get_source_authority_resolver", lambda: resolve)
    memory, source = await _operational_source(graph.group_id, observations=2)
    first = await graph.manager.publish_operational_entities(source)
    _, source = await _operational_source(graph.group_id, observations=1, previous=memory)
    kept = {entity.id for entity in (await source.projection()).entities}
    retired = tuple({entity.id for entity in first.entities} - kept)
    assert kept
    assert retired

    execute = graph.client.execute_query
    writes: list[str] = []

    def explained(write: re.Match[str]) -> str:
        writes.append(re.sub(r"\s+", " ", write[1]))
        return (
            f"CREATE write_plans CONTENT {{write: {len(writes) - 1},"
            f" plan: type::string(({write[1]} EXPLAIN))}};\n{write[0]}"
        )

    async def execute_explained(query: str, **params: object) -> object:
        if "FOR $entry IN $entries" in query:
            before, loops = re.split(r"(?=FOR \$entry IN \$entries)", query, maxsplit=1)
            query = before + re.sub(r"(?<!KEY )\b(UPDATE\s[^;]+);", explained, loops)
        return await execute(query, **params)

    monkeypatch.setattr(graph.client, "execute_query", execute_explained)
    await graph.manager.publish_operational_entities(source, retired_ids=retired)

    plans = normalize_records(await execute("SELECT write, plan FROM write_plans;"))
    # Adopting an unbound row is the one branch a second publication skips.
    assert len(writes) >= 6, writes
    assert len({row["write"] for row in plans}) >= len(writes) - 1, writes
    assert all("WriteOperator" in row["plan"] for row in plans), plans[:1]
    assert [(writes[row["write"]], row["plan"]) for row in plans if "Scan" in row["plan"]] == []


# SurrealDB's write planner (3.2.4, 3.2.5 and 3.3.0) can serve an UPDATE,
# DELETE or UPSERT, and any SELECT nested inside one, from a UNIQUE index, and
# a UNIQUE index walked with an IN list on any field of its key but the last
# hands back no rows (surrealdb/surrealdb#7534). On UNIQUE (a, b, c) both
# `a IN $list` and `a = $x AND b IN $list` match nothing; the write silently
# does nothing, and an UPSERT inserts a new row instead of updating. Which
# index the planner takes follows index names and, when a non-unique index
# competes, can differ from one namespace to the next.
#
# The shapes that always match: equality on every key field before the last
# (an IN list on the last one is fine), a list of record ids (UPDATE $ids,
# DELETE $ids), or one statement per value. The deletes below use none of
# those. They stay correct only because each IN field also carries a
# single-field index whose name sorts first, or because the list arrives as
# a subquery the planner cannot put on an index. Renaming or dropping that
# index, or binding the list as a parameter, turns the cleanup into a silent
# no-op.


async def _seed_api_keys(auth: SurrealAuthClient, organization_id: UUID) -> list[str]:
    now = datetime.now(UTC)
    key_ids = [str(uuid4()) for _ in range(2)]
    await auth.execute_query(
        "INSERT INTO api_keys $keys; "
        "INSERT INTO api_key_project_scopes $project_scopes; "
        "INSERT INTO api_key_memory_space_scopes $space_scopes;",
        keys=[
            {
                "uuid": key_id,
                "organization_id": str(organization_id),
                "user_id": str(uuid4()),
                "name": "cleanup",
                "key_prefix": f"sk_{key_id[:8]}",
                "key_salt": "salt",
                "key_hash": key_id,
                "created_at": now,
                "updated_at": now,
            }
            for key_id in key_ids
        ],
        project_scopes=[
            {
                "uuid": str(uuid4()),
                "api_key_id": key_id,
                "project_id": str(uuid4()),
                "created_at": now,
            }
            for key_id in key_ids
        ],
        space_scopes=[
            {
                "uuid": str(uuid4()),
                "api_key_id": key_id,
                "memory_space_id": str(uuid4()),
                "created_at": now,
            }
            for key_id in key_ids
        ],
    )
    return key_ids


async def _remaining_children(
    auth: SurrealAuthClient, *, team_ids: list[str], key_ids: list[str]
) -> dict[str, object]:
    rows = normalize_records(
        await auth.execute_query(
            """
            RETURN {
                members: (SELECT VALUE uuid FROM team_members
                    WHERE team_id = $teams[0] OR team_id = $teams[1]),
                project_scopes: (SELECT VALUE uuid FROM api_key_project_scopes
                    WHERE api_key_id = $keys[0] OR api_key_id = $keys[1]),
                space_scopes: (SELECT VALUE uuid FROM api_key_memory_space_scopes
                    WHERE api_key_id = $keys[0] OR api_key_id = $keys[1]),
            };
            """,
            teams=team_ids,
            keys=key_ids,
        )
    )
    return rows[0]


@pytest.mark.parametrize("cleanup", ["delete_org", "restore_org_archive"])
async def test_org_cleanup_deletes_children_listed_by_parent_id(auth, cleanup) -> None:
    organization_id = uuid4()
    teams = [
        await projects.create_team_record(
            organization_id=organization_id, created_by_user_id=uuid4(), name=name
        )
        for name in ("Platform", "Research")
    ]
    team_ids = [str(team.id) for team in teams]
    key_ids = await _seed_api_keys(auth, organization_id)
    seeded = await _remaining_children(auth, team_ids=team_ids, key_ids=key_ids)
    assert {name: len(rows) for name, rows in seeded.items()} == {
        "members": 2,
        "project_scopes": 2,
        "space_scopes": 2,
    }

    if cleanup == "delete_org":
        await organization_runtime._delete_org_auth_child_records(
            auth, organization_id=organization_id
        )
    else:
        await auth_archive._clean_auth_archive_rows(auth, str(organization_id))

    assert await _remaining_children(auth, team_ids=team_ids, key_ids=key_ids) == {
        "members": [],
        "project_scopes": [],
        "space_scopes": [],
    }


async def test_team_delete_removes_its_memory_space_members(auth) -> None:
    organization_id = uuid4()
    team = await projects.create_team_record(
        organization_id=organization_id, created_by_user_id=uuid4(), name="Platform"
    )
    now = datetime.now(UTC)
    await auth.execute_query(
        "INSERT INTO memory_space_members $rows;",
        rows=[
            {
                "uuid": str(uuid4()),
                "organization_id": str(organization_id),
                "space_id": str(team.memory_space_id),
                "principal_type": "user",
                "principal_id": str(uuid4()),
                "role": "member",
                "created_by_user_id": str(uuid4()),
                "created_at": now,
                "updated_at": now,
            }
            for _ in range(2)
        ],
    )

    async def members() -> list[object]:
        rows = normalize_records(
            await auth.execute_query(
                "SELECT uuid FROM memory_space_members WHERE space_id = $space_id;",
                space_id=str(team.memory_space_id),
            )
        )
        return [row["uuid"] for row in rows]

    # The two seeded rows plus the creator's own membership.
    assert len(await members()) == 3
    assert await projects.delete_team_record(organization_id=organization_id, team_ref=str(team.id))
    assert await members() == []


def _plan_steps(plan: object) -> list[dict[str, object]]:
    """Every step of a plan, which a server nests and the embedded engine lists."""
    if isinstance(plan, list):
        return [step for item in plan for step in _plan_steps(item)]
    if not isinstance(plan, dict):
        return []
    return [plan, *_plan_steps(plan.get("children"))]


async def test_agent_memory_listing_ranges_the_source_index_without_vectors(
    content, monkeypatch
) -> None:
    organization_id, principal_id = str(uuid4()), str(uuid4())

    def capture(source_id: str, **overrides: object) -> dict[str, object]:
        return {
            "uuid": str(uuid4()),
            "organization_id": organization_id,
            "principal_id": principal_id,
            "source_id": source_id,
            "title": source_id,
            "raw_content": f" text of {source_id}\n",
            "memory_scope": "private",
            "embedding": [0.5] * settings.embedding_dimensions,
            "metadata": {
                "agent_memory": {"agent": "codex"},
                "content_revisions": [{"revision": 1}],
                "correction_history": [{"action": "revise"}],
            },
            **overrides,
        }

    await content.execute_query(
        "INSERT INTO raw_captures $rows RETURN NONE;",
        rows=[
            capture("agent-memory:mine:codex:1:unlinked"),
            capture("agent-memory:mine:codex:2:unlinked"),
            capture("agent-memory:theirs:codex:1:unlinked", principal_id=str(uuid4())),
            capture("agent-memory:mine:codex:1:unlinked", organization_id=str(uuid4())),
            capture("agent-memoir:1"),
            capture("cli:manual"),
        ],
    )
    sent: list[tuple[str, dict[str, object], object]] = []
    execute = content.execute_query

    async def record(query: str, **params: object) -> object:
        rows = await execute(query, **params)
        sent.append((query, params, rows))
        return rows

    monkeypatch.setattr(content, "execute_query", record)
    digests = await list_principal_raw_memory_digests(
        organization_id=organization_id,
        principal_id=principal_id,
        source_prefix="agent-memory:",
    )

    assert [digest.memory.source_id for digest in digests] == [
        "agent-memory:mine:codex:1:unlinked",
        "agent-memory:mine:codex:2:unlinked",
    ]
    assert [digest.memory.metadata for digest in digests] == [
        {"agent_memory": {"agent": "codex"}}
    ] * 2
    assert all(digest.memory.raw_content == "" for digest in digests)
    assert [digest.content_sha256 for digest in digests] == [
        hashlib.sha256(f"text of {digest.memory.source_id}".encode()).hexdigest()
        for digest in digests
    ]

    [(statement, params, rows)] = sent
    assert not {"embedding", "raw_content"}.intersection(*[set(row) for row in rows])
    plan = await execute(f"{statement.rstrip().rstrip(';')} EXPLAIN;", **params)
    steps = _plan_steps(plan)
    text = json.dumps(plan, default=str)
    scans = [
        step
        for step in steps
        if step.get("operator") == "IndexScan" or step.get("operation") == "Iterate Index"
    ]
    assert len(scans) == 1, text
    scan = json.dumps(scans[0], default=str)
    assert "idx_raw_captures_source_lookup" in scan, text
    # The range itself, however the engine spells its bounds.
    assert re.search(r"agent-memory:|\$prefix|MoreThanEqual", scan), text
    assert not any(
        step.get("operator") == "TableScan"
        or str(step.get("operation", "")).startswith("Iterate Table")
        for step in steps
    ), text
