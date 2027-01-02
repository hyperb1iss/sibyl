"""Shared CLI utilities - colors, console, helpers.

Sibyl Design Language for consistent terminal output.
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import sys
import threading
from collections.abc import Awaitable, Callable, Generator, Mapping
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import typer
from rich import box
from rich.console import Console, Group, RenderableType
from rich.markup import escape
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from sibyl_cli import state
from sibyl_cli.auth_store import unwritable_store_problem
from sibyl_core.logging.colors import (
    CORAL,
    ELECTRIC_PURPLE,
    ELECTRIC_YELLOW,
    ERROR_RED,
    NEON_CYAN,
    SUCCESS_GREEN,
)

if TYPE_CHECKING:
    from sibyl_cli.client import SibylClientError
    from sibyl_cli.pending_writes import PendingWriteTriage

# A pipe has an agent or a script on the other end. Boxes and padding cost it
# tokens, and wrapping to a made-up width breaks values it needs whole.
PIPED = not sys.stdout.isatty()
_PIPE_WIDTH = 100_000

# Shared console instance (for styled output only, NOT for JSON)
console = Console(width=_PIPE_WIDTH) if PIPED else Console()
# Second console for notices that must never land in a --json pipe.
err_console = (
    Console(stderr=True) if sys.stderr.isatty() else Console(stderr=True, width=_PIPE_WIDTH)
)
CONTENT_FILE_MAX_SIZE = 1_048_576


def _strip_embeddings(obj: object) -> object:
    """Recursively strip embedding arrays from data structures."""
    if isinstance(obj, dict):
        return {k: _strip_embeddings(v) for k, v in obj.items() if k != "embedding"}
    if isinstance(obj, list):
        return [_strip_embeddings(item) for item in obj]
    return obj


def print_json(data: object) -> None:
    """Print JSON to stdout without Rich formatting.

    IMPORTANT: Never use console.print() for JSON output - Rich wraps
    long lines at terminal width, inserting literal newlines that break
    JSON parsing.

    Also strips embedding arrays which are useless in CLI output and bloat
    the response (1536 floats per entity).
    """
    import json

    clean_data = _strip_embeddings(data)
    print(json.dumps(clean_data, indent=2, default=str, ensure_ascii=False))


def print_json_result(data: object, *, succeeded: bool) -> None:
    """Emit a machine-readable result and let a refusal reach the exit status.

    Agents and CI call --json, so a refused write has to move $? on this path
    too and not only in the table renderer.
    """
    print_json(data)
    if not succeeded:
        raise typer.Exit(1)


def print_warnings(response: Mapping[str, object]) -> None:
    """Print what the server did as asked and still wants somebody to know."""
    warnings = response.get("warnings")
    for line in warnings if isinstance(warnings, list) else []:
        warn(escape(str(line)))


def print_mutation_receipt(response: Mapping[str, object]) -> None:
    receipt = response.get("mutation_receipt")
    if not isinstance(receipt, Mapping):
        return
    revision = receipt.get("revision") or "pending"
    operation_id = receipt.get("operation_id", "unknown")
    state = "replayed" if receipt.get("replayed") else "applied"
    if not receipt.get("applied"):
        affected_records = receipt.get("affected_records")
        state = (
            "queued" if isinstance(affected_records, list) and affected_records else "not applied"
        )
    console.print(f"  [dim]Revision: {revision} · Operation: {operation_id} ({state})[/dim]")


def _link_owner(link: Path) -> int:
    return link.lstat().st_uid


def _filesystem_root(link: Path) -> Path:
    return Path(link.anchor)


def _is_system_link(link: Path) -> bool:
    """Whether a directory link was laid down by the OS, like macOS /tmp or /var.

    The OS's own links sit directly under the filesystem root and belong to
    root, and only root can create either. A cloned repo or an unpacked archive
    cannot forge one, and a root-owned link deeper down (a checkout made with
    sudo) still counts as planted. Running as root erases the ownership signal,
    and without POSIX ownership no link qualifies.
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() == 0:
        return False
    return link.parent == _filesystem_root(link) and _link_owner(link) == 0


