from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from sibyl_cli import config_store
from sibyl_cli import docker as docker_module
from sibyl_cli import local as local_module
from sibyl_cli.docker_storage import (
    SURREAL_IMAGE,
    SURREAL_IMAGE_REFERENCE,
    SURREAL_STORAGE_ENV,
    SURREAL_STORE_PATH,
    shipped_surreal_tag,
)
from sibyl_cli.main import app
from sibyl_core.backends.surreal.server_version import SURREAL_STORE_GUARD


def _use_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)


def test_docker_compose_defaults_to_single_host_runtime() -> None:
    config = docker_module.compose_config(
        image_tag="1.0.0-rc.1",
        api_port=3334,
        web_port=3337,
        surreal_port=8000,
        with_worker=False,
        with_crawler=False,
    )

    services = config["services"]
    assert "worker" not in services
    assert "valkey" not in services
    assert services["api"]["environment"]["SIBYL_COORDINATION_BACKEND"] == "local"
    assert services["api"]["image"] == "ghcr.io/hyperb1iss/sibyl-api:1.0.0-rc.1"
    assert services["web"]["image"] == "ghcr.io/hyperb1iss/sibyl-web:1.0.0-rc.1"
    assert services["api"]["ports"] == ["127.0.0.1:3334:3334"]
    assert services["web"]["ports"] == ["127.0.0.1:3337:3337"]
    assert services["surrealdb"]["ports"] == ["127.0.0.1:8000:8000"]


def test_docker_compose_can_opt_into_worker_runtime() -> None:
    config = docker_module.compose_config(
        image_tag="1.0.0-rc.1",
        api_port=3334,
        web_port=3337,
        surreal_port=8000,
        with_worker=True,
        with_crawler=True,
    )

    services = config["services"]
    assert "worker" in services
    assert "valkey" in services
    assert services["api"]["environment"]["SIBYL_COORDINATION_BACKEND"] == "redis"
    assert services["api"]["image"] == "ghcr.io/hyperb1iss/sibyl-api-crawler:1.0.0-rc.1"
    # API and worker reach the same Valkey through the settings Sibyl reads.
    for name in ("api", "worker"):
        environment = services[name]["environment"]
        assert environment["SIBYL_COORDINATION_BACKEND"] == "redis"
        assert environment["SIBYL_REDIS_HOST"] == "valkey"
        assert environment["SIBYL_REDIS_PORT"] == "6379"
        assert "SIBYL_REDIS_URL" not in environment
        # Both decrypt the same stored settings and verify the same tokens.
        assert environment["SIBYL_SETTINGS_KEY"] == "${SIBYL_SETTINGS_KEY:-}"
        assert environment["SIBYL_JWT_SECRET"] == "${SIBYL_JWT_SECRET}"
    # Production turns password sign-in off, and the bundle has no other way in.
    assert services["api"]["environment"]["SIBYL_LOCAL_AUTH_ENABLED"] == "true"
    # The worker refuses to idle beside a local API, and reports its own health.
    assert services["worker"]["command"] == ["sibyld", "worker", "--require-redis"]
    assert services["worker"]["healthcheck"]["test"] == ["CMD", "sibyld", "worker", "--check"]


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
    assert published_ports("web") == ["3347"]
    assert published_ports("surrealdb") == ["8010"]
    assert config["networks"]["default"]["name"] == "sibyl-test"
    assert config["volumes"]["sibyl_secrets"]["name"] == "sibyl_test_secrets"
    assert config["volumes"]["sibyl_surreal"]["name"] == "sibyl_test_surreal"
    assert config["services"]["api"]["container_name"] == "sibyl-test-api"
    assert config["services"]["secrets-init"]["container_name"] == "sibyl-test-secrets-init"
    assert config["services"]["surrealdb"]["container_name"] == "sibyl-test-surrealdb"


