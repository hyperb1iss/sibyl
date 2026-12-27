from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import random
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from sibyl_cli import agent_memories as am
from sibyl_cli import config_store, ingest, setup
from sibyl_cli.client import SibylClientError
from sibyl_cli.main import app

REPO = "/work/acme"
CLAUDE_FEEDBACK = """---
name: run-tests-on-the-devbox
description: Run suites on the devbox, not the laptop
metadata:
  type: feedback
---

Heavy suites saturate the laptop.

**Why:** shared machine.
"""
CODEX_SUMMARY = f"""thread_id: 019e
updated_at: 2026-10-19T22:58:16+00:00
cwd: {REPO}
git_branch: main

# Fixed the flaky retry test

## Task 1: Fix it

Outcome: success
"""


def _claude_home(
    tmp_path: Path, *, repo: str = REPO, feedback: str = CLAUDE_FEEDBACK
) -> tuple[Path, Path]:
    home = tmp_path / ".claude"
    memory = home / "projects" / am.claude_slug(repo) / "memory"
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "devbox.md").write_text(feedback)
    (memory / "MEMORY.md").write_text("- [Devbox](devbox.md) — index line\n")
    (memory / "blank.md").write_text("---\nname: blank\n---\n\n")
    if not (memory / "linked.md").is_symlink():
        (memory / "linked.md").symlink_to(memory / "devbox.md")
    config = tmp_path / ".claude.json"
    config.write_text(json.dumps({"projects": {repo: {}}}))
    return home, config


def _codex_home(tmp_path: Path) -> Path:
    home = tmp_path / ".codex"
    summaries = home / "memories" / "rollout_summaries"
    summaries.mkdir(parents=True, exist_ok=True)
    (summaries / "2026-10-19-fix.md").write_text(CODEX_SUMMARY)
    (home / "memories" / "memory_summary.md").write_text("## User Profile\n\nShips fast.\n")
    (home / "memories" / "MEMORY.md").write_text("# Task Group index\n")
    (home / "memories" / "raw_memories.md").write_text("# Raw Memories\n")
    return home


class TestParsing:
    def test_frontmatter_reads_nested_type_and_keeps_the_body(self) -> None:
        meta, body = am.split_frontmatter(CLAUDE_FEEDBACK)
        assert meta["metadata"]["type"] == "feedback"
        assert body.startswith("Heavy suites")

    def test_text_without_frontmatter_is_all_body(self) -> None:
        assert am.split_frontmatter("just a note\n") == ({}, "just a note\n")

    def test_malformed_frontmatter_yields_no_metadata(self) -> None:
        meta, body = am.split_frontmatter("---\nname: [unclosed\n---\nbody\n")
        assert meta == {}
        assert body == "body"

    def test_slug_dashes_every_non_alphanumeric(self) -> None:
        assert am.claude_slug("/Users/me/dev/sibyl.ist") == "-Users-me-dev-sibyl-ist"

    def test_a_slug_two_projects_share_resolves_to_nothing(self, tmp_path: Path) -> None:
        config = tmp_path / ".claude.json"
        config.write_text(json.dumps({"projects": {"/a/b-c": {}, "/a/b/c": {}, "/x": {}}}))
        paths = am.claude_project_paths(config)
        assert paths[am.claude_slug("/a/b-c")] is None
        assert paths[am.claude_slug("/x")] == Path("/x")


class TestDiscovery:
    def test_claude_code_memories_are_typed_titled_and_tied_to_their_repo(
        self, tmp_path: Path
    ) -> None:
        home, config = _claude_home(tmp_path)
        found = am.discover_claude_code(home, config)
        assert [memory.file.name for memory in found.memories] == ["devbox.md"]
        memory = found.memories[0]
        assert memory.kind == "rule"
        assert memory.memory_type == "feedback"
        assert memory.title == "Run tests on the devbox"
        assert memory.repo == Path(REPO)
        assert memory.content.startswith("Run suites on the devbox, not the laptop\n\nHeavy")
        reasons = {skip.file.name: skip.reason for skip in found.skipped}
        assert reasons == {"blank.md": "empty", "linked.md": "symlink"}

    def test_an_unknown_slug_leaves_the_repo_unresolved(self, tmp_path: Path) -> None:
        home, config = _claude_home(tmp_path)
        config.write_text(json.dumps({"projects": {}}))
        found = am.discover_claude_code(home, config)
        assert found.memories[0].repo is None

    def test_codex_sessions_carry_their_cwd_and_the_profile_stays_personal(
        self, tmp_path: Path
    ) -> None:
        found = am.discover_codex(_codex_home(tmp_path))
        by_type = {memory.memory_type: memory for memory in found.memories}
        assert set(by_type) == {"profile", "session"}
        session = by_type["session"]
        assert session.kind == "session"
        assert session.title == "Fixed the flaky retry test"
        assert session.repo == Path(REPO)
        assert session.details == {
            "thread_id": "019e",
            "updated_at": "2026-10-19T22:58:16+00:00",
            "git_branch": "main",
        }
        assert not session.content.startswith("thread_id")
        assert by_type["profile"].personal
        assert by_type["profile"].repo is None

    def test_missing_agent_homes_find_nothing(self, tmp_path: Path) -> None:
        found = am.discover(
            am.AGENTS,
            claude_home=tmp_path / "no-claude",
            claude_config=tmp_path / "no.json",
            codex_home=tmp_path / "no-codex",
        )
        assert found.memories == []

    def test_source_ids_are_stable_and_name_the_project(self, tmp_path: Path) -> None:
        home, config = _claude_home(tmp_path)
        first = am.discover_claude_code(home, config).memories[0]
        again = am.discover_claude_code(home, config).memories[0]
        assert first.source_id("u", None) == again.source_id("u", None)
        assert first.source_id("u", None).endswith(":unlinked")
        assert first.source_id("u", "project_1").endswith(":project_1")
        assert first.source_id("u", None).startswith("agent-memory:")


THREAD = "0199fd2c-6f1e-7a53-9b1d-0123456789ab"
OLD_FILE = "2026-10-19T22-58-16-aB3d-fix_retry"
LATER_OLD_FILE = "2026-10-19T22-58-16-aB3d-fix_retry_again"
NEW_FILE = "2026-10-19T22-58-16-aB3d-retry_test_was_flaky"
PROFILE_ID = "agent-memory:c6c289e49e9c:codex:176d94022feeec7d:unlinked"


def _write_session(
    home: Path,
    folder: str,
    stem: str,
    *,
    thread: str = THREAD,
    updated: str = "2026-10-19T22:58:16+00:00",
    body: str = "# Fixed the flaky retry test\n\nOutcome: success",
) -> Path:
    file = home / folder / "rollout_summaries" / f"{stem}.md"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        f"thread_id: {thread}\nupdated_at: {updated}\n"
        f"rollout_path: /sessions/{thread}.jsonl\ncwd: {REPO}\n\n{body}\n"
    )
    return file


def _write_profile(home: Path, folder: str, text: str) -> Path:
    file = home / folder / "memory_summary.md"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    return file


class TestCodexFolders:
    """Codex keeps v1 memories in ``memories`` and v2 in ``memories_v2``."""

    @pytest.fixture
    def home(self, tmp_path: Path) -> Path:
        return tmp_path / ".codex"

    def _sessions(self, home: Path) -> list[am.AgentMemory]:
        return [m for m in am.discover_codex(home).memories if m.memory_type == "session"]

    def test_a_fresh_profile_is_found_in_the_new_folder(self, home: Path) -> None:
        _write_session(home, "memories_v2", NEW_FILE)
        _write_profile(home, "memories_v2", "v1\n\n## User Profile\nShips fast.\n")
        found = am.discover_codex(home)
        assert [memory.memory_type for memory in found.memories] == ["profile", "session"]
        assert found.memories[1].title == "Fixed the flaky retry test"
        assert found.memories[1].repo == Path(REPO)
        assert found.skipped == []

    def test_files_in_the_old_folder_keep_the_ids_they_were_imported_under(
        self, home: Path
    ) -> None:
        # Literal values: a computed expectation would move with the code, and
        # a changed ID would no longer match the memories already stored.
        _write_session(home, "memories", OLD_FILE)
        _write_session(home, "memories", LATER_OLD_FILE, thread="another-thread")
        _write_profile(home, "memories", "## User Profile\n")
        assert {m.source_id("user-1", None) for m in am.discover_codex(home).memories} == {
            "agent-memory:c6c289e49e9c:codex:b7bb70c5298fda6e:unlinked",
            "agent-memory:c6c289e49e9c:codex:4ca4b13de1b872b1:unlinked",
            PROFILE_ID,
        }

    def test_the_newest_of_several_summaries_in_one_folder_is_the_session(self, home: Path) -> None:
        _write_session(home, "memories", OLD_FILE, body="later", updated="2026-10-20T00:00:00Z")
        _write_session(home, "memories", LATER_OLD_FILE, body="earlier")
        assert [memory.content for memory in self._sessions(home)] == ["later"]

    @pytest.mark.parametrize(
        ("old_time", "text"),
        [
            pytest.param("2026-10-19T00:00:00+00:00", "new", id="the new folder is ahead"),
            pytest.param("2026-10-20T00:00:00+00:00", "new", id="a tie"),
            pytest.param("2026-10-21T00:00:00.5+00:00", "old", id="the old folder is ahead"),
            pytest.param("not a date", "new", id="an unreadable date"),
        ],
    )
    def test_a_session_in_both_folders_is_one_memory_with_the_newer_text(
        self, home: Path, old_time: str, text: str
    ) -> None:
        files = {
            "old": _write_session(home, "memories", OLD_FILE, body="old", updated=old_time),
            "new": _write_session(
                home, "memories_v2", NEW_FILE, body="new", updated="2026-10-20T00:00:00+00:00"
            ),
        }
        found = am.discover_codex(home)
        assert [(m.content, m.file) for m in found.memories] == [(text, files.pop(text))]
        assert [(s.file, s.reason) for s in found.skipped] == [
            (file, am.DUPLICATE_CODEX_COPY) for file in files.values()
        ]

    def test_different_sessions_in_the_two_folders_all_import(self, home: Path) -> None:
        _write_session(home, "memories", OLD_FILE, body="one")
        _write_session(home, "memories_v2", NEW_FILE, body="two", thread="another-thread")
        _write_session(home, "memories_v2", "2026-10-21T01-02-03-zZ9y", body="three", thread="")
        assert sorted(m.content for m in self._sessions(home)) == ["one", "three", "two"]

    def test_the_profile_is_the_new_folders_whenever_it_has_one(self, home: Path) -> None:
        _write_session(home, "memories", OLD_FILE, updated="2026-12-01T00:00:00+00:00")
        old = _write_profile(home, "memories", "old profile")
        new = _write_profile(home, "memories_v2", " \n")

        def profile() -> tuple[Path, str]:
            [memory] = [m for m in am.discover_codex(home).memories if m.personal]
            return memory.file, memory.source_id("user-1", None)

        assert profile() == (old, PROFILE_ID)
        new.write_text("new profile")
        assert profile() == (new, PROFILE_ID)
        assert (old, am.DUPLICATE_CODEX_COPY) in [
            (skip.file, skip.reason) for skip in am.discover_codex(home).skipped
        ]

    def test_a_summary_without_a_heading_is_titled_by_its_slug(self, home: Path) -> None:
        _write_session(home, "memories_v2", NEW_FILE, body="The user asked for a fix.")
        assert self._sessions(home)[0].title == "Retry test was flaky"


