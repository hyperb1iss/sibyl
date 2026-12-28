"""`sibyld migrate scope-backfill` says what it would do, by rule and by type."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from typer.testing import CliRunner, Result

from sibyl import embedded
from sibyl.cli import migrate as migrate_cli
from sibyl.cli.common import get_version, run_async
from sibyl.persistence import row_owners
from sibyl.persistence.row_owners import RowOwners, resolve_row_owners
from sibyl.services.row_readers import MemberReader
from sibyl_core.backends.surreal import SurrealAuthClient, bootstrap_auth_schema
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.runtime_ports import reset_runtime_ports
from sibyl_core.services import content_client
from sibyl_core.services.graph import EntityManager, SurrealGraphClient, prepare_graph_schema
from sibyl_core.services.graph_client import mark_graph_schema_dirty
from tests.harness.auth import stub_auth_context

ADA, BO, OLIVE, BOT, FORMER = (str(uuid4()) for _ in range(5))
SECRET = "the merger closes on friday"


@pytest.fixture(autouse=True)
def disconnected() -> Iterator[None]:
    """The command connects its process to the runtime ports, and all tests share that process."""
    yield
    reset_runtime_ports()


@pytest.mark.asyncio
async def test_an_organizations_owners_are_its_people_and_not_its_bots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = SurrealAuthClient(url="memory://", namespace=f"row_owners_{uuid4().hex}")
    await bootstrap_auth_schema(client)
    org, other_org, bot, gone = (str(uuid4()) for _ in range(4))
    users = [
        {"uuid": ADA},
        {"uuid": BO},
        {"uuid": OLIVE},
        {"uuid": bot, "kind": "service"},
        {"uuid": gone},
    ]
    members = [
        (org, ADA, "owner"),
        (org, BO, "admin"),
        (org, bot, "owner"),
        (org, gone, "owner"),
        (other_org, OLIVE, "owner"),
    ]
    await client.execute_query(
        "CREATE organizations CONTENT { uuid: $org, name: 'Storefront', slug: 'storefront' };",
        org=org,
    )
    for user in users:
        await client.execute_query(
            "CREATE users CONTENT $record;",
            record={**user, "email": f"{user['uuid']}@example.test"},
        )
    for organization_id, user_id, role in members:
        await client.execute_query(
            "CREATE organization_members CONTENT $record;",
            record={
                "uuid": str(uuid4()),
                "organization_id": organization_id,
                "user_id": user_id,
                "role": role,
            },
        )
    await client.execute_query(
        "UPDATE users SET deleted_at = time::now() WHERE uuid = $uuid;", uuid=gone
    )

    @asynccontextmanager
    async def auth_client() -> Any:
        yield client

    monkeypatch.setattr(row_owners, "surreal_auth_client_scope", auth_client)
    try:
        assert await resolve_row_owners(org) == RowOwners(
            slug="storefront",
            members=frozenset({ADA, BO, bot}),
            bots=frozenset({bot}),
            owners=(ADA,),
        )
    finally:
        await client.close()


class _Organization:
    """One organization's stored graph, on disk so each command run sees the last one."""

    def __init__(self, path: Path) -> None:
        self.id = str(uuid4())
        self._url = f"surrealkv://{path / 'graph.skv'}"
        self.owners = (OLIVE,)

    async def runtime(self, *_args: Any, ensure_schema: bool = True) -> SimpleNamespace:
        client = SurrealGraphClient(group_id=self.id, url=self._url)
        await client.connect()
        if ensure_schema:
            await prepare_graph_schema(client)
        return SimpleNamespace(client=client)

    def query(self, statement: str) -> Any:
        async def ask() -> Any:
            client = (await self.runtime(ensure_schema=False)).client
            try:
                return await client.execute_query(statement)
            finally:
                await client.close()

        return run_async(ask)()

    async def seed(self) -> None:
        client = (await self.runtime()).client
        manager = EntityManager(client, group_id=self.id)
        everyone = {"memory_scope": "organization"}
        for entity_id, kind, writer, metadata in (
            ("captured", EntityType.DECISION, None, {"raw_memory_id": "raw-1"}),
            ("task", EntityType.TASK, ADA, {"project_id": "project-1"}),
            ("note", EntityType.NOTE, None, {"task_id": "task"}),
            ("written", EntityType.EPISODE, BO, {}),
            ("by_a_program", EntityType.EPISODE, "raw_promotion", {}),
            ("by_nobody", EntityType.PATTERN, None, {}),
            ("lost", EntityType.EPISODE, None, {"memory_scope": "private"}),
            ("by_a_bot", EntityType.EPISODE, BOT, {}),
            ("gone", EntityType.CLAIM, None, {"memory_scope": "private", "principal_id": FORMER}),
            ("page", EntityType.DOCUMENT, "crawler_graph_integration", {}),
            ("said", EntityType.RULE, None, everyone),
            ("said_there", EntityType.RULE, None, {**everyone, "project_id": "project-ada"}),
            ("said_and_damaged", EntityType.RULE, None, {**everyone, "project_id": 5}),
            ("told", EntityType.RULE, None, {"memory_scope": "public"}),
        ):
            await manager.create_direct(
                Entity(
                    id=entity_id,
                    entity_type=kind,
                    name=SECRET,
                    content=SECRET,
                    created_by=writer,
                    metadata=metadata,
                )
            )
        await client.close()


