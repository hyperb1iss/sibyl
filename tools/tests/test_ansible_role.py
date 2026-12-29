"""The Ansible role's own logic, checked without a host or Ansible."""

from __future__ import annotations

import configparser
import itertools
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment
from packaging.version import Version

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


@pytest.mark.parametrize(
    ("dry_run", "installs", "writes"),
    [(True, True, False), (True, False, True), (False, True, True), (False, False, True)],
)
def test_dry_run_skips_the_source_only_without_its_library(
    *, dry_run: bool, installs: bool, writes: bool
) -> None:
    library = _task("Install the library that writes apt source files")
    source = _task("Add the Docker apt repository")
    environment = _role_environment()

    due = environment.compile_expression(source["when"])(
        {"ansible_check_mode": dry_run, library["register"]: {"changed": installs}}
    )
    assert due is writes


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


def _role_environment() -> NativeEnvironment:
    """Jinja with the few Ansible filters and tests the cleanup uses."""
    environment = NativeEnvironment(undefined=StrictUndefined)
    environment.filters["regex_replace"] = lambda value, pattern, new: re.sub(pattern, new, value)
    environment.filters["product"] = lambda left, right: list(itertools.product(left, right))
    environment.filters["difference"] = lambda left, right: [
        item for item in dict.fromkeys(left) if item not in right
    ]
    environment.tests["changed"] = lambda result: result["changed"]
    environment.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
    return environment


def _images_removed(previous: str, version: str, on_server: list[str]) -> list[str]:
    """The images the role removes after an upgrade from `previous` to `version`."""
    environment = _role_environment()
    block = _task("Remove the images of older Sibyl versions")
    listing, removal = block["block"]
    values: dict[str, Any] = {
        "ansible_check_mode": False,
        "sibyl_version": version,
        "sibyl_previous_image": {"stdout": previous},
        "sibyl_images": {"stdout_lines": on_server},
    }
    for name, template in block["vars"].items():
        values[name] = environment.from_string(template).render(values)
    if not all(environment.compile_expression(when)(values) for when in block["when"]):
        return []
    assert listing["register"] == "sibyl_images"
    removed: Any = environment.from_string(removal["loop"]).render(values)
    return removed


def _is_version(value: Any, other: str, operator: str, *, version_type: str) -> bool:
    assert (operator, version_type) == (">=", "semver")
    return Version(value) >= Version(other)


def _refuses(running: str, version: str, *, allowed: object = False) -> bool:
    """Whether the role stops on a server that runs the image `running`."""
    task = _task("Refuse to replace Sibyl with an older version")
    environment = _role_environment()
    tests: dict[str, Any] = environment.tests
    tests["version"] = _is_version
    environment.filters["bool"] = lambda value: str(value).lower() in {"true", "yes", "1"}
    values: dict[str, Any] = {
        "sibyl_version": version,
        "sibyl_allow_downgrade": allowed,
        "sibyl_previous_image": {"stdout": running},
    }
    for name, template in task["vars"].items():
        values[name] = str(environment.from_string(template).render(values))
    if not all(environment.compile_expression(when)(values) for when in task["when"]):
        return False
    environment.from_string(task["ansible.builtin.assert"]["fail_msg"]).render(values)
    return not environment.compile_expression(task["ansible.builtin.assert"]["that"])(values)


HEALTH_WAIT = "Wait until the stack is healthy on this version"
API = "ghcr.io/hyperb1iss/sibyl-api"
WEB = "ghcr.io/hyperb1iss/sibyl-web"
ON_SERVER = [
    f"{repository}:{tag}"
    for repository in (API, WEB)
    for tag in ("1.8.0", "1.7.0", "1.7.0-rc.1", "1.6.0", "1.5.2", "<none>")
]
OLD_IMAGES = [f"{repo}:{tag}" for repo in (API, WEB) for tag in ("1.7.0-rc.1", "1.6.0", "1.5.2")]


@pytest.mark.parametrize(
    ("previous", "version", "removed"),
    [
        (f"{API}:1.7.0", "1.8.0", OLD_IMAGES),
        (f"{API}:1.7.0@sha256:{'a' * 64}", "1.8.0", OLD_IMAGES),
        # Going back keeps the version it went back from.
        (f"{API}:1.8.0", "1.7.0", OLD_IMAGES),
        # A run that upgrades nothing, a first install, and images the role did not start.
        (f"{API}:1.8.0", "1.8.0", []),
        ("", "1.8.0", []),
        (f"sha256:{'a' * 64}", "1.8.0", []),
        (f"{API}@sha256:{'a' * 64}", "1.8.0", []),
        ("registry.example.com/sibyl-api:1.7.0", "1.8.0", []),
    ],
)
def test_upgrade_keeps_the_running_version_and_the_one_before(
    previous: str, version: str, removed: list[str]
) -> None:
    assert _images_removed(previous, version, ON_SERVER) == removed