def read_content_file(path: str) -> str:
    """Read a text file somebody named, or stdin for ``-`` and ``/dev/stdin``."""
    if path in {"-", "/dev/stdin"}:
        return sys.stdin.read()
    file_path = Path(path).expanduser()
    if not file_path.is_absolute():
        file_path = Path.cwd() / file_path

    # A checkout can hold a link that points at a private file, so what gets
    # stored is never something other than the path that was named.
    for link in (file_path, *file_path.parents):
        if link.is_symlink() and (link == file_path or not _is_system_link(link)):
            raise ValueError(
                f"Refusing to read through a symlink: {link}. Pipe the text in instead."
            )

    if not file_path.exists():
        raise ValueError(f"Content file not found: {file_path}")
    if not file_path.is_file():
        raise ValueError(f"Content path is not a file: {file_path}")
    try:
        size = file_path.stat().st_size
    except OSError as exc:
        raise ValueError(f"Content file is not readable: {file_path}") from exc
    if size > CONTENT_FILE_MAX_SIZE:
        raise ValueError(
            f"Content file is too large: {size} bytes exceeds {CONTENT_FILE_MAX_SIZE}."
        )
    try:
        fd = os.open(file_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            data = stream.read(CONTENT_FILE_MAX_SIZE + 1)
        if len(data) > CONTENT_FILE_MAX_SIZE:
            raise ValueError(f"Content file is too large: more than {CONTENT_FILE_MAX_SIZE} bytes.")
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Content file appears to be binary or non-UTF-8.") from exc
    except OSError as exc:
        raise ValueError(f"Content file is not readable: {file_path}") from exc


def resolve_content_input(
    value: str | None,
    *,
    content_file: str | None = None,
    required: bool,
) -> str | None:
    """The text a person gave as an argument, a file, or ``-`` for stdin.

    Leaving a required text out means it was piped in. Leaving an optional one
    out means there is none, and reading stdin to find out would wait forever:
    agents and background shells hold a stdin open that never ends.
    """
    if content_file:
        return read_content_file(content_file)
    if value == "-":
        return sys.stdin.read()
    if value is not None:
        return value
    if required and not sys.stdin.isatty():
        return sys.stdin.read()
    return None


def pagination_hint(
    offset: int, count: int, total: int, has_more: bool, limit: int, entity_type: str = "result"
) -> None:
    """Print pagination info to stderr (doesn't break JSON output).

    Shows something like:
        Showing 1-50 of 81 results (--page 2 for more)
    """
    import sys

    start = offset + 1
    end = offset + count
    plural = "s" if count != 1 else ""

    if has_more:
        next_page = (offset // limit) + 2
        msg = (
            f"Showing {start}-{end} of {total}+ {entity_type}{plural} (--page {next_page} for more)"
        )
    else:
        msg = f"Showing {count} {entity_type}{plural}"

    print(msg, file=sys.stderr)


def styled_header(text: str) -> Text:
    """Create a styled header with SilkCircuit colors."""
    return Text(text, style=f"bold {NEON_CYAN}")


# For the commands whose only output is JSON. Without it, the flag every other
# command takes would fail them.
AlwaysJsonOption = Annotated[
    bool, typer.Option("--json", "-j", help="Print JSON, which this command always does")
]


def success(message: str) -> None:
    """Print a success message."""
    console.print(f"[{SUCCESS_GREEN}]✓[/{SUCCESS_GREEN}] {message}")


def error(message: str) -> None:
    """Print an error message to stderr, so `--json | jq` still shows why it failed."""
    err_console.print(f"[{ERROR_RED}]✗[/{ERROR_RED}] {message}")


@contextmanager
def changing_login(outcome: Literal["saved", "cleared"]) -> Generator[None]:
    """End the command plainly when the credential store refuses the change."""
    try:
        yield
    except OSError as exc:
        error(
            f"The login could not be {outcome}: {escape(unwritable_store_problem(exc))}. "
            "Run this command again from a shell that can write there."
        )
        raise typer.Exit(1) from exc


def warn(message: str) -> None:
    """Print a warning message."""
    console.print(f"[{ELECTRIC_YELLOW}]![/{ELECTRIC_YELLOW}] {message}")


def notice(message: str) -> None:
    """Print a note or a next step to stderr, where it cannot land in piped output."""
    err_console.print(f"[{NEON_CYAN}]→[/{NEON_CYAN}] {message}")


def info(message: str) -> None:
    """Print an info message."""
    console.print(f"[{NEON_CYAN}]→[/{NEON_CYAN}] {message}")


def hint(message: str) -> None:
    """Print a hint message."""
    console.print(f"[{ELECTRIC_YELLOW}]Hint:[/{ELECTRIC_YELLOW}] {message}")


def local_time(value: object) -> str:
    """A time from the server to the second, on the reader's own clock."""
    try:
        return f"{datetime.fromisoformat(str(value)).astimezone():%Y-%m-%dT%H:%M:%S}"
    except ValueError:
        return str(value)


def format_write_age(seconds: float) -> str:
    """Render a queue age at the resolution an operator decides on."""
    if seconds < 60:
        return "under a minute"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


# Each class gets the words an operator needs to recognize it, and the counts
# are named separately so one line can carry the whole decision.
_PENDING_CLASS_LABELS: tuple[tuple[str, str], ...] = (
    ("needs_attention", "rejected or stuck on the server"),
    ("unowned", "with no owner this login can replay"),
    ("foreign_server", "for another server"),
    ("corrupt", "corrupt"),
)


def _parked_counts(triage: PendingWriteTriage) -> list[str]:
    counts = triage["counts"]
    return [
        f"{counts.get(name, 0)} {label}"
        for name, label in _PENDING_CLASS_LABELS
        if counts.get(name, 0)
    ]


def pending_writes_notice_lines(triage: PendingWriteTriage) -> list[str]:
    """Report only what the operator can act on, and nothing when all is well.

    A young write with a verified owner is in flight, not a problem, so it
    prints nothing. Everything else is parked until a person decides, so it
    gets one line that names the counts and the command that resolves them.
    """
    lines: list[str] = []
    stale = triage["stale_retrying"]
    if stale:
        age = format_write_age(triage["oldest_stale_retrying_seconds"])
        verb = "have" if stale != 1 else "has"
        retry = "they retry" if stale != 1 else "it retries"
        lines.append(
            f"{stale} buffered write{'s' if stale != 1 else ''} {verb} not reached the server "
            f"yet (oldest {age}); {retry} automatically, or run "
            "'sibyl pending-writes retry' to see why."
        )
    parked = _parked_counts(triage)
    if parked:
        foreign = triage["foreign_base_urls"]
        where = f" ({', '.join(foreign)})" if foreign else ""
        lines.append(
            f"Buffered writes need a decision: {', '.join(parked)}{where}. "
            "Run 'sibyl pending-writes list', then 'adopt' or 'discard'."
        )
    return lines


def pending_writes_headline(triage: PendingWriteTriage) -> str:
    """One line for the surfaces that report the queue whether or not it is healthy."""
    count = triage["count"]
    if not count:
        return "No writes are buffered locally."
    retrying = triage["counts"].get("retrying", 0)
    parts = [f"{retrying} retrying"] if retrying else []
    parts.extend(_parked_counts(triage))
    plural = "s" if count != 1 else ""
    return f"{count} write{plural} buffered locally: {', '.join(parts)}."


def current_pending_write_triage() -> PendingWriteTriage:
    """Classify the queue against this command's destination, with no network call."""
    from sibyl_cli.pending_identity import current_pending_owner
    from sibyl_cli.pending_writes import pending_write_triage

    base_url, replay_scope, identity = current_pending_owner()
    return pending_write_triage(
        base_url=base_url,
        replay_scope=replay_scope,
        identity=identity,
    )


_pending_writes_reported = False


def mark_pending_writes_reported() -> None:
    """Claim the queue report for a command that already made it.

    `sibyl health`, `sibyl doctor`, `pending-writes list` and `retry` all render
    the queue themselves, so the end-of-command notice would repeat them
    verbatim. `discard` deliberately does not claim it, because it can leave the
    queue untouched and the notice is then the only thing that says so.
    """
    global _pending_writes_reported
    _pending_writes_reported = True


def notify_pending_writes() -> None:
    """Warn on stderr when the local buffer holds something a person must resolve.

    Runs at the end of a command that tried to write, whether or not the write
    arrived. A read says nothing, because an agent reads dozens of times a
    session and cannot act on the queue any better the tenth time; `health` and
    `doctor` report it on request. A write that is young and owned is in flight, so it stays silent;
    a write that is rejected, unowned, or aimed at another server cannot move
    without a decision, so it gets named along with the command that makes it.

    Nothing in here may change the outcome. It runs from a finally block, so
    any exception that escapes replaces the status the command already earned,
    and a decorative notice turning a success into a failure is worse than no
    notice at all. Rich reports a closed stream as ValueError and converts a
    broken pipe into SystemExit, so neither an OSError guard nor a plain
    `except Exception` is enough on its own.
    """
    from sibyl_cli.pending_writes import pending_write_count

    if _pending_writes_reported or not state.wrote():
        return
    try:
        if pending_write_count() <= 0:
            return
        lines = pending_writes_notice_lines(current_pending_write_triage())
        for line in lines:
            err_console.print(f"[{ELECTRIC_YELLOW}]![/{ELECTRIC_YELLOW}] {escape(line)}")
    except (Exception, SystemExit):
        return
    # Claimed only once the line is out, so a queue we failed to read stays
    # unclaimed and a later caller can still report it.
    mark_pending_writes_reported()


def _is_identifier_column(header: str) -> bool:
    name = header.strip().lower()
    return name.endswith("id") or name.endswith("ids") or name.endswith("uuid")


def create_table(title: str | None = None, *columns: str, expand: bool = True) -> Table:
    """Create a styled table with SilkCircuit colors.

    Uses SIMPLE_HEAD box style - just a header underline, no heavy frames.
    Set expand=True (default) to use full terminal width. A pipe gets bare
    columns, no wider than what is in them.
    """
    table = Table(
        title=title,
        title_justify="left" if PIPED else "center",
        box=None if PIPED else box.SIMPLE_HEAD,
        pad_edge=not PIPED,
        header_style=f"bold {NEON_CYAN}",
        expand=expand and not PIPED,
    )
    for i, col in enumerate(columns):
        style = ELECTRIC_PURPLE if i == 0 else None
        justify = "left" if i == 0 else "right" if col.lower() in ("count", "score") else "left"
        # Rich ellipsizes an over-wide cell by default, which silently drops the
        # tail of an identifier. Agents then complete the missing characters by
        # guessing and buffer writes against UUIDs that never existed (see the
        # confabulated task IDs in the pending-write queue). An ID wraps instead.
        overflow = "fold" if _is_identifier_column(col) else "ellipsis"
        table.add_column(col, style=style, justify=justify, overflow=overflow, no_wrap=False)
    return table


def create_panel(
    content: RenderableType, title: str | None = None, subtitle: str | None = None
) -> RenderableType:
    """Create a styled panel with SilkCircuit colors, or just its text for a pipe."""
    if PIPED:
        return Group(*(part for part in (title, content, subtitle) if part))
    return Panel(
        content,
        title=f"[{ELECTRIC_PURPLE}]{title}[/{ELECTRIC_PURPLE}]" if title else None,
        subtitle=subtitle,
        border_style=NEON_CYAN,
    )


def create_tree(label: str) -> Tree:
    """Create a styled tree with SilkCircuit colors."""
    return Tree(f"[{ELECTRIC_PURPLE}]{label}[/{ELECTRIC_PURPLE}]")


def spinner(_description: str = "") -> Progress:
    """Create a spinner progress indicator.

    Args:
        _description: Unused - callers add their own task descriptions.
    """
    return Progress(
        SpinnerColumn(style=NEON_CYAN),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    )


class _CommandEventLoop(asyncio.EventLoop):
    """An event loop that ends when the command does, and as soon as it is told to.

    The stock loop resolves names on its default executor. A lookup that never
    answers cannot be cancelled, so after the request has timed out and the
    error is printed, asyncio.run still joins that thread for up to five
    minutes, and the interpreter joins it again on exit. Neither waits for a
    daemon thread, and nobody needs the answer to an abandoned lookup.

    A Ctrl-C that arrives just before the stock Unix loop goes to sleep is not
    seen until something else wakes it. The Windows loop has every signal write
    to the socket it sleeps on, and so does this one.
    """

    def __init__(self) -> None:
        super().__init__()
        if threading.current_thread() is threading.main_thread():
            signal.set_wakeup_fd(self._csock.fileno())

    def close(self) -> None:
        if not self.is_closed() and threading.current_thread() is threading.main_thread():
            signal.set_wakeup_fd(-1)
        super().close()

    async def getaddrinfo(
        self,
        host: Any,
        port: Any,
        *,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        lookup: Future[list[Any]] = Future()
        # Marked running so cancelling the awaiter cannot also cancel the
        # future the thread is still going to resolve.
        lookup.set_running_or_notify_cancel()

        def resolve() -> None:
            try:
                addresses = socket.getaddrinfo(host, port, family, type, proto, flags)
            except Exception as exc:
                lookup.set_exception(exc)
            else:
                lookup.set_result(addresses)

        threading.Thread(target=resolve, name="sibyl-resolver", daemon=True).start()
        return await asyncio.wrap_future(lookup, loop=self)


def run_async[**P, R](func: Callable[P, Awaitable[R]]) -> Callable[P, R]:
    """Decorator to run async functions in sync context (for Typer commands)."""

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        async def coro() -> R:
            return await func(*args, **kwargs)

        return asyncio.run(coro(), loop_factory=_CommandEventLoop)

    return wrapper


def format_status(status: str) -> str:
    """Format a task status with appropriate color."""
    status_colors = {
        "backlog": "dim",
        "todo": NEON_CYAN,
        "doing": ELECTRIC_PURPLE,
        "blocked": ERROR_RED,
        "review": ELECTRIC_YELLOW,
        "done": SUCCESS_GREEN,
        "archived": "dim",
    }
    color = status_colors.get(status.lower(), NEON_CYAN)
    return f"[{color}]{status}[/{color}]"


def format_priority(priority: str) -> str:
    """Format a task priority with appropriate color."""
    priority_colors = {
        "critical": ERROR_RED,
        "high": CORAL,
        "medium": ELECTRIC_YELLOW,
        "low": NEON_CYAN,
        "someday": "dim",
    }
    color = priority_colors.get(priority.lower(), NEON_CYAN)
    return f"[{color}]{priority}[/{color}]"


def truncate(text: str, max_length: int = 50) -> str:
    """Truncate text with ellipsis if too long.

    The lengths callers pass fit a terminal's columns. A pipe has no columns, and
    a name cut at 30 characters costs an agent another command to read.
    """
    if PIPED:
        max_length = max(max_length, 160)
    if len(text) <= max_length:
        return text
    return text[: max_length - 3] + "..."


def handle_client_error(
    e: SibylClientError,
    *,
    not_found_label: str = "Not found",
    invalid_request_label: str = "Invalid request",
    conflict_label: str = "Conflict",
) -> None:
    """Render a client error for a terminal reader, then exit with code 1.

    A structured server envelope (error code, request id, remediation) wins;
    bare errors fall back to a status-specific label.
    """
    # Server details and remediation echo stored text; escape them so a
    # bracket in the payload cannot be parsed as Rich markup.
    detail = escape(e.detail or str(e))
    if e.error_code or e.request_id or e.remediation:
        label = escape(e.error_code or "api_error")
        error(f"{label}: {detail}")
        if field := e.details.get("field"):
            expected = e.details.get("expected")
            problem = f"{field} ({expected})" if expected else str(field)
            err_console.print(f"  [{NEON_CYAN}]→[/{NEON_CYAN}] field: {escape(problem)}")
        if e.request_id:
            err_console.print(f"  [{NEON_CYAN}]→[/{NEON_CYAN}] request_id: {escape(e.request_id)}")
        if e.remediation:
            err_console.print(f"  [{NEON_CYAN}]→[/{NEON_CYAN}] {escape(e.remediation)}")
    elif "Cannot connect" in str(e):
        error(escape(str(e)))
    elif e.status_code == 401:
        error("Authentication required")
        err_console.print(
            f"  [{NEON_CYAN}]→[/{NEON_CYAN}] sibyl auth login         [dim]Log in[/dim]"
        )
        err_console.print(
            f"  [{NEON_CYAN}]→[/{NEON_CYAN}] sibyl auth local-signup  "
            "[dim]Create a local account[/dim]"
        )
    elif e.status_code == 403:
        error(f"Access denied: {detail}")
    elif e.status_code == 404:
        error(f"{not_found_label}: {detail}")
    elif e.status_code == 400:
        error(f"{invalid_request_label}: {detail}")
    elif e.status_code == 409:
        error(f"{conflict_label}: {detail}")
    else:
        error(escape(str(e)))
    raise typer.Exit(1)
