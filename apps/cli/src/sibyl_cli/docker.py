"""The Docker deployment on this machine: `sibyl up`, `sibyl down` and `sibyl docker`."""

from __future__ import annotations

import io
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import webbrowser
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from importlib.metadata import version as package_version
from pathlib import Path, PurePosixPath
from typing import Annotated, Any

import typer
import yaml
from rich.markup import escape

from sibyl_cli import containers, host
from sibyl_cli.common import NEON_CYAN, console, error, info, notice, success, warn
from sibyl_cli.docker_storage import (
    MANAGED_SURREAL_IMAGE,
    SURREAL_IMAGE,
    SURREAL_IMAGE_REFERENCE,
    SURREAL_STORAGE_ENV,
    SURREAL_STORE_PATH,
    SURREAL_VOLUME,
    plan_surreal_major_upgrade,
    run_surreal_major_upgrade,
    surreal_data_mount,
    surreal_healthcheck,
    surreal_image_override,
    surreal_init_for,
    surreal_kept_message,
    surreal_volume_initializer,
    upgraded_surreal_image,
    write_atomically,
)

try:
    import fcntl
except ImportError:  # Windows has no flock.
    fcntl = None

app = typer.Typer(
    help="Inspect and upgrade the server `sibyl up` started",
    no_args_is_help=True,
)
# `sibyl update` up to 1.6 upgrades this CLI, then runs `sibyl local upgrade
# --tag <version>` with it. Without this the server would stay behind.
legacy_local_app = typer.Typer(help="Use `sibyl docker` instead")


# ============================================================================
# Where the deployment lives
# ============================================================================


API_IMAGE = "ghcr.io/hyperb1iss/sibyl-api"
WEB_IMAGE = "ghcr.io/hyperb1iss/sibyl-web"


# A number, or a variable whose default is one: `${SIBYL_API_PORT:-3334}`.
_HOST_PORT = re.compile(r"(?:^|:)([1-9]\d*|\$\{\w+:?-\d+\})$")


def published_port(service: dict[str, Any], container_port: int) -> str | None:
    """The host port that reaches this port of the container, as the file writes it.

    None when the file does not say: nothing publishes the port, Docker picks
    one, or the entry is a range.
    """
    for entry in service.get("ports") or []:
        if isinstance(entry, dict):
            host = str(entry.get("published"))
            target = f"{entry.get('target')}/{entry.get('protocol', 'tcp')}"
        else:
            host, _, target = str(entry).rpartition(":")
        if target.removesuffix("/tcp") == str(container_port) and (port := _HOST_PORT.search(host)):
            return port[1]
    return None


@dataclass(frozen=True)
class Deployment:
    """A compose file and the secrets beside it."""

    directory: Path

    @property
    def compose_file(self) -> Path:
        return self.directory / "docker-compose.yml"

    @property
    def env_file(self) -> Path:
        return self.directory / ".env"

    @property
    def exists(self) -> bool:
        return self.compose_file.exists()

    def config(self) -> dict[str, Any]:
        """The compose file, or an exit when it cannot be read."""
        try:
            config = yaml.safe_load(self.compose_file.read_text())
            if isinstance(config["services"]["api"], dict):
                return config
        except (OSError, yaml.YAMLError, KeyError, TypeError):
            pass
        error(f"Could not read the API service in {self.compose_file}.")
        raise typer.Exit(1)

    def write(self, config: dict[str, Any], path: Path | None = None) -> None:
        text = yaml.dump(config, default_flow_style=False, sort_keys=False)
        (path or self.compose_file).write_text(text)

    def compose_command(self, args: Iterable[str], compose_file: Path | None = None) -> list[str]:
        file = str(compose_file or self.compose_file)
        return ["docker", "compose", "-f", file, "--env-file", str(self.env_file), *args]

    def compose(self, *args: str, compose_file: Path | None = None) -> bool:
        """Run Docker Compose with its output on the terminal; whether it succeeded."""
        return subprocess.run(self.compose_command(args, compose_file), check=False).returncode == 0

    def service(self, name: str) -> dict[str, Any]:
        service = self.config()["services"].get(name)
        return service if isinstance(service, dict) else {}

    def pinned_tag(self) -> str | None:
        """The tag of the API image the compose file names."""
        return containers.tag_of(self.service("api").get("image"))

    @property
    def runs_published_api(self) -> bool:
        """Whether the API runs an image Sibyl publishes, which an upgrade can move."""
        return str(self.service("api").get("image")).startswith(f"{API_IMAGE}:")

    def running_api(self) -> containers.ComposeContainer | None:
        """This deployment's running API container, if there is one."""
        ours = containers.containers_for(self.compose_file) or []
        return next((container for container in ours if container.service == "api"), None)

    def running_tag(self) -> str | None:
        """The version the API runs, or None when it is stopped or Docker cannot tell."""
        running = self.running_api()
        if running is None:
            return None
        return containers.tag_of(running.image) or containers.created_image_tag(
            running.container_id
        )

    def api_tag(self) -> str | None:
        """The version in use: what the API runs, else what the compose file names.

        An interrupted upgrade leaves the compose file ahead of the container.
        """
        return self.running_tag() or self.pinned_tag()

    def url(self, service: str) -> str:
        """Where this machine reaches a service, from the host port it publishes."""
        default = {"api": 3334, "web": 3337}[service]
        port = published_port(self.service(service), default) or ""
        return f"http://localhost:{port if port.isdigit() else default}"

    def wait_until_ready(self, timeout: int = 120) -> bool:
        return containers.wait_until_ready(f"{self.url('api')}/api/health/ready", timeout)


