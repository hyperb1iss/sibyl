"""Discover the memory files local coding agents keep, and import them.

Claude Code writes typed memory files under ``~/.claude/projects/<slug>/memory``,
and Codex writes one summary per session plus a user profile under
``~/.codex/memories`` or, on newer profiles, ``~/.codex/memories_v2``. Both are
already distilled by the agent, so each file lands whole as one raw memory
carrying its kind, where recall finds it at once and reflection can promote it,
rather than as transcript turns. Raw memories have their own identity: a graph
entity is identified by its type and name, so importing one per file would
overwrite any entity that shares a title, and a revision would leave the
entity's text behind. Files are read here, on the machine that has them, so the
import works against any server.

Every run starts by listing what the server holds for this person: one request
that names each copy, its state, and a hash of its text. The rest is planned
here, and only the writes a file needs are sent. A changed file revises its
memory in place (the server keeps the prior content). A file whose repository
was linked or moved gets a copy in its new place, and the one it had is marked
superseded. A copy that someone retired, hid, or shared stays as it is.

Nothing about a run is remembered on this machine, so any number of machines,
contexts, and interrupted runs agree with the server by construction.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml

from sibyl_cli.client import SibylClientError
from sibyl_cli.client_memory import correction_partially_applied

CLAUDE_CODE = "claude-code"
CODEX = "codex"
AGENTS = (CLAUDE_CODE, CODEX)

SOURCE_PREFIX = "agent-memory"
CAPTURE_SURFACE = "agent-memory-import"
# Agent memory files are short notes; anything larger is not one of them.
MAX_FILE_BYTES = 256 * 1024

# Claude Code's memory types, mapped to the Sibyl kind that reads the same way:
# feedback is standing guidance, references point at outside resources, and
# project and user memories are notes about the work and the person.
CLAUDE_KINDS = {
    "feedback": "rule",
    "project": "note",
    "reference": "artifact",
    "user": "note",
}
# About the person rather than any project: never attached to one, never shared.
PERSONAL_TYPES = frozenset({"user", "profile"})
# Index files that only point at the memories themselves.
CLAUDE_INDEX_FILES = frozenset({"MEMORY.md"})
# Codex keeps each version of its memories in its own folder, with the same
# layout. A profile can hold both: the old folder stays behind after a switch,
# and Codex can also be set to write the two side by side.
CODEX_FOLDER = "memories"
CODEX_V2_FOLDER = "memories_v2"
CODEX_PROFILE_FILE = "memory_summary.md"
DUPLICATE_CODEX_COPY = "another copy of a Codex memory"

Outcome = Literal["created", "updated", "unchanged", "relinked", "kept", "failed"]
OUTCOMES: tuple[Outcome, ...] = (
    "created",
    "updated",
    "relinked",
    "unchanged",
    "kept",
    "failed",
)
WRITE_OUTCOMES = frozenset({"created", "updated", "relinked"})


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class AgentMemory:
    """One memory file an agent wrote."""

    agent: str
    file: Path
    # Path under the agent's home directory: the file's stable identity.
    relative: str
    repo: Path | None
    memory_type: str
    kind: str
    title: str
    content: str
    details: dict[str, str] = field(default_factory=dict)

    @property
    def personal(self) -> bool:
        return self.memory_type in PERSONAL_TYPES

    @property
    def file_key(self) -> str:
        return _digest(f"{self.agent}:{self.relative}")[:16]

    @property
    def thread_id(self) -> str | None:
        """The Codex session a summary is about, which outlives its file name."""
        return self.details.get("thread_id") or None

    def source_id(self, owner: str, project_id: str | None) -> str:
        """The memory's identity: whose it is, which file, and where it attached.

        Source IDs resolve across the whole organization, and two people's agents
        keep files at the same relative paths (every Codex profile is
        ``memories/memory_summary.md``), so the owner is part of the identity.
        """
        owner_key = _digest(owner)[:12]
        return (
            f"{SOURCE_PREFIX}:{owner_key}:{self.agent}:{self.file_key}:{project_id or 'unlinked'}"
        )


@dataclass(frozen=True)
class SkippedFile:
    file: Path
    reason: str


@dataclass
class Discovery:
    memories: list[AgentMemory] = field(default_factory=list)
    skipped: list[SkippedFile] = field(default_factory=list)


@dataclass(frozen=True)
class StoredCopy:
    """One copy of a memory file on the server, as its listing describes it."""

    id: str
    source_id: str
    revision: int
    scope: str
    project_id: str | None
    # What keeps it out of recall, or nothing while recall returns it.
    retired: str | None
    # Absent when the server redacts the text or this credential cannot read it.
    content_hash: str | None
    # The copy that replaced this one, when it is one of the caller's own.
    superseded_by: str | None
    thread_id: str | None

    @property
    def file_key(self) -> str:
        parts = self.source_id.split(":", 4)
        return parts[3] if len(parts) == 5 else ""

    def came_from(self, memory: AgentMemory) -> bool:
        """Whether this is a copy of that file, wherever either of them was attached.

        Codex renames a session's summary and keeps it in more than one folder,
        so a session is told by its thread. The owner in the source ID is not
        compared: a copy migrated from another server still carries that one's.
        """
        if memory.thread_id and self.thread_id:
            return self.thread_id == memory.thread_id
        return self.file_key == memory.file_key


@dataclass(frozen=True)
class Stored:
    """Everything this person has imported into this server, in any state."""

    owner: str
    copies: tuple[StoredCopy, ...] = ()
    # Who the server says is asking, and in which organization.
    account: str = ""

    def of(self, memory: AgentMemory) -> tuple[StoredCopy, ...]:
        return tuple(copy for copy in self.copies if copy.came_from(memory))


@dataclass(frozen=True)
class PlannedImport:
    """What an import does about one file, and once it ran, how that went."""

    memory: AgentMemory
    project_id: str | None
    scope: str
    source_id: str
    outcome: Outcome = "created"
    detail: str = ""
    # Every copy of the file, and the one of them that is where the file belongs.
    copies: tuple[StoredCopy, ...] = ()
    current: StoredCopy | None = None

    @property
    def others(self) -> tuple[StoredCopy, ...]:
        """The copies this import takes out of recall."""
        return tuple(copy for copy in self.copies if not copy.retired and copy is not self.current)


@dataclass
class ImportPlan:
    imports: list[PlannedImport] = field(default_factory=list)
    # Memories whose repository is pinned to another context, by context name.
    elsewhere: dict[str, int] = field(default_factory=dict)


def _humanize(name: str) -> str:
    words = re.sub(r"[-_]+", " ", name).strip()
    return words[:1].upper() + words[1:] if words else name


def _read_text(path: Path, skipped: list[SkippedFile]) -> str | None:
    if path.is_symlink():
        skipped.append(SkippedFile(path, "symlink"))
        return None
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            skipped.append(SkippedFile(path, f"larger than {MAX_FILE_BYTES // 1024} KiB"))
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        skipped.append(SkippedFile(path, f"unreadable: {exc.__class__.__name__}"))
        return None


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split a ``---`` YAML frontmatter block from a markdown body."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    try:
        meta = yaml.safe_load(text[4:end])
    except yaml.YAMLError:
        meta = None
    body = text[end + len("\n---") :]
    body = body.split("\n", 1)[1] if "\n" in body else ""
    return (meta if isinstance(meta, dict) else {}), body.strip("\n")


def claude_slug(path: str) -> str:
    """Claude Code names a project's directory by its path, non-alphanumerics dashed."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def claude_project_paths(config_file: Path) -> dict[str, Path | None]:
    """Map each Claude Code project slug to its path, from ``~/.claude.json``.

    The slug is lossy (``/a/b-c`` and ``/a/b/c`` share one), so a slug that two
    known projects produce maps to None rather than to a guess.
    """
    try:
        data = json.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    projects = data.get("projects") if isinstance(data, dict) else None
    paths: dict[str, Path | None] = {}
    if isinstance(projects, dict):
        for raw in projects:
            if not isinstance(raw, str):
                continue
            slug = claude_slug(raw)
            if slug in paths and paths[slug] != Path(raw):
                paths[slug] = None
            else:
                paths[slug] = Path(raw)
    return paths