OWNER = "user-1"


def _memory(
    *,
    repo: str | None = REPO,
    memory_type: str = "project",
    content: str = "body",
    title: str = "Note",
) -> am.AgentMemory:
    return am.AgentMemory(
        agent=am.CLAUDE_CODE,
        file=Path(f"/home/me/.claude/projects/x/memory/{title}.md"),
        relative=f"projects/x/memory/{title}.md",
        repo=Path(repo) if repo else None,
        memory_type=memory_type,
        kind=am.CLAUDE_KINDS.get(memory_type, "note"),
        title=title,
        content=content,
    )


@dataclass
class Row:
    """One raw memory as the server stores it."""

    id: str
    source_id: str
    text: str
    user: str = OWNER
    scope: str = "private"
    project: str | None = None
    state: str = "active"
    flags: tuple[str, ...] = ()
    superseded_by: str | None = None
    revision: int = 1
    # Lost project access, or an API key limited to other memory spaces.
    readable: bool = True
    origin: dict[str, Any] = field(default_factory=dict)

    @property
    def recallable(self) -> bool:
        return self.state == "active" and not self.flags


TIMED_OUT = SibylClientError("Request timed out after 30s")
DROPPED = SibylClientError("Connection interrupted", error_code="response_unconfirmed")
SIGNED_OUT = SibylClientError("Not authenticated", status_code=401)
NOT_RENEWED = SibylClientError(
    "Login could not be renewed", status_code=503, error_code="token_refresh_failed"
)


class FakeServer:
    """Raw memories as the API stores and lists them, with its correction rules.

    Stateful, so a test reads back what persisted rather than which calls were
    made. The listing withholds what the real one withholds, a refused
    correction answers 200 with ``applied`` false, every correction bumps the
    revision it expects, and creates are keyed the way the idempotency layer
    keys them: the same key replays its receipt for the same body, whatever
    happened to the memory since, and conflicts for another body.
    """

    def __init__(self) -> None:
        self.user = OWNER
        self.organization = "org-1"
        self.rows: dict[str, Row] = {}
        self.projects = ["project_1", "project_2", "project_3"]
        self.receipts: dict[tuple[str, str], tuple[str, str]] = {}
        self.refuse: set[str] = set()
        self.partial: set[str] = set()
        # Keys a reservation holds without a record, or another import holds now.
        self.burned: set[str] = set()
        self.in_progress: set[str] = set()
        # What the server raises instead of answering a write, by title or raw
        # memory ID, and whether the write lands first.
        self.failing: dict[str, SibylClientError] = {}
        self.lands = False
        self.writes: list[str] = []
        # Changes this machine could not send earlier, each a function to call.
        self.waiting: list[Callable[[], object]] = []

    def add(self, source_id: str, text: str = "body", **values: Any) -> Row:
        project = source_id.rsplit(":", 1)[-1]
        values.setdefault("project", None if project == "unlinked" else project)
        row = Row(f"raw-{len(self.rows) + 1}", source_id, text, **values)
        self.rows[row.id] = row
        return row

    def at(self, source_id: str) -> Row:
        [row] = [row for row in self.rows.values() if row.source_id == source_id]
        return row

    def active(self) -> list[Row]:
        return [row for row in self.rows.values() if row.state == "active"]

    def snapshot(self) -> dict[str, Row]:
        return {key: replace(row) for key, row in self.rows.items()}

    def _describe(self, row: Row) -> dict[str, Any]:
        withheld = row.state == "deleted" or "redacted" in row.flags or not row.readable
        replacement = self.rows.get(row.superseded_by or "")
        return {
            "id": row.id,
            "source_id": row.source_id,
            "revision": row.revision,
            "memory_scope": row.scope,
            "scope_key": row.project if row.scope == "project" else None,
            "project_id": row.project,
            "retired": row.flags[0] if row.flags else row.state if row.state != "active" else None,
            "content_hash": None if withheld else _sha256(row.text.strip()),
            "superseded_by": (
                replacement.id if replacement and replacement.user == self.user else None
            ),
            "agent_memory": {
                "agent": row.origin.get("agent"),
                "file": None if withheld else row.origin.get("file"),
                "thread_id": row.origin.get("thread_id"),
            },
        }

    def client(self) -> MagicMock:
        client = MagicMock()
        user = self.user

        async def list_agent_memories() -> dict[str, Any]:
            await asyncio.sleep(0)
            copies = [self._describe(row) for row in self.rows.values() if row.user == user]
            return {
                "user_id": user,
                "organization_id": self.organization,
                "copies": copies,
            }

        async def remember_raw_memory(**kwargs: Any) -> dict[str, Any]:
            await asyncio.sleep(0)
            self.writes.append("remember")
            key = kwargs.pop("_idempotency_key")
            failure = self.failing.get(kwargs["title"])
            if failure and not self.lands:
                raise failure
            if key in self.in_progress:
                raise SibylClientError(
                    "still in progress", status_code=409, error_code="idempotency_in_progress"
                )
            if key in self.burned:
                raise SibylClientError(
                    "write may have landed",
                    status_code=409,
                    error_code="idempotency_reconciliation_required",
                )
            body = json.dumps(kwargs, sort_keys=True)
            earlier = self.receipts.get((user, key))
            if earlier and earlier[0] != body:
                raise SibylClientError(
                    "Idempotency-Key was already used for a different request", status_code=409
                )
            if earlier is None:
                row = self.add(
                    kwargs["source_id"],
                    kwargs["raw_content"],
                    user=user,
                    scope=kwargs["memory_scope"],
                    project=kwargs["metadata"].get("project_id"),
                    origin=kwargs["metadata"]["agent_memory"],
                )
                self.receipts[user, key] = (body, row.id)
            if failure:
                raise failure
            return {
                "id": self.receipts[user, key][1],
                "mutation_receipt": {"applied": True, "replayed": earlier is not None},
            }

        async def correct_memory(source_id: str, **kwargs: Any) -> dict[str, Any]:
            await asyncio.sleep(0)
            self.writes.append(kwargs["action"])
            row = self.rows.get(source_id) or self.at(source_id)
            failure = self.failing.get(row.id)
            if failure and not self.lands:
                raise failure
            if kwargs["action"] in self.refuse:
                return {"applied": False, "reason": "refused"}
            if reason := self._refusal(row, **kwargs):
                return {"applied": False, "reason": reason}
            # The server checks first and saves later. Only the revision guards
            # what another request does in between.
            await asyncio.sleep(0)
            if kwargs.get("expected_revision") not in (None, row.revision):
                raise SibylClientError(
                    "revision conflict", status_code=409, error_code="revision_conflict"
                )
            self.correct(row, **kwargs)
            if failure:
                raise failure
            return {
                "applied": True,
                "mutation_receipt": {"revision": row.revision},
                "recall_impact": {"propagation_complete": kwargs["action"] not in self.partial},
            }

        async def explore(**_: Any) -> dict[str, Any]:
            # Any request but the listing first sends the writes that wait here.
            while self.waiting:
                self.waiting.pop(0)()
            return {"entities": [{"id": project} for project in self.projects]}

        client.list_agent_memories = AsyncMock(side_effect=list_agent_memories)
        client.remember_raw_memory = AsyncMock(side_effect=remember_raw_memory)
        client.correct_memory = AsyncMock(side_effect=correct_memory)
        client.explore = AsyncMock(side_effect=explore)
        return client

    def _refusal(self, row: Row, action: str, **kwargs: Any) -> str:
        """Why the server would not apply a correction, or nothing."""
        if action == "supersede":
            target = self.rows[kwargs["replacement_source_id"]]
            if target.id == row.id or not target.recallable:
                return "replacement_source_not_recallable"
        if action == "revise" and kwargs["revised_content"] == row.text:
            return "unchanged_revised_content"
        return ""

    def correct(self, row: Row, action: str, **kwargs: Any) -> None:
        if action == "supersede":
            row.state, row.superseded_by = "superseded", kwargs["replacement_source_id"]
        elif action == "revise":
            row.text = kwargs["revised_content"]
        elif action == "restore":
            row.state, row.flags, row.superseded_by = "active", (), None
        elif action in {"hidden", "sensitive", "redacted"}:
            row.flags = (*row.flags, action)
        else:
            row.state = action
        row.revision += 1


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _payload(output: str) -> dict[str, Any]:
    # The CLI prints its command banner before the JSON document.
    return json.loads(output[output.index("{") :])


