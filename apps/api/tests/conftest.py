"""Pytest configuration and fixtures."""

import os
import re
import subprocess
from collections import defaultdict
from collections.abc import Generator
from pathlib import Path
from uuid import UUID

import pytest

from sibyl_core.backends.surreal.compact_cbor import install_compact_cbor
from sibyl_core.pytest_stores import (
    auth_client_with_tables,
    content_client_with_tables,
    graph_stores_with_tables,
)

# Raw SDK connections opened by tests speak the wire format Sibyl's own do.
install_compact_cbor()


_SHARED_STATE = pytest.StashKey[dict[str, tuple[object, dict[str, object]]]]()


def _shared_state() -> dict[str, tuple[object, dict[str, object]]]:
    """The settings, the environment and the runtime ports that every test in this process shares."""
    from sibyl import config
    from sibyl_core import config as core_config, runtime_ports

    environment = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    return {
        "sibyl.config.settings": (config.settings, dict(vars(config.settings))),
        "sibyl_core.config.core_config": (
            core_config.core_config,
            dict(vars(core_config.core_config)),
        ),
        "os.environ": (os.environ, environment),
        # By type, because a reset installs another audit port of the same kind.
        "sibyl_core.runtime_ports": (
            runtime_ports,
            {
                name: type(port)
                for name, port in vars(runtime_ports).items()
                if name.endswith(("_port", "_resolver", "_announcer")) and name.startswith("_")
            },
        ),
    }


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None]:
    if _SHARED_STATE not in item.config.stash:
        item.config.stash[_SHARED_STATE] = _shared_state()
    return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None]:
    """Fail the file that leaves changed settings behind, not the tests that then meet them.

    A fixture of a whole file may change them until its last test is done.
    """
    if nextitem is not None and nextitem.path == item.path:
        return (yield)
    before = item.config.stash[_SHARED_STATE]
    del item.config.stash[_SHARED_STATE]
    result = yield
    after = _shared_state()
    left = [
        f"{name} ({', '.join(sorted(changed)) or 'another object'})"
        for name, (instance, values) in before.items()
        if (changed := _changed(values, after[name][1])) or instance is not after[name][0]
    ]
    assert not left, f"{item.path.name} left {'; '.join(left)} changed: use monkeypatch"
    return result


def _changed(before: dict[str, object], after: dict[str, object]) -> set[str]:
    return {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}


@pytest.fixture(autouse=True)
def keep_test_process_gc_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # Lifespan tests run the server's startup in this process; freezing the
    # test heap there would keep every later test's garbage for good.
    monkeypatch.setattr("sibyl.gc_tuning.tune_gc_for_long_running_process", lambda: None)


@pytest.fixture(autouse=True)
def disable_raw_memory_auto_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sibyl_core.services.content_models.configured_raw_memory_embedding_provider",
        lambda: None,
    )


@pytest.fixture(autouse=True)
def reset_vector_lane_readiness() -> None:
    # Lane verdicts and schema facts are cached per process; one test's plane
    # state or schema must not decide another test's lanes.
    from sibyl_core.services.content_documents import reset_document_chunk_count_cache
    from sibyl_core.services.embedding_lane_readiness import reset_lane_readiness_cache
    from sibyl_core.services.graph_client import reset_graph_schema_facts

    reset_lane_readiness_cache()
    reset_document_chunk_count_cache()
    reset_graph_schema_facts()


@pytest.fixture(autouse=True)
def forget_shared_content_client(monkeypatch: pytest.MonkeyPatch) -> None:
    # The process keeps one content client, whose sockets belong to the event
    # loop of the test that opened it. The next test opens its own.
    from sibyl.persistence.surreal import auth, content
    from sibyl_core.services import content_client

    for module in (content, content_client):
        monkeypatch.setattr(module._shared_content_client_state, "client", None)
        content_client_with_tables(monkeypatch, module)
    auth_client_with_tables(monkeypatch, auth)
    graph_stores_with_tables(monkeypatch)


@pytest.fixture(autouse=True)
def reset_auth_hot_path_caches() -> None:
    # Request-time auth memoizes per process; a verdict reached in one test
    # must not be served to the next.
    from sibyl.auth.api_key_cache import verified_api_key_cache
    from sibyl.persistence.surreal.auth_runtime._common import reset_server_instance_id_cache
    from sibyl.persistence.surreal.auth_runtime.api_keys import reset_last_used_writes

    verified_api_key_cache.clear()
    reset_last_used_writes()
    reset_server_instance_id_cache()