def discover_claude_code(claude_home: Path, config_file: Path) -> Discovery:
    found = Discovery()
    projects_dir = claude_home / "projects"
    if not projects_dir.is_dir():
        return found
    slugs = claude_project_paths(config_file)
    for memory_dir in sorted(projects_dir.glob("*/memory")):
        if not memory_dir.is_dir() or memory_dir.is_symlink():
            continue
        repo = slugs.get(memory_dir.parent.name)
        for file in sorted(memory_dir.glob("*.md")):
            if file.name in CLAUDE_INDEX_FILES:
                continue
            text = _read_text(file, found.skipped)
            if text is None:
                continue
            meta, body = split_frontmatter(text)
            nested = meta.get("metadata")
            memory_type = str(
                (nested.get("type") if isinstance(nested, dict) else None)
                or meta.get("type")
                or "project"
            ).lower()
            description = str(meta.get("description") or "").strip()
            content = f"{description}\n\n{body}".strip() if description else body.strip()
            if not content:
                found.skipped.append(SkippedFile(file, "empty"))
                continue
            name = str(meta.get("name") or file.stem)
            found.memories.append(
                AgentMemory(
                    agent=CLAUDE_CODE,
                    file=file,
                    relative=file.relative_to(claude_home).as_posix(),
                    repo=repo,
                    memory_type=memory_type,
                    kind=CLAUDE_KINDS.get(memory_type, "note"),
                    title=_humanize(name),
                    content=content,
                    details={"memory_name": name},
                )
            )
    return found


