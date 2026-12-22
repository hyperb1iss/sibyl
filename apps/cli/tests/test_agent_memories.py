from __future__ import annotations

import asyncio
import base64
import errno
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from sibyl_cli import agent_memories as am
from sibyl_cli import config_store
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

    def test_the_old_folder_alone_keeps_the_ids_its_files_were_imported_under(
        self, home: Path
    ) -> None:
        # Literal values: a computed expectation would move with the code, and
        # a changed ID imports every existing memory a second time.
        _write_session(home, "memories", OLD_FILE)
        _write_session(home, "memories", LATER_OLD_FILE, updated="2026-10-20T00:00:00+00:00")
        _write_profile(home, "memories", "## User Profile\n")
        assert {m.source_id("user-1", None) for m in am.discover_codex(home).memories} == {
            "agent-memory:c6c289e49e9c:codex:b7bb70c5298fda6e:unlinked",
            "agent-memory:c6c289e49e9c:codex:4ca4b13de1b872b1:unlinked",
            PROFILE_ID,
        }

    def test_a_session_in_the_new_folder_has_one_id_whatever_the_old_one_holds(
        self, home: Path
    ) -> None:
        _write_session(home, "memories_v2", NEW_FILE)
        [alone] = self._sessions(home)
        _write_session(home, "memories", OLD_FILE, updated="2026-12-01T00:00:00+00:00")
        _write_session(home, "memories", LATER_OLD_FILE)
        [merged] = self._sessions(home)
        assert merged.source_id(OWNER, None) == alone.source_id(OWNER, None)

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

    def test_a_resumed_session_keeps_its_id_when_codex_renames_the_file(self, home: Path) -> None:
        file = _write_session(home, "memories_v2", OLD_FILE)
        before = self._sessions(home)[0].source_id(OWNER, None)
        file.unlink()
        _write_session(home, "memories_v2", NEW_FILE, updated="2026-10-22T00:00:00+00:00")
        assert self._sessions(home)[0].source_id(OWNER, None) == before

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


OWNER = "user-1"


def _plan(memories: list[am.AgentMemory], **kwargs: Any) -> am.ImportPlan:
    defaults: dict[str, Any] = {
        "owner": OWNER,
        "target_context": "team",
        "known_projects": {"project_1"},
        "share": False,
        "project_for_path": lambda path: "project_1",
        "context_for_path": lambda path: None,
    }
    defaults.update(kwargs)
    return am.build_plan(memories, **defaults)


class TestPlan:
    def test_a_linked_repo_attaches_its_project_privately(self) -> None:
        item = _plan([_memory()]).imports[0]
        assert item.project_id == "project_1"
        assert item.scope == "private"
        assert item.source_id == _memory().source_id(OWNER, "project_1")
        assert item.replaces == (_memory().source_id(OWNER, None),)

    def test_share_makes_only_project_memories_visible(self) -> None:
        plan = _plan([_memory(), _memory(repo=None, title="Loose")], share=True)
        scopes = {item.memory.title: item.scope for item in plan.imports}
        assert scopes == {"Note": "project", "Loose": "private"}

    def test_a_repo_pinned_to_another_context_is_left_for_that_server(self) -> None:
        plan = _plan([_memory()], context_for_path=lambda path: "personal")
        assert plan.imports == []
        assert plan.elsewhere == {"personal": 1}

    def test_a_personal_memory_still_follows_its_repository_pin(self) -> None:
        # Review finding: private on another server is still a copy there.
        plan = _plan([_memory(memory_type="user")], context_for_path=lambda path: "personal")
        assert plan.imports == []
        assert plan.elsewhere == {"personal": 1}

    def test_a_repo_pinned_to_the_target_context_imports(self) -> None:
        plan = _plan([_memory()], context_for_path=lambda path: "team")
        assert len(plan.imports) == 1

    def test_a_project_the_server_does_not_know_attaches_nothing(self) -> None:
        item = _plan([_memory()], known_projects=set()).imports[0]
        assert item.project_id is None
        assert item.replaces == ()

    def test_personal_memories_never_attach_or_share(self) -> None:
        item = _plan([_memory(memory_type="user")], share=True).imports[0]
        assert item.project_id is None
        assert item.scope == "private"

    def test_the_same_file_twice_plans_one_import(self) -> None:
        assert len(_plan([_memory(), _memory()]).imports) == 1

    def test_two_people_never_share_a_source_id(self) -> None:
        # Review finding: every Codex profile sits at the same relative path.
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


