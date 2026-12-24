"""What gives access is written on a row that still stands, whoever else writes it meanwhile."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from functools import partial
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request

from sibyl.persistence.organization_common import InvitationAcceptance, InvitationRecord
from sibyl.persistence.surreal import content, member_handles, organization_runtime
from sibyl.persistence.surreal.auth_runtime import _common as auth_common, projects
from sibyl.persistence.surreal.auth_runtime.sessions import validate_access_session
from sibyl.persistence.surreal.member_handles import handle_retired, member_handle
from sibyl_core.auth import OrganizationRole
from sibyl_core.backends.surreal import SurrealAuthClient
from sibyl_core.backends.surreal.records import normalize_records
from tests.test_password_sessions import (
    SOMEONE_ELSE,
    USER,
    _run_with,
    auth as auth,  # noqa: PLC0414
)

BOB = UUID(int=0xB0B)
REQUEST = Request({"type": "http", "headers": []})
AT_EVERY_QUERY = pytest.mark.parametrize(
    "before", [True, False], ids=["before_a_query", "after_a_query"]
)


# --- invitations -----------------------------------------------------------


@pytest.fixture
async def invitations(
    auth: SurrealAuthClient, monkeypatch: pytest.MonkeyPatch
) -> SurrealAuthClient:
    monkeypatch.setattr(
        organization_runtime, "surreal_auth_client_scope", auth_common.surreal_auth_client_scope
    )
    await auth.execute_query(
        "CREATE users CONTENT $bob;",
        bob={"uuid": str(BOB), "email": "bob@example.test", "name": "bob"},
    )
    # Like everyone, they own a personal organization, which counts for nothing elsewhere.
    for person in (USER, BOB):
        await _member(auth, uuid4(), person, "owner", "me")
    return auth


async def _member(
    auth: SurrealAuthClient, organization: UUID, user: UUID, role: str, handle: str
) -> None:
    await auth.execute_query(
        "CREATE organization_members CONTENT $membership;",
        membership={
            "uuid": str(uuid4()),
            "organization_id": str(organization),
            "user_id": str(user),
            "role": role,
            "handle": handle,
        },
    )


async def _organization(auth: SurrealAuthClient) -> UUID:
    """An organization that grace owns."""
    organization = uuid4()
    await auth.execute_query(
        "CREATE organizations CONTENT $organization;",
        organization={"uuid": str(organization), "name": "Acme", "slug": organization.hex},
    )
    await _member(auth, organization, SOMEONE_ELSE, "owner", "grace")
    return organization


async def _invite_ada(
    organization: UUID, role: str, maker: UUID = SOMEONE_ELSE
) -> InvitationRecord:
    return await organization_runtime.create_org_invitation(
        slug=organization.hex,
        actor_id=maker,
        email="ada@example.test",
        role=OrganizationRole(role),
        expires_days=1,
        request=REQUEST,
    )


async def _accept(invitation: InvitationRecord, user: UUID = USER) -> InvitationAcceptance | None:
    """What accepting answers, or None when the invitation is refused."""
    assert invitation.accept_url
    try:
        return await organization_runtime.accept_org_invitation(
            token=invitation.accept_url.split("/")[-2],
            user=SimpleNamespace(id=user, email="ada@example.test"),
            request=REQUEST,
        )
    except HTTPException as refused:
        if refused.status_code != 400:
            raise
        return None


async def _revoke(organization: UUID, invitation: InvitationRecord) -> bool:
    """Whether revoking it as an admin of ``organization`` found it open."""
    try:
        await organization_runtime.delete_org_invitation(
            slug=organization.hex,
            actor_id=SOMEONE_ELSE,
            invitation_id=invitation.id,
            request=REQUEST,
        )
    except HTTPException as refused:
        if refused.status_code != 404:
            raise
        return False
    return True


async def _roles(auth: SurrealAuthClient, organization: UUID) -> dict[str, str]:
    rows = normalize_records(
        await auth.execute_query(
            "SELECT * FROM organization_members WHERE organization_id = $organization;",
            organization=str(organization),
        )
    )
    return {str(row["user_id"]): str(row["role"]) for row in rows}


async def _invitation(
    auth: SurrealAuthClient, invitation: InvitationRecord
) -> dict[str, object] | None:
    rows = normalize_records(
        await auth.execute_query(
            "SELECT * FROM organization_invitations WHERE uuid = $uuid;", uuid=str(invitation.id)
        )
    )
    return rows[0] if rows else None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("had", "invited_as", "has"),
    [
        (None, "admin", "admin"),
        ("viewer", "admin", "admin"),
        ("admin", "viewer", "admin"),
        ("owner", "member", "owner"),
    ],
)
async def test_an_invitation_gives_its_role_once_and_never_takes_one_away(
    invitations: SurrealAuthClient, had: str | None, invited_as: str, has: str
) -> None:
    organization = await _organization(invitations)
    if had is not None:
        await _member(invitations, organization, USER, had, "ada")
    invitation = await _invite_ada(organization, invited_as)

    accepted = await _accept(invitation)

    assert accepted is not None
    assert (accepted.organization_id, accepted.invitation_id) == (organization, invitation.id)
    assert await validate_access_session(accepted.access_token)
    assert (await _roles(invitations, organization))[str(USER)] == has
    used = await _invitation(invitations, invitation)
    assert used is not None
    assert used["accepted_by_user_id"] == str(USER)
    assert await _accept(invitation) is None


@pytest.mark.asyncio
async def test_only_an_open_invitation_of_the_organization_is_revoked(
    invitations: SurrealAuthClient,
) -> None:
    organization, another = await _organization(invitations), await _organization(invitations)
    accepted, withdrawn = [await _invite_ada(organization, "member") for _ in range(2)]
    assert await _accept(accepted)
    as_accepted = await _invitation(invitations, accepted)

    assert not await _revoke(another, withdrawn)
    assert await _revoke(organization, withdrawn)
    assert not await _revoke(organization, withdrawn)
    assert not await _revoke(organization, accepted)

    assert await _invitation(invitations, withdrawn) is None
    assert await _invitation(invitations, accepted) == as_accepted
    revocations = await invitations.execute_query(
        "SELECT * FROM audit_logs WHERE action = 'org.invitation.delete';"
    )
    assert [row["details"]["invitation_id"] for row in normalize_records(revocations)] == [
        str(withdrawn.id)
    ]


@pytest.mark.asyncio
@AT_EVERY_QUERY
@pytest.mark.parametrize("had", [None, "viewer"])
async def test_a_revoked_invitation_lets_nobody_in(
    invitations: SurrealAuthClient, had: str | None, before: bool
) -> None:
    for query_number in count():
        organization = await _organization(invitations)
        if had is None:
            # She was a member once, and her handle waits for her.
            await invitations.execute_query(
                "CREATE retired_member_handles CONTENT $retired;",
                retired={
                    "uuid": str(uuid4()),
                    "organization_id": str(organization),
                    "handle": "ada",
                    "user_id": str(USER),
                },
            )
        else:
            await _member(invitations, organization, USER, had, "ada")
        invitation = await _invite_ada(organization, "admin")

        accepted, revoked, overlapped = await _run_with(
            invitations,
            lambda invitation=invitation: _accept(invitation),
            partial(_revoke, organization, invitation),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        role = (await _roles(invitations, organization)).get(str(USER))
        assert (await _invitation(invitations, invitation) is None) == revoked, query_number
        assert (accepted is None) == revoked, query_number
        assert role == (had if revoked else "admin"), query_number
        assert await handle_retired(
            invitations, organization_id=str(organization), handle="ada"
        ) == (role is None), query_number
    assert query_number, "the two never overlapped"


@pytest.fixture
def unlocked_handles(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whoever joins inside another's join can't wait for the lock the other holds."""

    @asynccontextmanager
    async def unlocked(_organization_id: str):
        yield

    monkeypatch.setattr(member_handles, "handles_locked", unlocked)