def deployment_folders() -> tuple[Path, Path]:
    """Where a deployment can be: the current folder, then the one of older CLIs."""
    home = Path.home() / ".sibyl"
    return home / "docker", home / "local"


def find_deployment() -> Deployment:
    """This machine's deployment, or where `sibyl up` would write one.

    `sibyl up` kept its files in ~/.sibyl/local until 1.7, and `sibyl docker`
    kept its own in ~/.sibyl/docker. Both used the same containers and data,
    so a machine has one deployment, in whichever folder it was written.
    """
    folders = deployment_folders()
    found = [Deployment(folder) for folder in folders if Deployment(folder).exists]
    if len(found) == 2:
        in_use = [one for one in found if containers.containers_for(one.compose_file)]
        if len(in_use) != 1:
            error(f"Two setups share this machine's database: {folders[0]} and {folders[1]}.")
            notice(
                "Only the one that created the database has its password. "
                "Move the other folder out of ~/.sibyl, then run this again."
            )
            raise typer.Exit(1)
        return in_use[0]
    return found[0] if found else Deployment(folders[0])


def require_deployment() -> Deployment:
    deployment = find_deployment()
    if not deployment.exists:
        error("There is no Docker deployment on this machine.")
        notice("Start one with: sibyl up")
        raise typer.Exit(1)
    if not deployment.env_file.exists():
        error(f"{deployment.env_file} is missing. It holds the database password and server keys.")
        notice(f"Restore it from a backup, or move {deployment.directory} away to start over.")
        raise typer.Exit(1)
    return deployment


def refuse_second_setup(deployment: Deployment) -> None:
    """Keep a converted database away from a setup that may open it with SurrealDB 3."""
    for folder in deployment_folders():
        if folder != deployment.directory and Deployment(folder).exists:
            error(
                f"{folder} is a second setup on the same database. With an older SurrealDB, "
                "it would open the converted data as an empty database. Nothing changed."
            )
            notice("Move that folder out of ~/.sibyl, then run this again.")
            raise typer.Exit(1)


def refuse_foreign_server(deployment: Deployment) -> None:
    """Stop when a `sibyl-api` container runs that this deployment did not create."""
    running = containers.running_containers()
    if running is None:
        error("Docker did not say which containers run. Nothing changed.")
        raise typer.Exit(1)
    ours = deployment.compose_file.resolve()
    if any(one.name == "sibyl-api" and ours not in one.config_files for one in running):
        error("A sibyl-api container that `sibyl up` did not start is already running.")
        notice("Manage it with the Compose file that started it. Nothing changed.")
        raise typer.Exit(1)


# ============================================================================
# What `sibyl up` writes the first time
# ============================================================================

SURREAL_LOGIN_ENV = {
    "SIBYL_SURREAL_URL": "ws://surrealdb:8000/rpc",
    "SIBYL_SURREAL_USERNAME": "${SIBYL_SURREAL_USERNAME:-root}",
    "SIBYL_SURREAL_PASSWORD": "${SIBYL_SURREAL_PASSWORD}",
}
# From the env file, so stored secrets survive the container being recreated
# and every process decrypts them alike.
SETTINGS_KEY_ENV = {"SIBYL_SETTINGS_KEY": "${SIBYL_SETTINGS_KEY:-}"}
# The API and the worker share these: the worker verifies the API's tokens and
# decrypts the settings it saved.
SERVER_KEYS_ENV = {
    "SIBYL_JWT_SECRET": "${SIBYL_JWT_SECRET}",
    **SETTINGS_KEY_ENV,
    "SIBYL_ENVIRONMENT": "production",
}
PROVIDER_KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")
PROVIDER_ENV = {f"SIBYL_{key}": f"${{SIBYL_{key}:-}}" for key in PROVIDER_KEYS}
# Password sign-in is off by default in production, and this deployment starts
# with no other way to sign in.
LOCAL_AUTH_ENV = {"SIBYL_LOCAL_AUTH_ENABLED": "true"}
# Either name turns on sign-in with GitHub.
GITHUB_SIGN_IN_ENV = ("SIBYL_GITHUB_CLIENT_ID", "GITHUB_CLIENT_ID")
# Where the API and worker find the bundled Valkey. Settings read the host and
# port; there is no URL setting, so a URL here would leave both on localhost.
VALKEY_ADDRESS = {"SIBYL_REDIS_HOST": "valkey", "SIBYL_REDIS_PORT": "6379"}
# What the server writes outside the database, its nightly backups above all, has
# to outlive the container. The volume covers the image user's whole home,
# because Docker gives a new volume the owner of the folder it covers, and only
# the home is in the image.
FILES_VOLUME = "sibyl_files"
FILES_MOUNT = f"{FILES_VOLUME}:/home/sibyl"
BACKUPS_PATH = "/home/sibyl/.sibyl/backups"
# Naming the folder tells the API and the worker that they share it.
BACKUPS_ENV = {"SIBYL_BACKUP_DIR": BACKUPS_PATH}
API_HEALTHCHECK = {
    "test": [
        "CMD",
        "python",
        "-c",
        "import httpx; httpx.get('http://localhost:3334/api/health/ready', trust_env=False).raise_for_status()",
    ],
    "interval": "10s",
    "timeout": "5s",
    "retries": 5,
    # The first start on a new SurrealDB major rebuilds the auth and content
    # indexes before it serves; dependents must not give up.
    "start_period": "10m",
}
WORKER_COMMAND = ["sibyld", "worker", "--require-redis"]
# The image's own healthcheck asks the API port, which a worker does not serve.
WORKER_HEALTHCHECK = {
    "test": ["CMD", "sibyld", "worker", "--check"],
    "interval": "30s",
    "timeout": "10s",
    "retries": 3,
    "start_period": "30s",
}


