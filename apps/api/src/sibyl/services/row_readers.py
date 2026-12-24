"""What each account of an organization may open, by the rules of the routes."""

from collections.abc import Callable

from sibyl.api.routes import entity_policy
from sibyl.auth.context import AuthContext
from sibyl.persistence.auth_common import UserNotFoundError
from sibyl.persistence.auth_runtime import resolve_auth_context
from sibyl.persistence.row_owners import RowOwners
from sibyl_core.models.entities import Entity


class MemberReader:
    """One member, who opens a row as `entity_policy.require_entity_read_access` lets them."""

    def __init__(self, ctx: AuthContext, *, accessible: set[str], recorded: frozenset[str]) -> None:
        self.account = str(ctx.user.id)
        self._ctx = ctx
        self._accessible = accessible
        self._recorded = recorded
        self._rules: dict[str | None, Callable[[Entity], bool]] = {}

    def rule_for(self, row: Entity) -> Callable[[Entity], bool] | None:
        project = entity_policy.entity_read_project_id(row)
        if project in self._accessible:
            project = None
        elif project in self._recorded:
            return None
        if project not in self._rules:
            # A project without a record shuts nobody out, so whoever opens a
            # row in it reads the row's sources there too.
            beside = set() if project is None else {project}
            self._rules[project] = entity_policy.reader_filter(self._ctx, self._accessible | beside)
        return self._rules[project]


async def member_readers(organization_id: str, who: RowOwners) -> list[MemberReader]:
    """Every account that reads here, the owners first because they open the most."""
    readers = []
    for account in dict.fromkeys((*who.owners, *sorted(who.members))):
        try:
            ctx = await resolve_auth_context(claims={"sub": account, "org": organization_id})
        except UserNotFoundError:
            # Deleted a moment ago, or a bot whose sponsor left.
            continue
        readers.append(
            MemberReader(
                ctx,
                accessible=await entity_policy.accessible_project_ids_for_read(ctx),
                recorded=who.projects,
            )
        )
    return readers
