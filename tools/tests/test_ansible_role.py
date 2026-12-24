"""The Ansible role's own logic, checked without a host or Ansible."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROLE = Path(__file__).resolve().parents[2] / "infra/ansible/roles/sibyl"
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