def compose_config(
    *,
    image_tag: str,
    api_port: int = 3334,
    web_port: int = 3337,
    surreal_port: int = 8000,
    with_worker: bool = False,
) -> dict[str, Any]:
    server_image = f"{API_IMAGE}:{image_tag}"
    server_env = {
        "SIBYL_STORE": "surreal",
        "SIBYL_AUTH_STORE": "surreal",
        "SIBYL_COORDINATION_BACKEND": "redis" if with_worker else "local",
        **(VALKEY_ADDRESS if with_worker else {}),
        **SURREAL_LOGIN_ENV,
        **SERVER_KEYS_ENV,
        **PROVIDER_ENV,
        **BACKUPS_ENV,
    }
    services: dict[str, Any] = {
        "api": {
            "image": server_image,
            "container_name": "sibyl-api",
            "ports": [f"127.0.0.1:{api_port}:3334"],
            "depends_on": {"surrealdb": {"condition": "service_healthy"}},
            "environment": {
                **server_env,
                "SIBYL_PUBLIC_URL": f"http://localhost:{web_port}",
                # Where MCP clients are sent to sign in. The web app's port, the
                # default, forwards none of the OAuth paths.
                "SIBYL_SERVER_URL": f"http://localhost:{api_port}",
                "SIBYL_SERVER_HOST": "0.0.0.0",
                "SIBYL_SERVER_PORT": "3334",
                **LOCAL_AUTH_ENV,
            },
            "volumes": [FILES_MOUNT],
            "healthcheck": deepcopy(API_HEALTHCHECK),
            "restart": "unless-stopped",
        },
        "web": {
            "image": f"{WEB_IMAGE}:{image_tag}",
            "container_name": "sibyl-web",
            "ports": [f"127.0.0.1:{web_port}:3337"],
            "depends_on": {"api": {"condition": "service_healthy"}},
            "environment": {
                "SIBYL_API_URL": "http://api:3334/api",  # Server-side (SSR) fetches
                "NEXT_PUBLIC_API_URL": f"http://localhost:{api_port}",  # Browser fetches
                "NODE_ENV": "production",
                # Next.js standalone binds 0.0.0.0 (IPv4 only) by default; :: makes
                # the server dual-stack so it answers on both ::1 and 127.0.0.1.
                "HOSTNAME": "::",
            },
            "healthcheck": {
                "test": ["CMD", "wget", "-q", "--spider", "http://127.0.0.1:3337/"],
                "interval": "10s",
                "timeout": "5s",
                "retries": 3,
            },
            "restart": "unless-stopped",
        },
        "surreal-init": surreal_volume_initializer(SURREAL_IMAGE_REFERENCE, SURREAL_STORE_PATH),
        "surrealdb": {
            "image": SURREAL_IMAGE_REFERENCE,
            "container_name": "sibyl-surrealdb",
            "depends_on": {"surreal-init": {"condition": "service_completed_successfully"}},
            "command": [
                "start",
                "--log",
                "info",
                "--user",
                SURREAL_LOGIN_ENV["SIBYL_SURREAL_USERNAME"],
                "--pass",
                SURREAL_LOGIN_ENV["SIBYL_SURREAL_PASSWORD"],
                SURREAL_STORE_PATH,
            ],
            "environment": dict(SURREAL_STORAGE_ENV),
            "ports": [f"127.0.0.1:{surreal_port}:8000"],
            "volumes": [surreal_data_mount()],
            "healthcheck": surreal_healthcheck(),
            "restart": "unless-stopped",
        },
    }
    if with_worker:
        services["valkey"] = {
            "image": "${SIBYL_VALKEY_IMAGE:-valkey/valkey:8-alpine}",
            "container_name": "sibyl-valkey",
            "restart": "unless-stopped",
        }
        services["worker"] = {
            "image": server_image,
            "container_name": "sibyl-worker",
            "command": list(WORKER_COMMAND),
            "depends_on": {
                "api": {"condition": "service_started"},
                "valkey": {"condition": "service_started"},
            },
            "environment": dict(server_env),
            "volumes": [FILES_MOUNT],
            "healthcheck": deepcopy(WORKER_HEALTHCHECK),
            "restart": "unless-stopped",
        }
        services["api"]["depends_on"]["valkey"] = {"condition": "service_started"}
    return {
        "services": services,
        "volumes": {name: {"name": name} for name in (SURREAL_VOLUME, FILES_VOLUME)},
        "networks": {"default": {"name": "sibyl"}},
    }


