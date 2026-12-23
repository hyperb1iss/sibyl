"""`sibyl update`: bring what is installed on this machine up to date.

The CLI goes first and then runs this command again as its new version, so the
server, the skill and the hook always come from the release that was installed.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Annotated, Literal

import httpx
import typer
from packaging.version import InvalidVersion, Version
from rich.markup import escape
from rich.table import Table

from sibyl_cli import config_store, connect, containers, docker, doctor, skill
from sibyl_cli.common import (
    ELECTRIC_YELLOW,
    NEON_CYAN,
    SUCCESS_GREEN,
    console,
    create_panel,
    error,
    info,
    notice,
    success,
)
from sibyl_cli.docker_storage import held_surreal_tag, shipped_surreal_tag
from sibyl_core.version_contract import server_is_ahead

PYPI_URL = "https://pypi.org/pypi/sibyl-dev/json"

# ============================================================================
# The CLI
# ============================================================================


def installed_from() -> Literal["source", "uv", "other"]:
    """How this CLI was installed, which decides who can upgrade it."""
    try:
        origin = json.loads(distribution("sibyl-dev").read_text("direct_url.json") or "{}")
    except (PackageNotFoundError, ValueError):
        origin = {}
    if origin.get("dir_info", {}).get("editable"):
        return "source"
    return "uv" if (Path(sys.prefix) / "uv-receipt.toml").exists() else "other"


def get_latest_cli_version() -> str | None:
    """The newest CLI on PyPI, or None when it cannot be asked."""
    try:
        response = httpx.get(PYPI_URL, timeout=10.0)
        return response.raise_for_status().json()["info"]["version"]
    except (httpx.HTTPError, ValueError, KeyError):
        return None


def is_newer(version: str | None, than: str) -> bool:
    try:
        return version is not None and Version(version) > Version(than)
    except InvalidVersion:
        return False


def upgrade_cli_and_continue() -> int:
    """Upgrade the CLI, then let the new version do the rest. Returns the exit code."""
    info("Upgrading the CLI...")
    result = subprocess.run(
        ["uv", "tool", "upgrade", "sibyl-dev"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        error("Could not upgrade the CLI. Nothing else was changed.")
        notice(escape(result.stderr.strip()))
        return 1
    # This install's own script: another `sibyl` may come first on PATH.
    script = Path(sys.prefix) / "bin" / "sibyl"
    command = [str(script) if script.exists() else "sibyl", "update", "--yes", "--skip-cli"]
    return subprocess.run(command, check=False).returncode


# ============================================================================
# The servers
# ============================================================================


def get_server_version() -> str | None:
    """Ask the configured server what it is running.

    PyPI is the wrong target on its own: against a remote server, matching
    the newest release proves nothing if that server is pinned elsewhere.
    Returns None when there is no configured server or it cannot be reached.
    """
    base_url = config_store.get_effective_server_url()
    if not base_url:
        return None
    try:
        response = httpx.get(f"{base_url.rstrip('/')}/api/health", timeout=5.0)
        version = response.json().get("version") if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    return str(version) if version else None


@dataclass(frozen=True)
class DeploymentPlan:
    """Where the Docker deployment on this machine stands against a CLI version."""

    folder: Path
    current: str | None
    target: str | None
    running: bool | None
    # Whether its API runs a published image. One of the operator's own never moves.
    published: bool = True
    # The SurrealDB tag the compose file holds on an older major, if any.
    surreal_held: str | None = None

    @property
    def behind(self) -> bool:
        return self.published and containers.is_older(self.current, self.target)

    @property
    def applies(self) -> bool:
        """Only a running server is upgraded; `update` never starts one."""
        return self.behind and self.running is True

    @property
    def needs_attention(self) -> bool:
        return (self.behind and not self.applies) or self.surreal_held is not None

    def status(self) -> str:
        text = escape(self.current or "unknown version")
        if self.applies:
            text += f" → [{SUCCESS_GREEN}]{self.target}[/{SUCCESS_GREEN}]"
        elif not self.published:
            text += " [dim](an image of your own; left alone)[/dim]"
        elif self.running is None:
            text += " [dim](Docker did not answer; left alone)[/dim]"
        elif self.behind:
            text += f" [dim](stopped; `sibyl docker upgrade` starts it on {self.target})[/dim]"
        elif not self.running:
            text += " [dim](stopped)[/dim]"
        if self.surreal_held:
            text += (
                f"\n[dim]SurrealDB stays on {escape(self.surreal_held)}. "
                f"`sibyl docker upgrade --surreal-major` moves it to {shipped_surreal_tag()}, "
                "one way[/dim]"
            )
        return text


def plan_deployment(cli_version: str) -> DeploymentPlan | None:
    """Compare this machine's deployment with the image `cli_version` was released with."""
    deployment = docker.find_deployment()
    if not deployment.exists:
        return None
    ours = containers.containers_for(deployment.compose_file)
    return DeploymentPlan(
        folder=deployment.directory,
        current=deployment.api_tag(),
        target=containers.release_image_tag(cli_version),
        running=None if ours is None else any(one.service == "api" for one in ours),
        published=deployment.runs_published_api,
        surreal_held=held_surreal_tag(str(deployment.service("surrealdb").get("image") or "")),
    )