class _FakeClientContext:
    def __init__(self, client: MagicMock) -> None:
        self._client = client

    async def __aenter__(self) -> MagicMock:
        return self._client

    async def __aexit__(self, *exc: object) -> None:
        return None


class Machine:
    """One person's memory files and links, imported through the real command."""

    def __init__(self, home: Path) -> None:
        self.server = FakeServer()
        self.claude = home / ".claude"
        self.claude_config = home / ".claude.json"
        self.codex = home / ".codex"
        self.links: dict[str, str] = {}
        self.pins: dict[str, str] = {}
        self.share = False
        self.client = self.server.client()

    def note(self, text: str = "body", *, name: str = "note", memory_type: str = "project") -> Path:
        folder = self.claude / "projects" / am.claude_slug(REPO) / "memory"
        folder.mkdir(parents=True, exist_ok=True)
        self.claude_config.write_text(json.dumps({"projects": {REPO: {}}}))
        file = folder / f"{name}.md"
        file.write_text(f"---\nname: {name}\nmetadata:\n  type: {memory_type}\n---\n\n{text}\n")
        return file

    def session(self, folder: str, stem: str, body: str = "body", **kwargs: Any) -> Path:
        return _write_session(self.codex, folder, stem, body=body, **kwargs)

    @contextmanager
    def connected(self) -> Iterator[None]:
        """Point the command at this machine's links and a fresh connection."""
        self.client = self.server.client()
        with (
            patch("sibyl_cli.ingest.get_client", return_value=_FakeClientContext(self.client)),
            patch("sibyl_cli.ingest.resolve_client_context_name", return_value="team"),
            patch.object(config_store, "get_path_mappings", return_value=self.links),
            patch.object(config_store, "get_path_context_mappings", return_value=self.pins),
        ):
            yield

    def invoke(self, *args: str, answer: str | None = None) -> Any:
        """Run the command, at a terminal when there is a question to answer."""
        homes = ["--claude-dir", str(self.claude), "--codex-dir", str(self.codex)]
        share = ["--share"] if self.share else []
        terminal = SimpleNamespace(isatty=lambda: answer is not None)
        with (
            self.connected(),
            patch("sibyl_cli.ingest.sys", SimpleNamespace(stdin=terminal, stdout=terminal)),
        ):
            return CliRunner().invoke(
                app, ["ingest", "memories", *homes, *share, *args], input=answer
            )

    def run(self, *args: str) -> dict[str, int]:
        """Import everything, and return the outcomes that happened."""
        result = self.invoke("--yes", "--json", *args)
        assert result.exception is None or isinstance(result.exception, SystemExit), result.output
        outcomes = _payload(result.output)["outcomes"]
        return {outcome: count for outcome, count in outcomes.items() if count}


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    with patch.object(config_store, "config_dir", return_value=tmp_path / ".sibyl"):
        config_store.create_context("team", "https://sibyl.example.com")
        account = f"{OWNER} in org-1"
        assert config_store.set_agent_memory_sync("team", "https://sibyl.example.com", account)
        yield Machine(tmp_path)


def _syncs() -> bool:
    context = config_store.get_context("team")
    assert context is not None
    return context.syncs_agent_memories


RETIREMENTS = [
    "deleted",
    "archived",
    "contested",
    "superseded",
    "hidden",
    "sensitive",
    "redacted",
]


def _retire(server: FakeServer, row: Row, how: str) -> None:
    """Take a copy out of recall the way a person would."""
    if how == "superseded":
        note = server.add("cli:manual", "a better note")
        server.correct(row, "supersede", replacement_source_id=note.id)
    else:
        server.correct(row, how)


def _stored(server: FakeServer) -> am.Stored:
    return asyncio.run(am.read_stored(server.client()))


def _plan(
    memories: list[am.AgentMemory], *, stored: am.Stored | None = None, **kwargs: Any
) -> am.ImportPlan:
    defaults: dict[str, Any] = {
        "target_context": "team",
        "known_projects": {"project_1"},
        "share": False,
        "project_for_path": lambda path: "project_1",
        "context_for_path": lambda path: None,
    }
    defaults.update(kwargs)
    return am.build_plan(memories, stored=stored or am.Stored(OWNER), **defaults)


class TestPlan:
    def test_a_linked_repo_attaches_its_project_privately(self) -> None:
        item = _plan([_memory()]).imports[0]
        assert item.project_id == "project_1"
        assert item.scope == "private"
        assert item.source_id == _memory().source_id(OWNER, "project_1")
        assert item.outcome == "created"

    def test_share_makes_only_project_memories_visible(self) -> None:
        plan = _plan([_memory(), _memory(repo=None, title="Loose")], share=True)
        scopes = {item.memory.title: item.scope for item in plan.imports}
        assert scopes == {"Note": "project", "Loose": "private"}

    def test_a_repo_pinned_to_another_context_is_left_for_that_server(self) -> None:
        plan = _plan([_memory()], context_for_path=lambda path: "personal")
        assert plan.imports == []
        assert plan.elsewhere == {"personal": 1}

    def test_a_personal_memory_still_follows_its_repository_pin(self) -> None:
        # Private on another server is still a copy there.
        plan = _plan([_memory(memory_type="user")], context_for_path=lambda path: "personal")
        assert plan.imports == []
        assert plan.elsewhere == {"personal": 1}

    def test_a_repo_pinned_to_the_target_context_imports(self) -> None:
        plan = _plan([_memory()], context_for_path=lambda path: "team")
        assert len(plan.imports) == 1

    def test_a_project_the_server_does_not_know_attaches_nothing(self) -> None:
        assert _plan([_memory()], known_projects=set()).imports[0].project_id is None

    def test_personal_memories_never_attach_or_share(self) -> None:
        item = _plan([_memory(memory_type="user")], share=True).imports[0]
        assert item.project_id is None
        assert item.scope == "private"

    def test_the_same_file_twice_plans_one_import(self) -> None:
        assert len(_plan([_memory(), _memory()]).imports) == 1

    def test_two_people_never_share_a_source_id(self) -> None:
        # Every Codex profile sits at the same relative path.
        memory = _memory(repo=None)
        assert memory.source_id("alice", None) != memory.source_id("bob", None)

    def test_asking_for_an_agent_twice_discovers_it_once(self, tmp_path: Path) -> None:
        found = am.discover(
            [am.CODEX, am.CODEX],
            claude_home=tmp_path / "none",
            claude_config=tmp_path / "none.json",
            codex_home=_codex_home(tmp_path),
        )
        assert len(found.memories) == 2


