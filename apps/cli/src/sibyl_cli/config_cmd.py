"""CLI config commands.

Commands for managing ~/.sibyl/config.toml settings.
"""

from typing import Annotated

import typer
from rich.markup import escape

from sibyl_cli import config_store
from sibyl_cli.common import (
    console,
    create_table,
    success,
)

app = typer.Typer(
    name="config",
    help="Manage CLI configuration",
    no_args_is_help=True,
)


@app.command("show")
def config_show() -> None:
    """Display current configuration."""
    config = config_store.load_config()

    table = create_table("Sibyl CLI Config", "Setting", "Value")

    _sensitive_fragments = {"key", "secret", "password", "token"}

    def _is_sensitive(key: str) -> bool:
        lower = key.lower()
        return any(frag in lower for frag in _sensitive_fragments)

    # Flatten config for display
    def add_rows(d: dict, prefix: str = "") -> None:
        for key, value in d.items():
            full_key = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                add_rows(value, full_key)
            else:
                if not value:
                    display_value = "[dim]not set[/dim]"
                elif _is_sensitive(full_key) and isinstance(value, str) and len(value) > 8:
                    display_value = escape(f"{value[:4]}{'•' * 8}{value[-4:]}")
                else:
                    display_value = escape(str(value))
                table.add_row(escape(full_key), display_value)

    add_rows(config)

    console.print()
    console.print(table)
    console.print()
    console.print(f"[dim]Config file: {escape(str(config_store.config_path()))}[/dim]")
    console.print()


@app.command("set")
def config_set(
    key: Annotated[str, typer.Argument(help="Config key (e.g., server.url)")],
    value: Annotated[str, typer.Argument(help="Value to set")],
) -> None:
    """Set a configuration value."""
    config_store.set_value(key, value)
    success(f"Set {escape(key)} = {escape(value)}")
