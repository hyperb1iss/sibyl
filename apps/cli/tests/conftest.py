"""Keep CLI tests independent of the invoking shell's server credentials."""

import shutil
import signal
import subprocess
import webbrowser
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from sibyl_cli import containers, doctor, host, setup

PROVIDER_VARIABLES = [
    f"{prefix}{key}"
    for prefix in ("", "SIBYL_")
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY")
]


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """Commands such as `up` and `login` open a page; a test must never do that for real."""
    monkeypatch.setattr(webbrowser, "open", lambda *_args, **_kwargs: True)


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
    run = Path(home) / ".sibyl" / "run"
    monkeypatch.setattr(host, "SIBYL_RUN_DIR", run)
    monkeypatch.setattr(host, "SIBYLD_PID_FILE", run / "sibyld.pid")
    monkeypatch.setattr(host, "SIBYLD_LOG_FILE", run / "sibyld.log")
    # The recall resolver falls back to the legacy defaults.project setting in
    # ~/.sibyl/config.toml; a developer's real config must not decide whether
    # a test sees a refusal. Tests that need a legacy default patch it back in.
    monkeypatch.setattr("sibyl_cli.project_scope.get_default_project", lambda: "")


@pytest.fixture
def ctrl_c_works() -> Iterator[None]:
    """A shell starts background jobs with Ctrl-C ignored, which every child inherits."""
    inherited = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, inherited)


class FakeDocker:
    """Docker on this machine: it answers each command the CLI runs, and records it.

    `calls` holds the Compose and volume commands in order, such as `up -d`.
    `fail` names the calls that fail. `up -d` runs every service of the compose
    file it is given, so a test reads the outcome the way `docker ps` reports it.
    """

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.files: list[Path] = []
        self.fail: set[str] = set()
        self.containers: list[tuple[Path | str, str, str, str]] = []
        self.volumes: set[str] = set()
        # What `docker inspect` says a container was created from.
        self.created_from: dict[str, str] = {}
        # The environment each container was created with.
        self.environment: dict[str, str] = {}
        # The settings key file inside the API container, as `docker cp` sends it.
        self.key_archive: bytes | None = None
        self.key_error = b"Error: Could not find the file in container"
        # The archives in a container, by its name, that no volume holds.
        self.backups: dict[str, list[str]] = {}
        self.backups_error = "Error: Could not find the file in container"
        # The paths each container has a volume or a host folder on.
        self.mounts: dict[str, list[str]] = {}
        # What `docker compose ps` fails with.
        self.ps_error = ""
        # Called while Compose pulls images, which can take minutes.
        self.during_pull: Callable[[], None] = lambda: None
        # Called when Compose is about to replace or remove containers.
        self.before_compose: Callable[[], None] = lambda: None
        self.answers = True

    def run(self, compose_file: Path) -> None:
        self.stop(compose_file)
        for service, spec in yaml.safe_load(compose_file.read_text())["services"].items():
            if service != "surreal-init":
                name = f"sibyl-{service}"
                self.environment[f"id-{name}"] = self._environment(compose_file, spec)
                self.mounts[f"id-{name}"] = [
                    volume["target"] if isinstance(volume, dict) else volume.split(":")[1]
                    for volume in spec.get("volumes") or []
                ]
                self.containers.append((compose_file, service, str(spec.get("image")), name))

    @staticmethod
    def _environment(compose_file: Path, spec: dict[str, Any]) -> str:
        """The settings key as Compose passes it, from the env file."""
        if "SIBYL_SETTINGS_KEY" not in (spec.get("environment") or {}):
            return ""
        lines = compose_file.with_name(".env").read_text().splitlines()
        given = [line for line in lines if line.startswith("SIBYL_SETTINGS_KEY=")]
        return given[-1] if given else "SIBYL_SETTINGS_KEY="

    def stop(self, compose_file: Path) -> None:
        self.containers = [one for one in self.containers if one[0] != compose_file]

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        assert cmd[0] == "docker", f"unexpected command: {cmd}"
        code, stdout, stderr = 0, "", b""
        if cmd[1] in {"ps", "info", "inspect"} or cmd[1:3] == ["compose", "version"]:
            assert kwargs["timeout"] == containers.DOCKER_PROBE_TIMEOUT_SECONDS
            if not self.answers:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        if cmd[1] == "ps":
            stdout = "".join(
                f"{file}\t{service}\t{image}\tid-{name}\t{name}\n"
                for file, service, image, name in self.containers
            )
        elif cmd[1] == "inspect":
            if "Mounts" in cmd[3]:
                stdout = "\n".join(self.mounts.get(cmd[-1], []))
            else:
                answers = self.environment if "Env" in cmd[3] else self.created_from
                stdout = answers.get(cmd[-1], "")
        elif cmd[1] == "volume":
            code = 0 if cmd[-1] in self.volumes else 1
        elif cmd[1] == "cp" and cmd[3] != "-":
            container, _, source = cmd[2].partition(":")
            assert source == "/home/sibyl/.sibyl/backups/."
            archives = self.backups.get(container.removeprefix("id-"))
            if archives is None:
                return subprocess.CompletedProcess(cmd, 1, "", self.backups_error)
            for name in archives:
                (Path(cmd[3]) / name).write_text(name)
        elif cmd[1] == "cp":
            code = 1 if self.key_archive is None else 0
            return subprocess.CompletedProcess(cmd, code, self.key_archive or b"", self.key_error)
        elif cmd[1:3] == ["compose", "-f"]:
            compose_file, name = Path(cmd[3]), " ".join(cmd[6:])
            assert cmd[4] == "--env-file"
            if name.startswith("ps --all --quiet ") and self.ps_error:
                return subprocess.CompletedProcess(cmd, 1, "", self.ps_error)
            if name.startswith("ps --all --quiet "):
                services = cmd[9:]
                assert set(services) <= yaml.safe_load(compose_file.read_text())["services"].keys()
                ours = [
                    one for one in self.containers if one[0] == compose_file and one[1] in services
                ]
                stdout = "".join(f"id-{one[3]}\n" for one in ours)
                return subprocess.CompletedProcess(cmd, 0, stdout, "")
            self.calls.append(name)
            self.files.append(compose_file)
            code = 1 if name in self.fail else 0
            if name.startswith("pull"):
                self.during_pull()
            if name == "up -d" or name.startswith("down"):
                self.before_compose()
            if code == 0 and name == "up -d":
                self.run(compose_file)
            elif code == 0 and name.startswith("down"):
                self.stop(compose_file)
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    """A working Docker with nothing in it, and an API that is ready once started."""
    fake = FakeDocker()
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(containers, "wait_until_ready", lambda _url, _timeout=120: True)
    for variable in ("SIBYL_SURREAL_IMAGE", *PROVIDER_VARIABLES):
        monkeypatch.delenv(variable, raising=False)
    return fake
