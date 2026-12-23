"""`sibyl update`: the CLI first, then the server, the skill and the hook."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from sibyl_cli import config_store, connect, update
from sibyl_cli import docker as docker_module
from sibyl_cli.main import app
from sibyl_cli.skill import default_skill_roots, install_canonical_skill

from .conftest import FakeDocker
from .test_docker_runtime import API, install, managed, rewrite, text


def run(*args: str) -> Any:
    return CliRunner().invoke(app, ["update", *args])


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, docker: FakeDocker) -> SimpleNamespace:
    """A machine with CLI 1.7.0 from uv, PyPI on 1.7.0, and no server configured."""
    state = SimpleNamespace(source="uv", current="1.7.0", latest="1.7.0", docker=docker)
    monkeypatch.setattr(update, "installed_from", lambda: state.source)
    monkeypatch.setattr(
        update, "distribution", lambda _name: SimpleNamespace(version=state.current)
    )
    monkeypatch.setattr(docker_module, "package_version", lambda _name: state.current)
    monkeypatch.setattr(update, "get_latest_cli_version", lambda: state.latest)
    monkeypatch.setattr(update, "get_server_version", lambda: None)
    return state


# ============================================================================
# The CLI
# ============================================================================


@pytest.mark.parametrize(
    ("direct_url", "receipt", "expected"),
    [
        ({"dir_info": {"editable": True}}, True, "source"),
        ({"dir_info": {}}, True, "uv"),
        (None, True, "uv"),
        (None, False, "other"),
    ],
)
def test_how_the_cli_was_installed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    direct_url: dict[str, Any] | None,
    *,
    receipt: bool,
    expected: str,
) -> None:
    recorded = json.dumps(direct_url) if direct_url is not None else None
    monkeypatch.setattr(
        update, "distribution", lambda _name: SimpleNamespace(read_text=lambda _file: recorded)
    )
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    if receipt:
        (tmp_path / "uv-receipt.toml").touch()

    assert update.installed_from() == expected


def test_a_checkout_updates_itself(machine: SimpleNamespace) -> None:
    machine.source, machine.latest = "source", "1.8.0"

    result = run("--yes")

    assert result.exit_code == 0
    assert "git pull && moon run install-dev" in text(result)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(200, json={"info": {"version": "1.8.0"}}), "1.8.0"),
        (httpx.Response(200, json={}), None),
        (httpx.Response(200, text="<html>"), None),
        (httpx.Response(503), None),
        (httpx.ConnectError("offline"), None),
    ],
)
def test_asking_pypi_never_fails_the_command(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response | Exception, expected: str | None
) -> None:
    def get(url: str, **_kwargs: object) -> httpx.Response:
        if isinstance(response, Exception):
            raise response
        response.request = httpx.Request("GET", url)
        return response

    monkeypatch.setattr(httpx, "get", get)

    assert update.get_latest_cli_version() == expected


def test_a_new_cli_does_the_rest_itself(
    machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Its own code writes the compose file, the skill and the hook, not the old one's."""
    machine.latest = "1.8.0"
    deployment = install(machine.docker)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    script = tmp_path / "bin" / "sibyl"
    script.parent.mkdir()
    script.touch()
    ran: list[list[str]] = []

    def answer(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[0] == "docker":
            return machine.docker(cmd, **kwargs)
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 5 if cmd[0] == str(script) else 0, "", "")

    monkeypatch.setattr(subprocess, "run", answer)

    result = run("--yes")

    assert ran == [
        ["uv", "tool", "upgrade", "sibyl-dev"],
        [str(script), "update", "--yes", "--skip-cli"],
    ]
    # What the new version says is the outcome.
    assert result.exit_code == 5
    assert "1.6.0 → 1.8.0" in text(result)
    assert deployment.pinned_tag() == "1.6.0" and machine.docker.calls == []


