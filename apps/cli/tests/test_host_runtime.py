"""`sibyl serve`: the server without Docker."""

from __future__ import annotations

import os
import plistlib
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import IO

import pytest
from rich.console import Console
from typer.testing import CliRunner

from sibyl_cli import host
from sibyl_cli.main import app


@pytest.fixture(autouse=True)
def sibyld(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/opt/bin/{name}")


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The commands started in the background; none keeps running."""
    commands: list[list[str]] = []

    def popen(cmd: list[str], *, stdout: IO[bytes], **_kwargs: object) -> SimpleNamespace:
        commands.append(cmd)
        stdout.write(b"What sibyld is doing.\n")
        return SimpleNamespace(pid=4242, poll=lambda: None)

    monkeypatch.setattr(host.subprocess, "Popen", popen)
    monkeypatch.setattr(host, "pid_alive", lambda _pid: False)
    monkeypatch.setattr(host, "_listens", lambda _host, _port: bool(commands))
    return commands


def test_serve_runs_the_server_and_returns_its_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(
        host.subprocess,
        "run",
        lambda cmd, **_: ran.append(cmd) or SimpleNamespace(returncode=7),
    )

    result = CliRunner().invoke(app, ["serve", "--port", "4444"])

    assert result.exit_code == 7
    assert ran == [
        ["/opt/bin/sibyld", "serve", "--embedded", "--port", "4444", "--host", "127.0.0.1"]
    ]
    # install.sh finds its own daemon by these two parts.
    assert " serve --embedded " in " ".join(ran[0])
    assert "--port 4444 " in " ".join(ran[0])


def test_serve_in_the_background_records_what_it_started(started: list[list[str]]) -> None:
    result = CliRunner().invoke(app, ["serve", "--background", "--port", "4444"])

    assert result.exit_code == 0, result.output
    assert started[0][:3] == ["/opt/bin/sibyld", "serve", "--embedded"]
    assert host.SIBYLD_PID_FILE.read_text() == "4242\n"
    assert "sibyl setup http://localhost:4444" in " ".join(result.output.split())
    assert "doesn't answer yet" not in result.output
    assert "What sibyld is doing." not in result.output


def test_a_background_server_that_takes_longer_keeps_running(
    started: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """After an upgrade it can convert its database before it answers."""
    monkeypatch.setattr(host, "_listens", lambda _host, _port: False)
    monkeypatch.setattr(host, "START_TIMEOUT_SECONDS", 0)

    result = CliRunner().invoke(app, ["serve", "--background"])

    assert result.exit_code == 0, result.output
    assert "It doesn't answer yet." in result.output
    assert "What sibyld is doing." in result.output
    assert "".join(str(host.SIBYLD_LOG_FILE).split()) in "".join(result.output.split())
    assert host.SIBYLD_PID_FILE.read_text() == "4242\n"


@pytest.mark.parametrize("ended", [None, 1], ids=["waits", "stopped"])
def test_the_log_is_shown_as_it_is(
    started: list[list[str]], monkeypatch: pytest.MonkeyPatch, ended: int | None
) -> None:
    """It can name an address to copy, and a folder that looks like markup."""
    said = f"Download https://example.com/{'a' * 90}/old.whl and put it into /srv/[data]/sibyl."

    def popen(cmd: list[str], *, stdout: IO[bytes], **_kwargs: object) -> SimpleNamespace:
        stdout.write(f"{said}\n".encode())
        return SimpleNamespace(pid=4242, poll=lambda: ended)

    monkeypatch.setattr(host.subprocess, "Popen", popen)
    monkeypatch.setattr(host, "_listens", lambda _host, _port: False)
    monkeypatch.setattr(host, "START_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(host, "console", Console(width=80))

    result = CliRunner().invoke(app, ["serve", "--background"])

    assert result.exit_code == (ended or 0)
    assert said in result.output.splitlines()


def test_a_second_background_server_is_refused(
    started: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    host.SIBYL_RUN_DIR.mkdir(parents=True)
    host.SIBYLD_PID_FILE.write_text("99\n")
    monkeypatch.setattr(host, "pid_alive", lambda _pid: True)
    monkeypatch.setattr(
        host, "_command_of", lambda _pid: "/opt/bin/sibyld serve --embedded --host 127.0.0.1"
    )

    result = CliRunner().invoke(app, ["serve", "--background"])

    assert result.exit_code == 1
    assert "already running as pid 99" in result.output
    assert started == []


def test_a_background_server_that_stops_at_once_is_not_called_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusing = tmp_path / "sibyld"
    refusing.write_text("#!/bin/sh\necho 'Another process has the database open.'\nexit 1\n")
    refusing.chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda _name: str(refusing))
    monkeypatch.setattr(host, "_listens", lambda _host, _port: False)
    host.SIBYL_RUN_DIR.mkdir(parents=True)
    host.SIBYLD_LOG_FILE.write_text("An older line.\n")

    result = CliRunner().invoke(app, ["serve", "--background"])

    assert result.exit_code == 1
    assert "Another process has the database open." in result.output
    assert "Started" not in result.output
    assert "An older line." not in result.output
    assert not host.SIBYLD_PID_FILE.exists()


def test_a_background_server_needs_a_free_port(
    started: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host, "_listens", lambda _host, _port: True)

    result = CliRunner().invoke(app, ["serve", "--background", "--port", "4444"])

    assert result.exit_code == 1
    assert "Port 4444 is already in use" in result.output
    assert started == []


@pytest.mark.parametrize("args", [[], ["--background"], ["--install"]])
def test_serve_without_the_server_program_says_how_to_get_it(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    result = CliRunner().invoke(app, ["serve", *args])

    assert result.exit_code == 1
    assert "uv tool install sibyld" in result.output


@pytest.mark.parametrize("options", [(), ("--background",), ("--install",)])
def test_serve_on_windows_names_the_command_that_works(
    started: list[list[str]], monkeypatch: pytest.MonkeyPatch, options: tuple[str, ...]
) -> None:
    monkeypatch.setattr(host.platform, "system", lambda: "Windows")
    monkeypatch.setattr(host.subprocess, "run", lambda *_a, **_k: pytest.fail("started a server"))

    result = CliRunner().invoke(app, ["serve", *options])

    assert result.exit_code == 1
    assert "On Windows, use: sibyl up" in result.output
    assert started == []


def test_background_and_install_are_one_or_the_other(started: list[list[str]]) -> None:
    result = CliRunner().invoke(app, ["serve", "--background", "--install"])

    assert result.exit_code == 2
    assert started == []


def test_install_writes_a_launchd_plist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host.platform, "system", lambda: "Darwin")

    result = CliRunner().invoke(app, ["serve", "--install"])

    assert result.exit_code == 0, result.output
    plist = Path.home() / "Library" / "LaunchAgents" / "tech.hyperbliss.sibyl.plist"
    payload = plistlib.loads(plist.read_bytes())
    assert payload["Label"] == "tech.hyperbliss.sibyl"
    assert payload["ProgramArguments"][:3] == ["/opt/bin/sibyld", "serve", "--embedded"]
    assert "launchctl bootstrap" in result.output
    assert "not running yet" in result.output


def test_install_writes_a_systemd_unit_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host.platform, "system", lambda: "Linux")
    unit = Path.home() / ".config" / "systemd" / "user" / "sibyl.service"

    result = CliRunner().invoke(app, ["serve", "--install"])

    assert result.exit_code == 0, result.output
    assert "ExecStart=/opt/bin/sibyld serve --embedded" in unit.read_text()
    assert "Restart=on-failure" in unit.read_text()
    assert "systemctl --user enable --now sibyl.service" in result.output

    unit.write_text("edited by hand\n")
    refused = CliRunner().invoke(app, ["serve", "--install"])
    assert refused.exit_code == 1 and "--force" in refused.output
    assert unit.read_text() == "edited by hand\n"
    assert CliRunner().invoke(app, ["serve", "--install", "--force"]).exit_code == 0
    assert "ExecStart" in unit.read_text()


def _background_server(monkeypatch: pytest.MonkeyPatch, alive: list[bool]) -> list[tuple[int, int]]:
    host.SIBYL_RUN_DIR.mkdir(parents=True)
    host.SIBYLD_PID_FILE.write_text("4242\n")
    states = iter(alive)
    monkeypatch.setattr(host, "pid_alive", lambda _pid: next(states, alive[-1]))
    monkeypatch.setattr(
        host, "_command_of", lambda _pid: "/opt/bin/sibyld serve --embedded --host 127.0.0.1"
    )
    clock = iter(range(1000))
    monkeypatch.setattr(host.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(host.time, "sleep", lambda _seconds: None)
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(host.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    return signals


def test_down_stops_the_background_server(monkeypatch: pytest.MonkeyPatch) -> None:
    signals = _background_server(monkeypatch, [True, True, False])

    result = CliRunner().invoke(app, ["down"])

    assert result.exit_code == 0, result.output
    assert signals == [(4242, host.signal.SIGTERM)]
    assert not host.SIBYLD_PID_FILE.exists()


def test_a_server_that_does_not_stop_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _background_server(monkeypatch, [True])

    result = CliRunner().invoke(app, ["down"])

    assert result.exit_code == 1
    assert "still running" in result.output
    assert host.SIBYLD_PID_FILE.exists()


@pytest.mark.parametrize(
    "command", ["/usr/bin/vim notes.md", "tail -f /home/ada/.sibyl/run/sibyld.log", ""]
)
def test_down_never_signals_a_process_that_reused_the_pid(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    signals = _background_server(monkeypatch, [True])
    monkeypatch.setattr(host, "_command_of", lambda _pid: command)

    result = CliRunner().invoke(app, ["down"])

    assert result.exit_code == 0, result.output
    assert signals == [] and not host.SIBYLD_PID_FILE.exists()


def test_a_server_is_not_forgotten_when_its_command_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals = _background_server(monkeypatch, [True, True, False])
    monkeypatch.setattr(host, "_command_of", lambda _pid: None)

    assert CliRunner().invoke(app, ["down"]).exit_code == 0
    assert signals == [(4242, host.signal.SIGTERM)]


def test_the_command_of_a_process_is_read_from_the_system() -> None:
    assert "python" in str(host._command_of(os.getpid())).lower()


def test_a_stale_pid_file_is_cleaned_up(monkeypatch: pytest.MonkeyPatch) -> None:
    signals = _background_server(monkeypatch, [False])

    result = CliRunner().invoke(app, ["down"])

    assert result.exit_code == 0
    assert "not running" in result.output
    assert signals == [] and not host.SIBYLD_PID_FILE.exists()