class TestOneCopyPerFile:
    """Whatever the server holds for a file, a run leaves one current copy of it."""

    def test_a_new_memory_is_stored_raw_with_its_source_and_kind(self, machine: Machine) -> None:
        machine.note("Use the devbox.", memory_type="feedback")
        machine.links[REPO] = "project_1"
        assert machine.run() == {"created": 1}
        kwargs = machine.client.remember_raw_memory.await_args.kwargs
        assert kwargs["raw_content"] == "Use the devbox."
        assert kwargs["memory_scope"] == "private"
        assert kwargs["scope_key"] is None
        assert kwargs["capture_surface"] == am.CAPTURE_SURFACE
        metadata = kwargs["metadata"]
        assert metadata["remember_kind"] == "rule"
        assert metadata["project_id"] == "project_1"
        assert metadata["capture_mode"] == "import"
        assert metadata["agent_memory"]["type"] == "feedback"

    def test_a_shared_memory_is_scoped_to_its_project(self, machine: Machine) -> None:
        machine.note()
        machine.links[REPO] = "project_1"
        machine.share = True
        assert machine.run() == {"created": 1}
        kwargs = machine.client.remember_raw_memory.await_args.kwargs
        assert (kwargs["memory_scope"], kwargs["scope_key"]) == ("project", "project_1")

    def test_a_changed_memory_is_revised_in_place(self, machine: Machine) -> None:
        machine.note("old")
        assert machine.run() == {"created": 1}
        machine.note("new")
        assert machine.run() == {"updated": 1}
        [row] = machine.server.rows.values()
        assert (row.text, row.revision) == ("new", 2)

    def test_linking_a_repository_attaches_its_memory(self, machine: Machine) -> None:
        machine.note()
        machine.run()
        [unattached] = machine.server.active()
        machine.links[REPO] = "project_1"
        assert machine.run() == {"relinked": 1}
        [attached] = machine.server.active()
        assert attached.project == "project_1"
        assert unattached.superseded_by == attached.id

    def test_a_repository_that_moves_to_another_project_keeps_one_copy(
        self, machine: Machine
    ) -> None:
        machine.note()
        for project in ("project_1", "project_2", "project_3"):
            machine.links[REPO] = project
            machine.run()
            assert [row.project for row in machine.server.active()] == [project]

    def test_moving_back_brings_back_the_copy_the_move_replaced(self, machine: Machine) -> None:
        machine.note("first")
        machine.links[REPO] = "project_1"
        machine.run()
        machine.links[REPO] = "project_2"
        machine.run()
        machine.note("edited since")
        machine.links[REPO] = "project_1"
        assert machine.run() == {"relinked": 1}
        [row] = machine.server.active()
        assert (row.project, row.text) == ("project_1", "edited since")
        assert len(machine.server.rows) == 2

    def test_unlinking_a_repository_detaches_its_memory(self, machine: Machine) -> None:
        machine.note()
        for links in ({}, {REPO: "project_1"}, {}):
            machine.links = links
            machine.run()
        assert [row.project for row in machine.server.active()] == [None]
        assert len(machine.server.rows) == 2

    def test_a_memory_that_stops_being_personal_attaches(self, machine: Machine) -> None:
        machine.links[REPO] = "project_1"
        machine.note(memory_type="user")
        machine.run()
        assert [row.project for row in machine.server.active()] == [None]
        machine.note(memory_type="project")
        assert machine.run("--sync") == {"relinked": 1}
        assert [row.project for row in machine.server.active()] == ["project_1"]

    @pytest.mark.parametrize("linked", [False, True], ids=["in place", "after linking"])
    @pytest.mark.parametrize("how", RETIREMENTS)
    def test_a_copy_someone_took_out_of_recall_is_left_as_it_is(
        self, machine: Machine, how: str, linked: bool
    ) -> None:
        machine.note("old")
        machine.run()
        [row] = machine.server.rows.values()
        _retire(machine.server, row, how)
        before = machine.server.snapshot()
        machine.note("new")
        if linked:
            machine.links[REPO] = "project_1"
        [item] = _import_directly(machine).outcomes()
        assert (item.outcome, item.detail) == ("kept", f"{how} in Sibyl; left as it is")
        assert machine.server.rows == before

    @pytest.mark.parametrize("how", RETIREMENTS)
    def test_a_retired_copy_beside_a_current_one_stops_the_import_too(
        self, machine: Machine, how: str
    ) -> None:
        machine.note("old")
        machine.run()
        [unattached] = machine.server.active()
        machine.links[REPO] = "project_1"
        machine.run()
        machine.server.correct(unattached, "restore")
        _retire(machine.server, unattached, how)
        before = machine.server.snapshot()
        machine.note("new")
        assert machine.run() == {"kept": 1}
        assert machine.server.rows == before

    @pytest.mark.parametrize("how", ["deleted", "contested"])
    def test_an_earlier_copy_that_is_restored_later_is_replaced_then(
        self, machine: Machine, how: str
    ) -> None:
        machine.note()
        machine.run()
        [unattached] = machine.server.active()
        machine.links[REPO] = "project_1"
        # The import stops between storing the attached copy and replacing this one.
        machine.server.failing[unattached.id] = TIMED_OUT
        assert machine.run() == {"failed": 1}
        machine.server.failing.clear()
        machine.server.correct(unattached, how)
        assert machine.run("--sync") == {"kept": 1}
        machine.server.correct(unattached, "restore")
        assert machine.run("--sync") == {"relinked": 1}
        assert [row.project for row in machine.server.active()] == ["project_1"]

    def test_a_private_run_never_changes_a_shared_copy(self, machine: Machine) -> None:
        machine.note("old")
        machine.links[REPO] = "project_1"
        machine.share = True
        machine.run()
        before = machine.server.snapshot()
        machine.share = False
        machine.note("something private")
        assert machine.run() == {"kept": 1}
        machine.links[REPO] = "project_2"
        assert machine.run() == {"kept": 1}
        assert machine.server.rows == before

    def test_sharing_attaches_a_private_copy_that_had_no_project(self, machine: Machine) -> None:
        machine.note()
        machine.run()
        machine.links[REPO] = "project_1"
        machine.share = True
        assert machine.run() == {"relinked": 1}
        [row] = machine.server.active()
        assert (row.scope, row.project) == ("project", "project_1")

    def test_sharing_keeps_a_copy_already_in_the_project_private(self, machine: Machine) -> None:
        machine.note("old")
        machine.links[REPO] = "project_1"
        machine.run()
        machine.share = True
        assert machine.run() == {"unchanged": 1}
        machine.note("new")
        assert machine.run() == {"updated": 1}
        [row] = machine.server.rows.values()
        assert (row.scope, row.text) == ("private", "new")

    @pytest.mark.parametrize("share", [True, False], ids=["shared runs", "private runs"])
    def test_moving_back_under_share_leaves_one_private_copy_every_run_can_update(
        self, machine: Machine, share: bool
    ) -> None:
        machine.note("old")
        machine.links[REPO] = "project_1"
        machine.run()
        machine.share = True
        machine.links[REPO] = "project_2"
        assert machine.run() == {"relinked": 1}
        [moved] = machine.server.active()
        assert (moved.scope, moved.project) == ("project", "project_2")
        machine.links[REPO] = "project_1"
        assert machine.run() == {"relinked": 1}
        [back] = machine.server.active()
        assert (back.scope, back.project) == ("private", "project_1")
        machine.share = share
        machine.note("new")
        assert machine.run() == {"updated": 1}
        assert machine.server.active() == [back]

    def test_a_private_run_never_brings_back_a_shared_copy(self, machine: Machine) -> None:
        machine.note()
        machine.links[REPO] = "project_1"
        machine.share = True
        machine.run()
        [shared] = machine.server.rows.values()
        private = machine.server.add(_source_id(machine, "project_2"), origin=shared.origin)
        machine.server.correct(shared, "supersede", replacement_source_id=private.id)
        machine.share = False
        before = machine.server.snapshot()
        assert machine.run() == {"kept": 1}
        assert machine.server.rows == before

    def test_a_copy_this_credential_cannot_read_is_left_as_it_is(self, machine: Machine) -> None:
        machine.note("old")
        machine.run()
        [row] = machine.server.rows.values()
        row.readable = False
        machine.note("new")
        assert machine.run() == {"kept": 1}
        assert row.text == "old"

    def test_losing_access_to_a_project_it_left_does_not_stop_a_file(
        self, machine: Machine
    ) -> None:
        machine.note("old")
        for project in ("project_1", "project_2"):
            machine.links[REPO] = project
            machine.run()
        machine.server.at(_source_id(machine, "project_1")).readable = False
        machine.note("new")
        assert machine.run() == {"updated": 1}

    def test_a_copy_migrated_from_another_server_is_recognized(self, machine: Machine) -> None:
        # It arrives under the source ID the other server's user ID made, and
        # attached to this server's project.
        machine.note()
        machine.run()
        [elsewhere] = machine.server.rows.values()
        machine.server = FakeServer()
        source_id = elsewhere.source_id.replace(elsewhere.source_id.split(":")[1], "0123456789ab")
        migrated = machine.server.add(
            source_id, "old", scope="project", project="project_1", origin=elsewhere.origin
        )
        machine.links[REPO] = "project_1"
        assert machine.run() == {"kept": 1}
        machine.share = True
        assert machine.run() == {"updated": 1}
        assert machine.server.active() == [migrated]

    def test_another_person_or_organization_starts_from_nothing(self, machine: Machine) -> None:
        machine.note()
        machine.run()
        machine.server.user = "user-2"
        assert machine.run() == {"created": 1}
        assert [row.user for row in machine.server.active()] == [OWNER, "user-2"]
        machine.server = FakeServer()
        assert machine.run() == {"created": 1}


def _source_id(machine: Machine, project: str | None) -> str:
    """The ID this machine's one note has when attached to ``project``."""
    [memory] = am.discover_claude_code(machine.claude, machine.claude_config).memories
    return memory.source_id(machine.server.user, project)


