"""What Docker runs on this machine, and which image tag a Sibyl version has."""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import typer
from packaging.version import InvalidVersion, Version
from rich.markup import escape

from sibyl_cli.common import console, err_console, error

# A wedged Docker daemon accepts the socket and never answers, so every probe
# the CLI makes on its own behalf gives up after this long.
DOCKER_PROBE_TIMEOUT_SECONDS = 10


# ============================================================================
# Image tags
# ============================================================================


class ContainerUnreadableError(Exception):
    """A container exists, but what it holds could not be read."""


def image_tag_version(tag: str | None) -> Version | None:
    """A Sibyl image tag as a comparable version (`1.0.0-rc.8` sorts below `1.0.0`)."""
    if not tag:
        return None
    try:
        return Version(tag)
    except InvalidVersion:
        return None


def is_older(tag: str | None, than: str | None) -> bool:
    """Whether `tag` names an earlier release than `than`; False when either is not a release."""
    left, right = image_tag_version(tag), image_tag_version(than)
    return left is not None and right is not None and left < right


def release_image_tag(version: str) -> str | None:
    """The published image tag for a release or rc CLI version, else None.

    Images are only published from `vX.Y.Z` and `vX.Y.Z-rc.N` tags, so a dev
    build, a local version such as `1.4.0+g1a2b3c` (a `+` is not even legal in
    a Docker tag), an alpha or beta, or a post release has no image to move to.
    """
    parsed = image_tag_version(version)
    if (
        parsed is None
        or len(parsed.release) != 3
        or parsed.epoch
        or parsed.dev is not None
        or parsed.post is not None
        or parsed.local
    ):
        return None
    if parsed.pre is None:
        return parsed.base_version
    kind, number = parsed.pre
    return f"{parsed.base_version}-rc.{number}" if kind == "rc" else None


# A tag that is really an image ID: `docker ps` shows `sha256:<hex>` once the
# tag a container started from has moved on to another image.
_IMAGE_ID_TAG = re.compile(r"[0-9a-f]{12,64}")
_DOCKER_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def tag_of(image: object) -> str | None:
    """The tag of an image reference, or None for an image ID or an untagged name."""
    if not isinstance(image, str) or image.startswith("sha256:"):
        return None
    repository, _, tag = image.rpartition(":")
    if not repository or not _DOCKER_TAG.fullmatch(tag) or _IMAGE_ID_TAG.fullmatch(tag):
        return None
    return tag


# ============================================================================
# Docker and the containers it runs
# ============================================================================


def require_docker() -> None:
    """Exit with what to do when Docker or Docker Compose cannot be used."""
    if not shutil.which("docker"):
        error("Docker is not installed")
        err_console.print("\nInstall it from https://docs.docker.com/get-docker/")
        raise typer.Exit(1)
    for command, problem in (
        (["docker", "info"], "The Docker daemon is not running"),
        (["docker", "compose", "version"], "Docker Compose is not available"),
    ):
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                check=False,
                timeout=DOCKER_PROBE_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            error(f"Docker did not answer within {DOCKER_PROBE_TIMEOUT_SECONDS}s")
            raise typer.Exit(1) from None
        except OSError as exc:
            error(f"Could not run Docker: {escape(str(exc))}")
            raise typer.Exit(1) from None
        if result.returncode != 0:
            error(problem)
            raise typer.Exit(1)


@dataclass(frozen=True)
class ComposeContainer:
    """A running container and the compose file and service that created it."""

    config_files: tuple[Path, ...]
    service: str
    image: str
    container_id: str = ""
    name: str = ""


def running_containers() -> list[ComposeContainer] | None:
    """Every running container, with its Compose labels, or None when Docker did not answer."""
    fields = (
        '{{.Label "com.docker.compose.project.config_files"}}',
        '{{.Label "com.docker.compose.service"}}',
        "{{.Image}}",
        "{{.ID}}",
        "{{.Names}}",
    )
    try:
        result = subprocess.run(
            ["docker", "ps", "--no-trunc", "--format", "\t".join(fields)],
            capture_output=True,
            text=True,
            check=False,
            timeout=DOCKER_PROBE_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        return []  # No Docker installed means nothing of ours runs.
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    containers = []
    for line in (result.stdout or "").splitlines():
        config_files, service, image, container_id, name = (line.split("\t") + [""] * 5)[:5]
        # Compose writes absolute paths; a relative one cannot be placed, so it
        # matches nothing rather than whatever the cwd happens to be.
        files = tuple(Path(f).resolve() for f in config_files.split(",") if f.startswith("/"))
        containers.append(
            ComposeContainer(files, service, image.strip(), container_id.strip(), name.strip())
        )
    return containers


def containers_for(compose_file: Path) -> list[ComposeContainer] | None:
    """The running containers `compose_file` created, or None when Docker did not answer.

    Matching on the compose-file label, not the project name, keeps an
    unrelated project in a directory that happens to be called `docker` from
    reading as this one.
    """
    containers = running_containers()
    if containers is None:
        return None
    target = compose_file.resolve()
    return [container for container in containers if target in container.config_files]


def _inspect(container_id: str, template: str) -> str | None:
    """One `docker inspect` answer, or None when Docker gave none."""
    if not container_id:
        return None
    try:
        result = subprocess.run(
            ["docker", "inspect", "--format", template, container_id],
            capture_output=True,
            text=True,
            check=False,
            timeout=DOCKER_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (result.stdout or "").strip() if result.returncode == 0 else None


def created_image_tag(container_id: str) -> str | None:
    """The tag a container was created from, which survives the tag moving on."""
    return tag_of(_inspect(container_id, "{{.Config.Image}}"))


def mount_targets(container_id: str) -> list[str]:
    """The paths inside a container that a volume or a host folder provides."""
    found = _inspect(container_id, "{{range .Mounts}}{{println .Destination}}{{end}}")
    return found.splitlines() if found else []


def was_given(container_id: str, variable: str) -> bool:
    """Whether a container was created with a value for this environment variable."""
    environment = _inspect(container_id, "{{range .Config.Env}}{{println .}}{{end}}") or ""
    return any(
        line.startswith(f"{variable}=") and line != f"{variable}="
        for line in environment.splitlines()
    )


def wait_until_ready(url: str, timeout: int = 120) -> bool:
    """Wait for the API at `url` to report ready."""
    start = time.time()
    while time.time() - start < timeout:
        try:
            if httpx.get(url, timeout=2, trust_env=False).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(2)
        console.print(".", end="", style="dim")
    return False