def test_a_failed_cli_upgrade_changes_nothing_else(
    machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.latest = "1.8.0"
    ran: list[list[str]] = []

    def answer(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[Any]:
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "no network")

    monkeypatch.setattr(subprocess, "run", answer)

    result = run("--yes")

    assert result.exit_code == 1
    assert "Nothing else was changed" in text(result) and "no network" in text(result)
    assert ran == [["uv", "tool", "upgrade", "sibyl-dev"]]


def test_a_cli_uv_did_not_install_is_left_to_its_installer(
    machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.source, machine.latest = "other", "1.8.0"
    monkeypatch.setattr(connect, "upgrade_command", lambda: "brew upgrade sibyl")
    deployment = install(machine.docker)

    result = run("--yes")

    assert result.exit_code == 0, result.output
    assert "1.8.0 is out: brew upgrade sibyl" in text(result)
    # The server follows the CLI that is installed, never the one that is out.
    assert deployment.api_tag() == "1.7.0"


# ============================================================================
# The server this CLI talks to
# ============================================================================


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.Response(200, json={"version": "1.2.0"}), "1.2.0"),
        (httpx.Response(200, json={}), None),
        (httpx.Response(404, json={"version": "1.2.0"}), None),
        (httpx.Response(503, json={"version": "1.2.0"}), None),
        (httpx.ConnectError("connection refused"), None),
    ],
)
def test_the_configured_server_is_asked_for_its_version(
    monkeypatch: pytest.MonkeyPatch, answer: httpx.Response | Exception, expected: str | None
) -> None:
    def get(url: str, **_kwargs: object) -> httpx.Response:
        assert url == "https://sibyl.test/api/health"
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(config_store, "get_effective_server_url", lambda: "https://sibyl.test/")
    monkeypatch.setattr(httpx, "get", get)

    assert update.get_server_version() == expected


def test_no_configured_server_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_store, "get_effective_server_url", lambda: "")

    assert update.get_server_version() is None


def test_a_server_ahead_of_the_cli_is_pointed_out(
    machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update, "get_server_version", lambda: "1.9.0")

    assert "1.9.0 (newer than this CLI)" in text(run("--check"))


# ============================================================================
# The server on this machine
# ============================================================================


@pytest.mark.parametrize("name", ["docker", "local"])
def test_a_running_server_moves_to_this_clis_version(machine: SimpleNamespace, name: str) -> None:
    deployment = install(machine.docker, name)

    checked = run("--check")
    assert checked.exit_code == 0, checked.output
    assert "1.6.0 → 1.7.0" in text(checked) and "sibyl update" in text(checked)
    assert machine.docker.calls == []

    result = run("--yes")
    assert result.exit_code == 0, result.output
    assert deployment.api_tag() == "1.7.0"


def test_a_failed_server_upgrade_fails_the_command(machine: SimpleNamespace) -> None:
    install(machine.docker)
    machine.docker.fail = {"pull --quiet"}

    result = run("--yes")

    assert result.exit_code == 1
    assert "The server is unchanged" in text(result)


@pytest.mark.parametrize(
    ("setup", "says"),
    [
        ("stopped", "stopped; `sibyl docker upgrade` starts it on 1.7.0"),
        ("api-stopped", "stopped; `sibyl docker upgrade` starts it on 1.7.0"),
        ("silent-docker", "Docker did not answer; left alone"),
        ("newer", "1.8.0"),
        ("custom-tag", "main"),
        ("own-image", "an image of your own; left alone"),
        ("someone-elses", "stopped"),
    ],
)
def test_a_server_update_should_not_touch_stays_as_it_is(
    machine: SimpleNamespace, setup: str, says: str
) -> None:
    docker = machine.docker
    tag = {"newer": "1.8.0", "custom-tag": "main"}.get(setup, "1.6.0")
    running = setup not in {"stopped", "someone-elses"}
    deployment = install(docker, tag=tag, running=running)
    if setup == "api-stopped":
        docker.containers = [one for one in docker.containers if one[1] != "api"]
    elif setup == "own-image":
        rewrite(deployment, "api", image="registry.example/sibyl-api:1.6.0")
    elif setup == "silent-docker":
        docker.answers = False
    elif setup == "someone-elses":
        docker.containers = [("/srv/compose.yml", "api", "sibyl-api:1.6.0", "sibyl-api")]

    result = run("--yes")

    assert result.exit_code == 0, result.output
    assert says in text(result)
    assert docker.calls == [] and deployment.pinned_tag() == tag


@pytest.mark.parametrize("missing", ["pypi", "deployment"])
def test_what_could_not_be_checked_is_never_called_up_to_date(
    machine: SimpleNamespace, missing: str
) -> None:
    if missing == "pypi":
        machine.latest = None
    else:
        install(machine.docker, "docker", running=False)
        install(machine.docker, "local", running=False)

    result = run("--yes")

    assert result.exit_code == 1
    assert "may not be up to date" in text(result)
    assert "Everything is up to date" not in result.output
    assert machine.docker.calls == []