def _codex_header(text: str) -> tuple[dict[str, str], str]:
    """Split the ``key: value`` header Codex writes above a rollout summary."""
    header: dict[str, str] = {}
    lines = text.split("\n")
    index = 0
    while index < len(lines) and lines[index].strip():
        key, sep, value = lines[index].partition(": ")
        if not sep or not re.fullmatch(r"[a-z_]+", key):
            return {}, text
        header[key] = value.strip()
        index += 1
    return header, "\n".join(lines[index:]).strip("\n")


# Codex names a summary by its session's start time, a short hash, and a slug.
_ROLLOUT_PREFIX = re.compile(r"^\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-[0-9A-Za-z]{4}-(?=.)")
_NEVER = datetime.min.replace(tzinfo=UTC)


def _codex_sessions(memories_dir: Path, found: Discovery) -> list[AgentMemory]:
    sessions: list[AgentMemory] = []
    summaries = memories_dir / "rollout_summaries"
    if not summaries.is_dir():
        return sessions
    for file in sorted(summaries.glob("*.md")):
        text = _read_text(file, found.skipped)
        if text is None:
            continue
        header, body = _codex_header(text)
        if not body.strip():
            found.skipped.append(SkippedFile(file, "empty"))
            continue
        heading = next(
            (line[2:].strip() for line in body.split("\n") if line.startswith("# ")),
            "",
        )
        cwd = header.get("cwd")
        details = {
            key: header[key] for key in ("thread_id", "updated_at", "git_branch") if key in header
        }
        sessions.append(
            AgentMemory(
                agent=CODEX,
                file=file,
                relative=file.relative_to(memories_dir.parent).as_posix(),
                repo=Path(cwd) if cwd else None,
                memory_type="session",
                kind="session",
                title=heading or _humanize(_ROLLOUT_PREFIX.sub("", file.stem)),
                content=body.strip(),
                details=details,
            )
        )
    return sessions


def _codex_profile(memories_dir: Path, found: Discovery) -> AgentMemory | None:
    file = memories_dir / CODEX_PROFILE_FILE
    text = _read_text(file, found.skipped) if file.is_file() else None
    if text is None or not text.strip():
        return None
    return AgentMemory(
        agent=CODEX,
        file=file,
        # There is one profile per person, whichever folder it was read from.
        relative=f"{CODEX_FOLDER}/{CODEX_PROFILE_FILE}",
        repo=None,
        memory_type="profile",
        kind="note",
        title="Codex user profile",
        content=text.strip(),
    )


def _updated_at(session: AgentMemory) -> datetime:
    try:
        updated = datetime.fromisoformat(session.details.get("updated_at", ""))
    except ValueError:
        return _NEVER
    return updated if updated.tzinfo else updated.replace(tzinfo=UTC)


def discover_codex(codex_home: Path) -> Discovery:
    """Find the profile and one summary per session, across both folders.

    Codex can leave several summaries of one session behind, under names its
    model picked, so only the thread ID says that files are one memory. The
    newest one is imported, and the newer folder wins a tie.
    """
    found = Discovery()
    folders = [codex_home / CODEX_V2_FOLDER, codex_home / CODEX_FOLDER]
    profiles = [profile for folder in folders if (profile := _codex_profile(folder, found))]
    found.memories.extend(profiles[:1])
    extra = profiles[1:]
    threads: dict[str, list[AgentMemory]] = {}
    for folder in folders:
        for session in _codex_sessions(folder, found):
            threads.setdefault(session.thread_id or session.relative, []).append(session)
    for summaries in threads.values():
        latest = max(summaries, key=_updated_at)
        found.memories.append(latest)
        extra.extend(summary for summary in summaries if summary is not latest)
    found.skipped.extend(SkippedFile(memory.file, DUPLICATE_CODEX_COPY) for memory in extra)
    return found