class TestCodexCopies:
    """A session is one memory, whichever folder or file name it came from."""

    def test_sessions_stored_from_the_old_folder_are_revised_from_the_new_one(
        self, machine: Machine
    ) -> None:
        old = [
            machine.session("memories", f"{OLD_FILE}-{n}", f"old {n}", thread=f"thread-{n}")
            for n in range(18)
        ]
        assert machine.run() == {"created": 18}
        stored = {row.id: row.source_id for row in machine.server.rows.values()}
        # The person switched before any import saw a session in both folders.
        for n, file in enumerate(old):
            file.unlink()
            machine.session("memories_v2", f"{NEW_FILE}-{n}", f"new {n}", thread=f"thread-{n}")
        assert machine.run() == {"updated": 18}
        assert {row.id: row.source_id for row in machine.server.active()} == stored
        assert sorted(row.text for row in machine.server.active()) == sorted(
            f"new {n}" for n in range(18)
        )

    def test_a_session_survives_its_file_moving_between_folders(self, machine: Machine) -> None:
        old = machine.session("memories", OLD_FILE, "one")
        machine.run("--sync")
        new = machine.session("memories_v2", NEW_FILE, "two")
        assert machine.run("--sync") == {"updated": 1}
        old.unlink()
        assert machine.run("--sync") == {"unchanged": 1}
        machine.session("memories", OLD_FILE, "one")
        assert machine.run("--sync") == {"unchanged": 1}
        machine.session("memories", OLD_FILE, "one").unlink()
        machine.session("memories_v2", NEW_FILE, "three")
        assert machine.run("--sync") == {"updated": 1}
        new.unlink()
        later = "2026-10-30T00:00:00+00:00"
        machine.session("memories_v2", "2026-10-19T22-58-16-aB3d-renamed", "four", updated=later)
        assert machine.run("--sync") == {"updated": 1}
        assert [row.text for row in machine.server.rows.values()] == ["four"]

    @pytest.mark.parametrize("seen_together", [True, False])
    @pytest.mark.parametrize("how", RETIREMENTS)
    def test_a_retired_session_stays_retired_in_the_new_folder(
        self, machine: Machine, how: str, seen_together: bool
    ) -> None:
        old = machine.session("memories", OLD_FILE)
        machine.run()
        [row] = machine.server.rows.values()
        _retire(machine.server, row, how)
        before = machine.server.snapshot()
        machine.session("memories_v2", NEW_FILE)
        if seen_together:
            assert machine.run() == {"kept": 1}
        old.unlink()
        assert machine.run() == {"kept": 1}
        assert machine.server.rows == before

    def test_a_shared_session_is_not_replaced_by_a_private_one(self, machine: Machine) -> None:
        machine.links[REPO] = "project_1"
        machine.share = True
        machine.session("memories_v2", NEW_FILE)
        machine.run()
        before = machine.server.snapshot()
        machine.session("memories", OLD_FILE)
        machine.share = False
        assert machine.run() == {"kept": 1}
        assert machine.server.rows == before

    def test_summaries_that_were_stored_separately_become_one(self, machine: Machine) -> None:
        # Earlier versions stored each of a thread's summaries on its own.
        for number, stem in enumerate((OLD_FILE, LATER_OLD_FILE)):
            memory = replace(
                _memory(), agent=am.CODEX, relative=f"memories/rollout_summaries/{stem}.md"
            )
            machine.server.add(
                memory.source_id(OWNER, None),
                f"summary {number}",
                origin={"agent": "codex", "thread_id": THREAD},
            )
        machine.session("memories", OLD_FILE, "summary 0")
        machine.session(
            "memories", LATER_OLD_FILE, "summary 1", updated="2026-10-20T00:00:00+00:00"
        )
        machine.session("memories_v2", NEW_FILE, "newest", updated="2026-10-21T00:00:00+00:00")
        assert machine.run() == {"relinked": 1}
        assert [row.text for row in machine.server.active()] == ["newest"]
        assert len(machine.server.rows) == 2

    @staticmethod
    def _stored_twice(machine: Machine) -> None:
        """One session under two file names, as earlier versions stored it."""
        for name in ("one", "two"):
            machine.session("memories", f"2026-01-01T00-00-00-aaaa-{name}", thread=f"thread-{name}")
        machine.run()
        for row in machine.server.rows.values():
            row.origin["thread_id"] = "thread-a"
        shutil.rmtree(machine.codex)

    def test_sharing_reconciles_summaries_that_were_stored_privately(
        self, machine: Machine
    ) -> None:
        machine.links["/work/acme"] = "project_1"
        self._stored_twice(machine)
        machine.session("memories", "2026-01-01T00-00-00-aaaa-one", thread="thread-a")
        machine.share = True
        assert machine.run() == {"relinked": 1}
        assert [row.scope for row in machine.server.active()] == ["private"]

    def test_sharing_never_puts_a_shared_copy_back_over_a_private_one(
        self, machine: Machine
    ) -> None:
        machine.links["/work/acme"] = "project_1"
        self._stored_twice(machine)
        shared, private = machine.server.rows.values()
        shared.scope = "project"
        machine.server.correct(shared, "supersede", replacement_source_id=private.id)
        machine.session("memories", "2026-01-01T00-00-00-aaaa-one", "new", thread="thread-a")
        machine.share = True
        assert machine.run() == {"updated": 1}
        assert machine.server.active() == [private]

    def test_two_imports_that_find_different_files_keep_the_same_copy(
        self, machine: Machine, tmp_path: Path
    ) -> None:
        self._stored_twice(machine)
        other = Machine(tmp_path / "other")
        other.server = machine.server
        machine.session("memories", "2026-01-01T00-00-00-aaaa-one", thread="thread-a")
        other.session("memories", "2026-01-01T00-00-00-aaaa-two", thread="thread-a")

        async def both() -> None:
            client = machine.server.client()
            jobs = [
                await am.plan_memory_import(
                    client,
                    agents=[am.CODEX],
                    claude_home=each.claude,
                    claude_config=each.claude_config,
                    codex_home=each.codex,
                    target_context="team",
                    share=False,
                )
                for each in (machine, other)
            ]
            await asyncio.gather(*(am.apply_memory_import(client, job) for job in jobs))

        with machine.connected():
            asyncio.run(both())
        assert len(machine.server.active()) == 1

    def test_a_session_whose_repository_moves_keeps_one_copy(self, machine: Machine) -> None:
        machine.session("memories_v2", NEW_FILE)
        for project in ("project_1", "project_2"):
            machine.links[REPO] = project
            machine.run()
        assert [row.project for row in machine.server.active()] == ["project_2"]

    def test_the_profile_keeps_its_memory_when_the_new_folder_has_one(
        self, machine: Machine
    ) -> None:
        _write_profile(machine.codex, "memories", "old profile")
        machine.run()
        new = _write_profile(machine.codex, "memories_v2", "new profile")
        assert machine.run() == {"updated": 1}
        new.unlink()
        assert machine.run() == {"updated": 1}
        [row] = machine.server.rows.values()
        assert (row.source_id, row.text) == (PROFILE_ID, "old profile")


