"""The Docker server: `sibyl up`, `sibyl down` and `sibyl docker`, against a fake Docker."""

from __future__ import annotations

import fcntl
import io
import json
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from sibyl_cli import containers, docker_storage, host
from sibyl_cli import docker as docker_module
from sibyl_cli.docker import Deployment
from sibyl_cli.docker_storage import (
    SURREAL_IMAGE,
    SURREAL_IMAGE_REFERENCE,
    SURREAL_STORAGE_ENV,
    SURREAL_STORE_PATH,
    held_surreal_tag,
    shipped_surreal_tag,
    upgraded_surreal_image,
)
from sibyl_cli.main import app
from sibyl_core.backends.surreal.server_version import SURREAL_STORE_GUARD

from .conftest import FakeDocker

API = "ghcr.io/hyperb1iss/sibyl-api"
OLD_KEY = "A" * 43 + "="


def sibyl(*args: str, input: str | None = None) -> Any:
    return CliRunner().invoke(app, list(args), input=input)


def text(result: Any) -> str:
    """The output on one line, so a wrapped sentence still matches."""
    return " ".join(result.output.split())


@pytest.fixture(autouse=True)
def cli_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docker_module, "package_version", lambda _name: "1.7.0")


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []
    monkeypatch.setattr(docker_module.webbrowser, "open", urls.append)
    return urls


def folder(name: str = "docker") -> Deployment:
    return Deployment(Path.home() / ".sibyl" / name)


def install(
    docker: FakeDocker,
    name: str = "docker",
    *,
    tag: str = "1.6.0",
    running: bool = True,
    settings_key: bool = True,
) -> Deployment:
    """A server the 1.6.0 CLI set up, in the folder and with the file it used."""
    deployment = folder(name)
    deployment.directory.mkdir(parents=True)
    written = (Path(__file__).parent / "fixtures" / f"compose-1.6-{name}.yml").read_text()
    deployment.compose_file.write_text(written.replace(":1.6.0", f":{tag}"))
    key = f"SIBYL_SETTINGS_KEY={'0' * 64}\n" if settings_key else ""
    deployment.env_file.write_text(f"SIBYL_SURREAL_PASSWORD=pw\nSIBYL_JWT_SECRET=jwt\n{key}")
    if running:
        docker.run(deployment.compose_file)
    return deployment


def rewrite(deployment: Deployment, service: str, **changes: Any) -> None:
    config = deployment.config()
    config["services"][service].update(changes)
    deployment.write(config)


def settings_keys(deployment: Deployment) -> list[str]:
    return re.findall(r"^SIBYL_SETTINGS_KEY=(.*)$", deployment.env_file.read_text(), re.MULTILINE)


# ============================================================================
# The compose file `sibyl up` writes
# ============================================================================


def test_the_default_server_is_an_api_a_web_app_and_a_database() -> None:
    services = docker_module.compose_config(image_tag="1.0.0-rc.1")["services"]

    assert set(services) == {"api", "web", "surreal-init", "surrealdb"}
    assert services["api"]["image"] == f"{API}:1.0.0-rc.1"
    assert services["web"]["image"] == "ghcr.io/hyperb1iss/sibyl-web:1.0.0-rc.1"
    # Only this machine can reach any of them.
    assert services["api"]["ports"] == ["127.0.0.1:3334:3334"]
    assert services["web"]["ports"] == ["127.0.0.1:3337:3337"]
    assert services["surrealdb"]["ports"] == ["127.0.0.1:8000:8000"]
    environment = services["api"]["environment"]
    assert environment["SIBYL_COORDINATION_BACKEND"] == "local"
    # Production turns password sign-in off, and this server has no other way in.
    assert environment["SIBYL_LOCAL_AUTH_ENABLED"] == "true"
    # A model set here would lock the model setting in the web app.
    assert not [key for key in environment if key.startswith("SIBYL_LLM")]
    assert environment["SIBYL_ANTHROPIC_API_KEY"] == "${SIBYL_ANTHROPIC_API_KEY:-}"


def test_a_client_is_sent_to_sign_in_where_the_api_answers() -> None:
    """The web app's port, where people open Sibyl, forwards none of the OAuth paths."""
    api = docker_module.compose_config(image_tag="1.7.0", api_port=4334, web_port=4337)["services"][
        "api"
    ]

    assert api["ports"] == ["127.0.0.1:4334:3334"]
    assert api["environment"]["SIBYL_SERVER_URL"] == "http://localhost:4334"
    assert api["environment"]["SIBYL_PUBLIC_URL"] == "http://localhost:4337"


def test_a_worker_shares_the_apis_queue_database_and_keys() -> None:
    config = docker_module.compose_config(image_tag="1.7.0", with_worker=True)
    api, worker = (config["services"][name] for name in ("api", "worker"))

    assert "valkey" in config["services"]
    for key in (
        "SIBYL_COORDINATION_BACKEND",
        "SIBYL_REDIS_HOST",
        "SIBYL_REDIS_PORT",
        "SIBYL_SURREAL_URL",
        "SIBYL_SURREAL_PASSWORD",
        # Both decrypt the same stored settings and verify the same tokens.
        "SIBYL_SETTINGS_KEY",
        "SIBYL_JWT_SECRET",
        "SIBYL_ANTHROPIC_API_KEY",
    ):
        assert api["environment"][key] == worker["environment"][key]
    assert api["environment"]["SIBYL_COORDINATION_BACKEND"] == "redis"
    assert api["environment"]["SIBYL_REDIS_HOST"] == "valkey"
    assert api["image"] == worker["image"] == f"{API}:1.7.0"
    # The worker refuses to idle beside a local API, and reports its own health.
    assert worker["command"] == ["sibyld", "worker", "--require-redis"]
    assert worker["healthcheck"]["test"] == ["CMD", "sibyld", "worker", "--check"]


def test_a_fresh_database_runs_surrealdb_4_on_a_surrealkv_store() -> None:
    surrealdb = docker_module.compose_config(image_tag="1.7.0")["services"]["surrealdb"]

    assert SURREAL_IMAGE == "surrealdb/surrealdb:v4.0.1"
    assert surrealdb["image"] == SURREAL_IMAGE_REFERENCE
    assert surrealdb["command"][-1] == SURREAL_STORE_PATH == "surrealkv:///data/sibyl.db"
    assert surrealdb["environment"] == SURREAL_STORAGE_ENV
    # Nothing listens while 4.0 converts a store; start-period failures do not count.
    assert surrealdb["healthcheck"]["start_period"] == "10m"


def test_the_volume_initializer_drops_every_right_it_does_not_need() -> None:
    services = docker_module.compose_config(image_tag="1.7.0")["services"]
    initializer, database = services["surreal-init"], services["surrealdb"]
    shell, flag, script = initializer["command"]

    assert (shell, flag) == ("sh", "-c")
    # The guard runs first, with every `$` doubled so Compose leaves it alone.
    assert script == SURREAL_STORE_GUARD.replace("$", "$$") + "chown 65532:65532 /data"
    assert re.search(r"(?<!\$)\$(?!\$)", script.replace("$$", "")) is None
    assert initializer["environment"] == {
        "SURREAL_IMAGE": SURREAL_IMAGE_REFERENCE,
        "SURREAL_STORE": SURREAL_STORE_PATH,
    }
    assert initializer["user"] == "0:0"
    assert initializer["network_mode"] == "none"
    assert initializer["cap_drop"] == ["ALL"]
    assert initializer["cap_add"] == ["CHOWN"]
    assert initializer["read_only"] is True
    assert "user" not in database
    assert database["depends_on"]["surreal-init"] == {"condition": "service_completed_successfully"}
    assert database["volumes"] == initializer["volumes"]
    assert database["volumes"] == [
        {
            "type": "volume",
            "source": "sibyl_surreal",
            "target": "/data",
            "volume": {"nocopy": True},
        }
    ]