def _auth_columns() -> dict[str, set[str]]:
    from sibyl_core.backends.surreal import auth_schema

    definitions = "\n".join(v for v in vars(auth_schema).values() if isinstance(v, str))
    columns: dict[str, set[str]] = defaultdict(set)
    for name, table in re.findall(
        r"DEFINE FIELD\s+(?:IF NOT EXISTS\s+|OVERWRITE\s+)?([\w.*]+)\s+ON\s+(\w+)", definitions
    ):
        columns[table].add(name.partition(".")[0])
    return columns


@pytest.fixture(autouse=True)
def refuse_unknown_auth_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse an auth record with a column its table lacks, as a SurrealDB server does.

    The embedded engine drops such a column without a word and a stubbed client
    takes anything, so a write that always fails in production passes here.
    """
    from sibyl.persistence.surreal.auth_runtime._common import _SurrealRepository

    replace_record = _SurrealRepository.replace_record

    async def strict(
        self: _SurrealRepository, table: str, *, uuid: UUID, record: dict[str, object]
    ) -> dict[str, object]:
        unknown = record.keys() - _AUTH_COLUMNS[table] - {"id"}
        assert not unknown, f"{table} has no column {sorted(unknown)}"
        return await replace_record(self, table, uuid=uuid, record=record)

    monkeypatch.setattr(_SurrealRepository, "replace_record", strict)


_AUTH_COLUMNS = _auth_columns()


# =============================================================================
# Git Repository Fixtures
# =============================================================================


@pytest.fixture
def tmp_git_repo(tmp_path: Path) -> Generator[Path]:
    """Create a temporary git repository.

    Yields:
        Path to an initialized git repo with one commit.
    """
    repo_path = tmp_path / "test_repo"
    repo_path.mkdir()

    # Initialize
    subprocess.run(["git", "init"], cwd=repo_path, check=True, capture_output=True)  # noqa: S607
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],  # noqa: S607
        cwd=repo_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],  # noqa: S607
        cwd=repo_path,
        check=True,
        capture_output=True,
    )

    # Initial commit
    (repo_path / "README.md").write_text("# Test Repository\n")
    subprocess.run(["git", "add", "."], cwd=repo_path, check=True, capture_output=True)  # noqa: S607
    subprocess.run(
        ["git", "commit", "-m", "Initial commit"],  # noqa: S607
        cwd=repo_path,
        check=True,
        capture_output=True,
    )

    return repo_path


# =============================================================================
# Sample Data Fixtures
# =============================================================================


@pytest.fixture
def sample_pattern() -> dict[str, object]:
    """Return a sample pattern for testing."""
    return {
        "id": "pattern-001",
        "entity_type": "pattern",
        "name": "Error Boundary Pattern",
        "description": "Wrap risky operations in error boundaries",
        "category": "error-handling",
        "languages": ["python", "typescript"],
    }


@pytest.fixture
def sample_rule() -> dict[str, object]:
    """Return a sample sacred rule for testing."""
    return {
        "id": "rule-001",
        "entity_type": "rule",
        "name": "Never commit secrets",
        "description": "API keys, passwords, and credentials must never be committed",
        "severity": "error",
        "enforcement": "pre-commit",
    }


@pytest.fixture
def scripted_membership_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Write memberships with the bare CREATE, for tests whose fake clients script every query.

    Handle choice reads users and memberships first; tests of the code around
    a membership write answer only the queries they script, and handles have
    their own tests against real stores.
    """
    from sibyl.persistence.surreal import auth, organization_runtime
    from sibyl.persistence.surreal.auth_runtime import _common, bots, login

    async def create(client, record):
        return await client.execute_query(
            "CREATE organization_members CONTENT $record;", record=dict(record)
        )

    async def first_handle(client, user_id):
        return "owner"

    async def retire(client, *, user_id, organization_id=None):
        return None

    for module in (auth, organization_runtime, _common, bots, login):
        monkeypatch.setattr(module, "create_membership", create)
    for module in (auth, organization_runtime, bots):
        monkeypatch.setattr(module, "retire_member_handles", retire)
    monkeypatch.setattr(organization_runtime, "first_member_handle", first_handle)