def discover(
    agents: Iterable[str],
    *,
    claude_home: Path,
    claude_config: Path,
    codex_home: Path,
) -> Discovery:
    found = Discovery()
    for agent in dict.fromkeys(agents):
        part = (
            discover_claude_code(claude_home, claude_config)
            if agent == CLAUDE_CODE
            else discover_codex(codex_home)
        )
        found.memories.extend(part.memories)
        found.skipped.extend(part.skipped)
    return found


def _why_left_alone(copies: tuple[StoredCopy, ...], scope: str) -> str:
    """Why an import must not touch a file with these copies, or nothing when it may.

    A copy that an import moved on from is superseded by another copy of the
    same file. Any other way out of recall was someone's choice, and so was
    showing the memory to more people than this run would.
    """
    own = {copy.id for copy in copies}
    for copy in copies:
        if copy.retired == "superseded" and copy.superseded_by in own:
            continue
        if copy.retired:
            return copy.retired
        if copy.scope not in {"private", scope}:
            return f"{copy.scope} scope"
        if copy.content_hash is None:
            return "not readable"
    return ""


def _plan_file(item: PlannedImport) -> PlannedImport:
    """Decide what one file needs, given every copy of it the server holds.

    Two imports can run at once and find the file under different names, so
    the choice between equal copies rests only on what the server lists. If
    they chose differently, each would retire the copy the other one keeps.
    """
    reason = _why_left_alone(item.copies, item.scope)
    current = min(
        (copy for copy in item.copies if copy.project_id == item.project_id),
        key=lambda copy: (copy.retired is not None, copy.scope != item.scope, copy.id),
        default=None,
    )
    if not reason and current and current.scope not in {"private", item.scope}:
        reason = f"{current.scope} scope"
    if reason:
        return replace(item, outcome="kept", detail=f"{reason} in Sibyl; left as it is")
    # Sharing is for a memory's first import. A stored copy keeps its scope.
    item = replace(item, current=current)
    outcome: Outcome = "unchanged"
    if item.others or (current and current.retired):
        outcome = "relinked"
    elif current is None:
        outcome = "created"
    elif current.content_hash != _digest(item.memory.content):
        outcome = "updated"
    return replace(item, outcome=outcome)


def build_plan(
    memories: Iterable[AgentMemory],
    *,
    stored: Stored,
    target_context: str | None,
    known_projects: set[str],
    share: bool,
    project_for_path: Callable[[Path], str | None],
    context_for_path: Callable[[Path], str | None],
) -> ImportPlan:
    """Route each memory the way commands run in its repository would.

    A repository pinned to another context belongs to that server and is left
    for a run against it, personal memories included: private on one server is
    still a copy on a server the person did not pick. A linked project the
    target server does not know (a link meant for another server) attaches
    nothing, and personal memories never attach.
    """
    plan = ImportPlan()
    seen: set[str] = set()
    for memory in memories:
        project_id: str | None = None
        if memory.repo is not None:
            pinned = context_for_path(memory.repo)
            if pinned and pinned != target_context:
                plan.elsewhere[pinned] = plan.elsewhere.get(pinned, 0) + 1
                continue
            if not memory.personal:
                linked = project_for_path(memory.repo)
                project_id = linked if linked in known_projects else None
        source_id = memory.source_id(stored.owner, project_id)
        if source_id in seen:
            continue
        seen.add(source_id)
        scope = "project" if share and project_id else "private"
        plan.imports.append(
            _plan_file(
                PlannedImport(memory, project_id, scope, source_id, copies=stored.of(memory))
            )
        )
    return plan


async def read_stored(client: Any) -> Stored:
    """Ask the server, in one request, for every import of the signed-in person."""
    try:
        listing = await client.list_agent_memories()
    except SibylClientError as exc:
        # The framework's own answer for a path that no route serves.
        if exc.status_code == 404 and exc.detail == "Not Found":
            msg = "this server cannot list agent memories yet; update Sibyl on the server"
            raise ValueError(msg) from exc
        raise
    return Stored(
        owner=listing["user_id"],
        account=f"{listing['user_id']} in {listing['organization_id']}",
        copies=tuple(
            StoredCopy(
                id=copy["id"],
                source_id=copy["source_id"],
                revision=copy["revision"],
                scope=copy["memory_scope"],
                project_id=copy["project_id"],
                retired=copy["retired"],
                content_hash=copy["content_hash"],
                superseded_by=copy["superseded_by"],
                thread_id=copy["agent_memory"]["thread_id"],
            )
            for copy in listing["copies"]
        ),
    )


