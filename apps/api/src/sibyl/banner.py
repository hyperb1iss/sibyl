"""Sibyl startup banner: the name, the tagline and the version on one line."""

import structlog
from rich.console import Console
from rich.text import Text

from sibyl import __version__
from sibyl_core.logging.colors import DIM, ELECTRIC_PURPLE

TAGLINE = "collective intelligence"


def print_banner(*, component: str | None = None) -> None:
    """Print the Sibyl startup banner (Rich styled, no timestamp).

    Args:
        component: Optional component name (e.g., "worker", "api")
    """
    banner = Text()
    banner.append("⬢ ", style=ELECTRIC_PURPLE)
    banner.append("Sibyl", style="bold")
    banner.append(f"  {TAGLINE}")
    banner.append(f"  v{__version__}", style=DIM)
    if component:
        banner.append(f"  {component}", style=DIM)

    Console(stderr=True).print(banner)


def log_banner(*, component: str | None = None) -> None:
    """Log the Sibyl startup banner via structlog (with timestamp).

    Args:
        component: Optional component name (e.g., "worker", "api")
    """
    banner = f"⬢ Sibyl  {TAGLINE}  v{__version__}"
    if component:
        banner += f"  {component}"

    structlog.get_logger().info(banner)