def test_docker_init_writes_runtime_files_and_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_home(tmp_path, monkeypatch)
    docker_dir = tmp_path / "docker"
    monkeypatch.setattr(docker_module, "SIBYL_DOCKER_DIR", docker_dir)
    monkeypatch.setattr(docker_module, "SIBYL_DOCKER_ENV", docker_dir / ".env")
    monkeypatch.setattr(docker_module, "SIBYL_DOCKER_COMPOSE", docker_dir / "docker-compose.yml")

    result = CliRunner().invoke(app, ["docker", "init", "--tag", "1.2.3"])

    assert result.exit_code == 0
    env = (docker_dir / ".env").read_text()
    compose = yaml.safe_load((docker_dir / "docker-compose.yml").read_text())
    assert "SIBYL_IMAGE_TAG=1.2.3" in env
    settings_keys = [line for line in env.splitlines() if line.startswith("SIBYL_SETTINGS_KEY=")]
    assert len(settings_keys) == 1
    assert len(settings_keys[0].removeprefix("SIBYL_SETTINGS_KEY=")) == 64
    assert compose["services"]["api"]["image"] == "ghcr.io/hyperb1iss/sibyl-api:1.2.3"
    ctx = config_store.get_active_context()
    assert ctx is not None
    assert ctx.name == "docker"
    assert ctx.server_url == "http://localhost:3334"


def _docker_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    surreal_image: str = SURREAL_IMAGE_REFERENCE,
    with_crawler: bool = False,
    pull_status: int = 0,
) -> tuple[Path, list[dict[str, object]]]:
    """An initialized 1.3.2 runtime whose SurrealDB slot holds `surreal_image`.

    The returned list records each compose call: its arguments, the compose
    file it read, that file's SurrealDB image, and the SurrealDB image the live
    compose file held at that moment.
    """
    docker_dir = tmp_path / "docker"
    compose_path = docker_dir / "docker-compose.yml"
    monkeypatch.setattr(docker_module, "SIBYL_DOCKER_DIR", docker_dir)
    monkeypatch.setattr(docker_module, "SIBYL_DOCKER_ENV", docker_dir / ".env")
    monkeypatch.setattr(docker_module, "SIBYL_DOCKER_COMPOSE", compose_path)
    monkeypatch.setattr(docker_module, "require_docker", lambda: None)
    monkeypatch.delenv("SIBYL_SURREAL_IMAGE", raising=False)
    docker_module.write_env_file(image_tag="1.3.2", surreal_password="surreal", jwt_secret="jwt")
    config = docker_module.compose_config(
        image_tag="1.3.2",
        api_port=3334,
        web_port=3337,
        surreal_port=8000,
        with_worker=True,
        with_crawler=with_crawler,
    )
    config["services"]["surrealdb"]["image"] = surreal_image
    docker_module.write_compose_file(config)

    calls: list[dict[str, object]] = []

    def surreal_image_in(path: Path) -> str:
        return yaml.safe_load(path.read_text())["services"]["surrealdb"]["image"]

    def fake_run_compose(
        args: list[str], compose_file: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        read = compose_file or compose_path
        calls.append(
            {
                "args": args,
                "file": read.name,
                "surreal": surreal_image_in(read),
                "live_surreal": surreal_image_in(compose_path),
            }
        )
        return subprocess.CompletedProcess(args, pull_status if args == ["pull"] else 0)

    monkeypatch.setattr(docker_module, "run_compose", fake_run_compose)
    return compose_path, calls


def test_docker_upgrade_tag_updates_pinned_compose_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compose_path, _ = _docker_runtime(tmp_path, monkeypatch, with_crawler=True)

    result = CliRunner().invoke(app, ["docker", "upgrade", "--tag", "1.0.0-rc.8"])

    assert result.exit_code == 0, result.output
    env = (compose_path.parent / ".env").read_text()
    services = yaml.safe_load(compose_path.read_text())["services"]
    assert "SIBYL_IMAGE_TAG=1.0.0-rc.8" in env
    assert services["api"]["image"] == "ghcr.io/hyperb1iss/sibyl-api-crawler:1.0.0-rc.8"
    assert services["worker"]["image"] == "ghcr.io/hyperb1iss/sibyl-api-crawler:1.0.0-rc.8"
    assert services["web"]["image"] == "ghcr.io/hyperb1iss/sibyl-web:1.0.0-rc.8"
    assert services["surrealdb"]["image"] == SURREAL_IMAGE_REFERENCE


@pytest.mark.parametrize(
    ("written", "after"),
    [
        ({}, "true"),
        ({"SIBYL_LOCAL_AUTH_ENABLED": "false"}, "false"),
        ({"SIBYL_OIDC__PROVIDERS": "[]"}, None),
    ],
)
def test_docker_upgrade_restores_password_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: dict[str, str], after: str | None
) -> None:
    """An older bundle refused passwords once setup was done; an operator's choice stays."""
    compose_path, _ = _docker_runtime(tmp_path, monkeypatch)
    config = yaml.safe_load(compose_path.read_text())
    environment = config["services"]["api"]["environment"]
    environment.pop("SIBYL_LOCAL_AUTH_ENABLED", None)
    environment.update(written)
    compose_path.write_text(yaml.dump(config, sort_keys=False))

    result = CliRunner().invoke(app, ["docker", "upgrade"])

    assert result.exit_code == 0, result.output
    services = yaml.safe_load(compose_path.read_text())["services"]
    assert services["api"]["environment"].get("SIBYL_LOCAL_AUTH_ENABLED") == after


