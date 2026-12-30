"""The server without Docker: `sibyl serve`, one process with its own database."""

from __future__ import annotations

import os
import platform
import plistlib
import shlex
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Annotated

import typer

from sibyl_cli.common import NEON_CYAN, console, error, info, notice, success

SIBYL_RUN_DIR = Path.home() / ".sibyl" / "run"
SIBYLD_PID_FILE = SIBYL_RUN_DIR / "sibyld.pid"
SIBYLD_LOG_FILE = SIBYL_RUN_DIR / "sibyld.log"
SERVICE_LABEL = "tech.hyperbliss.sibyl"
# The server finishes the jobs it is running before it exits, for up to 30 seconds, and
# waits for an embedded database to close, for up to 15.
STOP_TIMEOUT_SECONDS = 50
# A first start creates the database.
START_TIMEOUT_SECONDS = 60


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_pid(path: Path | None = None) -> int | None:
    path = path or SIBYLD_PID_FILE
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _command_of(pid: int) -> str | None:
    """The command line of a process, or None when this machine cannot say."""
    try:
        return Path(f"/proc/{pid}/cmdline").read_text(errors="replace").replace("\0", " ")
    except OSError:
        pass
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "args="], capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    return result.stdout


def background_server_pid() -> int | None:
    """The server `serve --background` started, while it runs.

    A process ID is reused once its process is gone, so the ID in the file
    counts only while that process is a server.
    """
    pid = read_pid()
    if pid is None:
        return None
    if pid_alive(pid):
        command = _command_of(pid)
        if command is None or "sibyld serve --embedded " in command:
            return pid
    SIBYLD_PID_FILE.unlink(missing_ok=True)
    return None


def daemon_command(host: str, port: int) -> list[str]:
    executable = shutil.which("sibyld")
    if executable is None:
        error("The server program, sibyld, is not installed.")
        notice("Install it with: uv tool install sibyld")
        raise typer.Exit(1)
    return [
        executable,
        "serve",
        "--embedded",
        # The installer looks for the port with a space after it, so it is not last.
        "--port",
        str(port),
        "--host",
        host,
    ]


def launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"


def systemd_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / "sibyl.service"


def service_log_file() -> Path:
    return SIBYL_RUN_DIR / "sibyld.service.log"


def render_launchd_plist(command: list[str]) -> str:
    log_path = service_log_file()
    payload = {
        "Label": SERVICE_LABEL,
        "ProgramArguments": command,
        "RunAtLoad": True,
        "KeepAlive": True,
        "WorkingDirectory": str(Path.home()),
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    return plistlib.dumps(payload, sort_keys=True).decode("utf-8")


def render_systemd_unit(command: list[str]) -> str:
    return "\n".join(
        [
            "[Unit]",
            "Description=Sibyl local embedded daemon",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=simple",
            f"ExecStart={shlex.join(command)}",
            "Restart=on-failure",
            "RestartSec=5",
            "WorkingDirectory=%h",
            f"StandardOutput=append:{service_log_file()}",
            f"StandardError=append:{service_log_file()}",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )


def serve(
    host: Annotated[str, typer.Option("--host", help="Address to listen on")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", "-p", help="Port to listen on")] = 3334,
    background: Annotated[
        bool,
        typer.Option("--background", "-d", help="Run in the background; stop with `sibyl down`"),
    ] = False,
    install: Annotated[
        bool,
        typer.Option("--install", help="Write a service file that starts it when you log in"),
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="With --install, replace an existing service file")
    ] = False,
) -> None:
    """Run a server on this machine without Docker. It has no web app."""
    if platform.system() == "Windows":
        error("sibyl serve needs macOS or Linux. On Windows, use: sibyl up")
        raise typer.Exit(1)
    if background and install:
        error("--background starts it now and --install starts it at login. Choose one.")
        raise typer.Exit(2)
    command = daemon_command(host, port)
    if install:
        install_service(command, force=force)
    elif background:
        start_in_background(command, host, port)
        info(f"Connect this machine's CLI and agents: sibyl setup http://localhost:{port}")
    else:
        raise typer.Exit(subprocess.run(command, check=False).returncode)


def _listens(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def start_in_background(command: list[str], host: str, port: int) -> None:
    if existing_pid := background_server_pid():
        error(f"sibyld is already running as pid {existing_pid}.")
        raise typer.Exit(1)
    if _listens(host, port):
        error(f"Port {port} is already in use. Choose another one with --port.")
        raise typer.Exit(1)

    SIBYL_RUN_DIR.mkdir(parents=True, exist_ok=True)
    with SIBYLD_LOG_FILE.open("ab") as log:
        logged_before = log.tell()
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    SIBYLD_PID_FILE.write_text(f"{process.pid}\n")
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while process.poll() is None and not _listens(host, port) and time.monotonic() < deadline:
        time.sleep(0.2)
    said = SIBYLD_LOG_FILE.read_bytes()[logged_before:].decode(errors="replace")
    said = "\n".join(said.splitlines()[-10:])
    if process.poll() is not None:
        SIBYLD_PID_FILE.unlink(missing_ok=True)
        error("sibyld stopped while it was starting:")
        console.print(said, markup=False, highlight=False, soft_wrap=True)
        raise typer.Exit(1)
    success(f"Started sibyld as pid {process.pid}")
    if not _listens(host, port):
        notice("It doesn't answer yet. The first start after an upgrade can take minutes.")
        # A server that needs somebody's help says so here, and waits.
        console.print(said, markup=False, highlight=False, soft_wrap=True)
    console.print(f"  [{NEON_CYAN}]Logs:[/{NEON_CYAN}] {SIBYLD_LOG_FILE}")


def stop_background_server() -> bool:
    """Stop the server `serve --background` started; whether there was one."""
    pid = background_server_pid()
    if pid is None:
        return False

    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            SIBYLD_PID_FILE.unlink(missing_ok=True)
            success("sibyld stopped")
            return True
        time.sleep(0.1)

    error(f"sibyld (pid {pid}) is still running after {STOP_TIMEOUT_SECONDS} seconds.")
    notice(f"See what it is doing in {SIBYLD_LOG_FILE}")
    raise typer.Exit(1)


def install_service(command: list[str], *, force: bool) -> None:
    system = platform.system()
    if system == "Darwin":
        service_file = launchd_plist_path()
        content = render_launchd_plist(command)
        start_command = f"launchctl bootstrap gui/$(id -u) {shlex.quote(str(service_file))}"
    elif system == "Linux":
        service_file = systemd_unit_path()
        content = render_systemd_unit(command)
        start_command = "systemctl --user enable --now sibyl.service"
    else:
        error(f"Service files are not supported on {system or 'this platform'}.")
        raise typer.Exit(1)

    if service_file.exists() and not force:
        error(f"{service_file} already exists. Use --force to replace it.")
        raise typer.Exit(1)

    service_file.parent.mkdir(parents=True, exist_ok=True)
    SIBYL_RUN_DIR.mkdir(parents=True, exist_ok=True)
    service_file.write_text(content, encoding="utf-8")

    success(f"Wrote {service_file}")
    console.print(f"  [{NEON_CYAN}]Logs:[/{NEON_CYAN}] {service_log_file()}")
    info(f"It is not running yet. Start it with: {start_command}")
