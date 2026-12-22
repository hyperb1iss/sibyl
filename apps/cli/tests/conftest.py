"""Keep CLI tests independent of the invoking shell's server credentials."""

from pathlib import Path

import pytest

from sibyl_cli import doctor, setup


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
    # These were computed from the real home when the modules were imported.
    claude = Path(home) / ".claude"
    monkeypatch.setattr(setup, "CLAUDE_HOOKS_DIR", claude / "hooks" / "sibyl")
    monkeypatch.setattr(setup, "CLAUDE_SETTINGS_FILE", claude / "settings.json")
    monkeypatch.setattr(doctor, "CLAUDE_SETTINGS_PATH", claude / "settings.json")
    # The recall resolver falls back to the legacy defaults.project setting in
    # ~/.sibyl/config.toml; a developer's real config must not decide whether
    # a test sees a refusal. Tests that need a legacy default patch it back in.
    monkeypatch.setattr("sibyl_cli.project_scope.get_default_project", lambda: "")
