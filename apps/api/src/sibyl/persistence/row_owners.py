"""Who the rows of an organization's graph can belong to."""

from dataclasses import dataclass

from sibyl.persistence.surreal.auth import surreal_auth_client_scope
from sibyl_core.backends.surreal.records import normalize_records, raise_on_error


@dataclass(frozen=True, slots=True)
class RowOwners:
    # The organization's short name, which `sibyld bootstrap org` takes.
    slug: str
    # The accounts that belong to this organization, its bots included. A writer
    # outside it is a program, or somebody who reads nothing here any more.
    members: frozenset[str]
    bots: frozenset[str]
    # The people who own this organization, without its bots.
    owners: tuple[str, ...]
    # Every project it keeps a record of. A row may name one that it does not.
    projects: frozenset[str] = frozenset()


async def resolve_row_owners(organization_id: str) -> RowOwners:
    async with surreal_auth_client_scope() as client:
        result = await client.execute_query(
            """
            RETURN {
                slug: (SELECT VALUE slug FROM organizations WHERE uuid = $organization_id),
                members: (SELECT VALUE user_id FROM organization_members
                    WHERE organization_id = $organization_id
                        AND user_id IN (SELECT VALUE uuid FROM users WHERE deleted_at = NONE)),
                bots: (SELECT VALUE user_id FROM organization_members
                    WHERE organization_id = $organization_id
                        AND user_id IN (SELECT VALUE uuid FROM users
                            WHERE deleted_at = NONE AND kind = 'service')),
                owners: (SELECT VALUE user_id FROM organization_members
                    WHERE organization_id = $organization_id AND role = 'owner'
                        AND user_id IN (SELECT VALUE uuid FROM users
                            WHERE deleted_at = NONE AND kind != 'service')),
                projects: (SELECT VALUE graph_project_id FROM projects
                    WHERE organization_id = $organization_id),
            };
            """,
            organization_id=organization_id,
        )
    raise_on_error(result, query="row_owners")
    payload = (normalize_records(result) or [{}])[0]

    def ids(field: str) -> list[str]:
        found = payload.get(field)
        return [str(value) for value in found] if isinstance(found, list) else []

    return RowOwners(
        slug=next(iter(ids("slug")), ""),
        members=frozenset(ids("members")),
        bots=frozenset(ids("bots")),
        owners=tuple(sorted(ids("owners"))),
        projects=frozenset(ids("projects")),
    )