@pytest.mark.parametrize("meanwhile", ["upgraded", "stopped", "replaced"])
def test_a_server_that_changed_during_the_question_is_not_touched(
    machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    docker = machine.docker
    deployment = install(docker)
    if meanwhile == "replaced":
        # The same version, in the folder of an older CLI.
        other = install(docker, "local", running=False)

    def confirm(*_args: object, **_kwargs: object) -> bool:
        if meanwhile != "upgraded":
            docker.stop(deployment.compose_file)
        if meanwhile == "replaced":
            docker.run(other.compose_file)
        elif meanwhile == "upgraded":
            rewrite(deployment, "api", image=f"{API}:1.8.0")
            docker.run(deployment.compose_file)
        return True

    monkeypatch.setattr(update.typer, "confirm", confirm)

    result = run()

    assert result.exit_code == 1
    assert "The Docker server changed" in text(result)
    assert docker.calls == []


def test_a_development_cli_moves_no_server(machine: SimpleNamespace) -> None:
    machine.current = "1.8.0.dev3"
    install(machine.docker)

    assert run("--yes").exit_code == 0
    assert machine.docker.calls == []


def test_a_held_surrealdb_is_reported_and_never_crossed(machine: SimpleNamespace) -> None:
    deployment = install(machine.docker)
    config = deployment.config()
    config["services"]["surrealdb"]["image"] = managed("v3.2.4")
    config["services"]["surrealdb"]["command"][-1] = "rocksdb:///data/sibyl.db"
    deployment.write(config)

    result = run("--yes")

    assert result.exit_code == 0, result.output
    assert "SurrealDB stays on v3.2.4" in text(result)
    assert "`sibyl docker upgrade --surreal-major` moves it to v4.0.1" in text(result)
    assert deployment.api_tag() == "1.7.0"
    assert deployment.service("surrealdb")["image"] == managed("v3.2.4")

    # The API is current now, and there is still something to do.
    after = run("--check")
    assert "SurrealDB stays on v3.2.4" in text(after)
    assert "Everything is up to date" not in after.output


# ============================================================================
# The skill and the hook
# ============================================================================


@pytest.fixture
def installed_agent_files(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The skill and the hook, as an older version left them."""
    (Path.home() / ".claude").mkdir()
    (Path.home() / ".claude" / "settings.json").write_text("{}")
    install_canonical_skill()
    assert connect.ensure_hook().ok
    files = [root / "sibyl" / "SKILL.md" for root in default_skill_roots()]
    files.append(connect.setup.CLAUDE_HOOKS_DIR / "session-start.py")
    for file in files:
        file.write_text("from an older version\n")
    return files


def test_old_agent_files_are_replaced(
    machine: SimpleNamespace, installed_agent_files: list[Path]
) -> None:
    assert "skill and hook from an older version" in text(run("--check"))

    result = run("--yes")

    assert result.exit_code == 0, result.output
    assert not [f for f in installed_agent_files if "older version" in f.read_text()]
    assert "Everything is up to date" in run().output


def test_agent_files_nobody_installed_are_not_added(machine: SimpleNamespace) -> None:
    """`setup --no-hooks` is a choice, and `update` keeps it."""
    (Path.home() / ".claude").mkdir()
    settings = Path.home() / ".claude" / "settings.json"
    settings.write_text("{}")

    result = run("--yes")

    assert result.exit_code == 0
    assert "Everything is up to date" in result.output
    assert settings.read_text() == "{}"
    assert not any((root / "sibyl").exists() for root in default_skill_roots())


def test_a_failed_refresh_fails_the_command_after_the_server(
    machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, installed_agent_files: list[Path]
) -> None:
    deployment = install(machine.docker)
    failed = connect.Step("Skill", False, "cannot write")
    monkeypatch.setattr(connect, "ensure_skill", lambda: failed)

    result = run("--yes")

    assert result.exit_code == 1
    assert "cannot write" in result.output
    assert deployment.api_tag() == "1.7.0"


def test_declining_changes_nothing(
    machine: SimpleNamespace, installed_agent_files: list[Path]
) -> None:
    result = CliRunner().invoke(app, ["update"], input="n\n")

    assert result.exit_code == 1
    assert all("older version" in file.read_text() for file in installed_agent_files)