class TestWrites:
    """Two writers, or a write whose reply never came, still leave one record."""

    @staticmethod
    def _import(server: FakeServer, *contents: str) -> list[am.PlannedImport]:
        """Plan each version of one file, then send them all at once."""
        plans = [
            _plan([_memory(content=content)], stored=_stored(server), known_projects=set())
            for content in contents
        ]

        async def race() -> list[list[am.PlannedImport]]:
            return await asyncio.gather(
                *(am.run_imports(server.client(), plan.imports) for plan in plans)
            )

        return [item for items in asyncio.run(race()) for item in items]

    @staticmethod
    def _keys(content: str = "body") -> Iterator[str]:
        return am._capture_keys(_plan([_memory(content=content)], known_projects=set()).imports[0])

    def test_racing_imports_of_one_file_land_one_record(self) -> None:
        server = FakeServer()
        assert [item.outcome for item in self._import(server, "body", "body")] == ["created"] * 2
        assert len(server.rows) == 1

    @pytest.mark.parametrize("burned", [False, True])
    def test_racing_imports_of_two_versions_land_one_record(self, burned: bool) -> None:
        server = FakeServer()
        if burned:
            server.burned.add(next(self._keys()))
        items = self._import(server, "old", "new")
        assert sorted(item.outcome for item in items) == ["created", "failed"]
        assert ["run the import again" in item.detail for item in items].count(True) == 1
        assert len(server.rows) == 1
        assert list(self._keys("old")) == list(self._keys("new"))

    def test_two_revisions_of_one_copy_do_not_overwrite_each_other(self) -> None:
        server = FakeServer()
        self._import(server, "body")
        items = self._import(server, "mine", "theirs")
        assert sorted(item.outcome for item in items) == ["failed", "updated"]
        assert [row.revision for row in server.rows.values()] == [2]

    @pytest.mark.parametrize("how", RETIREMENTS)
    @pytest.mark.parametrize("back", [False, True], ids=["new project", "moving back"])
    def test_a_memory_retired_while_the_question_was_open_stays_retired(
        self, machine: Machine, how: str, back: bool
    ) -> None:
        machine.note()
        machine.run()
        if back:
            machine.links[REPO] = "project_1"
            machine.run()
            del machine.links[REPO]
        else:
            machine.links[REPO] = "project_1"
        [current] = machine.server.active()

        def retire_then_agree(*_: Any, **__: Any) -> bool:
            _retire(machine.server, current, how)
            return True

        with patch("sibyl_cli.ingest.typer.confirm", side_effect=retire_then_agree):
            result = machine.invoke(answer="")
        assert result.exit_code == 1
        assert "changed in Sibyl since; run the import again" in " ".join(result.output.split())
        assert [row for row in machine.server.rows.values() if row.recallable and row.origin] == []
        assert machine.run() == {"kept": 1}

    @pytest.mark.parametrize("how", RETIREMENTS)
    def test_a_first_import_brings_nothing_back_that_was_retired_meanwhile(
        self, machine: Machine, how: str
    ) -> None:
        machine.session("memories", OLD_FILE)

        def import_elsewhere_and_retire(*_: Any, **__: Any) -> bool:
            # The same session, imported under the name Codex gave it later.
            origin = {"agent": "codex", "file": NEW_FILE, "thread_id": THREAD}
            source_id = f"agent-memory:{OWNER}:codex:{NEW_FILE}:unlinked"
            _retire(machine.server, machine.server.add(source_id, origin=origin), how)
            return True

        with patch("sibyl_cli.ingest.typer.confirm", side_effect=import_elsewhere_and_retire):
            result = machine.invoke(answer="")
        assert result.exit_code == 1
        assert "changed in Sibyl since; run the import again" in " ".join(result.output.split())
        assert [row for row in machine.server.rows.values() if row.recallable and row.origin] == []

    def test_changes_waiting_on_this_machine_land_before_the_import_plans(
        self, machine: Machine
    ) -> None:
        machine.note()
        machine.run()
        [row] = machine.server.rows.values()
        machine.links[REPO] = "project_1"
        machine.server.waiting.append(lambda: _retire(machine.server, row, "hidden"))
        assert machine.run() == {"kept": 1}
        assert len(machine.server.rows) == 1

    def test_a_create_whose_reply_was_lost_is_not_repeated(self, machine: Machine) -> None:
        machine.note()
        machine.server.failing["Note"] = TIMED_OUT
        machine.server.lands = True
        assert machine.run() == {"failed": 1}
        machine.server.failing.clear()
        assert machine.run() == {"unchanged": 1}
        assert len(machine.server.rows) == 1

    def test_an_edit_whose_reply_was_lost_can_be_taken_back(self, machine: Machine) -> None:
        machine.note("first")
        machine.run()
        [row] = machine.server.rows.values()
        machine.server.failing[row.id] = TIMED_OUT
        machine.server.lands = True
        machine.note("second")
        assert machine.run("--sync") == {"failed": 1}
        machine.server.failing.clear()
        machine.note("first")
        assert machine.run("--sync") == {"updated": 1}
        assert row.text == "first"

    def test_a_reservation_whose_write_landed_counts_as_created(self) -> None:
        server = FakeServer()
        plan = _plan([_memory()], stored=_stored(server), known_projects=set())
        server.burned.add(next(self._keys()))
        client = server.client()
        answer = client.remember_raw_memory.side_effect

        async def store_and_stop(**kwargs: Any) -> dict[str, Any]:
            # The server stored it and stopped before it could save the receipt.
            server.add(kwargs["source_id"])
            return await answer(**kwargs)

        client.remember_raw_memory.side_effect = store_and_stop
        [item] = asyncio.run(am.run_imports(client, plan.imports))
        assert item.outcome == "created"
        assert len(server.rows) == 1

    def test_a_reservation_that_never_wrote_does_not_strand_the_file(self) -> None:
        server = FakeServer()
        server.burned.add(next(self._keys()))
        assert [item.outcome for item in self._import(server, "body")] == ["created"]
        assert len(server.rows) == 1

    def test_a_purged_memory_can_be_imported_again_and_again(self) -> None:
        # The receipt outlives the memory, and replaying it stores nothing.
        server = FakeServer()
        for round_ in range(20):
            assert [item.outcome for item in self._import(server, "body")] == ["created"], round_
            assert len(server.rows) == 1
            server.rows.clear()

    def test_a_write_still_in_progress_is_never_raced_with_another_key(self) -> None:
        server = FakeServer()
        server.in_progress.add(next(self._keys()))
        [item] = self._import(server, "body")
        assert item.outcome == "failed"
        assert "run the import again" in item.detail
        assert server.rows == {}

    @pytest.mark.parametrize("action", ["revise", "supersede", "restore"])
    def test_a_refused_correction_is_a_failure_not_a_success(
        self, machine: Machine, action: str
    ) -> None:
        machine.note("old")
        for project in ("project_1", "project_2"):
            machine.links[REPO] = project
            machine.run()
        machine.note("new")
        if action != "revise":
            machine.links[REPO] = "project_1"
        machine.server.refuse.add(action)
        result = machine.invoke("--yes", "--json")
        assert result.exit_code == 1
        [failure] = _payload(result.output)["failures"]
        assert f"{action} on " in failure["error"]
        assert "not applied: refused" in failure["error"]

    @pytest.mark.parametrize(
        ("action", "left"),
        [("revise", "readable"), ("supersede", "readable"), ("restore", "hidden")],
    )
    def test_a_correction_that_misses_entries_is_a_failure(
        self, machine: Machine, action: str, left: str
    ) -> None:
        machine.note("old")
        for project in ("project_1", "project_2"):
            machine.links[REPO] = project
            machine.run()
        machine.note("new")
        if action != "revise":
            machine.links[REPO] = "project_1"
        machine.server.partial.add(action)
        result = machine.invoke("--yes", "--json")
        assert result.exit_code == 1
        [failure] = _payload(result.output)["failures"]
        assert f"{action} on " in failure["error"]
        assert f"may still be {left}" in failure["error"]


class TestRunStops:
    """A background sync must not outlive the server it is talking to."""

    @staticmethod
    def _files(machine: Machine, count: int = 40) -> None:
        for number in range(count):
            machine.note(f"note {number}", name=f"note-{number:02}")

    def test_no_answer_to_the_listing_ends_the_run(self, machine: Machine) -> None:
        self._files(machine)
        with patch.object(machine.server, "client", return_value=_dead_client()):
            result = machine.invoke("--yes")
        assert result.exit_code == 1
        assert "timed out" in result.output
        assert machine.server.writes == []

    @pytest.mark.parametrize("failure", [TIMED_OUT, DROPPED], ids=["timed out", "dropped"])
    def test_a_server_that_stops_answering_gets_four_writes(
        self, machine: Machine, failure: SibylClientError
    ) -> None:
        self._files(machine)
        machine.server.failing = {f"Note {number:02}": failure for number in range(40)}
        assert machine.run("--sync") == {"failed": 40}
        assert len(machine.server.writes) == 4
        machine.server.failing.clear()
        assert machine.run("--sync") == {"created": 40}

    @pytest.mark.parametrize("failure", [TIMED_OUT, DROPPED], ids=["timed out", "dropped"])
    def test_up_to_three_files_without_an_answer_cost_only_themselves(
        self, machine: Machine, failure: SibylClientError
    ) -> None:
        self._files(machine)
        machine.server.failing = {f"Note {number:02}": failure for number in (0, 1, 39)}
        assert machine.run() == {"failed": 3, "created": 37}

    def test_files_that_never_get_an_answer_do_not_starve_the_others(
        self, machine: Machine
    ) -> None:
        self._files(machine, 20)
        machine.server.failing = {f"Note {number:02}": TIMED_OUT for number in range(5, 9)}
        for _ in range(60):
            machine.run("--sync")
            if len(machine.server.rows) == 16:
                break
        assert len(machine.server.rows) == 16

    @pytest.mark.parametrize("failure", [SIGNED_OUT, NOT_RENEWED], ids=["rejected", "not renewed"])
    def test_a_rejected_sign_in_stops_the_writes(
        self, machine: Machine, failure: SibylClientError
    ) -> None:
        self._files(machine)
        machine.server.failing = {f"Note {number:02}": failure for number in range(40)}
        assert machine.run("--sync") == {"failed": 40}
        assert len(machine.server.writes) <= 4

    def test_errors_the_server_answers_with_never_stop_the_run(self, machine: Machine) -> None:
        self._files(machine)
        boom = SibylClientError("boom", status_code=500)
        machine.server.failing = {f"Note {number:02}": boom for number in range(39)}
        assert machine.run() == {"failed": 39, "created": 1}


def _dead_client() -> MagicMock:
    client = MagicMock()
    client.list_agent_memories = AsyncMock(side_effect=TIMED_OUT)
    client.explore = AsyncMock(side_effect=TIMED_OUT)
    return client


class History:
    """Random days in one person's life with two agents, folders and projects."""

    THREADS = ("thread-a", "thread-b")
    PROJECTS = (None, "project_1", "project_2")

    def __init__(self, machine: Machine, seed: int) -> None:
        self.machine = machine
        self.random = random.Random(seed)
        self.clock = datetime(2026, 1, 1, tzinfo=UTC)
        self.steps: list[str] = []
        self.words = 0

    def text(self) -> str:
        self.words += 1
        return f"words {self.words if self.random.random() < 0.7 else self.random.randrange(4)}"

    def step(self) -> None:
        name = self.random.choices(
            ["note", "session", "profile", "prune", "link", "retire", "restore", "share"],
            [4, 6, 2, 3, 5, 1, 2, 1],
        )[0]
        self.steps.append(name)
        getattr(self, f"_{name}")()

    def _note(self) -> None:
        self.machine.note(self.text(), memory_type=self.random.choice(["project", "user"]))

    def _session(self) -> None:
        self.clock += timedelta(hours=self.random.choice([0, 1]))
        thread = self.random.choice(self.THREADS)
        self.machine.session(
            self.random.choice(["memories", "memories_v2"]),
            f"2026-01-01T00-00-00-{thread[-1] * 4}-{self.random.choice(['one', 'two'])}",
            self.text(),
            thread=thread,
            updated=self.clock.isoformat(),
        )

    def _profile(self) -> None:
        folder = self.random.choice(["memories", "memories_v2"])
        _write_profile(self.machine.codex, folder, self.text())

    def _prune(self) -> None:
        folder = self.random.choice(["memories", "memories_v2"])
        shutil.rmtree(self.machine.codex / folder, ignore_errors=True)

    def _link(self) -> None:
        project = self.random.choice(self.PROJECTS)
        self.machine.links = {REPO: project} if project else {}

    def _retire(self) -> None:
        if rows := [row for row in self.machine.server.rows.values() if row.origin]:
            _retire(self.machine.server, self.random.choice(rows), self.random.choice(RETIREMENTS))

    def _restore(self) -> None:
        # Someone undoes a retirement, or brings back a copy a move had replaced.
        rows = [row for row in self.machine.server.rows.values() if not row.recallable]
        if rows:
            self.machine.server.correct(self.random.choice(rows), "restore")

    def _share(self) -> None:
        self.machine.share = not self.machine.share

    def lose_replies(self) -> None:
        """Let some of the next run's writes land, or not, without an answer."""
        server = self.machine.server
        server.lands = self.random.random() < 0.5
        titles = ("Note", "Codex user profile", *(row for row in server.rows))
        chosen = self.random.sample(titles, k=self.random.randint(0, min(3, len(titles))))
        server.failing = dict.fromkeys(chosen, TIMED_OUT)

    def interrupt(self) -> None:
        """Import, while someone retires or restores a copy before it is agreed to."""
        server = self.machine.server
        agreed: dict[str, Row] = {}

        def change_then_agree(_job: am.MemoryImport) -> bool:
            self.random.choice([self._retire, self._retire, self._restore])()
            agreed.update(server.snapshot())
            return True

        if not _import_directly(self.machine, change_then_agree) or not agreed:
            return
        for file, rows in _files(server).items():
            if _retired([agreed[row.id] for row in rows if row.id in agreed]):
                back = [
                    row.id
                    for row in rows
                    if row.recallable and (row.id not in agreed or not agreed[row.id].recallable)
                ]
                assert back == [], (file, self.steps)


