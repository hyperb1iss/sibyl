"""CI pulls the images it starts through a mirror, so a Docker Hub outage is not a red build."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[2]
ACTIONS = REPO_ROOT / ".github" / "actions"
SCRIPT = ACTIONS / "start-surrealdb" / "pull-through-mirror.sh"

FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$CALLS"
case "$1" in
  compose) printf '%s\\n' "$IMAGES" ;;
  pull) [[ "$2" != *"$MISSING"* ]] ;;
esac
"""


def _run(tmp_path: Path, *args: str, images: list[str], missing: str = "nothing") -> list[str]:
    docker = tmp_path / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    calls = tmp_path / "calls"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CALLS": str(calls),
        "IMAGES": "\n".join(images),
        "MISSING": missing,
    }
    result = subprocess.run(  # noqa: S603
        [str(SCRIPT), *args], check=False, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    return calls.read_text(encoding="utf-8").splitlines()


def test_every_image_of_a_service_and_its_dependencies_uses_the_mirror(tmp_path: Path) -> None:
    calls = _run(tmp_path, "surrealdb", images=["busybox:1.37", "surrealdb/surrealdb:v4.0.1"])

    assert calls == [
        "compose --env-file /dev/null config --images surrealdb",
        "pull mirror.gcr.io/library/busybox:1.37",
        "tag mirror.gcr.io/library/busybox:1.37 busybox:1.37",
        "pull mirror.gcr.io/surrealdb/surrealdb:v4.0.1",
        "tag mirror.gcr.io/surrealdb/surrealdb:v4.0.1 surrealdb/surrealdb:v4.0.1",
    ]


def test_an_image_the_mirror_lacks_does_not_stop_the_others(tmp_path: Path) -> None:
    calls = _run(
        tmp_path,
        "surrealdb",
        images=["busybox:1.37", "surrealdb/surrealdb:v4.0.1"],
        missing="busybox",
    )

    assert "tag mirror.gcr.io/library/busybox:1.37 busybox:1.37" not in calls
    assert calls[-1] == "tag mirror.gcr.io/surrealdb/surrealdb:v4.0.1 surrealdb/surrealdb:v4.0.1"


@pytest.mark.parametrize("image", ["ghcr.io/example/surrealdb:4", "localhost:5000/surrealdb:4"])
def test_an_image_from_another_registry_is_left_to_compose(tmp_path: Path, image: str) -> None:
    assert len(_run(tmp_path, "surrealdb", images=[image])) == 1


def test_compose_options_come_before_the_service(tmp_path: Path) -> None:
    calls = _run(tmp_path, "--profile", "redis", "redis", images=["valkey/valkey:8-alpine"])

    assert calls[0] == "compose --env-file /dev/null --profile redis config --images redis"


@pytest.mark.parametrize("action", ["start-surrealdb", "start-valkey"])
def test_the_actions_pull_through_the_mirror_before_they_start(action: str) -> None:
    steps = yaml.safe_load((ACTIONS / action / "action.yml").read_text(encoding="utf-8"))["runs"][
        "steps"
    ]
    script = steps[0]["run"].split()[2].strip("}/ ")

    assert (ACTIONS / action / script).resolve() == SCRIPT
    assert os.access(SCRIPT, os.X_OK)
