"""Keep CLI tests independent of the invoking shell's server credentials."""

import pytest


@pytest.fixture(autouse=True)
def isolated_cli_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    for variable in ("SIBYL_API_URL", "SIBYL_AUTH_TOKEN", "SIBYL_CONTEXT"):
        monkeypatch.delenv(variable, raising=False)
    # Credential renewal rewrites ~/.sibyl/auth.json, so a test that stubs the
    # lock but not the store would rewrite the developer's own login unlocked.
    home = str(tmp_path_factory.mktemp("home"))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    # The recall resolver falls back to the legacy defaults.project setting in
    # ~/.sibyl/config.toml; a developer's real config must not decide whether
    # a test sees a refusal. Tests that need a legacy default patch it back in.
    monkeypatch.setattr("sibyl_cli.project_scope.get_default_project", lambda: "")