def _files(server: FakeServer) -> dict[str, list[Row]]:
    files: dict[str, list[Row]] = {}
    for row in server.rows.values():
        if row.origin:
            files.setdefault(_file_of(row), []).append(row)
    return files


def _file_of(row: Row) -> str:
    """Which file a stored copy came from, by what the import recorded about it."""
    return row.origin.get("thread_id") or row.origin["file"].replace("memories_v2", "memories")


def _retired(rows: list[Row]) -> list[Row]:
    """The copies of one file that something other than its own import retired."""
    own = {row.id for row in rows}
    return [
        row
        for row in rows
        if row.flags
        or (row.state != "active" and not (row.state == "superseded" and row.superseded_by in own))
    ]


@pytest.mark.parametrize("seed", range(60))
def test_any_history_ends_with_one_current_copy_of_each_file(machine: Machine, seed: int) -> None:
    """After any run: one active copy per file, nothing revived, nothing left to do.

    A file is left alone only for a copy someone retired, or one that is
    shared when the run is private, and no copy ever changes its scope.
    """
    history = History(machine, seed)
    server = machine.server
    for _ in range(12):
        for _ in range(history.random.randint(1, 3)):
            history.step()
        if history.random.random() < 0.3:
            history.steps.append("lose replies")
            history.lose_replies()
            _import_directly(machine)
            server.failing = {}
        if history.random.random() < 0.3:
            history.steps.append("interrupt")
            history.interrupt()
        before = server.snapshot()
        history.steps.append("run")
        job = _import_directly(machine)
        items = {
            item.memory.thread_id or item.memory.relative: item
            for item in (job.outcomes() if job else [])
        }
        files = _files(server)
        for file, item in items.items():
            rows = files[file]
            assert item.outcome != "failed", history.steps
            old = [before[row.id] for row in rows if row.id in before]
            shared = any(row.scope == "project" for row in old)
            assert (item.outcome == "kept") >= bool(_retired(old)), history.steps
            if item.outcome == "kept":
                assert _retired(old) or (shared and item.scope == "private"), history.steps
                assert rows == old, history.steps
                continue
            [live] = [row for row in rows if row.state == "active"]
            assert live.project == item.project_id, history.steps
            was = before.get(live.id)
            assert live.scope == (was.scope if was else item.scope), history.steps
            if not machine.share:
                assert not any(row.recallable and row.scope == "project" for row in old)
        [current] = [_plan_texts(machine)]
        for file, text in current.items():
            if items[file].outcome != "kept":
                assert [r.text for r in files[file] if r.state == "active"] == [text]

        server.writes.clear()
        again = _import_directly(machine)
        assert server.writes == [], history.steps
        assert {item.outcome for item in (again.outcomes() if again else [])} <= {
            "unchanged",
            "kept",
        }


def _import_directly(
    machine: Machine, confirm: Callable[[am.MemoryImport], bool] = lambda _job: True
) -> am.MemoryImport | None:
    with machine.connected():
        return asyncio.run(
            ingest.run_memory_import(
                agents=list(am.AGENTS),
                claude_dir=machine.claude,
                codex_dir=machine.codex,
                share=machine.share,
                confirm=confirm,
            )
        )


def _plan_texts(machine: Machine) -> dict[str, str]:
    """The text each file should end up stored with."""
    found = am.discover(
        am.AGENTS,
        claude_home=machine.claude,
        claude_config=machine.claude_config,
        codex_home=machine.codex,
    )
    return {memory.thread_id or memory.relative: memory.content for memory in found.memories}


class TestPathResolution:
    def test_project_and_context_resolve_for_any_path(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / "sub").mkdir(parents=True)
        with (
            patch.object(config_store, "get_path_mappings", return_value={str(repo): "proj"}),
            patch.object(
                config_store, "get_path_context_mappings", return_value={str(repo): "team"}
            ),
        ):
            assert config_store.resolve_project_for_path(repo / "sub") == "proj"
            assert config_store.resolve_context_for_path(repo / "sub") == "team"
            assert config_store.resolve_project_for_path(tmp_path) is None