def _metadata(item: PlannedImport) -> dict[str, Any]:
    memory = item.memory
    return {
        "agent_memory": {
            "agent": memory.agent,
            "type": memory.memory_type,
            "file": memory.relative,
            "repo": str(memory.repo) if memory.repo else None,
            **memory.details,
        }
    }


# Another import holds this key's lock right now, so its write may still land.
_IN_PROGRESS = "idempotency_in_progress"
_STRANDED_MESSAGE = (
    "the server did not store this memory and another import may be writing it; "
    "run the import again"
)


# How many keys one source may burn through before its create gives up. A
# key burns only through a real event (a reservation interrupted before the
# write, or the receipt of a memory since purged), and walking past one costs
# a single request, so this bound exists only to guarantee the walk ends.
_MAX_CAPTURE_KEYS = 1024


def _capture_keys(item: PlannedImport) -> Iterator[str]:
    """The idempotency keys one file's create may use, in order.

    Every key names the source and an attempt number, never the content, and
    every import walks the same sequence. Two imports of one file, whatever
    text each read, therefore always contend for the same lock: a write under
    any key makes the source exist for whoever comes next. A key is skipped
    only once the server shows that nothing holds it and nothing was stored
    under it (a reservation interrupted before the write, or the receipt of a
    memory since purged).
    """
    for attempt in range(_MAX_CAPTURE_KEYS):
        identity = item.source_id if attempt == 0 else f"{item.source_id}#{attempt}"
        yield f"agent-memory-import-{_digest(identity)[:48]}"


async def _capture(client: Any, item: PlannedImport) -> str:
    """Store one memory file as one raw memory, and return its ID.

    Interrupted writes are never re-run blindly. A create the server refused,
    or answered with an old receipt, counts only if the listing now shows it.
    """
    memory = item.memory
    metadata: dict[str, Any] = {
        "capture_mode": "import",
        "capture_surface": CAPTURE_SURFACE,
        "remember_kind": memory.kind,
        **_metadata(item),
    }
    if item.project_id:
        metadata["project_id"] = item.project_id
    for key in _capture_keys(item):
        try:
            saved = await client.remember_raw_memory(
                title=memory.title,
                raw_content=memory.content,
                source_id=item.source_id,
                memory_scope=item.scope,
                scope_key=item.project_id if item.scope == "project" else None,
                tags=[f"agent:{memory.agent}"],
                metadata=metadata,
                provenance={"remember_kind": memory.kind},
                capture_surface=CAPTURE_SURFACE,
                _idempotency_key=key,
            )
            if not saved["mutation_receipt"]["replayed"]:
                return saved["id"]
        except SibylClientError as exc:
            if exc.status_code != 409:
                raise
            if exc.error_code == _IN_PROGRESS:
                raise ValueError(_STRANDED_MESSAGE) from exc
        stored = await read_stored(client)
        landed = next((copy for copy in stored.copies if copy.source_id == item.source_id), None)
        if landed is None:
            # Nothing holds this key and nothing was stored under it. Every
            # import moves on to the same next key, so they still contend.
            continue
        if landed.content_hash != _digest(memory.content):
            msg = "another import stored a different version of this file; run the import again"
            raise ValueError(msg)
        return landed.id
    raise ValueError(_STRANDED_MESSAGE)


async def _correct(client: Any, copy: StoredCopy, action: str, **kwargs: Any) -> StoredCopy:
    """Apply a correction to the revision that was planned for, and return the new one.

    A refused correction still answers 200, with ``applied`` false.
    """
    receipt = await client.correct_memory(
        copy.id, action=action, expected_revision=copy.revision, **kwargs
    )
    if not receipt["applied"]:
        msg = f"{action} on {copy.source_id} was not applied: {receipt.get('reason')}"
        raise ValueError(msg)
    if correction_partially_applied(receipt):
        left = "hidden" if action == "restore" else "readable"
        msg = (
            f"{action} on {copy.source_id} was only partly applied: "
            f"entries made from it may still be {left}"
        )
        raise ValueError(msg)
    return replace(copy, revision=receipt["mutation_receipt"]["revision"])