class FakeServer:
    """Raw memory sources as the API serves them, with its correction rules.

    Stateful so a test reads back what persisted rather than which calls were
    made. It answers the way the real serializer does (a deleted source comes
    back redacted, its state under ``visibility``; a superseded one names its
    replacement), refuses a correction the way the API does (200 with
    ``applied`` false), and keys creates the way the idempotency layer does:
    the same key replays for the same body and conflicts for another.
    """

    def __init__(self) -> None:
        self.sources: dict[str, dict[str, Any]] = {}
        self.records = 0
        self.keys: dict[str, tuple[str, str]] = {}
        self.refuse: set[str] = set()
        self.interrupt: str | None = None  # "after" or "before" the store
        # Keys a reservation holds without a record, or another import holds now.
        self.burned: set[str] = set()
        self.in_progress: set[str] = set()

    def add(
        self,
        source_id: str,
        content: str,
        *,
        state: str = "active",
        scope: str = "private",
        replacement: str | None = None,
        redacted: bool = False,
    ) -> None:
        lifecycle: dict[str, Any] = {"state": state}
        if replacement:
            # The API records a replacement by its raw memory ID, not its source ID.
            target = self.sources.get(replacement)
            lifecycle["replacement_source_id"] = target["id"] if target else replacement
        self.sources[source_id] = {
            "id": f"raw:{len(self.sources) + 1}",
            "source_id": source_id,
            "raw_content": content,
            "revision": 1,
            "memory_scope": scope,
            "lifecycle": lifecycle,
            "redacted": redacted,
        }

    def find(self, reference: str) -> str | None:
        """Resolve a source ID or raw memory ID, the way blame does."""
        if reference in self.sources:
            return reference
        return next(
            (key for key, source in self.sources.items() if source["id"] == reference), None
        )

    def state(self, source_id: str) -> str:
        return self.sources[source_id]["lifecycle"]["state"]

    def client(self) -> MagicMock:
        client = MagicMock()

        async def memory_blame(source_id: str) -> dict[str, Any]:
            await asyncio.sleep(0)
            found = self.find(source_id)
            if found is None:
                raise SibylClientError("memory_source_not_found", status_code=404)
            source = dict(self.sources[found])
            state = source["lifecycle"]["state"]
            if source.pop("redacted") or state == "deleted":
                source.update(raw_content=None, lifecycle={}, visibility={"lifecycle_state": state})
            return {"source": source}

        async def remember_raw_memory(**kwargs: Any) -> dict[str, Any]:
            key = kwargs["_idempotency_key"]
            body = (kwargs["source_id"], kwargs["raw_content"])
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
            if key in self.keys:
                if self.keys[key] != body:
                    raise SibylClientError(
                        "Idempotency-Key was already used for a different request",
                        status_code=409,
                    )
                return {"id": "replayed"}
            self.keys[key] = body
            if self.interrupt == "before":
                raise SibylClientError(
                    "write may have landed",
                    status_code=409,
                    error_code="idempotency_reconciliation_required",
                )
            self.records += 1
            self.add(kwargs["source_id"], kwargs["raw_content"], scope=kwargs["memory_scope"])
            if self.interrupt == "after":
                raise SibylClientError(
                    "write may have landed",
                    status_code=409,
                    error_code="idempotency_reconciliation_required",
                )
            return {"id": f"raw-{self.records}"}

        async def correct_memory(source_id: str, **kwargs: Any) -> dict[str, Any]:
            action = kwargs["action"]
            source = self.sources[source_id]
            if action in self.refuse:
                return {"applied": False, "reason": "refused"}
            if action == "supersede":
                target = self.find(kwargs["replacement_source_id"])
                replacement = self.sources.get(target) if target else None
                if replacement is None or replacement["lifecycle"]["state"] != "active":
                    return {"applied": False, "reason": "replacement is not recallable"}
                source["lifecycle"] = {
                    "state": "superseded",
                    "replacement_source_id": replacement["id"],
                }
            elif action == "revise":
                if kwargs["expected_revision"] != source["revision"]:
                    raise SibylClientError("revision conflict", status_code=409)
                source["raw_content"] = kwargs["revised_content"]
                source["revision"] += 1
            return {"applied": True}

        client.memory_blame = AsyncMock(side_effect=memory_blame)
        client.remember_raw_memory = AsyncMock(side_effect=remember_raw_memory)
        client.correct_memory = AsyncMock(side_effect=correct_memory)
        return client


def _item(
    memory: am.AgentMemory, project_id: str | None = "project_1", scope: str = "private"
) -> am.PlannedImport:
    return am.PlannedImport(
        memory=memory,
        project_id=project_id,
        scope=scope,
        source_id=memory.source_id(OWNER, project_id),
        replaces=(memory.source_id(OWNER, None),) if project_id else (),
    )


ATTACHED = _memory().source_id(OWNER, "project_1")
UNATTACHED = _memory().source_id(OWNER, None)