class TestCommand:
    @pytest.fixture(autouse=True)
    def _files(self, machine: Machine, tmp_path: Path) -> None:
        _claude_home(tmp_path)
        _codex_home(tmp_path)
        machine.links[REPO] = "project_1"

    def test_a_dry_run_previews_every_memory_and_writes_nothing(self, machine: Machine) -> None:
        result = machine.invoke("--dry-run", "--json")
        assert result.exit_code == 0, result.output
        payload = _payload(result.output)
        assert payload["found"] == 3
        assert payload["outcomes"]["created"] == 3
        assert payload["applied"] is False
        assert payload["attached_to_projects"] == 2
        assert machine.server.writes == []

    def test_a_run_imports_new_memories_and_a_rerun_changes_nothing(self, machine: Machine) -> None:
        result = machine.invoke("--yes", "--json")
        assert result.exit_code == 0, result.output
        assert _payload(result.output)["applied"] is True
        assert len(machine.server.rows) == 3
        again = machine.invoke("--yes", "--json")
        assert again.exit_code == 0, again.output
        assert _payload(again.output)["outcomes"]["unchanged"] == 3
        assert _payload(again.output)["applied"] is False

    @pytest.mark.parametrize("mode", ["--yes", "--sync"])
    def test_a_run_with_nothing_new_reads_twice_and_writes_nothing(
        self, machine: Machine, mode: str
    ) -> None:
        for number in range(30):
            machine.note(f"note {number}", name=f"note-{number}")
        machine.run(mode)
        machine.server.writes.clear()
        assert machine.run(mode) == {"unchanged": 33}
        requests = [name for name, _, _ in machine.client.method_calls]
        assert sorted(requests) == ["explore", "list_agent_memories"]

    def test_nothing_to_import_asks_the_server_nothing(self, machine: Machine) -> None:
        shutil.rmtree(machine.claude)
        shutil.rmtree(machine.codex)
        result = machine.invoke("--yes")
        assert result.exit_code == 0, result.output
        assert "No Claude Code or Codex memory files" in result.output
        assert machine.client.method_calls == []

    def test_the_summary_says_why_files_were_skipped(self, machine: Machine) -> None:
        machine.session("memories", OLD_FILE)
        machine.session("memories_v2", NEW_FILE)
        result = machine.invoke("--dry-run")
        assert result.exit_code == 0, result.output
        assert "3 files skipped: " in result.output
        for reason in ("1 empty", "1 symlink", f"1 {am.DUPLICATE_CODEX_COPY}"):
            assert reason in result.output

    def test_the_import_never_buffers_writes_and_restores_the_client(
        self, machine: Machine
    ) -> None:
        client = machine.server.client()
        client.buffer_writes = True
        seen: list[bool] = []
        store = client.remember_raw_memory.side_effect

        async def record(**kwargs: Any) -> dict[str, Any]:
            seen.append(client.buffer_writes)
            return await store(**kwargs)

        client.remember_raw_memory = AsyncMock(side_effect=record)
        with patch.object(machine.server, "client", return_value=client):
            assert machine.run() == {"created": 3}
        assert seen == [False, False, False]
        assert client.buffer_writes is True

    def test_an_unknown_agent_is_refused(self) -> None:
        result = CliRunner().invoke(app, ["ingest", "memories", "--from", "cursor"])
        assert result.exit_code == 1
        assert "Unknown agent" in result.output

    @pytest.mark.parametrize("mode", ["--yes", "--sync"])
    def test_a_server_without_the_listing_says_it_needs_updating(
        self, machine: Machine, mode: str
    ) -> None:
        client = machine.server.client()
        client.list_agent_memories = AsyncMock(
            side_effect=SibylClientError("Not found", status_code=404, detail="Not Found")
        )
        with patch.object(machine.server, "client", return_value=client):
            result = machine.invoke(mode)
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        said = " ".join(result.output.split())
        assert said.count("update Sibyl on the server") == (mode == "--yes")
        assert mode == "--yes" or result.stdout == ""
        assert machine.server.writes == []

    def test_another_404_is_not_taken_for_an_old_server(self, machine: Machine) -> None:
        client = machine.server.client()
        client.list_agent_memories = AsyncMock(
            side_effect=SibylClientError("gone", status_code=404, detail="Organization not found")
        )
        with patch.object(machine.server, "client", return_value=client):
            result = machine.invoke("--yes")
        assert result.exit_code == 1
        assert "Organization not found" in result.output

    def test_a_sync_does_nothing_until_the_context_keeps_memories_in_sync(
        self, machine: Machine
    ) -> None:
        config_store.set_agent_memory_sync("team", None)
        result = machine.invoke("--sync")
        assert (result.exit_code, result.stdout) == (0, "")
        assert machine.client.method_calls == []

    def test_a_sync_imports_without_a_word(self, machine: Machine) -> None:
        result = machine.invoke("--sync")
        assert (result.exit_code, result.stdout) == (0, "")
        assert len(machine.server.rows) == 3
        machine.server.failing["Codex user profile"] = SibylClientError("boom", status_code=500)
        _write_profile(machine.codex, "memories", "changed")
        [profile] = [row for row in machine.server.rows.values() if row.source_id == PROFILE_ID]
        machine.server.failing[profile.id] = SibylClientError("boom", status_code=500)
        failed = machine.invoke("--sync")
        assert (failed.exit_code, failed.stdout) == (1, "")

    def test_keep_synced_turns_the_sync_on_and_off(self, machine: Machine) -> None:
        config_store.set_agent_memory_sync("team", None)
        assert machine.run("--keep-synced") == {"created": 3}
        assert _syncs()
        result = machine.invoke("--no-keep-synced", "--json")
        assert result.exit_code == 0, result.output
        assert not _syncs()
        assert machine.client.method_calls == []

    @pytest.mark.parametrize(
        ("answer", "stored", "kept_in_sync"),
        [("y\n", 3, True), ("n\n", 0, False), ("", 0, False)],
        ids=["yes", "no", "interrupted"],
    )
    def test_keep_synced_takes_effect_only_once_the_import_is_agreed(
        self, machine: Machine, answer: str, stored: int, kept_in_sync: bool
    ) -> None:
        config_store.set_agent_memory_sync("team", None)
        result = machine.invoke("--keep-synced", answer=answer)
        assert "Import 3 new and update 0 memories" in result.output
        assert len(machine.server.rows) == stored
        assert _syncs() is kept_in_sync
        assert ("keep these in sync" in result.output) is kept_in_sync

    @pytest.mark.parametrize("installed", ["none", "outdated", "current"])
    def test_keep_synced_points_to_setup_when_the_hook_cannot_sync(
        self, machine: Machine, installed: str
    ) -> None:
        if installed != "none":
            data = setup.get_package_data_dir()
            assert data is not None
            assert setup.install_hooks_copy(data)
            assert setup.configure_claude_hooks()
        if installed == "outdated":
            (setup.CLAUDE_HOOKS_DIR / "session-start.py").write_text("# does not sync")
        output = " ".join(machine.invoke("--keep-synced", "--yes").output.split())
        ready = installed == "current"
        assert ("sessions will keep these in sync as they start" in output) is ready
        assert ("run sibyl setup" in output) is not ready

    def test_a_dry_run_leaves_the_sync_setting_alone(self, machine: Machine) -> None:
        config_store.set_agent_memory_sync("team", None)
        result = machine.invoke("--keep-synced", "--dry-run")
        assert result.exit_code == 0, result.output
        assert not _syncs()
        assert "keep these in sync" not in result.output

    @pytest.mark.parametrize(
        ("key", "value"), [("server_url", "https://other.example.com"), ("org_slug", "another")]
    )
    def test_a_context_edited_by_hand_syncs_nothing_to_its_new_destination(
        self, machine: Machine, key: str, value: str
    ) -> None:
        result = CliRunner().invoke(app, ["config", "set", f"contexts.team.{key}", value])
        assert result.exit_code == 0, result.output
        assert machine.invoke("--sync").exit_code == 0
        assert machine.client.method_calls == []

    @pytest.mark.parametrize(
        ("signed_in_as", "value"), [("user", "a-bot"), ("organization", "org-2")]
    )
    def test_a_sync_writes_nothing_to_an_account_that_never_agreed(
        self, machine: Machine, signed_in_as: str, value: str
    ) -> None:
        # Another login or token, which the context does not show.
        setattr(machine.server, signed_in_as, value)
        result = machine.invoke("--sync")
        assert (result.exit_code, result.stdout) == (0, "")
        assert machine.server.writes == []
        machine.run("--keep-synced")
        machine.note("new", name="later")
        assert machine.invoke("--sync").exit_code == 0
        assert len(machine.server.rows) == 4

    def test_a_sync_needs_something_to_agree_to(self, machine: Machine) -> None:
        config_store.set_agent_memory_sync("team", None)
        shutil.rmtree(machine.claude)
        shutil.rmtree(machine.codex)
        result = machine.invoke("--keep-synced")
        assert result.exit_code == 1
        assert "The sync stays off until there is something to import" in result.stderr
        assert not _syncs()

    def test_agreeing_to_one_server_never_syncs_the_context_to_another(
        self, machine: Machine
    ) -> None:
        config_store.set_agent_memory_sync("team", None)

        def retarget_then_agree(*_: Any, **__: Any) -> bool:
            config_store.update_context("team", server_url="https://other.example.com")
            return True

        with patch("sibyl_cli.ingest.typer.confirm", side_effect=retarget_then_agree):
            result = machine.invoke("--keep-synced", answer="")
        assert result.exit_code == 1
        assert len(machine.server.rows) == 3
        assert "points somewhere else now" in " ".join(result.output.split())
        assert not _syncs()
        assert machine.invoke("--sync").exit_code == 0
        assert machine.client.method_calls == []

    def test_a_script_hears_that_the_sync_was_not_turned_on(self, machine: Machine) -> None:
        config_store.set_agent_memory_sync("team", None)
        client = machine.server.client()
        listing = client.list_agent_memories.side_effect

        async def retarget_meanwhile() -> dict[str, Any]:
            config_store.update_context("team", org_slug="another")
            return await listing()

        client.list_agent_memories.side_effect = retarget_meanwhile
        with patch.object(machine.server, "client", return_value=client):
            result = machine.invoke("--keep-synced", "--json")
        assert result.exit_code == 1
        assert json.loads(result.stdout)["applied"] is True
        assert "points somewhere else now" in " ".join(result.stderr.split())
        assert not _syncs()

    def test_a_context_deleted_during_the_import_is_reported(self, machine: Machine) -> None:
        def delete_then_agree(*_: Any, **__: Any) -> bool:
            return config_store.delete_context("team")

        with patch("sibyl_cli.ingest.typer.confirm", side_effect=delete_then_agree):
            result = machine.invoke("--keep-synced", answer="")
        assert isinstance(result.exception, SystemExit)
        assert "Cannot save the sync setting" in result.output

    def test_the_question_says_who_will_see_what(self, machine: Machine) -> None:
        def asked(*args: str) -> str:
            output = machine.invoke(*args, answer="n\n").output
            return " ".join(output.split())

        assert "3 new and update 0 memories, private to you?" in asked()
        assert "2 visible to their linked projects and the rest private to you?" in asked("--share")
        machine.run()
        # Sharing keeps a stored copy's scope, so this edit stays private.
        _write_profile(machine.codex, "memories", "changed")
        machine.note("changed", name="only-shared")
        shutil.rmtree(machine.codex)
        assert "1 new and update 0 memories, visible to their linked projects?" in asked("--share")
        machine.run()
        machine.note("changed again", name="only-shared")
        assert "0 new and update 1 memories, private to you?" in asked("--share")

    def test_memories_pinned_elsewhere_are_counted_and_left(self, machine: Machine) -> None:
        machine.pins[REPO] = "other"
        result = machine.invoke("--sync", "--json")
        assert result.exit_code == 0, result.output
        payload = _payload(result.output)
        assert payload["elsewhere"] == {"other": 2}
        assert payload["outcomes"]["created"] == 1

    def test_failures_are_not_reported_as_a_finished_import(self, machine: Machine) -> None:
        titles = ("Run tests on the devbox", "Fixed the flaky retry test", "Codex user profile")
        machine.server.failing = dict.fromkeys(titles, TIMED_OUT)
        result = machine.invoke("--yes")
        assert result.exit_code == 1
        assert "3 memories failed; run the import again" in result.output
        assert "Imported agent memories" not in result.output
        assert "up to date" not in result.output

    def test_keep_synced_in_a_read_only_home_says_so_in_one_line(self, machine: Machine) -> None:
        read_only = OSError(errno.EROFS, "Read-only file system")
        with patch.object(config_store, "set_agent_memory_sync", side_effect=read_only):
            result = machine.invoke("--keep-synced")
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        assert "Cannot save the sync setting" in result.output

    def test_keep_synced_on_a_context_missing_from_the_config_is_an_error(self) -> None:
        with patch("sibyl_cli.ingest.resolve_client_context_name", return_value="gone"):
            result = CliRunner().invoke(app, ["ingest", "memories", "--keep-synced"])
        assert result.exit_code == 1
        assert "not found" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