def _as_older_worker_bundle(compose_path: Path) -> None:
    """Rewrite an initialized bundle the way --with-worker wrote it before 1.5."""
    config = yaml.safe_load(compose_path.read_text())
    services = config["services"]
    for name in ("api", "worker"):
        environment = services[name]["environment"]
        for key in ("SIBYL_REDIS_HOST", "SIBYL_REDIS_PORT", "SIBYL_SETTINGS_KEY"):
            environment.pop(key, None)
        environment["SIBYL_REDIS_URL"] = "redis://valkey:6379/0"
    for key in ("SIBYL_JWT_SECRET", "SIBYL_ENVIRONMENT"):
        services["worker"]["environment"].pop(key)
    services["worker"]["command"] = ["sibyld", "worker"]
    del services["worker"]["healthcheck"]
    compose_path.write_text(yaml.dump(config, sort_keys=False))
    env_path = compose_path.parent / ".env"
    env_path.write_text(
        "\n".join(
            line
            for line in env_path.read_text().splitlines()
            if not line.startswith("SIBYL_SETTINGS_KEY=")
        )
        + "\n"
    )


@pytest.mark.parametrize("running_key", ["A" * 43 + "=", None])
def test_docker_upgrade_migrates_an_older_worker_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, running_key: str | None
) -> None:
    compose_path, _ = _docker_runtime(tmp_path, monkeypatch)
    _as_older_worker_bundle(compose_path)
    monkeypatch.setattr(
        docker_module, "_existing_api_settings_key", lambda: (running_key, running_key is not None)
    )

    result = CliRunner().invoke(app, ["docker", "upgrade"])

    assert result.exit_code == 0, result.output
    services = yaml.safe_load(compose_path.read_text())["services"]
    for name in ("api", "worker"):
        environment = services[name]["environment"]
        assert "SIBYL_REDIS_URL" not in environment
        assert environment["SIBYL_REDIS_HOST"] == "valkey"
        assert environment["SIBYL_REDIS_PORT"] == "6379"
        assert environment["SIBYL_SETTINGS_KEY"] == "${SIBYL_SETTINGS_KEY:-}"
    assert services["worker"]["environment"]["SIBYL_JWT_SECRET"] == "${SIBYL_JWT_SECRET}"
    assert services["worker"]["command"] == ["sibyld", "worker", "--require-redis"]
    assert services["worker"]["healthcheck"]["test"] == ["CMD", "sibyld", "worker", "--check"]
    keys = [
        line.removeprefix("SIBYL_SETTINGS_KEY=")
        for line in (compose_path.parent / ".env").read_text().splitlines()
        if line.startswith("SIBYL_SETTINGS_KEY=")
    ]
    assert len(keys) == 1
    # The API container's own key is kept, so what it encrypted stays readable.
    assert keys[0] == running_key if running_key else len(keys[0]) == 64