class TestImportOne:
    async def test_a_new_memory_is_stored_raw_with_its_source_and_kind(self) -> None:
        server = FakeServer()
        client = server.client()
        item = _item(_memory(memory_type="feedback"))
        result = await am.import_one(client, item, apply=True)
        assert result.outcome == "created"
        assert server.sources[item.source_id]["raw_content"] == "body"
        kwargs = client.remember_raw_memory.await_args.kwargs
        assert kwargs["memory_scope"] == "private"
        assert kwargs["scope_key"] is None
        assert kwargs["capture_surface"] == am.CAPTURE_SURFACE
        assert kwargs["_idempotency_key"].startswith("agent-memory-import-")
        metadata = kwargs["metadata"]
        assert metadata["remember_kind"] == "rule"
        assert metadata["project_id"] == "project_1"
        assert metadata["capture_mode"] == "import"
        assert metadata["agent_memory"]["type"] == "feedback"

    async def test_a_shared_memory_is_scoped_to_its_project(self) -> None:
        client = FakeServer().client()
        await am.import_one(client, _item(_memory(), scope="project"), apply=True)
        kwargs = client.remember_raw_memory.await_args.kwargs
        assert kwargs["memory_scope"] == "project"
        assert kwargs["scope_key"] == "project_1"

    async def test_an_unchanged_memory_writes_nothing(self) -> None:
        server = FakeServer()
        server.add(ATTACHED, "body\n")
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == "unchanged"
        assert server.records == 0
        assert server.sources[ATTACHED]["revision"] == 1

    async def test_a_changed_memory_is_revised_in_place(self) -> None:
        server = FakeServer()
        server.add(ATTACHED, "old body")
        result = await am.import_one(
            server.client(), _item(_memory(content="new body")), apply=True
        )
        assert result.outcome == "updated"
        assert server.sources[ATTACHED]["raw_content"] == "new body"
        assert server.sources[ATTACHED]["revision"] == 2
        assert server.records == 0

    async def test_a_private_run_never_revises_a_shared_memory(self) -> None:
        # Review finding: the revision would publish new text to the project.
        server = FakeServer()
        server.add(ATTACHED, "old body", scope="project")
        result = await am.import_one(
            server.client(), _item(_memory(content="secret addition")), apply=True
        )
        assert result.outcome == "kept"
        assert server.sources[ATTACHED]["raw_content"] == "old body"

    async def test_a_memory_retired_in_sibyl_is_left_alone(self) -> None:
        server = FakeServer()
        server.add(ATTACHED, "old", state="deleted")
        result = await am.import_one(server.client(), _item(_memory(content="new")), apply=True)
        assert result.outcome == "kept"
        assert server.sources[ATTACHED]["raw_content"] == "old"

    async def test_attaching_a_project_supersedes_the_unattached_copy(self) -> None:
        server = FakeServer()
        server.add(UNATTACHED, "body")
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == "relinked"
        assert server.state(ATTACHED) == "active"
        assert server.state(UNATTACHED) == "superseded"

    async def test_sharing_still_attaches_a_private_copy(self) -> None:
        server = FakeServer()
        server.add(UNATTACHED, "body")
        result = await am.import_one(server.client(), _item(_memory(), scope="project"), apply=True)
        assert result.outcome == "relinked"
        assert server.sources[ATTACHED]["memory_scope"] == "project"
        assert server.state(UNATTACHED) == "superseded"

    @pytest.mark.parametrize("attached", [False, True], ids=["alone", "beside this import's copy"])
    @pytest.mark.parametrize(
        "earlier",
        [
            pytest.param({"scope": "project"}, id="shared with the project"),
            pytest.param({"scope": "organization"}, id="shared with everyone"),
            pytest.param({"state": "contested"}, id="contested"),
            pytest.param({"state": "active", "redacted": True}, id="redacted"),
        ],
    )
    async def test_an_earlier_copy_it_may_not_replace_is_left_as_it_is(
        self, earlier: dict[str, Any], attached: bool
    ) -> None:
        server = FakeServer()
        server.add(UNATTACHED, "body", **earlier)
        if attached:
            server.add(ATTACHED, "body")
        before = json.dumps(server.sources)
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == ("unchanged" if attached else "kept")
        assert json.dumps(server.sources) == before

    async def test_an_interrupted_relink_finishes_on_the_next_run(self) -> None:
        server = FakeServer()
        server.add(ATTACHED, "body")
        server.add(UNATTACHED, "body")
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == "relinked"
        assert server.state(UNATTACHED) == "superseded"
        assert server.records == 0

    async def test_a_contested_attached_copy_is_not_used_as_a_replacement(self) -> None:
        # Review finding: the server refuses a non-recallable replacement.
        server = FakeServer()
        server.add(ATTACHED, "body", state="contested")
        server.add(UNATTACHED, "body")
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == "unchanged"
        assert server.state(UNATTACHED) == "active"

    async def test_a_refused_correction_is_a_failure_not_a_success(self) -> None:
        # Review finding: a refused correction still answers 200.
        server = FakeServer()
        server.add(ATTACHED, "old")
        server.refuse.add("revise")
        result = await am.import_one(server.client(), _item(_memory(content="new")), apply=True)
        assert result.outcome == "failed"
        assert "not applied" in result.detail
        assert server.sources[ATTACHED]["raw_content"] == "old"

    async def test_a_retired_unattached_copy_keeps_the_link_from_recreating_it(self) -> None:
        # Review finding: linking the repository brought deleted memories back.
        server = FakeServer()
        server.add(UNATTACHED, "body", state="deleted")
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == "kept"
        assert ATTACHED not in server.sources
        assert server.records == 0

    async def test_two_imports_racing_on_one_memory_land_one_record(self) -> None:
        # Review finding: both saw it missing; the shared key collapses them.
        server = FakeServer()
        item = _item(_memory(), project_id=None)
        results = await asyncio.gather(
            am.import_one(server.client(), item, apply=True),
            am.import_one(server.client(), item, apply=True),
        )
        assert server.records == 1
        assert {result.outcome for result in results} <= {"created", "unchanged"}

    async def test_racing_imports_of_two_versions_of_a_file_land_one_record(self) -> None:
        # Review finding: the key used to carry the content, so each snapshot won.
        server = FakeServer()
        old = _item(_memory(content="old"), project_id=None)
        new = _item(_memory(content="new"), project_id=None)
        results = await asyncio.gather(
            am.import_one(server.client(), old, apply=True),
            am.import_one(server.client(), new, apply=True),
        )
        # Whichever lands first wins; the other either fails asking for a
        # re-run or revises it in place. Never a second record.
        assert server.records == 1
        assert server.sources[old.source_id]["raw_content"] in {"old", "new"}
        failed = [result for result in results if result.outcome == "failed"]
        assert all("run the import again" in result.detail for result in failed)

    async def test_an_interrupted_write_that_landed_counts_as_created(self) -> None:
        server = FakeServer()
        server.interrupt = "after"
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == "created"
        assert server.records == 1

    async def test_an_interrupted_write_is_never_repeated_blindly(self) -> None:
        # Review finding: taking over the reservation wrote a second record.
        server = FakeServer()
        server.interrupt = "before"
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == "failed"
        assert server.records == 0

    async def test_a_purged_memory_can_be_imported_again(self) -> None:
        # Review finding: the first key's receipt outlives the memory, and a
        # replay of it stores nothing, so the content key writes instead.
        server = FakeServer()
        item = _item(_memory(), project_id=None)
        assert (await am.import_one(server.client(), item, apply=True)).outcome == "created"
        del server.sources[item.source_id]
        result = await am.import_one(server.client(), item, apply=True)
        assert result.outcome == "created"
        assert server.records == 2
        assert server.state(item.source_id) == "active"

    async def test_a_reservation_that_never_wrote_does_not_strand_the_file(self) -> None:
        # Review finding: every retry used to hit the same burned key.
        server = FakeServer()
        item = _item(_memory(), project_id=None)
        server.burned.add(next(am._capture_keys(item)))
        result = await am.import_one(server.client(), item, apply=True)
        assert result.outcome == "created"
        assert server.records == 1

    async def test_racing_recoveries_of_two_versions_land_one_record(self) -> None:
        # Review finding: content-keyed fallbacks took independent locks.
        server = FakeServer()
        old = _item(_memory(content="old"), project_id=None)
        new = _item(_memory(content="new"), project_id=None)
        server.burned.add(next(am._capture_keys(old)))
        await asyncio.gather(
            am.import_one(server.client(), old, apply=True),
            am.import_one(server.client(), new, apply=True),
        )
        assert server.records == 1
        assert list(am._capture_keys(old)) == list(am._capture_keys(new))

    async def test_repeated_purges_never_strand_an_unchanged_file(self) -> None:
        # Review finding: two fixed keys ran out after two purges.
        server = FakeServer()
        item = _item(_memory(), project_id=None)
        for round_ in range(40):
            result = await am.import_one(server.client(), item, apply=True)
            assert result.outcome == "created", round_
            del server.sources[item.source_id]
        assert server.records == 40

    async def test_a_write_still_in_progress_is_never_raced_with_another_key(self) -> None:
        server = FakeServer()
        item = _item(_memory(), project_id=None)
        server.in_progress.add(next(am._capture_keys(item)))
        result = await am.import_one(server.client(), item, apply=True)
        assert result.outcome == "failed"
        assert "run the import again" in result.detail
        assert server.records == 0

    async def test_a_deleted_unattached_copy_as_the_server_serves_it_blocks_the_link(
        self,
    ) -> None:
        # Review finding: a redacted source carries its state under visibility.
        server = FakeServer()
        server.add(UNATTACHED, "body", state="deleted")
        client = server.client()
        blame = await client.memory_blame(UNATTACHED)
        assert blame["source"]["lifecycle"] == {}
        result = await am.import_one(client, _item(_memory()), apply=True)
        assert result.outcome == "kept"
        assert ATTACHED not in server.sources

    async def test_moving_to_another_project_follows_the_earlier_import(self) -> None:
        # Review finding: the importer's own supersession read as retirement.
        server = FakeServer()
        server.add(ATTACHED, "body")
        server.add(UNATTACHED, "body", state="superseded", replacement=ATTACHED)
        moved = _item(_memory(), project_id="project_2")
        result = await am.import_one(server.client(), moved, apply=True)
        assert result.outcome == "relinked"
        assert server.state(moved.source_id) == "active"
        assert server.state(ATTACHED) == "superseded"
        replacement = server.sources[ATTACHED]["lifecycle"]["replacement_source_id"]
        assert server.find(replacement) == moved.source_id

    async def test_a_project_copy_someone_deleted_is_not_recreated_elsewhere(self) -> None:
        # Review finding: following the move must still respect its retirement.
        server = FakeServer()
        server.add(ATTACHED, "body", state="deleted")
        server.add(UNATTACHED, "body", state="superseded", replacement=ATTACHED)
        moved = _item(_memory(), project_id="project_2")
        result = await am.import_one(server.client(), moved, apply=True)
        assert result.outcome == "kept"
        assert moved.source_id not in server.sources

    async def test_each_move_retires_the_copy_before_it(self) -> None:
        # Review finding: the walk stopped after one hop and left two live copies.
        server = FakeServer()
        second = _item(_memory(), project_id="project_2")
        server.add(second.source_id, "body")
        server.add(ATTACHED, "body", state="superseded", replacement=second.source_id)
        server.add(UNATTACHED, "body", state="superseded", replacement=ATTACHED)
        third = _item(_memory(), project_id="project_3")
        result = await am.import_one(server.client(), third, apply=True)
        assert result.outcome == "relinked"
        assert server.state(third.source_id) == "active"
        assert server.state(second.source_id) == "superseded"

    async def test_a_rerun_repairs_two_live_copies(self) -> None:
        server = FakeServer()
        second = _item(_memory(), project_id="project_2")
        third = _item(_memory(), project_id="project_3")
        server.add(second.source_id, "body")
        server.add(third.source_id, "body")
        server.add(ATTACHED, "body", state="superseded", replacement=second.source_id)
        server.add(UNATTACHED, "body", state="superseded", replacement=ATTACHED)
        result = await am.import_one(server.client(), third, apply=True)
        assert result.outcome == "relinked"
        assert server.state(second.source_id) == "superseded"
        assert server.state(third.source_id) == "active"
        assert server.records == 0

    async def test_a_supersession_someone_else_chose_still_blocks_the_link(self) -> None:
        server = FakeServer()
        server.add(UNATTACHED, "body", state="superseded", replacement="note:hand-written")
        result = await am.import_one(server.client(), _item(_memory()), apply=True)
        assert result.outcome == "kept"
        assert ATTACHED not in server.sources

    async def test_a_preview_reports_without_writing(self) -> None:
        server = FakeServer()
        server.add(UNATTACHED, "body")
        result = await am.import_one(server.client(), _item(_memory()), apply=False)
        assert result.outcome == "relinked"
        assert server.records == 0
        assert server.state(UNATTACHED) == "active"

    async def test_a_server_error_is_reported_as_a_failure(self) -> None:
        client = FakeServer().client()
        client.memory_blame = AsyncMock(side_effect=SibylClientError("boom", status_code=500))
        result = await am.import_one(client, _item(_memory()), apply=True)
        assert result.outcome == "failed"
        assert "boom" in result.detail


