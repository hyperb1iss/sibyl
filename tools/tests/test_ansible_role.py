"""The Ansible role's own logic, checked without a host or Ansible."""

from __future__ import annotations

import configparser
import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE = REPO_ROOT / "infra/ansible/roles/sibyl"
# Variables Ansible itself provides that are not injected facts.
MAGIC_VARIABLES = {"ansible_check_mode", "ansible_facts", "ansible_managed"}


def _tasks() -> list[dict[str, Any]]:
    return yaml.safe_load((ROLE / "tasks/main.yml").read_text(encoding="utf-8"))


def _task(name: str) -> dict[str, Any]:
    (task,) = [task for task in _tasks() if task["name"] == name]
    return task


def test_role_uses_no_form_ansible_is_removing() -> None:
    for path in sorted(ROLE.rglob("*")):
        if path.suffix not in {".yml", ".j2"}:
            continue
        text = path.read_text(encoding="utf-8")
        assert "apt_repository" not in text, path.name
        injected = set(re.findall(r"(?<![.\w])ansible_[a-z_]+", text)) - MAGIC_VARIABLES
        assert not injected, f"{path.name}: read {injected} from ansible_facts"


def test_docker_repository_replaces_the_one_line_source() -> None:
    names = [task["name"] for task in _tasks()]
    library = _task("Install the library that writes apt source files")
    repository = _task("Add the Docker apt repository")["ansible.builtin.deb822_repository"]
    old_source = _task("Remove the one-line Docker apt source")["ansible.builtin.file"]

    assert library["ansible.builtin.apt"]["name"] == "python3-debian"
    assert repository["signed_by"] == "/etc/apt/keyrings/docker.asc"
    assert old_source == {"path": "/etc/apt/sources.list.d/docker.list", "state": "absent"}
    steps = [
        "Install the library that writes apt source files",
        "Add the Docker apt repository",
        "Remove the one-line Docker apt source",
        "Install Docker Engine and the Compose plugin",
    ]
    assert [name for name in names if name in steps] == steps


def _unit() -> dict[str, dict[str, str]]:
    """The unit's sections, with configparser's lowercase keys."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string((ROLE / "templates/sibyl.service.j2").read_text(encoding="utf-8"))
    return {section: dict(parser[section]) for section in parser.sections()}


def test_unit_waits_for_tailscale_and_keeps_trying() -> None:
    unit = _unit()

    assert "tailscaled.service" in unit["Unit"]["after"].split()
    assert "tailscaled.service" in unit["Unit"]["wants"].split()
    # A oneshot unit may not use Restart=always. Tries more than two seconds
    # apart stay under systemd's default limit of five starts in 10 seconds.
    assert unit["Service"]["type"] == "oneshot"
    assert unit["Service"]["restart"] == "on-failure"
    assert int(unit["Service"]["restartsec"]) > 2  # noqa: PLR2004


def test_reboot_starts_the_stack_without_a_build() -> None:
    names = [task["name"] for task in _tasks()]
    build = _task("Build the Caddy image")
    compose = yaml.safe_load((ROLE / "files/docker-compose.yml").read_text(encoding="utf-8"))

    assert _unit()["Service"]["execstart"].endswith(" up -d")
    # Compose finds the image under this name only while the service sets none.
    assert "image" not in compose["services"]["caddy"]
    tag = build["ansible.builtin.command"]["argv"][3]
    assert tag == f"{compose['name']}-caddy"
    # A failed build stops the role before it stops, replaces or configures anything.
    first_change = min(
        names.index("Carry the old backend's state onto the host"),
        names.index("Deploy the compose and Caddy config"),
        names.index("Deploy the Caddy image build context"),
    )
    assert names.index("Ensure Docker is running") < names.index(build["name"]) < first_change


def test_caddy_build_checks_what_the_role_deploys() -> None:
    check = _task("Check whether the Caddy image needs a build")
    deploy = _task("Deploy the Caddy image build context")
    context = ROLE / "files/caddy"

    assert check["check_mode"] is True
    for option in ("src", "dest", "mode"):
        assert check["ansible.builtin.copy"][option] == deploy["ansible.builtin.copy"][option]
    # The build reads the Dockerfile from stdin, so it can use no other file.
    assert [path.name for path in context.iterdir()] == ["Dockerfile"]


def test_caddy_build_is_pinned_and_dependabot_moves_it() -> None:
    dockerfile = (ROLE / "files/caddy/Dockerfile").read_text(encoding="utf-8")
    bases = re.findall(r"^FROM (\S+)", dockerfile, re.MULTILINE)
    versions = [
        re.fullmatch(r"caddy:(\d+\.\d+\.\d+)(?:-builder)?@sha256:[0-9a-f]{64}", base)
        for base in bases
    ]
    modules = re.findall(r"--with (\S+)", dockerfile)
    dependabot = yaml.safe_load((REPO_ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    watched = {
        update["directory"]
        for update in dependabot["updates"]
        if update["package-ecosystem"] == "docker"
    }

    assert all(versions), bases
    assert len({version.group(1) for version in versions if version}) == 1, bases
    assert modules
    assert all(re.search(r"@v\d+\.\d+\.\d+$", module) for module in modules), modules
    assert f"/{(ROLE / 'files/caddy').relative_to(REPO_ROOT)}" in watched