@pytest.fixture
def organization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Organization]:
    org = _Organization(tmp_path)
    run_async(org.seed)()

    async def owners(_organization_id: str) -> RowOwners:
        return RowOwners(
            slug="storefront",
            members=frozenset({ADA, BO, OLIVE, BOT}),
            bots=frozenset({BOT}),
            owners=org.owners,
        )

    known = AsyncMock(return_value=[org.id])
    monkeypatch.setattr("sibyl.persistence.organization_runtime.list_org_ids", known)
    capture = SimpleNamespace(memory_scope="private", scope_key=None, principal_id=ADA)
    monkeypatch.setattr("sibyl.persistence.row_owners.resolve_row_owners", owners)

    async def readers(_organization_id: str, who: RowOwners) -> list[MemberReader]:
        return [
            MemberReader(
                stub_auth_context(user_id=person),
                accessible={"project-1"} | ({"project-ada"} if person == ADA else set()),
                recorded=frozenset({"project-1", "project-ada"}),
            )
            for person in sorted(who.members)
        ]

    monkeypatch.setattr("sibyl.services.row_readers.member_readers", readers)
    # The one capture that the seeded rows name, as the content store returns it.
    record = {"uuid": "raw-1", "organization_id": org.id, "principal_id": ADA, "revision": 1}
    content = SimpleNamespace(execute_query=AsyncMock(return_value=[record]))
    monkeypatch.setattr(
        content_client, "get_shared_surreal_content_client", AsyncMock(return_value=content)
    )
    monkeypatch.setattr("sibyl_core.services.graph.get_surreal_graph_runtime", org.runtime)
    monkeypatch.setattr(
        "sibyl_core.services.surreal_content.get_raw_memory", AsyncMock(return_value=capture)
    )
    monkeypatch.setattr(
        "sibyl_core.services.surreal_content.list_archived_copy_writers", AsyncMock(return_value={})
    )
    return org


def _run(organization: _Organization, *args: str) -> tuple[Result, list[str]]:
    result = CliRunner().invoke(
        migrate_cli.app, ["scope-backfill", "--org-id", organization.id, *args]
    )
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert SECRET not in plain
    # The console wraps long lines, so each line is matched without its breaks.
    return result, [" ".join(line.split()) for line in re.split(r"\n(?=[→!✓✗] )", plain)]


def test_a_dry_run_counts_each_rule_and_type_and_writes_nothing(
    organization: _Organization,
) -> None:
    result, lines = _run(organization)

    assert result.exit_code == 0, result.output
    assert f"→ {organization.id}: would stamp 8 row(s)" in lines
    assert "→ 1 for the audience of their raw capture (decision 1)" in lines
    assert "→ 1 for the audience of their task (note 1)" in lines
    assert "→ 1 for the whole organization, as crawled pages (document 1)" in lines
    assert "→ 1 for their project's members (task 1)" in lines
    assert "→ 2 for the person who wrote them (episode 2)" in lines
    bots = "1 of them go to the bot that wrote them, and no person reads those (episode 1)"
    assert f"→ {bots}" in lines
    assert "→ 2 for the organization's owner (episode 1, pattern 1)" in lines
    assert f"→ {organization.id}: 4 row(s) would stay unreadable" in lines
    assert "! 1: kept private, and nothing says by whom (episode 1)" in lines
    theirs = "private to somebody who can't open them any more, and still theirs (claim 1)"
    assert f"! 1: {theirs}" in lines
    assert "! 1: a scope that lets nobody in (public 1)" in lines
    said = [
        f"→ {organization.id}: 3 row(s) already said organization",
        "→ 1 read by every member (rule 1)",
        "→ 1 read only by members who can open their project and what they came from (rule 1)",
        "→ 1 read by nobody, and part of the counts below (rule 1)",
    ]
    assert lines[(first := lines.index(said[0])) : first + 4] == said
    assert lines[0] == f"→ sibyld {get_version()}"
    # Nothing was written, so a second dry run finds the same rows.
    assert f"→ {organization.id}: would stamp 8 row(s)" in _run(organization)[1]