class TestOneSessionInTwoFolders:
    """A thread in the new folder replaces what the old folder's files imported."""

    @staticmethod
    async def _import(
        server: FakeServer, home: Path, project_id: str | None = None
    ) -> dict[str, str]:
        """Import this home, and return the outcome of each source ID."""
        plan = _plan(
            am.discover_codex(home).memories,
            project_for_path=lambda path: project_id,
            known_projects={project_id} if project_id else set(),
        )
        results = await am.run_imports(server.client(), plan.imports, apply=True)
        return {result.item.source_id: result.outcome for result in results}

    @staticmethod
    def _active(server: FakeServer) -> list[str]:
        return [key for key in server.sources if server.state(key) == "active"]

    @pytest.mark.parametrize("project_id", [None, "project_1"])
    async def test_every_copy_from_the_old_folder_is_replaced_once(
        self, tmp_path: Path, project_id: str | None
    ) -> None:
        server = FakeServer()
        _write_session(tmp_path, "memories", OLD_FILE, body="first")
        _write_session(tmp_path, "memories", LATER_OLD_FILE, body="second")
        # One was imported before its repository was linked, as on real servers.
        assert len(await self._import(server, tmp_path)) == 2
        new = _write_session(tmp_path, "memories_v2", NEW_FILE, body="third")
        [(copy, outcome)] = (await self._import(server, tmp_path, project_id)).items()
        assert outcome == "relinked"
        assert self._active(server) == [copy]
        assert server.sources[copy]["raw_content"] == "third"

        assert await self._import(server, tmp_path, project_id) == {copy: "unchanged"}
        new.write_text(new.read_text() + "\nmore\n")
        assert await self._import(server, tmp_path, project_id) == {copy: "updated"}
        assert self._active(server) == [copy]

    async def test_a_session_outlives_the_old_folder(self, tmp_path: Path) -> None:
        server = FakeServer()
        new = _write_session(tmp_path, "memories_v2", NEW_FILE)
        [copy] = await self._import(server, tmp_path)
        old = _write_session(tmp_path, "memories", OLD_FILE)
        assert await self._import(server, tmp_path) == {copy: "unchanged"}
        old.unlink()
        assert await self._import(server, tmp_path) == {copy: "unchanged"}
        new.write_text(new.read_text() + "\nmore\n")
        assert await self._import(server, tmp_path) == {copy: "updated"}
        assert self._active(server) == [copy]

    async def test_a_session_someone_retired_outlives_the_old_folder_too(
        self, tmp_path: Path
    ) -> None:
        server = FakeServer()
        old = _write_session(tmp_path, "memories", OLD_FILE)
        _write_session(tmp_path, "memories_v2", NEW_FILE)
        [copy] = await self._import(server, tmp_path)
        server.sources[copy]["lifecycle"] = {"state": "deleted"}
        old.unlink()
        assert await self._import(server, tmp_path) == {copy: "kept"}
        assert self._active(server) == []

    @pytest.mark.parametrize("project_id", [None, "project_1"])
    async def test_a_copy_retired_before_the_new_folder_appeared_is_not_brought_back(
        self, tmp_path: Path, project_id: str | None
    ) -> None:
        server = FakeServer()
        _write_session(tmp_path, "memories", OLD_FILE)
        [retired] = await self._import(server, tmp_path)
        server.sources[retired]["lifecycle"] = {"state": "deleted"}
        _write_session(tmp_path, "memories_v2", NEW_FILE)
        assert list((await self._import(server, tmp_path, project_id)).values()) == ["kept"]
        assert list(server.sources) == [retired]

    async def test_linking_the_repository_later_still_attaches_it(self, tmp_path: Path) -> None:
        # The replaced copy points at the session's own name, which has to read
        # as the import's own move rather than as someone retiring it.
        server = FakeServer()
        _write_session(tmp_path, "memories", OLD_FILE)
        await self._import(server, tmp_path)
        _write_session(tmp_path, "memories_v2", NEW_FILE)
        await self._import(server, tmp_path)
        [attached] = await self._import(server, tmp_path, "project_1")
        assert self._active(server) == [attached]
        assert attached.endswith(":project_1")