def provider_keys_from_shell() -> dict[str, str]:
    """The model provider keys this shell exports, under either name Sibyl reads."""
    found = {key: os.environ.get(f"SIBYL_{key}") or os.environ.get(key) for key in PROVIDER_KEYS}
    return {key: value for key, value in found.items() if value}


def write_env_file(deployment: Deployment, provider_keys: dict[str, str]) -> None:
    lines = [
        "# Written by `sibyl up`. Back this file up: the database password and the",
        "# keys below cannot be recovered from the server.",
        "SIBYL_SURREAL_USERNAME=root",
        # Hex, because SurrealDB takes a password that starts with a dash for an option.
        f"SIBYL_SURREAL_PASSWORD={secrets.token_hex(32)}",
        f"SIBYL_JWT_SECRET={secrets.token_hex(32)}",
        f"SIBYL_SETTINGS_KEY={secrets.token_hex(32)}",
        *(f"SIBYL_{key}={provider_keys.get(key, '')}" for key in PROVIDER_KEYS),
    ]
    handle = os.open(deployment.env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w") as stream:
        stream.write("\n".join(lines) + "\n")


def cli_image_tag() -> str:
    """The server image this CLI was released with, or an exit when it has none."""
    version = package_version("sibyl-dev")
    if tag := containers.release_image_tag(version):
        return tag
    error(f"This CLI is {version}, which has no published server image.")
    notice("Choose a release with --tag.")
    raise typer.Exit(1)


def _leftover_database() -> bool:
    """Whether the data volume exists although no setup does."""
    result = subprocess.run(
        ["docker", "volume", "inspect", SURREAL_VOLUME], capture_output=True, check=False
    )
    return result.returncode == 0


def set_up(deployment: Deployment, **choices: Any) -> None:
    """Write the compose file and new secrets for a first start."""
    refuse_foreign_server(deployment)
    if "image_tag" not in choices:
        choices["image_tag"] = cli_image_tag()
    if _leftover_database():
        error(f"The Docker volume {SURREAL_VOLUME} holds a database, but its password is gone.")
        notice(f"Put the folder that belongs to it back: {deployment.directory}")
        notice(f"Or delete that data for good: docker volume rm {SURREAL_VOLUME}")
        raise typer.Exit(1)
    deployment.directory.mkdir(parents=True, exist_ok=True)
    provider_keys = provider_keys_from_shell()
    write_env_file(deployment, provider_keys)
    deployment.write(compose_config(**choices))
    success(f"Wrote {deployment.compose_file} and new secrets beside it")
    if not provider_keys:
        warn("No model provider key found in this shell. Add one in the web app.")


# ============================================================================
# Upgrading
# ============================================================================

# The URL setting files before 1.5 carried in place of VALKEY_ADDRESS, which
# Sibyl never read.
LEGACY_VALKEY_URL = "redis://valkey:6379/0"
# `sibyl up` pinned these until 1.7. An environment value locks the model
# setting in the web app, and a pinned model outlives its provider's support.
LEGACY_MODEL_ENV = {
    "SIBYL_LLM_PROVIDER": {"anthropic"},
    "SIBYL_LLM_MODEL": {"claude-haiku-4-5", "claude-haiku-5-5"},
}


def _retag_managed_image(image: str, image_tag: str) -> str:
    for repository in (API_IMAGE, WEB_IMAGE):
        if image.startswith(f"{repository}:"):
            return f"{repository}:{image_tag}"
    warn(f"Leaving the image {escape(image)} as written")
    return image


def _plan_surreal_image(service: dict[str, Any], env_file: Path) -> None:
    """Move an older CLI-written SurrealDB default up to the server this CLI runs.

    Only the default inside `${SIBYL_SURREAL_IMAGE:-...}` moves, never backwards
    and never across a major, so SIBYL_SURREAL_IMAGE still wins and a
    hand-written image stays. Only the image moves: the command and
    environment stay as written, so a held service keeps the store path its
    own server opens.
    """
    image = service.get("image")
    if not isinstance(image, str):
        return

    if image != SURREAL_IMAGE_REFERENCE:
        moved = upgraded_surreal_image(image)
        if moved is None:
            warn(surreal_kept_message(image))
            return
        service["image"] = moved
        match = MANAGED_SURREAL_IMAGE.fullmatch(image)
        shipped_tag = SURREAL_IMAGE.rpartition(":")[2]
        info(
            f"Upgrading SurrealDB from {match['tag'] if match else escape(image)} to {shipped_tag}"
        )

    override = surreal_image_override(env_file)
    if override and override != SURREAL_IMAGE:
        warn(
            f"SIBYL_SURREAL_IMAGE keeps SurrealDB on {escape(override)}; "
            f"this CLI runs {SURREAL_IMAGE}."
        )


def _migrate_server_service(name: str, service: dict[str, Any]) -> None:
    """Bring an older API or worker service up to what `sibyl up` writes now.

    Older files pointed both at Valkey through a URL setting Sibyl never read,
    gave the worker no keys, kept the settings key inside the API container,
    pinned the model, refused password sign-in once setup was done, and sent MCP
    clients to sign in at the web app's port. Only what the CLI wrote is
    rewritten; a value edited by hand stays.
    """
    environment = service.get("environment")
    if not isinstance(environment, dict):
        return
    if environment.get("SIBYL_REDIS_URL") == LEGACY_VALKEY_URL:
        del environment["SIBYL_REDIS_URL"]
        for key, value in VALKEY_ADDRESS.items():
            environment.setdefault(key, value)
    for key, written in LEGACY_MODEL_ENV.items():
        if environment.get(key) in written:
            del environment[key]
    if name == "worker":
        for key, value in SERVER_KEYS_ENV.items():
            environment.setdefault(key, value)
        if service.get("command") == ["sibyld", "worker"]:
            service["command"] = list(WORKER_COMMAND)
        service.setdefault("healthcheck", deepcopy(WORKER_HEALTHCHECK))
        return

    environment.setdefault(*next(iter(SETTINGS_KEY_ENV.items())))
    # The server reads its own settings in either case.
    named = {key.upper() for key in environment}
    # With SSO added by hand, or settings kept in a file of their own, an unset
    # value may be how the operator keeps passwords off.
    if "env_file" not in service and not any(key.startswith("SIBYL_OIDC") for key in named):
        for key, value in LOCAL_AUTH_ENV.items():
            environment.setdefault(key, value)
        # A sign-in provider returns people only to the address it was given, and
        # a server with a public address of its own is not on localhost.
        if (
            named.isdisjoint(GITHUB_SIGN_IN_ENV)
            and str(environment.get("SIBYL_PUBLIC_URL")).startswith("http://localhost:")
            and (port := published_port(service, 3334))
        ):
            environment.setdefault("SIBYL_SERVER_URL", f"http://localhost:{port}")
    probe = (service.get("healthcheck") or {}).get("test") or [""]
    if "localhost:3334/api/health" in str(probe[-1]):
        ours = deepcopy(API_HEALTHCHECK)
        service["healthcheck"] = {**ours, **service["healthcheck"], "test": ours["test"]}


def upgraded_compose_config(
    config: dict[str, Any], image_tag: str, env_file: Path
) -> dict[str, Any]:
    """The compose config an upgrade moves to, leaving `config` as it is."""
    target = deepcopy(config)
    services = target["services"]
    for name, service in services.items():
        if not isinstance(service, dict):
            continue
        if name in ("api", "web", "worker") and isinstance(service.get("image"), str):
            service["image"] = _retag_managed_image(service["image"], image_tag)
        if name in ("api", "worker"):
            _migrate_server_service(name, service)
    surreal = services.get("surrealdb")
    if isinstance(surreal, dict):
        _plan_surreal_image(surreal, env_file)
        # The guard follows whatever SurrealDB service the upgrade leaves. Files
        # from before 1.4 have none.
        if "surreal-init" in services or MANAGED_SURREAL_IMAGE.fullmatch(str(surreal.get("image"))):
            services["surreal-init"] = surreal_init_for(surreal)
    _mount_files(target)
    return target


# Where an older API kept the settings key it generated for itself.
API_SETTINGS_KEY_PATH = "/home/sibyl/.sibyl/settings.key"
_MISSING_PATH_MARKERS = ("could not find the file", "no such container:path")


def _env_assignment(line: str) -> tuple[str, str]:
    name, _, value = line.removeprefix("export ").partition("=")
    return name.strip(), value.strip().strip("\"'")


def _env_settings_key(deployment: Deployment) -> str | None:
    lines = deployment.env_file.read_text().splitlines()
    return dict(map(_env_assignment, lines)).get("SIBYL_SETTINGS_KEY") or None


def _container_ids(deployment: Deployment, *services: str) -> list[str]:
    """The containers of these services, running or stopped."""
    result = subprocess.run(
        deployment.compose_command(["ps", "--all", "--quiet", *services]),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise containers.ContainerUnreadableError(
            result.stderr.strip() or "docker compose ps failed"
        )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _own_settings_key(container_id: str) -> str | None:
    """The key an API container made for itself, or None if it was given one.

    ``docker cp`` reads a stopped container as well as a running one, which
    ``docker compose exec`` cannot.
    """
    if containers.was_given(container_id, "SIBYL_SETTINGS_KEY"):
        return None
    result = subprocess.run(
        ["docker", "cp", f"{container_id}:{API_SETTINGS_KEY_PATH}", "-"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode(errors="replace").strip()
        if any(marker in detail.lower() for marker in _MISSING_PATH_MARKERS):
            return None
        raise containers.ContainerUnreadableError(detail or f"docker cp exited {result.returncode}")
    try:
        with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
            member = next(entry for entry in archive.getmembers() if entry.isfile())
            content = archive.extractfile(member)
            key = content.read().decode().strip() if content is not None else ""
    except (tarfile.TarError, StopIteration, UnicodeDecodeError) as exc:
        raise containers.ContainerUnreadableError(f"unreadable key file: {exc}") from exc
    if len(key) != 44 or not key.endswith("="):
        raise containers.ContainerUnreadableError("the key file does not hold a settings key")
    return key


def _pass_settings_key_to_the_server(deployment: Deployment) -> None:
    """Have the compose file hand the env file's settings key to the API and worker."""
    config = deployment.config()
    changed = False
    for name in ("api", "worker"):
        environment = (config["services"].get(name) or {}).get("environment")
        if isinstance(environment, dict):
            for key, value in SETTINGS_KEY_ENV.items():
                changed = changed or key not in environment
                environment.setdefault(key, value)
    if changed:
        deployment.write(config)


def _write_settings_key(deployment: Deployment, key: str) -> None:
    lines = deployment.env_file.read_text().splitlines()
    kept = [line for line in lines if _env_assignment(line)[0] != "SIBYL_SETTINGS_KEY"]
    # The same file holds the only copy of the database password.
    text = "\n".join([*kept, f"SIBYL_SETTINGS_KEY={key}"]) + "\n"
    write_atomically(deployment.env_file, text, mode=0o600)


def keep_settings_key(deployment: Deployment, *, stopping: bool = False) -> None:
    """Move the settings key out of the API container, before that is replaced.

    An older API generated its key inside its container, so removing or
    recreating the container made every saved provider key unreadable. The
    key, read from the container whether it is running or stopped, goes into
    the env file, even over one already there: a container that made its own
    key was never given that one. A key that exists but cannot be read stops
    the command instead of being lost.
    """
    saved = _env_settings_key(deployment)
    try:
        container_ids = _container_ids(deployment, "api")
        own = next(filter(None, map(_own_settings_key, container_ids)), None)
    except containers.ContainerUnreadableError as exc:
        if saved is None:
            error(f"Could not read the settings key the API container holds: {escape(str(exc))}")
            notice(
                "Nothing was changed. Copy it into the env file yourself, as "
                f"SIBYL_SETTINGS_KEY=<contents of {API_SETTINGS_KEY_PATH} in the API "
                f"container> in {deployment.env_file}, then run this again."
            )
            raise typer.Exit(1) from exc
        container_ids, own = [], None

    if own is not None and own != saved:
        info("Keeping the settings key the API container generated, in the env file")
        _write_settings_key(deployment, own)
    elif saved is None:
        if stopping and not container_ids:
            return
        if container_ids:
            info("The API never stored an encrypted setting; writing a new settings key")
        else:
            warn(
                "No API container is left to read an earlier settings key from, so a new "
                "one is written. Provider keys saved in the web app before must be "
                "entered again."
            )
        _write_settings_key(deployment, secrets.token_hex(32))
    _pass_settings_key_to_the_server(deployment)


# ============================================================================
# Files the server keeps outside the database
# ============================================================================


def _covers_backups(paths: Iterable[str]) -> bool:
    return any(PurePosixPath(BACKUPS_PATH).is_relative_to(path) for path in paths if path)


def _mount_target(mount: object) -> str:
    """Where a compose volume entry goes in the container, from its short or long form."""
    if isinstance(mount, dict):
        return str(mount.get("target") or "")
    return next((part for part in str(mount).split(":")[1:] if part.startswith("/")), "")


def _mount_files(config: dict[str, Any]) -> bool:
    """Give the API and the worker the volume `sibyl up` writes now; whether that changed them.

    A place for backups that somebody chose by hand stays, and so does a service
    whose settings are in a form or a file that could hold such a choice.
    """
    services = [
        config["services"][name]
        for name in ("api", "worker")
        if isinstance(config["services"].get(name), dict)
    ]
    for service in services:
        environment = service.get("environment")
        if (
            not isinstance(environment, dict)
            or "env_file" in service
            or {"SIBYL_BACKUP_DIR", "SIBYL_BACKUP_ARCHIVE_URL"} & environment.keys()
            or _covers_backups(map(_mount_target, service.get("volumes") or []))
        ):
            return False
    for service in services:
        service["volumes"] = [*(service.get("volumes") or []), FILES_MOUNT]
        service["environment"].update(BACKUPS_ENV)
    config["volumes"] = {**(config.get("volumes") or {}), FILES_VOLUME: {"name": FILES_VOLUME}}
    return True


def _copy_container_backups(deployment: Deployment) -> None:
    """Copy the backups that only a container holds to this machine, before it is removed.

    `sibyl up` gave the server no volume for them until 1.7, so stopping or
    upgrading it deleted every backup it had made. What the container mounts
    decides, and not the compose file, which can have been changed since.
    """
    services = [name for name in ("api", "worker") if name in deployment.config()["services"]]
    folder = deployment.directory / "backups"
    had_folder = folder.exists()
    before = set(folder.glob("*"))
    try:
        for container_id in _container_ids(deployment, *services):
            if _covers_backups(containers.mount_targets(container_id)):
                continue
            folder.mkdir(mode=0o700, exist_ok=True)
            result = subprocess.run(
                ["docker", "cp", f"{container_id}:{BACKUPS_PATH}/.", str(folder)],
                text=True,
                capture_output=True,
                check=False,
            )
            detail = (result.stderr or "").strip()
            if result.returncode != 0 and not any(
                marker in detail.lower() for marker in _MISSING_PATH_MARKERS
            ):
                raise containers.ContainerUnreadableError(
                    detail or f"docker cp exited {result.returncode}"
                )
    except OSError as exc:
        raise containers.ContainerUnreadableError(str(exc)) from exc
    if saved := set(folder.glob("*")) - before:
        info(f"Saved the backups that only the container held ({len(saved)}) in {folder}")
    elif not had_folder and folder.exists():
        folder.rmdir()


def save_container_backups(deployment: Deployment) -> None:
    """Copy them, or stop the command that is about to remove the container."""
    try:
        _copy_container_backups(deployment)
    except containers.ContainerUnreadableError as exc:
        error(f"Could not save the backups the server's container holds: {escape(str(exc))}")
        notice("The server was left as it is. Removing a container deletes the backups in it.")
        notice(f"To remove it all the same: docker compose -f {deployment.compose_file} down")
        raise typer.Exit(1) from exc


@contextmanager
def _deployment_lock() -> Generator[None]:
    """Hold this machine's deployment, or stop when another command is changing it.

    The file is beside the deployment's folder and not in it, so it also covers
    writing the first secrets and deleting the folder.
    """
    lock = deployment_folders()[0].parent / ".docker.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as handle:
        if fcntl is not None:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                error("Another command is changing this server. Nothing changed.")
                raise typer.Exit(1) from None
        yield


# ============================================================================
# Commands
# ============================================================================


def _print_addresses(deployment: Deployment) -> None:
    console.print(f"  [{NEON_CYAN}]Web app:[/{NEON_CYAN}]  {deployment.url('web')}")
    console.print(f"  [{NEON_CYAN}]API:[/{NEON_CYAN}]      {deployment.url('api')}")


def up(
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Don't open the web app afterwards")
    ] = False,
    pull: Annotated[bool, typer.Option("--pull", help="Pull the images first")] = False,
    image_tag: Annotated[
        str | None,
        typer.Option("--tag", help="First start: Sibyl release to run (default: this CLI's)"),
    ] = None,
    api_port: Annotated[
        int | None, typer.Option("--api-port", help="First start: API port (default: 3334)")
    ] = None,
    web_port: Annotated[
        int | None, typer.Option("--web-port", help="First start: web app port (default: 3337)")
    ] = None,
    surreal_port: Annotated[
        int | None,
        typer.Option("--surreal-port", help="First start: database port (default: 8000)"),
    ] = None,
    with_worker: Annotated[
        bool,
        typer.Option("--with-worker", help="First start: run jobs in a container of their own"),
    ] = False,
) -> None:
    """Start Sibyl on this machine in Docker, setting it up the first time."""
    containers.require_docker()
    choices = {
        "image_tag": image_tag,
        "api_port": api_port,
        "web_port": web_port,
        "surreal_port": surreal_port,
        "with_worker": with_worker,
    }
    chosen = {key: value for key, value in choices.items() if value}
    with _deployment_lock():
        deployment = find_deployment()
        if not deployment.exists:
            set_up(deployment, **chosen)
        else:
            deployment = require_deployment()
            if chosen:
                error(
                    f"Sibyl is already set up in {deployment.directory}, so those options do nothing."
                )
                notice(
                    f"Edit {deployment.compose_file}, or change the release: sibyl docker upgrade"
                )
                raise typer.Exit(1)
            refuse_foreign_server(deployment)
            keep_settings_key(deployment)
        was_running = deployment.running_api() is not None

        if pull and not deployment.compose("pull", "--quiet"):
            error("Could not pull the images. Nothing was started.")
            raise typer.Exit(1)
        save_container_backups(deployment)
        config = deployment.config()
        if deployment.runs_published_api and _mount_files(config):
            deployment.write(config)
        info("Starting Sibyl...")
        started = deployment.compose("up", "-d")
    if not started or not deployment.wait_until_ready():
        error("Sibyl did not come up.")
        notice("See why with: sibyl docker logs")
        raise typer.Exit(1)

    console.print()
    tag = deployment.api_tag()
    success(f"Sibyl {tag or ''} is running".replace("  ", " "))
    _print_addresses(deployment)
    info(f"Connect this machine's CLI and agents: sibyl setup {deployment.url('api')}")
    release = containers.release_image_tag(package_version("sibyl-dev"))
    if containers.is_older(tag, release):
        info(f"This CLI is {release}. Move the server to it: sibyl docker upgrade")
    if not no_browser and not was_running:
        webbrowser.open(deployment.url("web"))


def down(
    destroy: Annotated[
        bool, typer.Option("--destroy", help="Also delete the Docker data, settings and secrets")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip the --destroy question")] = False,
) -> None:
    """Stop the server on this machine, started with `up` or `serve --background`."""
    # First, so a stopped Docker or an old setup never keeps this one running.
    stopped = not destroy and host.stop_background_server()
    deployment = find_deployment()
    if destroy and not deployment.exists:
        error("There is no Docker deployment to delete.")
        raise typer.Exit(1)
    if stopped and (not deployment.exists or deployment.running_api() is None):
        return
    if not deployment.exists:
        if containers.running_containers() is not None:
            refuse_foreign_server(deployment)
        info("Sibyl is not running here.")
        return
    deployment = require_deployment()
    containers.require_docker()
    refuse_foreign_server(deployment)
    if destroy and not yes:
        warn(f"This deletes every memory on this server, and {deployment.directory}.")
        typer.confirm("Delete it all?", abort=True)
    with _deployment_lock():
        if not destroy:
            keep_settings_key(deployment, stopping=True)
            save_container_backups(deployment)

        if not deployment.compose("down", *(("-v", "--remove-orphans") if destroy else ())):
            error("Docker Compose could not stop Sibyl.")
            raise typer.Exit(1)
        if destroy:
            shutil.rmtree(deployment.directory)
    success(
        "Sibyl stopped, and its data is deleted" if destroy else "Sibyl stopped. Your data stays"
    )


@app.command("status")
def status() -> None:
    """Show the containers and their health."""
    deployment = require_deployment()
    containers.require_docker()
    if not deployment.compose("ps"):
        raise typer.Exit(1)


@app.command("logs")
def logs(
    service: Annotated[
        str | None, typer.Argument(help="Only this service, such as api, web or surrealdb")
    ] = None,
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Keep printing new lines until Ctrl+C")
    ] = False,
    tail: Annotated[int, typer.Option("--tail", "-n", help="Lines to show per service")] = 100,
) -> None:
    """Show what the containers logged."""
    deployment = require_deployment()
    containers.require_docker()
    args = [f"--tail={tail}", *(["--follow"] if follow else []), *([service] if service else [])]
    if not deployment.compose("logs", *args):
        raise typer.Exit(1)


@app.command("upgrade")
def upgrade(
    image_tag: Annotated[
        str | None,
        typer.Option("--tag", help="Release to move to, older ones included (default: this CLI's)"),
    ] = None,
    surreal_major: Annotated[
        bool,
        typer.Option(
            "--surreal-major",
            help="Move SurrealDB to this CLI's major version; converts its data one way",
        ),
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Skip the --surreal-major confirmation")
    ] = False,
) -> None:
    """Move the server to this CLI's version, and start it.

    Images are pulled while the current containers keep serving, so a failed
    pull leaves the server as it was. Only then is the compose file rewritten and the
    containers recreated. There is no rollback after that point: the new
    SurrealDB may already have opened the data, and an older API must not
    start against a schema a newer one migrated.
    """
    deployment = require_deployment()
    containers.require_docker()
    refuse_foreign_server(deployment)
    if surreal_major and image_tag:
        error("--surreal-major moves only SurrealDB; run it without --tag. Nothing changed.")
        raise typer.Exit(1)
    with _deployment_lock():
        if surreal_major:
            refuse_second_setup(deployment)
            planned = plan_surreal_major_upgrade(
                deployment.compose_file, deployment.env_file, deployment.compose_command([])
            )
            if planned is not None:
                run_surreal_major_upgrade(
                    planned,
                    yes=yes,
                    save_backups=lambda: _copy_container_backups(deployment),
                    wait_for_api=deployment.wait_until_ready,
                )
            return
        _upgrade_images(deployment, image_tag)


def _upgrade_images(deployment: Deployment, image_tag: str | None) -> None:
    tag = image_tag or cli_image_tag()
    current = deployment.api_tag()
    if image_tag is None and containers.is_older(tag, current):
        # A CLI older than the server would move the API backwards onto a
        # schema the newer one may already have migrated.
        error(f"The server is on {current}, newer than this CLI's {tag}. Nothing changed.")
        notice("Upgrade the CLI first with sibyl update, or choose the release with --tag.")
        raise typer.Exit(1)

    if not deployment.runs_published_api:
        image = escape(str(deployment.service("api").get("image")))
        error(f"The API runs {image}, an image of your own. Nothing changed.")
        notice(f"Set the image you want in {deployment.compose_file}, then run: sibyl up")
        raise typer.Exit(1)

    keep_settings_key(deployment)
    target = upgraded_compose_config(deployment.config(), tag, deployment.env_file)
    staged = deployment.directory / "docker-compose.next.yml"
    try:
        deployment.write(target, staged)
        info(f"Pulling {tag} while the current server keeps running...")
        if not deployment.compose("pull", "--quiet", compose_file=staged):
            error(f"Could not pull {tag}. The server is unchanged.")
            raise typer.Exit(1)
        # After the pull, which can take long enough for another backup to finish.
        save_container_backups(deployment)
        staged.chmod(deployment.compose_file.stat().st_mode & 0o777)
        staged.replace(deployment.compose_file)
    finally:
        staged.unlink(missing_ok=True)

    info(f"Starting {tag}...")
    # The API waits on a healthy SurrealDB, so Compose recreates that first.
    started = deployment.compose("up", "-d")
    ready = started and deployment.wait_until_ready()
    now = deployment.running_tag()
    console.print()
    if ready and now == tag:
        success(f"Sibyl {tag} is running")
        return
    if ready:
        error(f"A server answers, but it runs {now or 'an unknown version'}, not {tag}.")
    elif started:
        error(f"Sibyl {tag} started but was not ready within 2 minutes.")
        notice("A long migration can take longer. Check again with: sibyl docker status")
    else:
        error(f"Docker Compose could not start every service on {tag}.")
    notice("See why with: sibyl docker logs. Then try again with: sibyl up")
    notice(
        f"The compose file stays on {tag}, because an older server must not open data "
        "that a newer one may have changed."
    )
    raise typer.Exit(1)


legacy_local_app.command("upgrade")(upgrade)