async def _write(client: Any, item: PlannedImport) -> None:
    """Put one file's memory in place, then retire its copies elsewhere.

    The copies go last, so a run that stops in between leaves the memory in
    recall, and the next run retires what is left. That order must not bring
    back what someone retired since the plan was made, which can be minutes
    ago when a person was asked first, so the copies are read again before
    one of them returns to recall or a new one is stored.
    """
    current, memory = item.current, item.memory
    if current is None or current.retired:
        stored = await read_stored(client)
        if stored.of(memory) != item.copies:
            msg = "changed in Sibyl since; run the import again"
            raise ValueError(msg)
    if current is None:
        current_id = await _capture(client, item)
    else:
        current_id = current.id
        if current.retired:
            reason = "the file belongs here again"
            current = await _correct(client, current, "restore", reason=reason)
        if current.content_hash != _digest(memory.content):
            reason = f"{memory.agent} memory file {memory.relative} changed"
            await _correct(client, current, "revise", reason=reason, revised_content=memory.content)
    for copy in item.others:
        reason = "a newer import of the same agent memory replaced this copy"
        await _correct(client, copy, "supersede", reason=reason, replacement_source_id=current_id)


# How many files may go without an answer before the server counts as gone.
_MAX_UNANSWERED = 4
_STOPPED_MESSAGE = "not tried after the failures above; run the import again"


async def run_imports(
    client: Any, items: Iterable[PlannedImport], *, concurrency: int = 4
) -> list[PlannedImport]:
    """Write each file, until the server stops answering or rejects the sign-in.

    The files go in a random order, so that a few that never get an answer
    cannot keep the same others waiting run after run.
    """
    slots = asyncio.Semaphore(concurrency)
    unanswered = 0
    signed_out = False

    async def guarded(item: PlannedImport) -> PlannedImport:
        nonlocal unanswered, signed_out
        async with slots:
            if signed_out or unanswered >= _MAX_UNANSWERED:
                return replace(item, outcome="failed", detail=_STOPPED_MESSAGE)
            try:
                await _write(client, item)
            except (SibylClientError, ValueError) as exc:
                if isinstance(exc, SibylClientError):
                    unanswered += exc.status_code is None
                    signed_out |= exc.status_code == 401 or exc.error_code == "token_refresh_failed"
                return replace(item, outcome="failed", detail=str(exc))
        return item

    items = list(items)
    return list(await asyncio.gather(*map(guarded, random.sample(items, len(items)))))


def tally(items: Iterable[PlannedImport]) -> dict[str, int]:
    counts: dict[str, int] = dict.fromkeys(OUTCOMES, 0)
    for item in items:
        counts[item.outcome] += 1
    return counts


@dataclass
class MemoryImport:
    """A planned import: what was found, where it routes, and what would change."""

    discovery: Discovery
    plan: ImportPlan
    results: list[PlannedImport] = field(default_factory=list)
    account: str = ""

    @property
    def pending(self) -> list[PlannedImport]:
        return [item for item in self.plan.imports if item.outcome in WRITE_OUTCOMES]

    def outcomes(self) -> list[PlannedImport]:
        """Applied results where they exist, the plan for everything else."""
        applied = {result.source_id: result for result in self.results}
        return [applied.get(item.source_id, item) for item in self.plan.imports]


async def plan_memory_import(
    client: Any,
    *,
    agents: Iterable[str],
    claude_home: Path,
    claude_config: Path,
    codex_home: Path,
    target_context: str | None,
    share: bool,
) -> MemoryImport:
    """Discover, route, and plan an import without writing anything."""
    from sibyl_cli import config_store
    from sibyl_cli.project_refs import list_accessible_projects

    found = discover(
        agents,
        claude_home=claude_home,
        claude_config=claude_config,
        codex_home=codex_home,
    )
    if not found.memories:
        return MemoryImport(discovery=found, plan=ImportPlan())
    # This request also sends the changes that wait on this machine for a
    # connection, so it comes before the listing they would make outdated.
    projects = await list_accessible_projects(client, limit=500)
    stored = await read_stored(client)
    plan = build_plan(
        found.memories,
        stored=stored,
        target_context=target_context,
        known_projects={str(project["id"]) for project in projects if project.get("id")},
        share=share,
        project_for_path=config_store.resolve_project_for_path,
        context_for_path=config_store.resolve_context_for_path,
    )
    return MemoryImport(discovery=found, plan=plan, account=stored.account)


async def apply_memory_import(client: Any, job: MemoryImport) -> MemoryImport:
    """Write what the plan found new or changed."""
    job.results = await run_imports(client, job.pending)
    return job