TIMED_OUT = SibylClientError("Request timed out after 30s")
DROPPED = SibylClientError("Connection interrupted", error_code="response_unconfirmed")


class TestRunStops:
    """A background sync must not outlive the server it is talking to."""

    @staticmethod
    async def _run(
        failing: set[int], failure: SibylClientError, *, apply: bool = True
    ) -> tuple[dict[str, int], MagicMock]:
        """Import 40 files, of which the numbered ones fail."""
        plan = [_item(_memory(title=f"Note {n}"), project_id=None) for n in range(40)]
        client = FakeServer().client()
        answer = client.memory_blame.side_effect
        broken = {plan[number].source_id for number in failing}

        async def blame(source_id: str) -> dict[str, Any]:
            # A dropped connection fails before others are answered, and timeouts
            # of requests sent together still end one after another.
            if source_id in broken and failure is TIMED_OUT:
                await asyncio.sleep(0.1 + 0.005 * (client.memory_blame.await_count % 4))
            if source_id in broken:
                raise failure
            await asyncio.sleep(0.001)
            return await answer(source_id)

        client.memory_blame = AsyncMock(side_effect=blame)
        async with asyncio.timeout(5):
            results = await am.run_imports(client, plan, apply=apply)
        return am.tally(results), client

    @pytest.mark.parametrize("failure", [TIMED_OUT, DROPPED], ids=["timed out", "dropped"])
    async def test_a_server_that_stopped_answering_is_not_asked_about_every_file(
        self, failure: SibylClientError
    ) -> None:
        counts, client = await self._run(set(range(40)), failure)
        assert client.memory_blame.await_count == 4
        assert counts["failed"] == 40

    @pytest.mark.parametrize("failure", [TIMED_OUT, DROPPED], ids=["timed out", "dropped"])
    @pytest.mark.parametrize("failing", [{0}, {3}, {0, 1, 2}, set(range(0, 40, 4))], ids=str)
    async def test_files_that_get_no_answer_do_not_hold_up_the_others(
        self, failing: set[int], failure: SibylClientError
    ) -> None:
        counts, _ = await self._run(failing, failure)
        assert counts["failed"] == len(failing)
        assert counts["created"] == 40 - len(failing)

    async def test_errors_the_server_answers_with_never_stop_the_run(self) -> None:
        counts, client = await self._run(set(range(39)), SibylClientError("boom", status_code=500))
        assert client.memory_blame.await_count >= 40
        assert (counts["failed"], counts["created"]) == (39, 1)

    async def test_a_preview_cut_off_leaves_what_it_found_to_the_next_run(self) -> None:
        # Found new but never written: counting it as created would be a lie.
        counts, _ = await self._run(set(range(20, 40)), TIMED_OUT, apply=False)
        assert counts["failed"] == 40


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


SERVER = "https://sibyl.example.com|"
READ_ONLY = OSError(errno.EROFS, "Read-only file system")