@pytest.mark.parametrize("command", ["scope-backfill", "collapse-epics"])
def test_a_dry_run_leaves_the_schema_of_an_older_version_alone(
    organization: _Organization, command: str
) -> None:
    """An operator counts with the new version before the server moves to it."""
    organization.query("UPDATE schema_version SET version = version - 1;")
    mark_graph_schema_dirty(organization.id)
    stored = "SELECT * FROM schema_version; "
    before = str(organization.query(stored))

    result = CliRunner().invoke(migrate_cli.app, [command, "--org-id", organization.id])

    assert result.exit_code == 0, result.output
    assert str(organization.query(stored)) == before


def test_a_graph_from_before_derived_rows_is_not_counted_as_unreadable(
    organization: _Organization,
) -> None:
    organization.query("REMOVE TABLE memory_derivations;")
    mark_graph_schema_dirty(organization.id)

    result, lines = _run(organization)

    assert result.exit_code == 0, result.output
    assert f"→ {organization.id}: would stamp 8 row(s)" in lines
    assert [line for line in lines if "older than 1.4" in line]
    assert not [line for line in lines if "would stay unreadable" in line]


@pytest.mark.parametrize("broken", ["capture", "accounts"])
def test_a_count_that_breaks_off_prints_no_number(
    organization: _Organization, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    dropped = AsyncMock(side_effect=ConnectionError("[Errno 54] the database hung up"))
    if broken == "capture":
        client = SimpleNamespace(execute_query=dropped)
        monkeypatch.setattr(
            content_client, "get_shared_surreal_content_client", AsyncMock(return_value=client)
        )
    else:
        monkeypatch.setattr("sibyl.services.row_readers.member_readers", dropped)

    counted, planned = _run(organization)
    applied, done = _run(organization, "--apply")

    assert (counted.exit_code, applied.exit_code) == (1, 0)
    (problem,) = [line for line in planned if "[Errno 54] the database hung up" in line]
    assert problem.startswith(
        f"✗ {organization.id}: could not count the rows that would stay unreadable: "
    )
    assert "✗ Nothing was written. Run it again" in planned
    assert f"→ {organization.id}: stamped 8 row(s)" in done
    (problem,) = [line for line in done if "[Errno 54] the database hung up" in line]
    assert problem.startswith(
        f"! {organization.id}: could not count the rows that stay unreadable: "
    )
    assert "! The migration is done, and every row counted above was written" in done
    assert f"! To count again: sibyld migrate scope-backfill --org-id {organization.id}" in done
    for lines in (planned, done):
        assert not [line for line in lines if re.search(r"\d row\(s\) .*stay unreadable", line)]
    assert not [line for line in done if line.startswith("✗")]


def test_a_count_that_breaks_off_leaves_the_owner_to_choose(
    organization: _Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    organization.owners = tuple(sorted((ADA, OLIVE)))
    monkeypatch.setattr(
        "sibyl.services.row_readers.member_readers", AsyncMock(side_effect=TimeoutError)
    )

    for flags in ([], ["--apply"]):
        result, lines = _run(organization, *flags)

        assert result.exit_code == 1
        assert [line for line in lines if line.endswith("unreadable: TimeoutError")]
        assert f"! Choose who takes them: --org-id {organization.id} --owner <user ID>" in lines


@pytest.mark.parametrize("command", ["scope-backfill", "collapse-epics"])
def test_a_dry_run_passes_an_organization_that_stored_nothing(
    organization: _Organization, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    empty = _Organization(tmp_path / "empty")
    known = AsyncMock(return_value=[empty.id])
    monkeypatch.setattr("sibyl.persistence.organization_runtime.list_org_ids", known)
    (tmp_path / "empty").mkdir()
    monkeypatch.setattr("sibyl_core.services.graph.get_surreal_graph_runtime", empty.runtime)

    result = CliRunner().invoke(migrate_cli.app, [command, "--org-id", empty.id])

    assert result.exit_code == 0, result.output
    assert "nothing stored yet" in result.output


def test_several_owners_have_to_say_who_takes_the_rest(organization: _Organization) -> None:
    organization.owners = tuple(sorted((ADA, OLIVE)))

    result, lines = _run(organization, "--apply")

    assert result.exit_code == 1
    assert f"→ {organization.id}: stamped 6 row(s)" in lines
    assert "! 2: no writer, and no owner chosen to take them (episode 1, pattern 1)" in lines
    assert f"! This organization's owners are: {', '.join(organization.owners)}" in lines
    assert f"! Choose who takes them: --org-id {organization.id} --owner <user ID>" in lines

    refused, _ = _run(organization, "--apply", "--owner", BO)
    assert refused.exit_code == 1

    chosen, lines = _run(organization, "--apply", "--owner", OLIVE)
    assert chosen.exit_code == 0, chosen.output
    assert "→ 2 for the organization's owner (episode 1, pattern 1)" in lines


def test_an_organization_without_an_owner_is_told_how_to_get_one(
    organization: _Organization,
) -> None:
    organization.owners = ()

    counted, lines = _run(organization)
    applied, applied_lines = _run(organization, "--apply")
    refused, refused_lines = _run(organization, "--apply", "--owner", ADA)

    assert (counted.exit_code, applied.exit_code, refused.exit_code) == (0, 1, 1)
    for told in (lines, applied_lines, refused_lines):
        (advice,) = [line for line in told if "sibyld bootstrap org" in line]
        assert "--slug storefront --owner-email" in advice
        assert "administrator of this server" in advice
        assert not [line for line in told if "Choose who takes them" in line]


@pytest.mark.parametrize("flags", [[], ["--apply"]])
@pytest.mark.parametrize("command", ["scope-backfill", "collapse-epics"])
def test_a_mistyped_organization_gets_no_graph(
    organization: _Organization,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    flags: list[str],
) -> None:
    opened = AsyncMock(side_effect=organization.runtime)
    monkeypatch.setattr("sibyl_core.services.graph.get_surreal_graph_runtime", opened)
    mistyped = str(uuid4())

    result = CliRunner().invoke(migrate_cli.app, [command, "--org-id", mistyped, *flags])

    assert result.exit_code == 1
    assert f"no organization {mistyped}" in " ".join(result.output.split())
    opened.assert_not_awaited()


def test_a_sweep_reads_the_accounts_on_the_loop_that_listed_the_organizations(
    organization: _Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shared account client keeps its sockets on the loop that opened them."""
    loops: list[asyncio.AbstractEventLoop] = []

    async def listed() -> list[str]:
        loops.append(asyncio.get_running_loop())
        return [organization.id]

    async def owners(_organization_id: str) -> RowOwners:
        loops.append(asyncio.get_running_loop())
        return RowOwners(
            slug="storefront",
            members=frozenset({ADA, BO, OLIVE}),
            bots=frozenset(),
            owners=organization.owners,
        )

    monkeypatch.setattr("sibyl.persistence.organization_runtime.list_org_ids", listed)
    monkeypatch.setattr("sibyl.persistence.row_owners.resolve_row_owners", owners)

    result = CliRunner().invoke(migrate_cli.app, ["scope-backfill"])

    assert result.exit_code == 0, result.output
    assert loops[0] is loops[1]


def test_an_owner_is_chosen_for_one_organization_at_a_time() -> None:
    result = CliRunner().invoke(migrate_cli.app, ["scope-backfill", "--owner", OLIVE])

    assert result.exit_code == 2


def test_the_stamps_can_be_taken_back(organization: _Organization) -> None:
    applied, _ = _run(organization, "--apply")
    assert applied.exit_code == 0, applied.output

    undone, lines = _run(organization, "--reverse", "--apply")

    assert undone.exit_code == 0, undone.output
    assert f"→ {organization.id}: reverted 8" in lines
    assert not [line for line in lines if "moved since" in line]
    assert f"→ {organization.id}: would stamp 8 row(s)" in _run(organization)[1]


def test_a_row_moved_after_its_stamp_is_named_when_the_stamps_go_back(
    organization: _Organization,
) -> None:
    _run(organization, "--apply")
    organization.query(
        "UPDATE entity SET project_id = 'project-1', attributes.project_id = 'project-1'"
        " WHERE uuid = 'written';"
    )

    _, lines = _run(organization, "--reverse", "--apply")

    assert f"→ {organization.id}: reverted 7" in lines
    assert f"→ {organization.id}: 1 row(s) were moved since and keep their readers" in lines


@pytest.mark.parametrize("flags", [[], ["--apply"]])
@pytest.mark.parametrize("command", ["scope-backfill", "collapse-epics"])
def test_no_migration_runs_beside_an_embedded_server(
    command: str, flags: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "embedded-surreal.lock"
    url = f"surrealkv://{tmp_path}/data"
    organizations = AsyncMock(return_value=[])
    monkeypatch.setattr(embedded, "default_embedded_lock_path", lambda: lock)
    monkeypatch.setattr(migrate_cli, "settings", SimpleNamespace(resolved_surreal_url=url))
    monkeypatch.setattr(migrate_cli, "_org_ids_to_migrate", organizations)

    with embedded.embedded_store_lock(url):
        refused = CliRunner().invoke(migrate_cli.app, [command, *flags])
    assert refused.exit_code == 1
    assert "Another process has the embedded database" in refused.output
    organizations.assert_not_awaited()

    alone = CliRunner().invoke(migrate_cli.app, [command, *flags])
    assert alone.exit_code == 0, alone.output
    organizations.assert_awaited_once()
    assert not lock.exists()