@pytest.mark.asyncio
@AT_EVERY_QUERY
@pytest.mark.usefixtures("unlocked_handles")
@pytest.mark.parametrize("second", [USER, UUID(int=0xCC)], ids=["same_person", "another_person"])
async def test_one_invitation_lets_one_person_in_once(
    invitations: SurrealAuthClient, second: UUID, before: bool
) -> None:
    """Two people can hold the invited address in turn, and one can click twice."""
    for query_number in count():
        organization = await _organization(invitations)
        invitation = await _invite_ada(organization, "member")
        first_answer, second_answer, overlapped = await _run_with(
            invitations,
            lambda invitation=invitation: _accept(invitation),
            lambda invitation=invitation: _accept(invitation, second),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        assert (first_answer is None) != (second_answer is None), query_number
        assert len(await _roles(invitations, organization)) == 2, query_number
    assert query_number, "the two never overlapped"


async def _remove(organization: UUID, user: UUID) -> None:
    await organization_runtime.remove_org_member(
        slug=organization.hex, actor_id=SOMEONE_ELSE, target_user_id=user, request=REQUEST
    )


@pytest.mark.asyncio
@AT_EVERY_QUERY
async def test_an_invitation_still_counts_for_a_member_removed_meanwhile(
    invitations: SurrealAuthClient, before: bool
) -> None:
    orders = set()
    for query_number in count():
        organization = await _organization(invitations)
        await _member(invitations, organization, USER, "viewer", "ada-2")
        invitation = await _invite_ada(organization, "admin")
        accepted, _, overlapped = await _run_with(
            invitations,
            partial(_accept, invitation),
            partial(_remove, organization, USER),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        used = await _invitation(invitations, invitation)
        assert used is not None
        assert accepted is not None, query_number
        assert used.get("accepted_by_user_id") == str(USER), query_number
        role = (await _roles(invitations, organization)).get(str(USER))
        handle = await member_handle(
            invitations, organization_id=str(organization), user_id=str(USER)
        )
        assert (role, handle) in {("admin", "ada-2"), (None, None)}, query_number
        orders.add(role)
    assert orders == {"admin", None}, "she was never removed on both sides of joining"


async def _change_role(organization: UUID, user: UUID, role: str | None) -> None:
    """Have the owner give a member another role, or remove them for None."""
    if role is None:
        await _remove(organization, user)
        return
    await organization_runtime.update_org_member_role(
        slug=organization.hex,
        actor_id=SOMEONE_ELSE,
        target_user_id=user,
        role=OrganizationRole(role),
        request=REQUEST,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("maker_is_now", "invited_as", "joins_as"),
    [
        ("owner", "owner", "owner"),
        ("admin", "owner", "admin"),
        ("admin", "admin", "admin"),
        ("member", "admin", "member"),
        ("viewer", "member", "member"),
        ("viewer", "viewer", "viewer"),
        (None, "owner", "member"),
        (None, "member", "member"),
        (None, "viewer", "viewer"),
        ("deleted", "owner", "member"),
    ],
)
async def test_an_invitation_gives_at_most_what_its_maker_still_may(
    invitations: SurrealAuthClient, maker_is_now: str | None, invited_as: str, joins_as: str
) -> None:
    organization = await _organization(invitations)
    await _member(invitations, organization, BOB, "owner", "bob")
    invitation = await _invite_ada(organization, invited_as, maker=BOB)
    if maker_is_now == "deleted":
        await invitations.execute_query(
            "UPDATE users SET deleted_at = time::now() WHERE uuid = $bob;", bob=str(BOB)
        )
    else:
        await _change_role(organization, BOB, maker_is_now)

    assert await _accept(invitation) is not None

    assert (await _roles(invitations, organization))[str(USER)] == joins_as


@pytest.mark.asyncio
@AT_EVERY_QUERY
@pytest.mark.parametrize("maker_is_now", ["viewer", None], ids=["demoted", "removed"])
async def test_the_maker_counts_as_what_they_are_when_it_is_accepted(
    invitations: SurrealAuthClient, maker_is_now: str | None, before: bool
) -> None:
    outcomes = set()

    async def change_the_maker(organization: UUID, invitation: InvitationRecord) -> bool:
        used = await _invitation(invitations, invitation)
        await _change_role(organization, BOB, maker_is_now)
        return used is not None and "accepted_at" in used

    for query_number in count():
        organization = await _organization(invitations)
        await _member(invitations, organization, BOB, "admin", "bob")
        invitation = await _invite_ada(organization, "admin", maker=BOB)
        accepted, already_used, overlapped = await _run_with(
            invitations,
            partial(_accept, invitation),
            partial(change_the_maker, organization, invitation),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        assert accepted is not None, query_number
        role = (await _roles(invitations, organization))[str(USER)]
        assert role == ("admin" if already_used else "member"), query_number
        outcomes.add(role)
    assert outcomes == {"admin", "member"}, "the change never came on both sides of joining"


@pytest.mark.asyncio
@AT_EVERY_QUERY
@pytest.mark.parametrize("invited_as", ["admin", "member"])
@pytest.mark.parametrize("is_now", ["viewer", None], ids=["demoted", "removed"])
async def test_nobody_lets_themselves_back_in(
    invitations: SurrealAuthClient, invited_as: str, is_now: str | None, before: bool
) -> None:
    refused = 0
    for query_number in count():
        organization = await _organization(invitations)
        await _member(invitations, organization, USER, "admin", "ada")
        invitation = await _invite_ada(organization, invited_as, maker=USER)
        accepted, _, overlapped = await _run_with(
            invitations,
            partial(_accept, invitation),
            partial(_change_role, organization, USER, is_now),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        assert (await _roles(invitations, organization)).get(str(USER)) == is_now, query_number
        used = await _invitation(invitations, invitation)
        assert used is not None
        assert ("accepted_at" in used) == (accepted is not None), query_number
        refused += accepted is None
    assert refused, "the change never came before joining"


async def _add_ada(organization: UUID) -> bool:
    """Whether the owner could add her as a member, rather than hear she already is one."""
    try:
        await organization_runtime.add_org_member(
            slug=organization.hex,
            actor_id=SOMEONE_ELSE,
            target_user_id=USER,
            role=OrganizationRole.MEMBER,
            request=REQUEST,
        )
    except HTTPException as refused:
        if refused.status_code != 409:
            raise
        return False
    return True


@pytest.mark.asyncio
@AT_EVERY_QUERY
@pytest.mark.usefixtures("unlocked_handles")
@pytest.mark.parametrize("outer", ["accepts", "is_added"])
@pytest.mark.parametrize("inner", ["accepts", "is_added"])
async def test_a_person_who_joins_twice_at_once_joins(
    invitations: SurrealAuthClient, outer: str, inner: str, before: bool
) -> None:
    for query_number in count():
        organization = await _organization(invitations)
        invited = [await _invite_ada(organization, role) for role in ("viewer", "admin")]
        steps = [
            partial(_accept, invitation) if step == "accepts" else partial(_add_ada, organization)
            for step, invitation in zip((outer, inner), invited, strict=True)
        ]
        *answers, overlapped = await _run_with(
            invitations, *steps, query_number=query_number, before=before
        )
        if not overlapped:
            break
        assert any(answers), query_number
        for step, invitation, answer in zip((outer, inner), invited, answers, strict=True):
            used = await _invitation(invitations, invitation)
            assert used is not None
            if step == "accepts":
                assert answer is not None, query_number
            assert ("accepted_at" in used) == (step == "accepts"), query_number
        assert str(USER) in await _roles(invitations, organization), query_number
    assert query_number, "the two never overlapped"


@pytest.mark.asyncio
@AT_EVERY_QUERY
async def test_nobody_joins_an_organization_that_was_deleted(
    invitations: SurrealAuthClient, before: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def no_content():
        yield SimpleNamespace(execute_query=AsyncMock(return_value=[]))

    monkeypatch.setattr(content, "surreal_content_client", no_content)
    monkeypatch.setattr(organization_runtime, "delete_graph_data", AsyncMock())
    for query_number in count():
        organization = await _organization(invitations)
        invitation = await _invite_ada(organization, "admin")
        _, _, overlapped = await _run_with(
            invitations,
            lambda invitation=invitation: _accept(invitation),
            lambda organization=organization: organization_runtime.delete_org(
                request=REQUEST, slug=organization.hex, user_id=SOMEONE_ELSE
            ),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        assert await _roles(invitations, organization) == {}, query_number
        assert await _invitation(invitations, invitation) is None, query_number
    assert query_number, "the two never overlapped"


# --- teams and memory spaces -----------------------------------------------


async def _team(auth: SurrealAuthClient) -> tuple[UUID, str, UUID]:
    """A team, with the memory space that came with it."""
    organization = uuid4()
    team = await projects.create_team_record(
        organization_id=organization, created_by_user_id=USER, name="Night Shift"
    )
    space = await _space(auth, str(team.id))
    assert space is not None
    return organization, str(team.id), UUID(str(space["uuid"]))


async def _space(auth: SurrealAuthClient, team: str) -> dict[str, object] | None:
    rows = normalize_records(
        await auth.execute_query("SELECT * FROM memory_spaces WHERE scope_key = $team;", team=team)
    )
    return rows[0] if rows else None


async def _rename_team(organization: UUID, team: str, _space: UUID) -> None:
    await projects.update_team_record(organization_id=organization, team_ref=team, name="Day Shift")


async def _rename_space(organization: UUID, _team: str, space: UUID) -> None:
    await projects.update_memory_space(
        organization_id=organization, space_id=space, name="Day Shift memory"
    )


EDITS = pytest.mark.parametrize("edit", [_rename_team, _rename_space])


@pytest.mark.asyncio
@AT_EVERY_QUERY
@EDITS
async def test_no_edit_switches_a_disabled_memory_space_back_on(
    auth: SurrealAuthClient,
    edit: Callable[[UUID, str, UUID], Awaitable[None]],
    before: bool,
) -> None:
    for query_number in count():
        ids = await _team(auth)
        organization, team, space = ids
        _, _, overlapped = await _run_with(
            auth,
            partial(edit, *ids),
            partial(
                projects.update_memory_space,
                organization_id=organization,
                space_id=space,
                state="disabled",
            ),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        saved = await _space(auth, team)
        assert saved is not None
        assert saved["state"] == "disabled", query_number
        assert saved["disabled_reason"] == "manually_disabled", query_number
        assert saved["name"] == "Day Shift memory", query_number
    assert query_number, "the two never overlapped"


@pytest.mark.asyncio
@AT_EVERY_QUERY
@EDITS
async def test_no_edit_brings_back_a_deleted_team(
    auth: SurrealAuthClient,
    edit: Callable[[UUID, str, UUID], Awaitable[None]],
    before: bool,
) -> None:
    async def edit_if_there(*ids: object) -> None:
        with suppress(HTTPException):
            await edit(*ids)

    for query_number in count():
        ids = await _team(auth)
        organization, team, _ = ids
        _, _, overlapped = await _run_with(
            auth,
            partial(edit_if_there, *ids),
            partial(projects.delete_team_record, organization_id=organization, team_ref=team),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        assert await projects.list_team_records(organization_id=organization) == [], query_number
        assert await _space(auth, team) is None, query_number
    assert query_number, "the two never overlapped"


@pytest.mark.asyncio
@AT_EVERY_QUERY
async def test_two_edits_of_a_team_are_both_kept(auth: SurrealAuthClient, before: bool) -> None:
    for query_number in count():
        ids = await _team(auth)
        organization, team, _ = ids
        _, _, overlapped = await _run_with(
            auth,
            partial(_rename_team, *ids),
            partial(
                projects.update_team_record,
                organization_id=organization,
                team_ref=team,
                slug="nights",
                description="After dark",
            ),
            query_number=query_number,
            before=before,
        )
        if not overlapped:
            break
        [saved] = await projects.list_team_records(organization_id=organization)
        space = await _space(auth, team)
        assert (saved.name, saved.description) == ("Day Shift", "After dark"), query_number
        assert space is not None
        assert (space["name"], space["description"]) == ("Day Shift memory", "After dark")
        assert space["metadata"] == {"team_id": team, "team_slug": saved.slug}, query_number
    assert query_number, "the two never overlapped"