class TestCommand:
    @pytest.fixture(autouse=True)
    def _config(self, tmp_path: Path) -> Iterator[None]:
        with patch.object(config_store, "config_dir", return_value=tmp_path / ".sibyl"):
            config_store.create_context("team", "https://sibyl.example.com")
            yield

    def _run(
        self,
        tmp_path: Path,
        client: MagicMock,
        *args: str,
        feedback: str = CLAUDE_FEEDBACK,
        pins: dict[str, str] | None = None,
        owner: str = OWNER,
        token: str | None = None,
        json_out: bool = True,
    ) -> Any:
        claude_home, _ = _claude_home(tmp_path, feedback=feedback)
        codex_home = _codex_home(tmp_path)
        client.explore = AsyncMock(return_value={"entities": [{"id": "project_1"}]})
        client._request = AsyncMock(return_value={"user": {"id": owner}})
        claims = base64.urlsafe_b64encode(json.dumps({"sub": owner}).encode()).decode()
        client.auth_token = token or f"header.{claims.rstrip('=')}.signature"
        with (
            patch("sibyl_cli.ingest.get_client", return_value=_FakeClientContext(client)),
            patch("sibyl_cli.ingest.resolve_client_context_name", return_value="team"),
            patch.object(config_store, "get_path_mappings", return_value={REPO: "project_1"}),
            patch.object(config_store, "get_path_context_mappings", return_value=pins or {}),
        ):
            return CliRunner().invoke(
                app,
                [
                    "ingest",
                    "memories",
                    "--claude-dir",
                    str(claude_home),
                    "--codex-dir",
                    str(codex_home),
                    *(["--json"] if json_out else []),
                    *args,
                ],
            )

    def test_a_dry_run_previews_every_memory_and_writes_nothing(self, tmp_path: Path) -> None:
        client = FakeServer().client()
        result = self._run(tmp_path, client, "--dry-run")
        assert result.exit_code == 0, result.output
        payload = _payload(result.output)
        assert payload["found"] == 3
        assert payload["outcomes"]["created"] == 3
        assert payload["applied"] is False
        assert payload["attached_to_projects"] == 2
        client.remember_raw_memory.assert_not_awaited()

    def test_a_run_imports_new_memories_and_a_rerun_changes_nothing(self, tmp_path: Path) -> None:
        server = FakeServer()
        result = self._run(tmp_path, server.client(), "--yes")
        assert result.exit_code == 0, result.output
        assert _payload(result.output)["applied"] is True
        assert server.records == 3
        again = self._run(tmp_path, server.client(), "--yes")
        assert again.exit_code == 0, again.output
        assert _payload(again.output)["outcomes"]["unchanged"] == 3
        assert server.records == 3

    def test_the_summary_says_why_files_were_skipped(self, tmp_path: Path) -> None:
        home = _codex_home(tmp_path)
        _write_session(home, "memories", OLD_FILE)
        _write_session(home, "memories_v2", NEW_FILE)
        result = self._run(tmp_path, FakeServer().client(), "--dry-run", json_out=False)
        assert result.exit_code == 0, result.output
        assert "3 files skipped: " in result.output
        for reason in ("1 empty", "1 symlink", f"1 {am.DUPLICATE_CODEX_COPY}"):
            assert reason in result.output

    def test_a_sync_follows_a_session_between_codex_folders_like_a_full_run(
        self, tmp_path: Path
    ) -> None:
        home = _codex_home(tmp_path)
        full, synced = FakeServer(), FakeServer()
        state_file = am.sync_state_path("team")
        moving = {"thread": "moving", "body": "moved between folders"}

        def check(step: str) -> list[str]:
            """Run both ways, and return the state of every copy of the session."""
            assert self._run(tmp_path, synced.client(), "--sync").exit_code == 0, step
            # The full run must not use or change what the sync recorded.
            kept = state_file.read_bytes()
            state_file.unlink()
            assert self._run(tmp_path, full.client(), "--yes").exit_code == 0, step
            state_file.write_bytes(kept)
            copies = [
                {key: (server.state(key), source["raw_content"]) for key, source in found.items()}
                for server, found in ((synced, synced.sources), (full, full.sources))
            ]
            assert copies[0] == copies[1], step
            return sorted(
                state for state, text in copies[0].values() if text.startswith(moving["body"])
            )

        def old(text: str = "") -> Path:
            stem = "2026-10-20T08-00-00-mv01-moved"
            return _write_session(
                home, "memories", stem, **{**moving, "body": moving["body"] + text}
            )

        def new(text: str = "") -> Path:
            stem = "2026-10-20T08-00-00-mv02-moving"
            body = {**moving, "body": moving["body"] + text}
            return _write_session(home, "memories_v2", stem, **body)

        config_store.update_context("team", sync_agent_memories=True)
        old()
        assert check("only the old folder") == ["active"]
        new()
        assert check("the new folder appears") == ["active", "superseded"]
        old().unlink()
        assert check("the old copy is pruned") == ["active", "superseded"]
        old()
        assert check("the old copy returns") == ["active", "superseded"]
        old().unlink()
        new(", then edited")
        assert check("the session goes on in the new folder") == ["active", "superseded"]

        # Another machine with only the old folder imported its copy again.
        for server in (full, synced):
            for source in server.sources.values():
                if source["raw_content"] == moving["body"]:
                    source["lifecycle"] = {"state": "active"}
        old()
        assert check("the old copy is back on the server") == ["active", "superseded"]

    def test_an_edit_whose_reply_was_lost_is_checked_again(self, tmp_path: Path) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        client = server.client()
        revise = client.correct_memory.side_effect
        during_write: list[int] = []

        async def lose_the_reply(source_id: str, **kwargs: Any) -> None:
            during_write.append(len(am.load_synced("team", SERVER).files))
            await revise(source_id, **kwargs)
            raise TIMED_OUT

        client.correct_memory = AsyncMock(side_effect=lose_the_reply)
        edited = CLAUDE_FEEDBACK + "\nAlso the bench.\n"
        assert self._run(tmp_path, client, "--sync", feedback=edited).exit_code == 1
        # A process killed here must not leave the old fingerprint behind either.
        assert during_write == [2]

        assert self._run(tmp_path, server.client(), "--sync").exit_code == 0
        assert not any("bench" in source["raw_content"] for source in server.sources.values())

    @pytest.mark.parametrize("contested", ["project_1", "unlinked"])
    def test_a_contested_copy_with_another_still_live_is_checked_again(
        self, tmp_path: Path, contested: str
    ) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        [attached] = [key for key in server.sources if "claude" in key]
        unattached = attached.replace(":project_1", ":unlinked")
        server.add(unattached, "earlier")
        disputed = server.sources[attached.replace("project_1", contested)]
        disputed["lifecycle"] = {"state": "contested"}
        assert self._run(tmp_path, server.client(), "--yes").exit_code == 0
        disputed["lifecycle"] = {"state": "active"}
        assert self._run(tmp_path, server.client(), "--sync").exit_code == 0
        assert server.state(unattached) == "superseded"

    def test_the_record_covers_only_the_files_the_last_run_saw(self, tmp_path: Path) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        assert len(am.load_synced("team", SERVER).files) == 3
        assert self._run(tmp_path, server.client(), "--yes", "--from", "codex").exit_code == 0
        assert len(am.load_synced("team", SERVER).files) == 2

    def test_a_run_that_lost_a_race_records_only_what_the_other_agrees_on(
        self, tmp_path: Path
    ) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        recorded = am.load_synced("team", SERVER)
        _, *agreed = sorted(recorded.files)
        client = server.client()
        blame = client.memory_blame.side_effect

        async def race(source_id: str) -> dict[str, Any]:
            # Another run is about to write one of these files.
            files = {key: recorded.files[key] for key in agreed}
            am.save_synced("team", replace(am.load_synced("team", SERVER), files=files))
            return await blame(source_id)

        client.memory_blame = AsyncMock(side_effect=race)
        assert self._run(tmp_path, client, "--yes").exit_code == 0
        assert sorted(am.load_synced("team", SERVER).files) == agreed

    def test_the_import_never_buffers_writes_and_restores_the_client(self, tmp_path: Path) -> None:
        client = FakeServer().client()
        client.buffer_writes = True
        seen: list[bool] = []
        store = client.remember_raw_memory.side_effect

        async def record(**kwargs: Any) -> dict[str, Any]:
            seen.append(client.buffer_writes)
            return await store(**kwargs)

        client.remember_raw_memory = AsyncMock(side_effect=record)
        result = self._run(tmp_path, client, "--yes")
        assert result.exit_code == 0, result.output
        assert seen == [False, False, False]
        assert client.buffer_writes is True

    def test_an_unknown_agent_is_refused(self, tmp_path: Path) -> None:
        result = CliRunner().invoke(app, ["ingest", "memories", "--from", "cursor"])
        assert result.exit_code == 1
        assert "Unknown agent" in result.output

    def test_a_dry_run_records_nothing_for_a_sync(self, tmp_path: Path) -> None:
        result = self._run(tmp_path, FakeServer().client(), "--dry-run")
        assert result.exit_code == 0, result.output
        assert am.load_synced("team", SERVER).files == {}

    def test_a_sync_does_nothing_until_the_context_keeps_memories_in_sync(
        self, tmp_path: Path
    ) -> None:
        server = FakeServer()
        client = server.client()
        result = self._run(tmp_path, client, "--sync")
        assert result.exit_code == 0, result.output
        assert "{" not in result.output
        client.memory_blame.assert_not_awaited()
        assert server.records == 0

    def test_keep_synced_turns_the_sync_on_and_a_quiet_sync_sends_no_requests(
        self, tmp_path: Path
    ) -> None:
        server = FakeServer()
        result = self._run(tmp_path, server.client(), "--yes", "--keep-synced")
        assert result.exit_code == 0, result.output
        context = config_store.get_context("team")
        assert context is not None
        assert context.sync_agent_memories is True

        client = server.client()
        again = self._run(tmp_path, client, "--sync")
        assert again.exit_code == 0, again.output
        assert _payload(again.output)["outcomes"]["unchanged"] == 3
        client._request.assert_not_awaited()
        client.memory_blame.assert_not_awaited()
        assert server.records == 3

    def test_a_sync_asks_the_server_only_about_the_file_that_changed(self, tmp_path: Path) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        client = server.client()
        result = self._run(
            tmp_path, client, "--sync", feedback=CLAUDE_FEEDBACK + "\nAlso the bench.\n"
        )
        assert result.exit_code == 0, result.output
        payload = _payload(result.output)
        assert payload["outcomes"]["updated"] == 1
        assert payload["outcomes"]["unchanged"] == 2
        sources = {call.args[0] for call in client.memory_blame.await_args_list}
        assert all(":claude-code:" in source for source in sources)

    def test_no_keep_synced_only_changes_the_setting(self, tmp_path: Path) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        client = server.client()
        result = self._run(tmp_path, client, "--no-keep-synced")
        assert result.exit_code == 0, result.output
        context = config_store.get_context("team")
        assert context is not None
        assert context.sync_agent_memories is False
        client.memory_blame.assert_not_awaited()

    def test_a_sync_still_counts_memories_pinned_elsewhere_as_elsewhere(
        self, tmp_path: Path
    ) -> None:
        server = FakeServer()
        pins = {REPO: "other"}
        first = self._run(tmp_path, server.client(), "--yes", "--keep-synced", pins=pins)
        assert first.exit_code == 0, first.output
        client = server.client()
        again = self._run(tmp_path, client, "--sync", pins=pins)
        assert again.exit_code == 0, again.output
        payload = _payload(again.output)
        assert payload["elsewhere"] == {"other": 2}
        assert payload["outcomes"]["unchanged"] == 1
        client._request.assert_not_awaited()
        client.memory_blame.assert_not_awaited()

    def test_a_failed_write_is_never_recorded_and_the_next_sync_retries_it(
        self, tmp_path: Path
    ) -> None:
        server = FakeServer()
        client = server.client()
        store = client.remember_raw_memory.side_effect

        async def refuse_profile(**kwargs: Any) -> dict[str, Any]:
            if kwargs["title"] == "Codex user profile":
                raise SibylClientError("boom", status_code=500)
            return await store(**kwargs)

        client.remember_raw_memory = AsyncMock(side_effect=refuse_profile)
        first = self._run(tmp_path, client, "--yes", "--keep-synced")
        assert _payload(first.output)["outcomes"]["failed"] == 1
        assert server.records == 2

        retry = server.client()
        again = self._run(tmp_path, retry, "--sync")
        assert again.exit_code == 0, again.output
        payload = _payload(again.output)
        assert payload["outcomes"]["created"] == 1
        assert payload["outcomes"]["unchanged"] == 2
        assert server.records == 3
        assert retry.memory_blame.await_count >= 1

    def test_a_context_moved_to_another_server_checks_every_file_again(
        self, tmp_path: Path
    ) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        config_store.update_context("team", server_url="https://other.example.com")
        moved = FakeServer()
        result = self._run(tmp_path, moved.client(), "--sync")
        assert result.exit_code == 0, result.output
        assert _payload(result.output)["outcomes"]["created"] == 3
        assert moved.records == 3

    @pytest.mark.parametrize("token", [None, "sk_live_opaque"], ids=["login", "API key"])
    @pytest.mark.parametrize("feedback", [CLAUDE_FEEDBACK, CLAUDE_FEEDBACK + "\nMore.\n"])
    def test_another_user_signed_in_checks_every_file_again(
        self, tmp_path: Path, feedback: str, token: str | None
    ) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        result = self._run(
            tmp_path, server.client(), "--sync", feedback=feedback, owner="user-2", token=token
        )
        assert result.exit_code == 0, result.output
        assert _payload(result.output)["outcomes"]["created"] == 3
        assert server.records == 6

    def test_a_key_that_names_nobody_has_the_server_say_whose_it_is(self, tmp_path: Path) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        client = server.client()
        result = self._run(tmp_path, client, "--sync", token="sk_live_opaque")
        assert _payload(result.output)["outcomes"]["unchanged"] == 3
        assert [call.args for call in client._request.await_args_list] == [("GET", "/auth/me")]
        client.memory_blame.assert_not_awaited()

    def test_a_sync_cut_off_partway_writes_nothing_and_keeps_what_it_settled(
        self, tmp_path: Path
    ) -> None:
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        recorded = am.load_synced("team", SERVER).files
        home = _codex_home(tmp_path)
        for number in range(12):
            _write_session(home, "memories", f"new-{number}", thread=f"thread-{number}")

        client = server.client()
        answer = client.memory_blame.side_effect

        async def answers_for_a_while(source_id: str) -> dict[str, Any]:
            if client.memory_blame.await_count > 15:
                raise TIMED_OUT
            return await answer(source_id)

        client.memory_blame = AsyncMock(side_effect=answers_for_a_while)
        result = self._run(tmp_path, client, "--sync")
        assert result.exit_code == 1, result.output
        client.remember_raw_memory.assert_not_awaited()
        assert am.load_synced("team", SERVER).files == recorded
        assert _payload(result.output)["outcomes"]["failed"] == 12

        again = self._run(tmp_path, server.client(), "--sync")
        assert _payload(again.output)["outcomes"]["created"] == 12

    def test_failures_are_not_reported_as_a_finished_import(self, tmp_path: Path) -> None:
        client = FakeServer().client()
        client.memory_blame = AsyncMock(side_effect=SibylClientError("Request timed out"))
        result = self._run(tmp_path, client, "--yes", json_out=False)
        assert result.exit_code == 1
        assert "3 memories failed; run the import again" in result.output
        assert "Imported agent memories" not in result.output
        assert "up to date" not in result.output

    def test_a_home_that_cannot_hold_a_record_still_imports(self, tmp_path: Path) -> None:
        server = FakeServer()
        config_store.update_context("team", sync_agent_memories=True)
        with patch.object(am, "save_synced", side_effect=READ_ONLY):
            result = self._run(tmp_path, server.client(), "--sync", json_out=False)
            by_hand = self._run(tmp_path, server.client(), "--yes", json_out=False)
        assert (result.exit_code, result.stdout) == (0, "")
        assert server.records == 3
        # Someone watching hears why the next sync will take longer.
        assert by_hand.exit_code == 0, by_hand.output
        assert "Could not save what was synced (Read-only file system)" in by_hand.output

    @pytest.mark.parametrize("mode", ["--sync", "--yes"])
    def test_a_record_that_cannot_be_updated_is_never_left_wrong(
        self, tmp_path: Path, mode: str
    ) -> None:
        # Writing an edit while the record still vouches for the old text would
        # make a later sync skip the file once the edit is taken back.
        server = FakeServer()
        assert self._run(tmp_path, server.client(), "--yes", "--keep-synced").exit_code == 0
        before = json.dumps(server.sources)
        edited = CLAUDE_FEEDBACK + "\nAlso the bench.\n"
        with patch.object(am, "save_synced", side_effect=READ_ONLY):
            quiet = self._run(tmp_path, server.client(), mode)
            result = self._run(tmp_path, server.client(), mode, feedback=edited, json_out=False)
        assert quiet.exit_code == 0, quiet.output
        assert result.exit_code == 1
        assert "nothing was imported" in " ".join(result.output.split())
        assert json.dumps(server.sources) == before
        assert self._run(tmp_path, server.client(), "--sync", feedback=edited).exit_code == 0
        assert any("bench" in source["raw_content"] for source in server.sources.values())

    def test_keep_synced_in_a_read_only_home_says_so_in_one_line(self, tmp_path: Path) -> None:
        with patch.object(config_store, "update_context", side_effect=READ_ONLY):
            result = self._run(tmp_path, FakeServer().client(), "--keep-synced", json_out=False)
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        assert "Cannot save the sync setting" in result.output

    def test_keep_synced_on_a_context_missing_from_the_config_is_an_error(
        self, tmp_path: Path
    ) -> None:
        with patch("sibyl_cli.ingest.resolve_client_context_name", return_value="gone"):
            result = CliRunner().invoke(app, ["ingest", "memories", "--keep-synced"])
        assert result.exit_code == 1
        assert "not found" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)


class TestFingerprint:
    def test_a_new_link_or_pin_changes_the_fingerprint(self) -> None:
        memory = _memory()

        def print_for(project: str | None, context: str | None) -> str:
            return am.fingerprint(
                memory,
                share=False,
                project_for_path=lambda _: project,
                context_for_path=lambda _: context,
            )

        base = print_for(None, None)
        assert print_for(None, None) == base
        assert print_for("project_1", None) != base
        assert print_for(None, "team") != base
        assert (
            am.fingerprint(
                memory,
                share=True,
                project_for_path=lambda _: None,
                context_for_path=lambda _: None,
            )
            != base
        )