def _key_archive(content: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        member = tarfile.TarInfo("settings.key")
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    return buffer.getvalue()


def _docker_cp_answers(
    monkeypatch: pytest.MonkeyPatch, *, stdout: bytes = b"", stderr: bytes = b"", code: int = 0
) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(args, **_kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, code, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(docker_module.subprocess, "run", run)
    return calls


def test_the_key_is_read_from_a_stopped_api_container(monkeypatch: pytest.MonkeyPatch) -> None:
    key = "B" * 43 + "="
    calls = _docker_cp_answers(monkeypatch, stdout=_key_archive(f"{key}\n".encode()))

    assert docker_module._container_settings_key("c0ffee") == key
    # docker cp, unlike compose exec, reads a container that is not running.
    assert calls == [["docker", "cp", "c0ffee:/home/sibyl/.sibyl/settings.key", "-"]]


def test_a_container_without_a_key_file_has_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _docker_cp_answers(
        monkeypatch,
        code=1,
        stderr=b"Error response from daemon: Could not find the file "
        b"/home/sibyl/.sibyl/settings.key in container c0ffee",
    )

    assert docker_module._container_settings_key("c0ffee") is None


def test_a_key_that_cannot_be_read_stops_the_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose_path, calls = _docker_runtime(tmp_path, monkeypatch)
    _as_older_worker_bundle(compose_path)
    env_before = (compose_path.parent / ".env").read_text()
    compose_before = compose_path.read_text()
    monkeypatch.setattr(docker_module, "_api_container_ids", lambda: ["c0ffee"])
    _docker_cp_answers(monkeypatch, code=1, stderr=b"permission denied while reading the daemon")

    result = CliRunner().invoke(app, ["docker", "upgrade"])

    assert result.exit_code == 1
    assert "SIBYL_SETTINGS_KEY" in " ".join(result.output.split())
    assert (compose_path.parent / ".env").read_text() == env_before
    assert compose_path.read_text() == compose_before
    assert calls == []


def test_an_api_that_never_stored_a_secret_gets_a_fresh_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose_path, _ = _docker_runtime(tmp_path, monkeypatch)
    _as_older_worker_bundle(compose_path)
    monkeypatch.setattr(docker_module, "_api_container_ids", lambda: ["c0ffee"])
    monkeypatch.setattr(docker_module, "_container_settings_key", lambda _container: None)

    result = CliRunner().invoke(app, ["docker", "upgrade"])

    assert result.exit_code == 0, result.output
    keys = [
        line
        for line in (compose_path.parent / ".env").read_text().splitlines()
        if line.startswith("SIBYL_SETTINGS_KEY=")
    ]
    assert len(keys) == 1
    assert len(keys[0].removeprefix("SIBYL_SETTINGS_KEY=")) == 64


def test_docker_upgrade_keeps_a_settings_key_and_hand_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose_path, _ = _docker_runtime(tmp_path, monkeypatch)
    config = yaml.safe_load(compose_path.read_text())
    config["services"]["worker"]["environment"]["SIBYL_REDIS_HOST"] = "redis.internal"
    compose_path.write_text(yaml.dump(config, sort_keys=False))
    env_before = (compose_path.parent / ".env").read_text()
    monkeypatch.setattr(
        docker_module,
        "_existing_api_settings_key",
        lambda: (_ for _ in ()).throw(AssertionError("an env key needs no API container")),
    )

    result = CliRunner().invoke(app, ["docker", "upgrade"])

    assert result.exit_code == 0, result.output
    assert (compose_path.parent / ".env").read_text() == env_before
    worker = yaml.safe_load(compose_path.read_text())["services"]["worker"]
    assert worker["environment"]["SIBYL_REDIS_HOST"] == "redis.internal"


@pytest.mark.parametrize("tag_args", [[], ["--tag", "1.4.0"]])
def test_docker_upgrade_moves_older_surreal_default_to_shipped_pin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tag_args: list[str],
) -> None:
    old_pin = "${SIBYL_SURREAL_IMAGE:-surrealdb/surrealdb:v4.0.0-beta.1}"
    compose_path, calls = _docker_runtime(tmp_path, monkeypatch, surreal_image=old_pin)

    result = CliRunner().invoke(app, ["docker", "upgrade", *tag_args])

    assert result.exit_code == 0, result.output
    services = yaml.safe_load(compose_path.read_text())["services"]
    assert services["surrealdb"]["image"] == SURREAL_IMAGE_REFERENCE
    assert f"Upgrading SurrealDB from v4.0.0-beta.1 to {shipped_surreal_tag()}" in result.output
    # The pull reads a staged copy with the new pin while the live file still
    # holds the old one; only then does the live file move and `up -d` run.
    assert calls == [
        {
            "args": ["pull"],
            "file": "docker-compose.upgrade.yml",
            "surreal": SURREAL_IMAGE_REFERENCE,
            "live_surreal": old_pin,
        },
        {
            "args": ["up", "-d"],
            "file": "docker-compose.yml",
            "surreal": SURREAL_IMAGE_REFERENCE,
            "live_surreal": SURREAL_IMAGE_REFERENCE,
        },
    ]
    # Compose holds the API until the recreated SurrealDB reports healthy.
    assert services["api"]["depends_on"]["surrealdb"] == {"condition": "service_healthy"}
    assert not (compose_path.parent / "docker-compose.upgrade.yml").exists()


def test_docker_upgrade_failed_pull_leaves_pins_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compose_path, calls = _docker_runtime(
        tmp_path,
        monkeypatch,
        surreal_image="${SIBYL_SURREAL_IMAGE:-surrealdb/surrealdb:v4.0.0-beta.1}",
        pull_status=1,
    )
    env_path = compose_path.parent / ".env"
    compose_before, env_before = compose_path.read_text(), env_path.read_text()

    result = CliRunner().invoke(app, ["docker", "upgrade", "--tag", "1.4.0"])

    assert result.exit_code == 1
    # The running 1.3.2 containers and the pins that describe them still agree.
    assert compose_path.read_text() == compose_before
    assert env_path.read_text() == env_before
    assert [call["args"] for call in calls] == [["pull"]]
    assert "Failed to pull the upgrade images" in result.output
    assert "Docker deployment upgraded" not in result.output
    assert not (compose_path.parent / "docker-compose.upgrade.yml").exists()


@pytest.mark.parametrize("source", ["env-file", "shell"])
def test_docker_upgrade_keeps_explicit_surreal_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    compose_path, calls = _docker_runtime(
        tmp_path,
        monkeypatch,
        surreal_image="${SIBYL_SURREAL_IMAGE:-surrealdb/surrealdb:v4.0.0-beta.1}",
    )
    pinned = "registry.example/surrealdb:v4.0.0-patched"
    env_path = compose_path.parent / ".env"
    if source == "shell":
        monkeypatch.setenv("SIBYL_SURREAL_IMAGE", pinned)
    else:
        env_path.write_text(env_path.read_text() + f"SIBYL_SURREAL_IMAGE={pinned}\n")
    env_before = env_path.read_text()

    result = CliRunner().invoke(app, ["docker", "upgrade"])

    assert result.exit_code == 0, result.output
    # The override still feeds the interpolated slot, and nothing rewrote it.
    image = yaml.safe_load(compose_path.read_text())["services"]["surrealdb"]["image"]
    assert image.startswith("${SIBYL_SURREAL_IMAGE:-")
    assert env_path.read_text() == env_before
    assert f"keeps SurrealDB on {pinned}" in result.output
    assert [call["args"] for call in calls] == [["pull"], ["up", "-d"]]


@pytest.mark.parametrize(
    "image",
    [
        "surrealdb/surrealdb:v3.2.3",
        "registry.example/surrealdb:custom",
        "${SIBYL_SURREAL_IMAGE:-surrealdb/surrealdb:nightly}",
        "${SIBYL_SURREAL_IMAGE:-surrealdb/surrealdb:v4.3.0}",
    ],
)
def test_docker_upgrade_leaves_hand_edited_surreal_image(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    image: str,
) -> None:
    compose_path, _ = _docker_runtime(tmp_path, monkeypatch, surreal_image=image)
    surrealdb_before = yaml.safe_load(compose_path.read_text())["services"]["surrealdb"]

    result = CliRunner().invoke(app, ["docker", "upgrade"])

    assert result.exit_code == 0, result.output
    services = yaml.safe_load(compose_path.read_text())["services"]
    assert services["surrealdb"] == surrealdb_before
    # The guard follows the image as written, so a start it would open wrong refuses.
    assert services["surreal-init"]["environment"]["SURREAL_IMAGE"] == image
    assert "Leaving the SurrealDB image" in result.output


def _as_3x_surreal_bundle(compose_path: Path) -> dict[str, object]:
    """Rewrite the bundle's surrealdb service the way a 3.x CLI wrote it; return it."""
    config = yaml.safe_load(compose_path.read_text())
    service = config["services"]["surrealdb"]
    service["image"] = "${SIBYL_SURREAL_IMAGE:-surrealdb/surrealdb:v3.2.4}"
    service["command"][-1] = "rocksdb:///data/sibyl.db"
    del service["environment"]
    del service["healthcheck"]["start_period"]
    compose_path.write_text(yaml.dump(config, sort_keys=False))
    return service


def test_docker_upgrade_holds_an_older_major_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 3.x image keeps its RocksDB path; only `--surreal-major` crosses the major."""
    compose_path, calls = _docker_runtime(tmp_path, monkeypatch)
    held = _as_3x_surreal_bundle(compose_path)

    result = CliRunner().invoke(app, ["docker", "upgrade", "--tag", "1.4.0"])

    assert result.exit_code == 0, result.output
    services = yaml.safe_load(compose_path.read_text())["services"]
    assert services["surrealdb"] == held
    assert services["surrealdb"]["command"][-1] == "rocksdb:///data/sibyl.db"
    assert services["surreal-init"]["environment"] == {
        "SURREAL_IMAGE": held["image"],
        "SURREAL_STORE": "rocksdb:///data/sibyl.db",
    }
    assert services["api"]["image"] == "ghcr.io/hyperb1iss/sibyl-api:1.4.0"
    output = " ".join(result.output.split())
    assert "SurrealDB stays on v3.2.4" in output
    assert "converts its data in place" in output
    assert "sibyl docker upgrade --surreal-major" in output
    assert [call["args"] for call in calls] == [["pull"], ["up", "-d"]]


def test_up_starts_local_runtime_without_agent_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_dir = tmp_path / "local"
    monkeypatch.setattr(local_module, "SIBYL_LOCAL_DIR", local_dir)
    monkeypatch.setattr(local_module, "SIBYL_LOCAL_ENV", local_dir / ".env")
    monkeypatch.setattr(local_module, "SIBYL_LOCAL_COMPOSE", local_dir / "docker-compose.yml")
    monkeypatch.setattr(local_module, "check_docker", lambda: True)
    monkeypatch.setattr(local_module, "check_docker_compose", lambda: True)
    monkeypatch.setattr(local_module, "is_running", lambda: False)
    monkeypatch.setattr(local_module, "wait_for_healthy", lambda: True)

    opened_urls: list[str] = []
    compose_calls: list[list[str]] = []
    monkeypatch.setattr(local_module.webbrowser, "open", opened_urls.append)

    def fake_run_compose(
        args: list[str],
        capture: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        compose_calls.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(local_module, "run_compose", fake_run_compose)

    result = CliRunner().invoke(app, ["up", "--pull", "--no-browser"])

    assert result.exit_code == 0
    assert opened_urls == []
    assert compose_calls == [["pull", "--quiet"], ["up", "-d"]]
    assert (local_dir / ".env").exists()
    assert (local_dir / "docker-compose.yml").exists()
    assert "sibyl local setup" not in result.output
    assert "Connect page" in result.output


def _fresh_config(runtime: str) -> dict:
    if runtime == "local":
        return local_module.compose_config_for("test")
    return docker_module.compose_config(
        image_tag="test",
        api_port=3334,
        web_port=3337,
        surreal_port=8000,
        with_worker=True,
        with_crawler=False,
    )


@pytest.mark.parametrize("runtime", ["local", "docker"])
def test_fresh_configs_run_surrealdb_4_on_a_surrealkv_store(runtime: str) -> None:
    surrealdb = _fresh_config(runtime)["services"]["surrealdb"]

    assert SURREAL_IMAGE == "surrealdb/surrealdb:v4.0.1"
    assert surrealdb["image"] == SURREAL_IMAGE_REFERENCE
    assert surrealdb["command"][-1] == SURREAL_STORE_PATH == "surrealkv:///data/sibyl.db"
    assert not any("rocksdb" in part for part in surrealdb["command"])
    assert surrealdb["environment"] == SURREAL_STORAGE_ENV
    healthcheck = surrealdb["healthcheck"]
    assert healthcheck["test"] == [
        "CMD",
        "/surreal",
        "is-ready",
        "--endpoint",
        "http://localhost:8000",
    ]
    # Nothing listens while 4.0 converts a store; start-period failures do not count.
    assert healthcheck["start_period"] == "10m"


@pytest.mark.parametrize("runtime", ["local", "docker"])
def test_surreal_volume_initialization_preserves_nonroot_and_existing_files(runtime: str) -> None:
    config = (
        local_module.COMPOSE_CONFIG
        if runtime == "local"
        else docker_module.compose_config(
            image_tag="test",
            api_port=3334,
            web_port=3337,
            surreal_port=8000,
            with_worker=False,
            with_crawler=False,
        )
    )
    services = config["services"]
    initializer = services["surreal-init"]
    database = services["surrealdb"]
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
    assert (
        database["volumes"]
        == initializer["volumes"]
        == [
            {
                "type": "volume",
                "source": "sibyl_surreal",
                "target": "/data",
                "volume": {"nocopy": True},
            }
        ]
    )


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