@pytest.mark.parametrize("status", [200, 503])
def test_the_api_healthcheck_fails_until_the_api_is_ready(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    def get(url: str, **kwargs: object) -> httpx.Response:
        assert url == "http://localhost:3334/api/health/ready"
        assert kwargs == {"trust_env": False}
        return httpx.Response(status, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    healthcheck = docker_module.compose_config(image_tag="1.7.0")["services"]["api"]["healthcheck"]
    # The first start on a new SurrealDB major rebuilds every index before it
    # serves; web waits on this check and must not give up meanwhile.
    assert healthcheck["start_period"] == "10m"
    if status == 503:
        with pytest.raises(httpx.HTTPStatusError):
            exec(healthcheck["test"][-1])
    else:
        exec(healthcheck["test"][-1])


def test_docker_compose_accepts_the_file(tmp_path: Path) -> None:
    program = shutil.which("docker")
    if program is None or subprocess.run([program, "compose", "version"], check=False).returncode:
        pytest.skip("docker compose is not available")
    deployment = Deployment(tmp_path)
    docker_module.write_env_file(deployment, {})
    deployment.write(docker_module.compose_config(image_tag="1.7.0", with_worker=True))

    result = subprocess.run(
        deployment.compose_command(["config", "--quiet"]),
        capture_output=True,
        text=True,
        check=False,
    )

    assert (result.returncode, result.stderr) == (0, "")


# ============================================================================
# sibyl up
# ============================================================================


def test_the_first_up_writes_the_server_and_starts_it(
    docker: FakeDocker, opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-shell")

    result = sibyl("up")

    assert result.exit_code == 0, result.output
    deployment = folder()
    assert deployment.pinned_tag() == "1.7.0"
    env = deployment.env_file.read_text()
    password = re.search(r"^SIBYL_SURREAL_PASSWORD=(\S+)$", env, re.MULTILINE)
    # SurrealDB takes a password that starts with a dash for an option, and exits.
    assert password and re.fullmatch("[0-9a-f]{64}", password[1])
    assert len(settings_keys(deployment)[0]) == 64
    assert "SIBYL_ANTHROPIC_API_KEY=sk-from-shell\n" in env
    assert deployment.env_file.stat().st_mode & 0o777 == 0o600
    assert docker.calls == ["up -d"]
    assert opened == ["http://localhost:3337"]
    output = text(result)
    assert "Sibyl 1.7.0 is running" in output
    assert "sibyl setup http://localhost:3334" in output
    assert password[1] not in output and "sk-from-shell" not in output


def test_the_first_up_takes_its_choices(docker: FakeDocker) -> None:
    result = sibyl(
        *("up", "--no-browser", "--pull", "--tag", "1.6.0", "--api-port", "4444"),
        *("--web-port", "4447", "--surreal-port", "9000", "--with-worker"),
    )

    assert result.exit_code == 0, result.output
    services = folder().config()["services"]
    assert services["worker"]["image"] == f"{API}:1.6.0"
    assert services["surrealdb"]["ports"] == ["127.0.0.1:9000:8000"]
    assert docker.calls == ["pull --quiet", "up -d"]
    output = text(result)
    assert "http://localhost:4447" in output
    assert "sibyl setup http://localhost:4444" in output
    # It runs what was asked for, and says how to move it.
    assert "sibyl docker upgrade" in output


def test_a_later_up_starts_the_server_as_it_is(docker: FakeDocker, opened: list[str]) -> None:
    deployment = install(docker, running=False)
    secrets = deployment.env_file.read_bytes()
    images = [service["image"] for service in deployment.config()["services"].values()]

    result = sibyl("up")

    assert result.exit_code == 0, result.output
    assert deployment.env_file.read_bytes() == secrets
    services = deployment.config()["services"]
    assert [service["image"] for service in services.values()] == images
    written = deployment.compose_file.read_bytes()
    assert sibyl("up").exit_code == 0
    assert deployment.compose_file.read_bytes() == written
    docker.calls.pop()
    assert "Sibyl 1.6.0 is running" in result.output
    assert "This CLI is 1.7.0" in result.output
    assert opened == ["http://localhost:3337"]
    # Running it again changes nothing and does not open another browser tab.
    assert sibyl("up").exit_code == 0
    assert opened == ["http://localhost:3337"]


def test_options_for_the_first_start_are_refused_later(docker: FakeDocker) -> None:
    install(docker)

    result = sibyl("up", "--api-port", "4444")

    assert result.exit_code == 1
    assert "those options do nothing" in text(result)
    assert docker.calls == []


@pytest.mark.parametrize("fail", ["pull --quiet", "up -d", "ready"])
def test_up_never_claims_a_server_that_did_not_come_up(
    docker: FakeDocker, opened: list[str], monkeypatch: pytest.MonkeyPatch, fail: str
) -> None:
    docker.fail = {fail}
    if fail == "ready":
        monkeypatch.setattr(containers, "wait_until_ready", lambda _url, _timeout=120: False)

    result = sibyl("up", "--pull")

    assert result.exit_code == 1
    assert "is running" not in result.output
    assert opened == []


def test_up_refuses_a_database_whose_password_is_gone(docker: FakeDocker) -> None:
    """New secrets would lock the old data in the volume out for good."""
    docker.volumes = {"sibyl_surreal"}

    result = sibyl("up")

    assert result.exit_code == 1
    assert "its password is gone" in text(result)
    assert not folder().exists and not folder().env_file.exists()
    assert docker.calls == []


@pytest.mark.parametrize("command", [("up",), ("docker", "upgrade"), ("docker", "status")])
def test_a_server_without_its_secrets_is_not_touched(
    docker: FakeDocker, command: tuple[str, ...]
) -> None:
    deployment = install(docker, running=False)
    deployment.env_file.unlink()

    result = sibyl(*command)

    assert result.exit_code == 1
    assert "database password" in text(result)
    assert docker.calls == []


def test_a_development_cli_has_no_image_of_its_own(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(docker_module, "package_version", lambda _name: "1.7.0.dev3")

    result = sibyl("up")

    assert result.exit_code == 1
    assert "Choose a release with --tag" in result.output
    assert not folder().exists

    assert sibyl("up", "--tag", "1.6.0").exit_code == 0
    assert folder().pinned_tag() == "1.6.0"


# ============================================================================
# Which server a command acts on
# ============================================================================


@pytest.mark.parametrize("name", ["docker", "local"])
def test_a_server_from_an_older_cli_is_used_where_it_is(docker: FakeDocker, name: str) -> None:
    deployment = install(docker, name, running=False)

    assert sibyl("up", "--no-browser").exit_code == 0
    assert sibyl("docker", "status").exit_code == 0
    assert sibyl("docker", "logs", "api").exit_code == 0
    assert sibyl("down").exit_code == 0

    assert docker.calls == ["up -d", "ps", "logs --tail=100 api", "down"]
    assert set(docker.files) == {deployment.compose_file}


def test_two_setups_use_the_one_that_runs(docker: FakeDocker) -> None:
    """Both used the same containers and volume, but each made its own password."""
    install(docker, "docker", running=False)
    running = install(docker, "local")

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    assert running.pinned_tag() == "1.7.0"
    assert folder("docker").pinned_tag() == "1.6.0"


def test_two_setups_with_neither_running_is_the_users_call(docker: FakeDocker) -> None:
    install(docker, "docker", running=False)
    install(docker, "local", running=False)

    result = sibyl("up")

    assert result.exit_code == 1
    assert "Two setups share this machine's database" in text(result)
    assert docker.calls == []


@pytest.mark.parametrize(
    "command",
    [("up",), ("docker", "upgrade"), ("down",), ("down", "--destroy", "--yes")],
)
@pytest.mark.parametrize("label", ["/srv/sibyl/compose.yml", "docker-compose.yml", ""])
def test_a_server_someone_else_started_is_left_alone(
    docker: FakeDocker, command: tuple[str, ...], label: str
) -> None:
    deployment = install(docker, running=False)
    before = deployment.compose_file.read_bytes()
    docker.containers = [(label, "api", f"{API}:1.6.0", "sibyl-api")]

    result = sibyl(*command)

    assert result.exit_code == 1
    assert "did not start is already running" in text(result)
    assert docker.calls == []
    assert deployment.compose_file.read_bytes() == before


@pytest.mark.parametrize("command", [("down", "--destroy", "--yes"), ("up",)])
def test_nothing_is_touched_when_docker_cannot_list_its_containers(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    deployment = install(docker)
    monkeypatch.setattr(containers, "running_containers", lambda: None)

    result = sibyl(*command)

    assert result.exit_code == 1
    assert "did not say which containers run" in text(result)
    assert docker.calls == [] and deployment.exists


def test_down_without_a_server_of_ours_leaves_someone_elses(docker: FakeDocker) -> None:
    docker.containers = [("/srv/sibyl/compose.yml", "api", f"{API}:1.6.0", "sibyl-api")]

    result = sibyl("down")

    assert result.exit_code == 1
    assert "did not start is already running" in text(result)
    assert docker.calls == []


def test_containers_match_on_the_compose_file_not_the_folder_name(docker: FakeDocker) -> None:
    ours = install(docker)
    foreign = Path("/work/shop/docker/docker-compose.yml")
    docker.containers += [(foreign, "api", "mycorp/api:1.0.3", "shop-api"), ("", "", "redis", "r")]

    found = containers.containers_for(ours.compose_file)

    assert found is not None and {one.service for one in found} == {"api", "web", "surrealdb"} | (
        {"valkey", "worker"}
    )
    assert ours.api_tag() == "1.6.0"
    docker.answers = False
    assert containers.containers_for(ours.compose_file) is None


@pytest.mark.parametrize(
    ("image", "tag"),
    [
        (f"{API}:1.4.0", "1.4.0"),
        (f"{API}:1.5.0-rc.2", "1.5.0-rc.2"),
        (f"{API}:main", "main"),
        ("sha256:" + "ab" * 32, None),
        (f"{API}:" + "ab12" * 3, None),
        ("localhost:5000/sibyl-api", None),
        ("", None),
    ],
)
def test_an_image_id_is_not_a_tag(image: str, tag: str | None) -> None:
    assert containers.tag_of(image) == tag


@pytest.mark.parametrize(
    ("version", "tag"),
    [
        ("1.4.0", "1.4.0"),
        ("1.5.0rc2", "1.5.0-rc.2"),
        ("1.4.0rc01", "1.4.0-rc.1"),
        ("1.4.0+g1a2b3c", None),
        ("1.5.0.dev3+gabc123", None),
        ("1.4.0.dev0", None),
        ("1.4.0.post1", None),
        ("1.5.0a1", None),
        ("1.5.0b2", None),
        ("1.4", None),
        ("1!1.4.0", None),
    ],
)
def test_only_releases_and_rcs_have_an_image(version: str, tag: str | None) -> None:
    assert containers.release_image_tag(version) == tag


@pytest.mark.parametrize("command", [("up",), ("down",), ("docker", "status"), ("docker", "logs")])
def test_a_docker_that_never_answers_stops_the_command(
    docker: FakeDocker, command: tuple[str, ...]
) -> None:
    install(docker)
    docker.answers = False

    result = sibyl(*command)

    assert result.exit_code == 1
    assert "did not answer" in result.output
    assert docker.calls == []


@pytest.mark.parametrize("status", [200, 503])
def test_waiting_asks_whether_the_api_is_ready(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    clock = iter([0, 0, 2])
    monkeypatch.setattr(containers.time, "time", lambda: next(clock))
    monkeypatch.setattr(containers.time, "sleep", lambda _seconds: None)
    calls = []

    def get(url: str, **kwargs: object) -> httpx.Response:
        calls.append((url, kwargs))
        return httpx.Response(status, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)

    assert containers.wait_until_ready("http://localhost:4444/ready", 1) is (status == 200)
    assert calls == [("http://localhost:4444/ready", {"timeout": 2, "trust_env": False})]


# ============================================================================
# sibyl down and the read-only commands
# ============================================================================


def test_down_keeps_the_data(docker: FakeDocker) -> None:
    deployment = install(docker)

    result = sibyl("down")

    assert result.exit_code == 0, result.output
    assert docker.calls == ["down"]
    assert deployment.env_file.exists()


def test_down_reports_a_failure(docker: FakeDocker) -> None:
    install(docker)
    docker.fail = {"down"}

    result = sibyl("down")

    assert result.exit_code == 1
    assert "could not stop" in result.output


def test_destroy_asks_then_deletes_the_data_and_the_secrets(docker: FakeDocker) -> None:
    deployment = install(docker)

    declined = sibyl("down", "--destroy", input="n\n")
    assert declined.exit_code == 1
    assert docker.calls == [] and deployment.exists

    result = sibyl("down", "--destroy", "--yes")
    assert result.exit_code == 0, result.output
    assert docker.calls == ["down -v --remove-orphans"]
    assert not deployment.directory.exists()


def test_a_failed_destroy_keeps_the_secrets(docker: FakeDocker) -> None:
    """The volume may still be there, and only this folder has its password."""
    deployment = install(docker)
    docker.fail = {"down -v --remove-orphans"}

    assert sibyl("down", "--destroy", "--yes").exit_code == 1
    assert deployment.env_file.exists()


def test_down_stops_a_background_server_beside_an_old_docker_setup(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Docker may not even be running when `serve` is what this machine uses."""
    install(docker, running=False)
    docker.answers = False
    stopped: list[bool] = []
    monkeypatch.setattr(host, "stop_background_server", lambda: not stopped.append(True))

    result = sibyl("down")

    assert result.exit_code == 0, result.output
    assert stopped == [True] and docker.calls == []


def test_down_says_when_nothing_runs(docker: FakeDocker) -> None:
    assert "not running" in sibyl("down").output
    result = sibyl("down", "--destroy", "--yes")
    assert result.exit_code == 1 and "no Docker deployment" in result.output


@pytest.mark.parametrize("command", ["status", "logs", "upgrade"])
def test_docker_commands_without_a_server_say_how_to_start_one(
    docker: FakeDocker, command: str
) -> None:
    result = sibyl("docker", command)

    assert result.exit_code == 1
    assert "sibyl up" in result.output


def test_logs_end_unless_asked_to_follow(docker: FakeDocker) -> None:
    """An agent that runs this must get its shell back."""
    install(docker)

    assert sibyl("docker", "logs").exit_code == 0
    assert sibyl("docker", "logs", "worker", "-f", "-n", "5").exit_code == 0

    assert docker.calls == ["logs --tail=100", "logs --tail=5 --follow worker"]


# ============================================================================
# sibyl docker upgrade
# ============================================================================


@pytest.mark.parametrize("name", ["docker", "local"])
def test_an_upgrade_brings_what_1_6_wrote_up_to_date(docker: FakeDocker, name: str) -> None:
    deployment = install(docker, name)

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    services = deployment.config()["services"]
    images = {service: spec["image"] for service, spec in services.items()}
    assert images["api"] == f"{API}:1.7.0"
    assert images["web"] == "ghcr.io/hyperb1iss/sibyl-web:1.7.0"
    assert images["surrealdb"] == SURREAL_IMAGE_REFERENCE
    environment = services["api"]["environment"]
    assert "SIBYL_LLM_PROVIDER" not in environment and "SIBYL_LLM_MODEL" not in environment
    assert environment["SIBYL_SETTINGS_KEY"] == "${SIBYL_SETTINGS_KEY:-}"
    assert environment["SIBYL_LOCAL_AUTH_ENABLED"] == "true"
    # Pulled from a copy while the old server kept running, then started once.
    assert docker.calls == ["pull --quiet", "up -d"]
    assert docker.files == [
        deployment.directory / "docker-compose.next.yml",
        deployment.compose_file,
    ]
    assert not docker.files[0].exists()
    assert deployment.api_tag() == "1.7.0"


def test_the_command_older_clis_call_still_upgrades(docker: FakeDocker) -> None:
    """`sibyl update` up to 1.6 upgrades this CLI, then runs this with it."""
    deployment = install(docker, "local")

    result = sibyl("local", "upgrade", "--tag", "1.7.0")

    assert result.exit_code == 0, result.output
    assert deployment.pinned_tag() == "1.7.0"


def test_a_failed_pull_changes_nothing(docker: FakeDocker) -> None:
    deployment = install(docker)
    before = deployment.compose_file.read_bytes(), deployment.env_file.read_bytes()
    docker.fail = {"pull --quiet"}

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    assert "The server is unchanged" in text(result)
    assert (deployment.compose_file.read_bytes(), deployment.env_file.read_bytes()) == before
    assert docker.calls == ["pull --quiet"]
    assert not docker.files[0].exists()


@pytest.mark.parametrize(
    ("fail", "says"),
    [
        # The new images started but are not ready, as in a long migration.
        ("ready", "started but was not ready"),
        # Compose recreated some services, then failed on another.
        ("up -d", "could not start every service on 1.7.0"),
    ],
)
def test_a_failed_start_never_rolls_back(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, fail: str, says: str
) -> None:
    """An older API would start on a schema the new one may have migrated."""
    deployment = install(docker)
    docker.fail = {fail}
    if fail == "ready":
        monkeypatch.setattr(containers, "wait_until_ready", lambda _url, _timeout=120: False)

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    output = text(result)
    assert says in output and "The compose file stays on 1.7.0" in output
    assert "sibyl docker logs" in output and "sibyl up" in output
    assert deployment.pinned_tag() == "1.7.0"
    assert docker.calls == ["pull --quiet", "up -d"]


@pytest.mark.parametrize(
    ("running", "pinned"),
    [
        ("1.8.0", "1.8.0"),
        # An interrupted upgrade left the file behind what runs.
        ("1.8.0", "1.6.0"),
        # Nothing runs, but the file names a newer release.
        (None, "1.8.0"),
        ("1.7.1-rc.1", "1.7.1-rc.1"),
    ],
)
def test_an_older_cli_never_moves_the_server_backwards(
    docker: FakeDocker, running: str | None, pinned: str
) -> None:
    deployment = install(docker, tag=running or pinned, running=running is not None)
    rewrite(deployment, "api", image=f"{API}:{pinned}")
    before = deployment.compose_file.read_bytes()

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    assert f"on {running or pinned}, newer than this CLI's 1.7.0" in text(result)
    assert docker.calls == []
    assert deployment.compose_file.read_bytes() == before


def test_a_named_release_may_be_older(docker: FakeDocker) -> None:
    deployment = install(docker, tag="1.8.0")

    assert sibyl("docker", "upgrade", "--tag", "1.6.0").exit_code == 0
    assert deployment.pinned_tag() == "1.6.0"


@pytest.mark.parametrize("created_from", [f"{API}:1.8.0", None])
def test_a_moved_tag_never_hides_a_newer_api(docker: FakeDocker, created_from: str | None) -> None:
    """`docker ps` shows `sha256:<hex>` once a tag has moved on to another image."""
    deployment = install(docker, tag="1.8.0")
    docker.containers = [
        (file, service, "sha256:" + "9f" * 32 if service == "api" else image, name)
        for file, service, image, name in docker.containers
    ]
    if created_from:
        rewrite(deployment, "api", image=f"{API}:1.6.0")
        docker.created_from = {"id-sibyl-api": created_from}

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    assert "on 1.8.0, newer than" in text(result)


def test_a_release_candidate_moves_to_its_release(docker: FakeDocker) -> None:
    deployment = install(docker, tag="1.7.0-rc.2")

    assert sibyl("docker", "upgrade").exit_code == 0
    assert deployment.pinned_tag() == "1.7.0"


@pytest.mark.parametrize(
    "command", [("docker", "upgrade"), ("up",), ("down",), ("down", "--destroy", "--yes")]
)
def test_only_one_command_changes_the_server_at_a_time(
    docker: FakeDocker, command: tuple[str, ...]
) -> None:
    deployment = install(docker, running=False)
    before = deployment.compose_file.read_bytes()

    with (deployment.directory.parent / ".docker.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = sibyl(*command)

    assert result.exit_code == 1
    assert "Another command is changing this server. Nothing changed." in result.output
    assert docker.calls == []
    assert deployment.compose_file.read_bytes() == before


def test_a_first_start_never_writes_over_the_secrets_of_another(docker: FakeDocker) -> None:
    deployment = folder("docker")
    deployment.directory.parent.mkdir(parents=True, exist_ok=True)

    with (deployment.directory.parent / ".docker.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = sibyl("up")

    assert result.exit_code == 1
    assert not deployment.directory.exists()


@pytest.mark.parametrize("written", ["services: [\n", "services: {}\n", "- not\n- compose\n"])
def test_an_unreadable_compose_file_is_not_replaced(docker: FakeDocker, written: str) -> None:
    deployment = install(docker, running=False)
    deployment.compose_file.write_text(written)

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    assert deployment.compose_file.read_text() == written
    assert docker.calls == []


def test_the_compose_file_keeps_its_mode(docker: FakeDocker) -> None:
    deployment = install(docker)
    deployment.compose_file.chmod(0o640)

    assert sibyl("docker", "upgrade").exit_code == 0
    assert deployment.compose_file.stat().st_mode & 0o777 == 0o640


def test_what_someone_edited_by_hand_stays(docker: FakeDocker) -> None:
    deployment = install(docker)
    config = deployment.config()
    config["services"]["mailhog"] = {"image": "mailhog/mailhog:v1"}
    config["services"]["web"]["image"] = "registry.example/web:custom"
    api, worker = (config["services"][name] for name in ("api", "worker"))
    api["environment"]["SIBYL_LLM_MODEL"] = "claude-opus-5-6"
    api["healthcheck"] = {"test": ["CMD", "true"]}
    worker["environment"]["SIBYL_REDIS_HOST"] = "redis.internal"
    deployment.write(config)

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    services = deployment.config()["services"]
    assert services["mailhog"] == {"image": "mailhog/mailhog:v1"}
    assert services["web"]["image"] == "registry.example/web:custom"
    assert services["api"]["environment"]["SIBYL_LLM_MODEL"] == "claude-opus-5-6"
    assert services["api"]["healthcheck"] == {"test": ["CMD", "true"]}
    assert services["worker"]["environment"]["SIBYL_REDIS_HOST"] == "redis.internal"
    assert "Leaving the image registry.example/web:custom" in text(result)


def test_an_api_image_of_the_operators_own_is_not_upgraded(docker: FakeDocker) -> None:
    """Reporting the new version would be a lie: that image would keep running."""
    deployment = install(docker)
    rewrite(deployment, "api", image="registry.example/sibyl-api:1.6.0")
    before = deployment.compose_file.read_bytes()

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    assert "an image of your own" in text(result) and "is running" not in text(result)
    assert deployment.compose_file.read_bytes() == before
    assert docker.calls == []


def test_an_upgrade_reports_what_runs_not_what_it_asked_for(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compose can succeed and leave the old container, as with an override file."""
    install(docker)
    monkeypatch.setattr(docker, "run", lambda _compose_file: None)

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    assert "it runs 1.6.0, not 1.7.0" in text(result)
    assert "Sibyl 1.7.0 is running" not in text(result)


def test_an_upgrade_never_takes_the_compose_file_for_what_runs(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Something answers on the port, and Docker cannot say what it is."""
    install(docker)

    def ready(_url: str, _timeout: int = 120) -> bool:
        docker.answers = False
        return True

    monkeypatch.setattr(containers, "wait_until_ready", ready)

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    assert "it runs an unknown version, not 1.7.0" in text(result)


def test_an_upgrade_keeps_the_healthcheck_times_someone_set(docker: FakeDocker) -> None:
    deployment = install(docker, "local")
    written = deployment.service("api")["healthcheck"]
    rewrite(deployment, "api", healthcheck={**written, "interval": "3s", "retries": 99})

    assert sibyl("docker", "upgrade").exit_code == 0

    healthcheck = deployment.service("api")["healthcheck"]
    assert (healthcheck["interval"], healthcheck["retries"]) == ("3s", 99)
    assert healthcheck["test"] == docker_module.API_HEALTHCHECK["test"]
    assert healthcheck["start_period"] == "10m"


@pytest.mark.parametrize(
    ("written", "after"),
    [
        ({}, "true"),
        ({"SIBYL_LOCAL_AUTH_ENABLED": "false"}, "false"),
        ({"SIBYL_OIDC__PROVIDERS": "[]"}, None),
    ],
)
def test_an_upgrade_restores_password_sign_in(
    docker: FakeDocker, written: dict[str, str], after: str | None
) -> None:
    """An older server refused passwords once setup was done; an operator's choice stays."""
    deployment = install(docker)
    environment = deployment.service("api")["environment"]
    rewrite(deployment, "api", environment={**environment, **written})

    assert sibyl("docker", "upgrade").exit_code == 0
    assert deployment.service("api")["environment"].get("SIBYL_LOCAL_AUTH_ENABLED") == after


@pytest.mark.parametrize(
    ("written", "after"),
    [
        ({}, "http://localhost:4334"),
        ({"SIBYL_SERVER_URL": "http://sibyl.lan:4334"}, "http://sibyl.lan:4334"),
        # Nobody but this machine can reach localhost.
        ({"SIBYL_PUBLIC_URL": "https://sibyl.example.com"}, None),
        # The provider only sends people back to the address it was given.
        ({"SIBYL_OIDC__PROVIDERS": "[]"}, None),
        ({"sibyl_oidc": "{}"}, None),
        ({"SIBYL_GITHUB_CLIENT_ID": "id"}, None),
        ({"GITHUB_CLIENT_ID": "id"}, None),
    ],
    ids=[
        "as_written",
        "own_address",
        "public_server",
        "sso",
        "sso_lowercase",
        "github",
        "github_short_name",
    ],
)
def test_an_upgrade_sends_clients_to_sign_in_where_the_api_answers(
    docker: FakeDocker, written: dict[str, str], after: str | None
) -> None:
    deployment = install(docker)
    environment = deployment.service("api")["environment"]
    rewrite(
        deployment,
        "api",
        environment={**environment, **written},
        ports=["127.0.0.1:4334:3334"],
    )

    assert sibyl("docker", "upgrade").exit_code == 0
    assert deployment.service("api")["environment"].get("SIBYL_SERVER_URL") == after


@pytest.mark.parametrize(
    ("ports", "after"),
    [
        (["9999:9999", "127.0.0.1:4334:3334"], "4334"),
        (["4334:3334/tcp"], "4334"),
        (["[::1]:4334:3334"], "4334"),
        ([{"target": 3334, "published": "4334"}], "4334"),
        ([{"target": 9999, "published": 9999}, {"target": 3334, "published": 4334}], "4334"),
        # Compose fills in the variable in both places.
        (["127.0.0.1:${SIBYL_API_PORT:-3334}:3334"], "${SIBYL_API_PORT:-3334}"),
        ([{"target": 3334, "published": "${API_PORT-4334}"}], "${API_PORT-4334}"),
        # The file does not say which port, or not surely that this is one.
        (["${SIBYL_API_BIND:-127.0.0.1:4334}:3334"], None),
        (["${SIBYL_API_PORT}:3334"], None),
        (["127.0.0.1::3334"], None),
        (["3334"], None),
        (["4334-4335:3334-3335"], None),
        (["5353:3334/udp"], None),
        ([{"target": 3334}], None),
        ([], None),
    ],
)
def test_an_upgrade_names_the_port_that_reaches_the_api(
    docker: FakeDocker, ports: list[Any], after: str | None
) -> None:
    deployment = install(docker)
    rewrite(deployment, "api", ports=ports)

    assert sibyl("docker", "upgrade").exit_code == 0
    written = deployment.service("api")["environment"].get("SIBYL_SERVER_URL")
    assert written == (after and f"http://localhost:{after}")


def test_an_upgrade_adds_no_sign_in_settings_beside_an_env_file(docker: FakeDocker) -> None:
    """Whatever the file sets, under any name, the compose file would override it."""
    deployment = install(docker)
    (deployment.directory / "sign-in.env").write_text("GITHUB_CLIENT_ID=id\n")
    rewrite(deployment, "api", env_file=["sign-in.env"])

    assert sibyl("docker", "upgrade").exit_code == 0
    environment = deployment.service("api")["environment"]
    assert not {"SIBYL_LOCAL_AUTH_ENABLED", "SIBYL_SERVER_URL"} & set(environment)


def test_a_worker_from_before_1_5_gets_what_it_was_missing(docker: FakeDocker) -> None:
    deployment = install(docker)
    config = deployment.config()
    for name in ("api", "worker"):
        environment = config["services"][name]["environment"]
        for key in ("SIBYL_REDIS_HOST", "SIBYL_REDIS_PORT", "SIBYL_SETTINGS_KEY"):
            del environment[key]
        environment["SIBYL_REDIS_URL"] = "redis://valkey:6379/0"
    worker = config["services"]["worker"]
    for key in ("SIBYL_JWT_SECRET", "SIBYL_ENVIRONMENT"):
        del worker["environment"][key]
    worker["command"] = ["sibyld", "worker"]
    del worker["healthcheck"]
    deployment.write(config)

    assert sibyl("docker", "upgrade").exit_code == 0

    fresh = docker_module.compose_config(image_tag="1.7.0", with_worker=True)["services"]
    services = deployment.config()["services"]
    for name in ("api", "worker"):
        environment = services[name]["environment"]
        assert "SIBYL_REDIS_URL" not in environment
        for key in ("SIBYL_REDIS_HOST", "SIBYL_REDIS_PORT", "SIBYL_SETTINGS_KEY"):
            assert environment[key] == fresh[name]["environment"][key]
    for key in ("SIBYL_JWT_SECRET", "SIBYL_ENVIRONMENT"):
        assert services["worker"]["environment"][key] == fresh["worker"]["environment"][key]
    assert services["worker"]["command"] == fresh["worker"]["command"]
    assert services["worker"]["healthcheck"] == fresh["worker"]["healthcheck"]


# ============================================================================
# The settings key an older API kept inside its container
# ============================================================================


def _key_archive(content: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        member = tarfile.TarInfo("settings.key")
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    return buffer.getvalue()


def test_the_containers_key_moves_to_the_env_file(docker: FakeDocker) -> None:
    """Recreating the container would lose it, and every provider key it encrypted."""
    deployment = install(docker, "local", settings_key=False)
    docker.key_archive = _key_archive(f"{OLD_KEY}\n".encode())

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    assert settings_keys(deployment) == [OLD_KEY]
    assert OLD_KEY not in result.output


def test_a_key_that_cannot_be_read_stops_the_upgrade(docker: FakeDocker) -> None:
    deployment = install(docker, "local", settings_key=False)
    before = deployment.compose_file.read_bytes(), deployment.env_file.read_bytes()
    docker.key_error = b"permission denied while reading the daemon"

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 1
    assert "SIBYL_SETTINGS_KEY" in text(result)
    assert (deployment.compose_file.read_bytes(), deployment.env_file.read_bytes()) == before
    assert docker.calls == []


@pytest.mark.parametrize(
    ("running", "says"),
    [
        (True, "never stored an encrypted setting"),
        (False, "must be entered again"),
    ],
)
def test_without_an_earlier_key_a_new_one_is_written(
    docker: FakeDocker, *, running: bool, says: str
) -> None:
    deployment = install(docker, "local", settings_key=False, running=running)

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    [key] = settings_keys(deployment)
    assert len(key) == 64
    assert says in text(result)


@pytest.mark.parametrize("command", [("down",), ("up",), ("up", "--pull")])
def test_replacing_the_api_container_never_loses_its_key(
    docker: FakeDocker, command: tuple[str, ...]
) -> None:
    """`sibyl up` before 1.7 left the only copy inside the container."""
    deployment = install(docker, "local", settings_key=False)
    docker.key_archive = _key_archive(OLD_KEY.encode())

    assert sibyl(*command).exit_code == 0
    docker.key_archive = None
    assert sibyl("up").exit_code == 0

    assert settings_keys(deployment) == [OLD_KEY]
    passed = deployment.service("api")["environment"]["SIBYL_SETTINGS_KEY"]
    assert passed == "${SIBYL_SETTINGS_KEY:-}"


def test_the_key_the_api_uses_wins_over_one_it_was_never_given(docker: FakeDocker) -> None:
    """A failed pull leaves the old API running beside a key made for its replacement."""
    deployment = install(docker, "local", settings_key=False)
    docker.fail = {"pull --quiet"}
    assert sibyl("up", "--pull").exit_code == 1
    [unused] = settings_keys(deployment)
    # The old API then saves its first provider key, with a key of its own.
    docker.fail, docker.key_archive = set(), _key_archive(OLD_KEY.encode())

    assert sibyl("down").exit_code == 0

    assert unused != OLD_KEY and settings_keys(deployment) == [OLD_KEY]
    assert "SIBYL_SURREAL_PASSWORD=pw\n" in deployment.env_file.read_text()
    assert deployment.env_file.stat().st_mode & 0o777 == 0o600


def test_down_keeps_a_container_whose_key_cannot_be_read(docker: FakeDocker) -> None:
    deployment = install(docker, "local", settings_key=False)
    docker.key_error = b"permission denied"

    result = sibyl("down")

    assert result.exit_code == 1
    assert "Could not read the settings key" in text(result)
    assert docker.calls == [] and deployment.running_api() is not None


def test_a_key_already_in_the_env_file_reaches_the_api(docker: FakeDocker) -> None:
    deployment = install(docker, "local")

    assert sibyl("up").exit_code == 0

    assert settings_keys(deployment) == ["0" * 64]
    assert "SIBYL_SETTINGS_KEY" in deployment.service("api")["environment"]


def test_a_key_in_the_env_file_is_kept(docker: FakeDocker) -> None:
    deployment = install(docker)
    before = deployment.env_file.read_bytes()
    docker.key_archive = _key_archive(OLD_KEY.encode())

    assert sibyl("docker", "upgrade").exit_code == 0
    assert deployment.env_file.read_bytes() == before


# ============================================================================
# The files the server keeps outside the database
# ============================================================================

FILES_MOUNT = "sibyl_files:/home/sibyl"
REPLACING = [("down",), ("up",), ("up", "--pull"), ("docker", "upgrade")]


def saved_backups(deployment: Deployment) -> list[str]:
    return sorted(path.name for path in (deployment.directory / "backups").glob("*"))


def test_the_api_and_the_worker_keep_their_backups_in_one_volume() -> None:
    config = docker_module.compose_config(image_tag="1.7.0", with_worker=True)

    assert config["volumes"]["sibyl_files"] == {"name": "sibyl_files"}
    for name in ("api", "worker"):
        service = config["services"][name]
        assert service["volumes"] == [FILES_MOUNT]
        # Without a folder chosen for both, a server with a worker refuses to back up.
        assert service["environment"]["SIBYL_BACKUP_DIR"] == "/home/sibyl/.sibyl/backups"


@pytest.mark.parametrize("name", ["docker", "local"])
@pytest.mark.parametrize("command", REPLACING)
def test_removing_a_container_never_loses_its_backups(
    docker: FakeDocker, command: tuple[str, ...], name: str
) -> None:
    """Until 1.7 nothing but the container held them, and the worker's could make some too."""
    deployment = install(docker, name)
    with_worker = "worker" in deployment.config()["services"]
    docker.backups = {"sibyl-api": ["monday.tar.gz"]}
    if with_worker:
        docker.backups["sibyl-worker"] = ["tuesday.tar.gz"]
    saved_before: list[list[str]] = []
    docker.before_compose = lambda: saved_before.append(saved_backups(deployment))

    result = sibyl(*command)

    assert result.exit_code == 0, result.output
    expected = ["monday.tar.gz", "tuesday.tar.gz"] if with_worker else ["monday.tar.gz"]
    # They are safe by the time Compose replaces the container.
    assert saved_before[-1] == expected
    assert f"({len(expected)}) in {deployment.directory / 'backups'}" in text(result)
    assert (deployment.directory / "backups").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("command", REPLACING[1:])
def test_an_older_server_gets_the_volume_when_it_starts(
    docker: FakeDocker, command: tuple[str, ...]
) -> None:
    deployment = install(docker)
    docker.backups = {"sibyl-api": ["monday.tar.gz"]}

    assert sibyl(*command).exit_code == 0

    assert "sibyl_files" in deployment.config()["volumes"]
    for service in ("api", "worker"):
        assert deployment.service(service)["volumes"] == [FILES_MOUNT]
    # The new containers have it, so nothing is left to save.
    docker.backups = {"sibyl-api": ["wednesday.tar.gz"]}
    assert sibyl("up").exit_code == 0
    assert sibyl("down").exit_code == 0
    assert "wednesday.tar.gz" not in saved_backups(deployment)


@pytest.mark.parametrize(
    "chosen",
    [
        {"volumes": ["/srv/sibyl:/home/sibyl/.sibyl"]},
        {"volumes": [{"type": "bind", "source": "/srv", "target": "/home/sibyl/.sibyl/backups"}]},
        {"environment": {"SIBYL_BACKUP_ARCHIVE_URL": "s3://archives/sibyl"}},
        {"environment": ["SIBYL_STORE=surreal"]},
        {"env_file": ["sibyl.env"]},
        {"image": "registry.example.com/sibyl:mine"},
    ],
    ids=["bind", "long-bind", "s3", "env-list", "env-file", "own-image"],
)
@pytest.mark.parametrize("command", [("up",), ("down",)])
def test_a_file_edited_by_hand_stays_and_the_container_is_still_emptied(
    docker: FakeDocker, chosen: dict[str, Any], command: tuple[str, ...]
) -> None:
    """The edit counts for the next container. The one that goes away has no volume yet."""
    deployment = install(docker)
    rewrite(deployment, "api", **chosen)
    docker.backups = {"sibyl-api": ["monday.tar.gz"]}

    assert sibyl(*command).exit_code == 0

    assert "sibyl_files" not in deployment.compose_file.read_text()
    assert saved_backups(deployment) == ["monday.tar.gz"]


def test_backups_made_after_a_failed_start_are_saved_too(docker: FakeDocker) -> None:
    """The file names the volume by then, but the container still running has none."""
    deployment = install(docker)
    docker.backups, docker.fail = {"sibyl-api": ["monday.tar.gz"]}, {"up -d"}
    assert sibyl("up").exit_code == 1
    docker.backups, docker.fail = {"sibyl-api": ["monday.tar.gz", "tuesday.tar.gz"]}, set()

    assert sibyl("down").exit_code == 0

    assert saved_backups(deployment) == ["monday.tar.gz", "tuesday.tar.gz"]


@pytest.mark.parametrize("command", REPLACING)
def test_backups_that_cannot_be_saved_stop_the_command(
    docker: FakeDocker, command: tuple[str, ...]
) -> None:
    deployment = install(docker)
    docker.backups_error = "write /home/ada/.sibyl: no space left on device"

    result = sibyl(*command)

    assert result.exit_code == 1
    assert "Could not save the backups the server's container holds: write" in text(result)
    assert not {"down", "up -d"} & set(docker.calls)
    assert deployment.running_api() is not None


@pytest.mark.parametrize("command", REPLACING)
def test_containers_that_cannot_be_listed_stop_the_command(
    docker: FakeDocker, command: tuple[str, ...]
) -> None:
    deployment = install(docker)
    # With a settings key of its own, only the backups make the CLI look for the container.
    with deployment.env_file.open("a") as env:
        env.write("SIBYL_SETTINGS_KEY=a-key\n")
    docker.ps_error = "yaml: line 3: mapping values are not allowed"

    result = sibyl(*command)

    assert result.exit_code == 1
    assert "yaml: line 3" in text(result)
    assert not {"down", "up -d"} & set(docker.calls)


@pytest.mark.parametrize("command", [("up", "--pull"), ("docker", "upgrade")])
def test_a_backup_that_finishes_during_the_pull_is_saved(
    docker: FakeDocker, command: tuple[str, ...]
) -> None:
    deployment = install(docker)
    docker.during_pull = lambda: docker.backups.update({"sibyl-api": ["nightly.tar.gz"]})

    assert sibyl(*command).exit_code == 0

    assert saved_backups(deployment) == ["nightly.tar.gz"]


def test_a_server_without_backups_leaves_no_empty_folder(docker: FakeDocker) -> None:
    deployment = install(docker)

    assert sibyl("down").exit_code == 0

    assert not (deployment.directory / "backups").exists()


# ============================================================================
# Which SurrealDB an upgrade leaves
# ============================================================================


def managed(tag: str) -> str:
    return f"${{SIBYL_SURREAL_IMAGE:-surrealdb/surrealdb:{tag}}}"


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        (SURREAL_IMAGE_REFERENCE, SURREAL_IMAGE_REFERENCE),
        # Same major, older: moves up.
        (managed("v4.0.0-beta.1"), SURREAL_IMAGE_REFERENCE),
        # Older major: held, because crossing converts the store one way.
        (managed("v3.2.4"), None),
        (managed("v3.9.0"), None),
        # Newer, on this major or the next: never moved backwards.
        (managed("v4.9.0"), None),
        (managed("v5.0.0"), None),
        # Hand-written or unparseable: left as written.
        ("surrealdb/surrealdb:v3.2.1", None),
        (managed("nightly"), None),
    ],
)
def test_the_surrealdb_rule(image: str, expected: str | None) -> None:
    assert upgraded_surreal_image(image) == expected


def test_the_rule_moves_within_a_major_and_holds_across_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a later 4.x shipped, any 4.x default moves up and a 3.x one still waits."""
    monkeypatch.setattr(docker_storage, "SURREAL_IMAGE", "surrealdb/surrealdb:v4.2.0")
    monkeypatch.setattr(docker_storage, "SURREAL_IMAGE_REFERENCE", managed("v4.2.0"))

    assert upgraded_surreal_image(managed("v4.0.0")) == managed("v4.2.0")
    assert upgraded_surreal_image(managed("v3.2.4")) is None
    assert held_surreal_tag(managed("v4.0.0")) is None
    assert held_surreal_tag(managed("v3.2.4")) == "v3.2.4"
    # Only a CLI-written default is ever held; a hand-written 3.x image is the user's.
    assert held_surreal_tag("surrealdb/surrealdb:v3.2.4") is None


def test_an_older_surrealdb_moves_with_the_api(docker: FakeDocker) -> None:
    deployment = install(docker)
    rewrite(deployment, "surrealdb", image=managed("v4.0.0-beta.1"))

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    assert deployment.service("surrealdb")["image"] == SURREAL_IMAGE_REFERENCE
    assert f"Upgrading SurrealDB from v4.0.0-beta.1 to {shipped_surreal_tag()}" in text(result)


@pytest.mark.parametrize(
    "image",
    [
        "surrealdb/surrealdb:v3.2.3",
        "registry.example/surrealdb:custom",
        managed("nightly"),
        managed("v4.9.0"),
    ],
)
def test_a_surrealdb_the_cli_did_not_choose_stays(docker: FakeDocker, image: str) -> None:
    deployment = install(docker)
    rewrite(deployment, "surrealdb", image=image)
    before = deployment.service("surrealdb")

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    assert deployment.service("surrealdb") == before
    # The guard follows the image as written, so a start it would open wrong refuses.
    assert deployment.service("surreal-init")["environment"]["SURREAL_IMAGE"] == image
    assert "Leaving the SurrealDB image" in text(result)


@pytest.mark.parametrize("has_guard", [True, False])
def test_an_older_major_is_held_whole(docker: FakeDocker, *, has_guard: bool) -> None:
    """A 3.x image keeps its RocksDB path; only `--surreal-major` crosses the major."""
    deployment = install(docker, "local")
    config = deployment.config()
    held = config["services"]["surrealdb"]
    held["image"] = managed("v3.2.4")
    held["command"][-1] = "rocksdb:///data/sibyl.db"
    del held["environment"]
    if not has_guard:  # Files from before 1.4 have none.
        del config["services"]["surreal-init"], held["depends_on"]
    deployment.write(config)

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    services = deployment.config()["services"]
    assert services["surrealdb"] == held
    assert services["surreal-init"]["environment"] == {
        "SURREAL_IMAGE": held["image"],
        "SURREAL_STORE": "rocksdb:///data/sibyl.db",
    }
    assert services["api"]["image"] == f"{API}:1.7.0"
    output = text(result)
    assert "SurrealDB stays on v3.2.4" in output
    assert "converts its data in place" in output
    assert "sibyl docker upgrade --surreal-major" in output


@pytest.mark.parametrize("source", ["env-file", "shell"])
def test_an_explicit_surrealdb_still_wins(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    deployment = install(docker)
    pinned = "registry.example/surrealdb:v4.0.0-patched"
    if source == "shell":
        monkeypatch.setenv("SIBYL_SURREAL_IMAGE", pinned)
    else:
        with deployment.env_file.open("a") as env:
            env.write(f"SIBYL_SURREAL_IMAGE={pinned}\n")

    result = sibyl("docker", "upgrade")

    assert result.exit_code == 0, result.output
    # The override still feeds the interpolated slot.
    assert deployment.service("surrealdb")["image"].startswith("${SIBYL_SURREAL_IMAGE:-")
    assert f"keeps SurrealDB on {pinned}" in text(result)


# ============================================================================
# The compose files in the repository
# ============================================================================


def test_quickstart_compose_persists_generated_runtime_secrets() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    compose = yaml.safe_load((repo_root / "docker-compose.quickstart.yml").read_text())

    services = compose["services"]
    secret_mount = "sibyl_secrets:/home/sibyl/.sibyl"
    assert "SIBYL_JWT_SECRET" not in services["api"]["environment"]
    assert secret_mount in services["api"]["volumes"]
    assert secret_mount in services["worker"]["volumes"]
    init_script = services["secrets-init"]["command"][-1]
    assert services["secrets-init"]["command"][:2] == ["sh", "-c"]
    assert 'chown -R "${SIBYL_API_UID:-10001}:${SIBYL_API_GID:-10001}" /home/sibyl/.sibyl' in (
        init_script
    )
    # One settings key in the shared volume, written once, for api and worker.
    assert "key=/home/sibyl/.sibyl/settings.key" in init_script
    assert 'if [ ! -s "$$key" ]' in init_script
    assert secret_mount in services["secrets-init"]["volumes"]
    assert services["api"]["depends_on"]["secrets-init"] == {
        "condition": "service_completed_successfully",
    }


def test_quickstart_sends_clients_to_sign_in_where_the_api_answers() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    api = yaml.safe_load((repo_root / "docker-compose.quickstart.yml").read_text())["services"][
        "api"
    ]

    (published,) = api["ports"]
    assert api["environment"]["SIBYL_SERVER_URL"] == (
        f"http://localhost:{published.removesuffix(':3334')}"
    )


def test_quickstart_test_compose_replaces_base_ports() -> None:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker compose is not available")

    repo_root = Path(__file__).resolve().parents[3]
    version = subprocess.run(
        [docker, "compose", "version"],
        cwd=repo_root,
        text=True,
        capture_output=True,
        check=False,
    )
    if version.returncode != 0:
        pytest.skip("docker compose is not available")

    result = subprocess.run(
        [
            docker,
            "compose",
            "--env-file",
            "/dev/null",
            "-f",
            "docker-compose.quickstart.yml",
            "-f",
            "docker-compose.quickstart.test.yml",
            "config",
            "--format",
            "json",
        ],
        cwd=repo_root,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)

    def published_ports(service: str) -> list[str]:
        return [str(port["published"]) for port in config["services"][service].get("ports", [])]

    assert published_ports("api") == ["3344"]
    environment = config["services"]["api"]["environment"]
    assert environment["SIBYL_SERVER_URL"] == "http://localhost:3344"
    assert published_ports("web") == ["3347"]
    assert published_ports("surrealdb") == ["8010"]
    assert config["networks"]["default"]["name"] == "sibyl-test"
    assert config["volumes"]["sibyl_secrets"]["name"] == "sibyl_test_secrets"
    assert config["volumes"]["sibyl_surreal"]["name"] == "sibyl_test_surreal"
    assert config["services"]["api"]["container_name"] == "sibyl-test-api"
    assert config["services"]["secrets-init"]["container_name"] == "sibyl-test-secrets-init"
    assert config["services"]["surrealdb"]["container_name"] == "sibyl-test-surrealdb"


def _guard(store: Path, image: str, path: str, *, converting: bool = False) -> int:
    """Run the unescaped guard the way the init's `sh` does; its exit status."""
    env = {"PATH": "/usr/bin:/bin", "SURREAL_IMAGE": image, "SURREAL_STORE": f"{path}{store}"}
    if converting:
        env["SURREAL_EXPERIMENTAL_UPGRADE_FROM_3X"] = "true"
    sh = shutil.which("sh") or "/bin/sh"
    return subprocess.run(
        [sh, "-c", SURREAL_STORE_GUARD + "exit 0"], env=env, capture_output=True, check=False
    ).returncode


@pytest.mark.parametrize(
    ("layout", "image", "path", "converting", "refuses"),
    [
        # A 3.x image given surrealkv:// on a RocksDB store serves an empty database.
        ("rocksdb", "surrealdb/surrealdb:v3.2.4", "surrealkv://", False, True),
        ("rocksdb", "surrealdb/surrealdb:v3.2.4", "rocksdb://", False, False),
        # 4.x converts a RocksDB store one way, so only the opt-in lets it start.
        ("rocksdb", "surrealdb/surrealdb:v4.0.0", "surrealkv://", False, True),
        ("rocksdb", "surrealdb/surrealdb:v4.0.0", "surrealkv://", True, False),
        # A 3.x image given rocksdb:// on a SurrealKV store serves an empty database.
        ("surrealkv", "surrealdb/surrealdb:v3.2.4", "rocksdb://", False, True),
        ("surrealkv", "surrealdb/surrealdb:v4.0.0", "surrealkv://", False, False),
        # The pairing alone decides first: 3.x runs only rocksdb://, 4.x only surrealkv://.
        ("surrealkv", "surrealdb/surrealdb:v3.2.4", "surrealkv://", False, True),
        ("empty", "surrealdb/surrealdb:v3.2.4", "surrealkv://", False, True),
        ("empty", "surrealdb/surrealdb:v4.0.0", "rocksdb://", False, True),
        ("empty", "surrealdb/surrealdb:v3.2.4", "rocksdb://", False, False),
        ("empty", "surrealdb/surrealdb:v4.0.0", "surrealkv://", False, False),
        # An image that names no version could be either major.
        ("empty", "surrealdb/surrealdb:latest", "surrealkv://", False, True),
        ("empty", "surrealdb/surrealdb@sha256:0123", "surrealkv://", True, True),
    ],
)
def test_the_store_guard_refuses_a_start_that_opens_data_wrong(
    tmp_path: Path, layout: str, image: str, path: str, converting: bool, refuses: bool
) -> None:
    store = tmp_path / "sibyl.db"
    store.mkdir()
    if layout == "rocksdb":
        (store / "CURRENT").write_text("MANIFEST-000001\n")
    elif layout == "surrealkv":
        (store / "manifest").mkdir()

    assert (_guard(store, image, path, converting=converting) != 0) is refuses