@pytest.mark.parametrize(
    ("running", "version", "refused"),
    [
        (f"{API}:1.9.1", "1.4.13", True),
        # As text, 1.10.0 comes before 1.9.1.
        (f"{API}:1.10.0", "1.9.1", True),
        (f"{API}:1.9.1", "1.10.0", False),
        (f"{API}:1.9.1@sha256:{'a' * 64}", "1.9.0", True),
        (f"{API}:1.9.1", "1.9.1-rc.1", True),
        (f"{API}:1.9.1-rc.1", "1.9.1", False),
        (f"{API}:1.9.1", "1.9.1", False),
        ("registry.example.com:5000/sibyl-api:1.9.1", "1.9.0", True),
        # A first install, and images that name no version.
        ("", "1.9.1", False),
        (f"{API}@sha256:{'a' * 64}", "1.9.1", False),
        (f"{API}:latest", "1.9.1", False),
        (f"{API}:1.9.1", "latest", False),
    ],
)
def test_an_older_version_never_replaces_a_newer_one_by_accident(
    running: str, version: str, *, refused: bool
) -> None:
    assert _refuses(running, version) is refused
    assert not _refuses(running, version, allowed=True)
    assert not _refuses(running, version, allowed="true")


def test_the_version_is_checked_before_anything_of_the_stack_changes() -> None:
    names = [task["name"] for task in _tasks()]
    check = names.index("Refuse to replace Sibyl with an older version")

    assert names[check - 1] == "Look up the version the backend runs before the upgrade"
    assert check < names.index("Carry the old backend's state onto the host")
    assert check < names.index("Deploy the compose and Caddy config")


def test_cleanup_names_nothing_but_sibyl_images() -> None:
    others = [
        "surrealdb/surrealdb:v3.2.4",
        "sibyl-caddy:latest",
        "busybox:1.37",
        "<none>:<none>",
        f"{API}-tools:1.5.2",
        f"mirror.example.com/{API}:1.5.2",
        "ghcr.io/hyperb1iss/other:1.5.2",
        f"{API}:1.5.2 --force",
    ]

    assert _images_removed(f"{API}:1.7.0", "1.8.0", others) == []
    assert _images_removed(f"{API}:1.7.0", "1.8.0", [*others, f"{WEB}:1.5.2"]) == [f"{WEB}:1.5.2"]


def test_cleanup_runs_two_docker_commands_and_forces_neither() -> None:
    names = [task["name"] for task in _tasks()]
    block = _task("Remove the images of older Sibyl versions")
    listing, removal = (task["ansible.builtin.command"]["argv"] for task in block["block"])
    healthy = _task(HEALTH_WAIT)

    assert listing[:3] == ["docker", "image", "ls"]
    assert [listing[i + 1] for i, option in enumerate(listing) if option == "--filter"] == [
        f"reference={API}",
        f"reference={WEB}",
    ]
    assert removal == ["docker", "image", "rm", "--no-prune", "{{ item }}"]
    # Reading the old version comes before the restart; removing comes after the health check.
    assert names.index("Look up the version the backend runs before the upgrade") < names.index(
        "Flush handlers so the unit is registered before starting"
    )
    assert names.index("Enable and start sibyl") < names.index(healthy["name"])
    assert names[-2:] == [healthy["name"], block["name"]]


@pytest.mark.parametrize(
    ("running", "restarts"),
    [
        (f"{API}:1.8.0", False),
        # The run that wrote the files for 1.8.0 died before the restart.
        (f"{API}:1.7.0", True),
        # There is no backend container, on a new server or after a failed start.
        ("", True),
    ],
)
def test_rerun_finishes_an_interrupted_upgrade(running: str, *, restarts: bool) -> None:
    names = [task["name"] for task in _tasks()]
    queue = _task("Queue the restart when the backend is not on this version")
    due = _role_environment().compile_expression(queue["when"])(
        sibyl_previous_image={"stdout": running}, sibyl_version="1.8.0"
    )

    assert due is restarts
    assert queue["changed_when"] is True
    # The dead run may also have written the unit without loading it.
    assert queue["notify"] == ["Daemon reload", "Restart sibyl"]
    assert names[names.index(queue["name"]) + 1].startswith("Flush handlers")


def _wait_accepts(**changes: str) -> bool:
    """Whether the health wait passes, given what Docker reports where it is not healthy."""
    wait = _task(HEALTH_WAIT)
    argv = wait["ansible.builtin.command"]["argv"]
    reported = {
        "backend": f"{API}:1.8.0 healthy",
        "frontend": f"{WEB}:1.8.0 healthy",
        "caddy": "sibyl-caddy healthy",
        **changes,
    }
    asked = [name.removeprefix("sibyl-") for name in argv[argv.index("--format") + 2 :]]
    environment = _role_environment()
    values: dict[str, Any] = {
        "sibyl_wanted": [
            environment.from_string(line).render(sibyl_version="1.8.0")
            for line in wait["vars"]["sibyl_wanted"]
        ],
        "sibyl_running": {"stdout_lines": [reported[name] for name in asked]},
    }
    return bool(environment.compile_expression(wait["until"])(values))


def test_health_wait_covers_the_whole_stack() -> None:
    compose = yaml.safe_load((ROLE / "files/docker-compose.yml").read_text(encoding="utf-8"))

    assert _wait_accepts()
    # Caddy cannot bind while the API and the web app are fine: the site is down.
    assert not _wait_accepts(caddy="sibyl-caddy down")
    assert not _wait_accepts(caddy="sibyl-caddy starting")
    assert not _wait_accepts(backend=f"{API}:1.8.0 unhealthy")
    assert not _wait_accepts(frontend=f"{WEB}:1.7.0 healthy")
    for service in ("backend", "frontend", "caddy"):
        assert compose["services"][service]["healthcheck"], service
