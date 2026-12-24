"""The whole graph one reader may see, as columns for the web app's map.

Everything here is drawn from a reader's own view of the graph, which already
holds only rows that reader may read. Nothing is looked up by an id a row
names: a project is named only when its own row is in the view, and a person
only from the organization's member list, which every member can read.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Mapping
from typing import Any

from sibyl import __version__
from sibyl.api.routes import entity_policy as policy
from sibyl.api.routes.activity_rollup import Member, derived_entity, first_member
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph_community_models import GraphSnapshot


def map_etag(view: GraphSnapshot, members: Mapping[str, Member], principal_id: str | None) -> str:
    """Name everything a map is drawn from, and who for, without drawing it.

    The fingerprint covers only rows this reader may see. The reader is named
    as well, so a tag never answers for anyone else, even when two readers
    see the same rows. Recall counts are left out, which makes the tag a weak
    one: two answers with the same tag may count recalls differently.
    """
    named = json.dumps(
        [
            __version__,
            principal_id,
            view.fingerprint,
            sorted((member.user_id, member.name) for member in members.values()),
        ]
    )
    return f'W/"{hashlib.sha256(named.encode()).hexdigest()}"'


def etag_matches(header: str | None, etag: str) -> bool:
    """Whether If-None-Match names this tag, compared weakly as RFC 9110 asks."""
    if header is None:
        return False
    opaque = etag.removeprefix("W/")
    return any(
        candidate == "*" or candidate.removeprefix("W/") == opaque
        for candidate in (value.strip() for value in header.split(","))
    )


def map_author(entity: Entity, members: Mapping[str, Member]) -> Member | None:
    """Who saved a row, or None when the row does not say.

    `created_by` is the author every page of the app shows. A memory saved
    in the background carries its author only as `principal_id`; on a row the
    server derived, that names whose memory it was derived from, which is not
    the same claim.
    """
    author = first_member(members, entity.created_by)
    if author is None and not derived_entity(entity):
        author = first_member(members, entity.metadata.get("principal_id"))
    return author


class _Names:
    """An indexed legend: each name once, in the order it is first used."""

    def __init__(self) -> None:
        self.index: dict[str, int] = {}
        self.rows: list[dict[str, str]] = []

    def of(self, identifier: str, name: str) -> int:
        position = self.index.get(identifier)
        if position is None:
            position = self.index[identifier] = len(self.rows)
            self.rows.append({"id": identifier, "name": name})
        return position


def map_columns(view: GraphSnapshot, members: Mapping[str, Member]) -> dict[str, Any]:
    """Every item in the view but passages, one array per column."""
    items = [entity for entity in view.entities if entity.entity_type is not EntityType.PASSAGE]
    position = {entity.id: index for index, entity in enumerate(items)}
    kinds: dict[str, int] = {}
    projects, people = _Names(), _Names()
    kind, project, person = [], [], []
    for entity in items:
        kind.append(kinds.setdefault(entity.entity_type.value, len(kinds)))
        home = view.entity_by_id.get(policy.entity_read_project_id(entity) or "")
        project.append(projects.of(home.id, home.name) if home is not None else -1)
        author = map_author(entity, members)
        person.append(people.of(author.user_id, author.name) if author is not None else -1)
    pairs: set[tuple[int, int]] = set()
    for edge in view.relationships:
        source, target = position.get(edge.source_id), position.get(edge.target_id)
        if source is not None and target is not None and source != target:
            pairs.add((min(source, target), max(source, target)))
    return {
        "ids": [entity.id for entity in items],
        "names": [entity.name for entity in items],
        "kinds": list(kinds),
        "kind": kind,
        "projects": projects.rows,
        "project": project,
        "people": people.rows,
        "person": person,
        "born": [int(entity.created_at.timestamp()) for entity in items],
        "recalled": [view.recalled.get(entity.id, 0) for entity in items],
        "links": [end for pair in sorted(pairs) for end in pair],
    }


def map_body(view: GraphSnapshot, members: Mapping[str, Member], *, compressed: bool) -> bytes:
    """A map as JSON, gzipped for a caller that accepts it."""
    columns = map_columns(view, members)
    body = json.dumps(columns, ensure_ascii=False, separators=(",", ":")).encode()
    return gzip.compress(body, compresslevel=6, mtime=0) if compressed else body


__all__ = ["etag_matches", "map_author", "map_body", "map_columns", "map_etag"]