# ============================================================================
# The skill and the hook
# ============================================================================


def stale_agent_files() -> list[str]:
    """Which of the skill and the hook this machine has, in an older version."""
    stale = []
    installed = any((root / skill.SKILL_NAME).exists() for root in skill.default_skill_roots())
    if installed and doctor._check_skill_stub().status == "fail":
        stale.append("skill")
    if doctor._check_session_hook().status == "pass" and not doctor.session_hook_ready():
        stale.append("hook")
    return stale


def refresh_agent_files(stale: list[str]) -> bool:
    steps = {"skill": connect.ensure_skill, "hook": connect.ensure_hook}
    results = [steps[name]() for name in stale]
    for step in results:
        (success if step.ok else error)(f"{step.label}: {escape(step.detail)}")
    return all(step.ok for step in results)


# ============================================================================
# The command
# ============================================================================


def update(
    check_only: Annotated[
        bool, typer.Option("--check", "-c", help="Show what would change, and stop")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask")] = False,
    skip_cli: Annotated[bool, typer.Option("--skip-cli", hidden=True)] = False,
) -> None:
    """Update the CLI, the Docker server on this machine, the skill and the hook."""
    source = installed_from()
    if source == "source":
        info("This CLI runs from a checkout. Update it with: git pull && moon run install-dev")
        return
    current = distribution("sibyl-dev").version
    latest = None if skip_cli else get_latest_cli_version()
    cli_behind = is_newer(latest, current)
    cli_applies = cli_behind and source == "uv"

    # The server follows the CLI this run leaves installed, so it never lands
    # ahead of the client that talks to it.
    try:
        plan = plan_deployment(latest if cli_applies and latest else current)
        checked = latest is not None or skip_cli
    except typer.Exit:
        # It said what is wrong with the setup. The CLI can still be updated.
        plan = None
        checked = False
    stale = stale_agent_files()

    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("Component", style=NEON_CYAN)
    table.add_column("Status")
    if cli_applies:
        table.add_row("CLI", f"{current} → [{SUCCESS_GREEN}]{latest}[/{SUCCESS_GREEN}]")
    elif cli_behind:
        table.add_row("CLI", f"{current} [dim]({latest} is out: {connect.upgrade_command()})[/dim]")
    elif latest or skip_cli:
        table.add_row("CLI", f"[{SUCCESS_GREEN}]{current}[/{SUCCESS_GREEN}]")
    else:
        table.add_row("CLI", f"{current} [dim](could not ask PyPI for a newer one)[/dim]")
    connected = get_server_version()
    if connected is None:
        table.add_row("Connected to", "[dim]no server answered[/dim]")
    elif server_is_ahead(client=current, server=connected):
        table.add_row(
            "Connected to",
            f"[{ELECTRIC_YELLOW}]{escape(connected)}[/{ELECTRIC_YELLOW}] (newer than this CLI)",
        )
    else:
        table.add_row("Connected to", escape(connected))
    if plan is not None:
        table.add_row("Docker server", plan.status())
    if stale:
        table.add_row("Agent files", f"{' and '.join(stale)} from an older version")

    updates = cli_applies or bool(stale) or bool(plan and plan.applies)
    console.print()
    console.print(create_panel(table, title="Updates available" if updates else "Status"))
    if check_only or not updates:
        if updates:
            info("Apply them with: sibyl update")
        elif not checked:
            error("Not everything could be checked, so this may not be up to date.")
            raise typer.Exit(1)
        elif not cli_behind and not (plan and plan.needs_attention):
            success("Everything is up to date")
        return
    if not yes:
        typer.confirm("Apply these updates?", default=True, abort=True)

    if cli_applies:
        raise typer.Exit(upgrade_cli_and_continue())
    ok = not stale or refresh_agent_files(stale)
    if plan and plan.applies:
        # The question can wait for hours, and another terminal can move or
        # stop the server meanwhile.
        if plan_deployment(current) != plan:
            error("The Docker server changed since. Run sibyl update again.")
            raise typer.Exit(1)
        # Exits with its own explanation when it fails.
        docker.upgrade()
    if not ok or not checked:
        raise typer.Exit(1)
