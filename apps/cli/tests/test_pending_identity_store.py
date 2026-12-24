from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from sibyl_cli import auth_store


def test_verified_owner_cache_survives_refresh_but_not_new_login(tmp_path: Path) -> None:
    path = tmp_path / "auth.json"
    url = "http://server.test/api"
    owner = {
        "version": 1,
        "server_instance_id": str(uuid4()),
        "user_id": str(uuid4()),
        "organization_id": str(uuid4()),
        "credential": {
            "kind": "session",
            "api_key_id": None,
            "scopes": [],
            "project_ids": None,
            "memory_space_ids": None,
            "memory_scope_keys": None,
        },
    }
    auth_store.set_tokens(url, "first", path=path)
    scope = auth_store.get_pending_replay_scope(url, path)
    assert auth_store.cache_pending_replay_identity(url, "first", owner, path=path)
    auth_store.set_tokens(url, "refreshed", path=path, pending_replay_scope=scope)
    assert auth_store.read_server_credentials(url, path)["pending_replay_identity"] == owner
    auth_store.set_tokens(url, "new-login", path=path)
    assert "pending_replay_identity" not in auth_store.read_server_credentials(url, path)
    assert not auth_store.cache_pending_replay_identity(url, "refreshed", owner, path=path)
    assert "pending_replay_identity" not in auth_store.read_server_credentials(url, path)


def test_cached_ownership_cannot_leak_between_contexts(tmp_path: Path) -> None:
    path = tmp_path / "auth.json"
    url = "http://server.test/api"
    auth_store.set_tokens(url, "a", path=path, credential_scope="org-a")
    auth_store.set_tokens(url, "b", path=path, credential_scope="org-b")
    before = deepcopy(auth_store.read_auth_data(path))
    assert not auth_store.cache_pending_replay_identity(
        url, "a", {"user_id": "not-the-current-token"}, path=path, credential_scope="org-b"
    )
    assert auth_store.read_auth_data(path) == before


def test_naming_the_owner_of_a_shared_login_does_not_sign_the_context_out(tmp_path: Path) -> None:
    path = tmp_path / "auth.json"
    url = "http://server.test/api"
    owner = {"user_id": "the-owner"}
    auth_store.set_tokens(url, "shared", "refresh", path=path)

    assert auth_store.cache_pending_replay_identity(
        url, "shared", owner, path=path, credential_scope="org-a"
    )

    for scope in ("org-a", "org-b", None):
        login = auth_store.read_server_credentials(url, path, credential_scope=scope)
        assert (login["access_token"], login["pending_replay_identity"]) == ("shared", owner)


def test_a_context_entry_without_a_token_is_not_a_login(tmp_path: Path) -> None:
    """Earlier versions left entries that held nothing but the owner."""
    path = tmp_path / "auth.json"
    url = "http://server.test/api"
    auth_store.set_tokens(url, "shared", "refresh", path=path)
    auth_store.write_server_credentials(
        url, {"pending_replay_identity": {}}, path, credential_scope="org-a"
    )

    assert auth_store.get_access_token(url, path, credential_scope="org-a") == "shared"
