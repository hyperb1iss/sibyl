"""Project management CLI commands.

Commands: list, show, create, update, progress, link, unlink.
All commands communicate with the REST API to ensure proper event broadcasting.
"""

from typing import Annotated

import typer
from rich.markup import escape

from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import (
    CORAL,
    ELECTRIC_PURPLE,
    NEON_CYAN,
    SUCCESS_GREEN,
    console,
    create_table,
    error,
    handle_client_error,
    info,
    notice,
    print_json,
    print_json_result,
    run_async,
    success,
    truncate,
)
from sibyl_cli.config_store import (
    LinkCleanupConflictError,
    apply_link_cleanup,
    get_context,
    get_current_context,
    get_path_context_mappings,
    get_path_mappings,
    plan_link_cleanup,
    remove_path_mapping,
    set_path_mapping,
)
from sibyl_cli.link_paths import resolve_link_target, resolve_unlink_target
from sibyl_cli.project_refs import (
    list_accessible_projects,
    matching_project_refs,
    project_matches_path_hint,
    resolve_project_reference,
)

app = typer.Typer(
    name="project",
    help="Projects, and which directory belongs to which",
    no_args_is_help=True,
)


def _print_pinned_context(context_name: str | None) -> None:
    """Show the context (and server) a directory link now routes to."""
    if not context_name:
        return
    ctx = get_context(context_name)
    server = f" [dim]{escape(ctx.server_url)}[/dim]" if ctx else ""
    console.print(f"  → context [{NEON_CYAN}]{escape(str(context_name))}[/{NEON_CYAN}]{server}")


@app.command("list")
def list_projects(
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max results")] = 20,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
    csv_out: Annotated[bool, typer.Option("--csv", help="CSV output")] = False,
) -> None:
    """List all projects."""
    format_ = "json" if json_out else ("csv" if csv_out else "table")

    @run_async
    async def _list() -> None:
        client = get_client()

        try:
            response = await client.explore(
                mode="list",
                types=["project"],
                limit=limit,
            )
            entities = response.get("entities", [])

            if format_ == "json":
                print_json(entities)
                return

            if format_ == "csv":
                import csv
                import sys

                writer = csv.writer(sys.stdout)
                writer.writerow(["id", "name", "status", "description"])
                for e in entities:
                    meta = e.get("metadata", {})
                    writer.writerow(
                        [
                            e.get("id", ""),
                            e.get("name", ""),
                            meta.get("status", ""),
                            truncate(e.get("description") or "", 100),
                        ]
                    )
                return

            if not entities:
                info("No projects found")
                return

            table = create_table("Projects", "ID", "Name", "Status", "Description")
            for e in entities:
                meta = e.get("metadata", {})
                table.add_row(
                    e.get("id", ""),
                    escape(truncate(e.get("name", ""), 30)),
                    meta.get("status", "active"),
                    escape(truncate(e.get("description") or "", 40)),
                )

            console.print(table)
            console.print(f"\n[dim]Showing {len(entities)} project(s)[/dim]")

        except SibylClientError as e:
            handle_client_error(e)

    _list()


DEFAULT_SCOPE_LABELS = {
    "private": "private (each writer's captures stay their own)",
    "project": "project (captures are shared with the project's readers)",
}


async def default_memory_scope(client, project_id: str) -> str | None:
    try:
        settings = await client.get_project_settings(project_id)
    except SibylClientError:
        # Older servers have no settings route; the panel just omits the line.
        return None
    scope = settings.get("default_memory_scope")
    return str(scope) if scope else None


@app.command("create")
def create_project(
    name: Annotated[str, typer.Option("--name", "-n", help="Project name (required)")],
    description: Annotated[
        str | None, typer.Option("--description", "-d", help="Project description")
    ] = None,
    repo: Annotated[str | None, typer.Option("--repo", "-r", help="Repository URL")] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Create a new project."""

    @run_async
    async def _create() -> None:
        client = get_client()

        try:
            metadata = {}
            if repo:
                metadata["repository_url"] = repo

            response = await client.create_entity(
                name=name,
                content=description or f"Project: {name}",
                entity_type="project",
                metadata=metadata if metadata else None,
            )

            # JSON output (default)
            if json_out:
                print_json_result(response, succeeded=bool(response.get("id")))
                return

            # Table output
            if response.get("id"):
                success(f"Project created: {response['id']}")
            else:
                error("Failed to create project")
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _create()


@app.command("update")
def update_project(
    project_id: Annotated[str, typer.Argument(help="Project ID or name")],
    default_scope: Annotated[
        str,
        typer.Option(
            "--default-scope",
            help=(
                "Where captures that name no scope land: private (default) or project. "
                "Project shares them with everyone who can read the project."
            ),
        ),
    ],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Change project settings. Requires project owner, maintainer, or org admin."""
    normalized = default_scope.strip().lower()
    if normalized not in DEFAULT_SCOPE_LABELS:
        error("--default-scope must be private or project")
        raise typer.Exit(code=1)

    @run_async
    async def _update() -> None:
        client = get_client()
        try:
            resolved = await resolve_project_reference(client, project_id)
            settings = await client.update_project_settings(
                resolved, default_memory_scope=normalized
            )
        except SibylClientError as e:
            handle_client_error(e)
            return
        if json_out:
            print_json(settings)
            return
        scope = str(settings.get("default_memory_scope") or normalized)
        success(f"Default write scope: {DEFAULT_SCOPE_LABELS.get(scope, scope)}")
        if scope == "project":
            info(
                "Captures here without --scope now reach every project reader. "
                "Writers without contributor access still land private."
            )

    _update()


def _retire_shadowing_pin(pin: str | None) -> None:
    """Remove a worktree's own link that would override the repository link just written."""
    if pin and remove_path_mapping(pin):
        info(f"Removed the worktree's own link on {escape(pin)}, which would have overridden it")


@app.command("link")
def link_project(
    reference: Annotated[
        str | None,
        typer.Argument(
            metavar="[PROJECT]", help="Project ID or name. Omit to match this directory's name"
        ),
    ] = None,
    path: Annotated[
        str | None, typer.Option("--path", "-p", help="Directory path (defaults to cwd)")
    ] = None,
    this_worktree: Annotated[
        bool,
        typer.Option(
            "--this-worktree",
            help="Inside a git worktree, pin only this worktree instead of its repository",
        ),
    ] = False,
) -> None:
    """Link current directory to a project for automatic context.

    Once linked, task commands in this directory will auto-scope to the project.
    Inside a git worktree the link is stored on the main repository, so every
    worktree of it routes the same way.

    Examples:
        sibyl project link                    # Link cwd to the project of the same name
        sibyl project link project_abc123     # Link cwd to specific project
        sibyl project link project_abc --path ~/dev/myproject
    """
    link_target = resolve_link_target(
        path, this_worktree=this_worktree, fields=("project", "context")
    )
    target_path = link_target.path

    @run_async
    async def _link() -> None:
        client = get_client()
        context_name = client.context_name
        try:
            projects = await list_accessible_projects(client)
            if reference:
                project_id = await resolve_project_reference(client, reference)
                matches = matching_project_refs(projects, project_id)
                if not matches:
                    raise ValueError(f"Project not found: {reference}")
            else:
                matches = [
                    item for item in projects if project_matches_path_hint(item, target_path)
                ]
                if len(matches) != 1:
                    found = "More than one project matches" if matches else "No project matches"
                    raise ValueError(f"{found} this directory. Name one")
        except (SibylClientError, ValueError) as exc:
            error(escape(str(exc)))
            notice("List them with: sibyl project list")
            raise typer.Exit(1) from exc

        # Pin the project together with the context it lives on, so this directory
        # always routes to the right server regardless of the active context.
        project_id = str(matches[0]["id"])
        set_path_mapping(target_path, project_id, context=context_name)
        _retire_shadowing_pin(link_target.shadowing_pin)

        success(f"Linked [{NEON_CYAN}]{escape(target_path)}[/{NEON_CYAN}]")
        console.print(
            f"  → [{ELECTRIC_PURPLE}]{escape(str(matches[0].get('name') or project_id))}"
            f"[/{ELECTRIC_PURPLE}] ({project_id})"
        )
        _print_pinned_context(context_name)
        info("Commands in this directory now route to this project and server")

    _link()


@app.command("unlink")
def unlink_project(
    path: Annotated[
        str | None, typer.Option("--path", "-p", help="Directory path (defaults to cwd)")
    ] = None,
) -> None:
    """Remove project link from a directory.

    Examples:
        sibyl project unlink              # Unlink cwd
        sibyl project unlink --path ~/dev/myproject
    """
    target_path = resolve_unlink_target(path, "project")

    if remove_path_mapping(target_path):
        success(f"Unlinked [{NEON_CYAN}]{escape(target_path)}[/{NEON_CYAN}]")
    else:
        info(f"No link found for {escape(target_path)}")


@app.command("links")
def list_links(
    prune: Annotated[
        bool,
        typer.Option(
            "--prune",
            help="Plan a cleanup: move worktree links onto their repository and drop "
            "links to directories that no longer exist",
        ),
    ] = False,
    apply: Annotated[
        bool, typer.Option("--apply", help="With --prune, write the planned cleanup")
    ] = False,
) -> None:
    """List all directory links (project and/or context pins)."""
    if apply and not prune:
        error("--apply only applies a --prune plan")
        raise typer.Exit(1)
    if prune:
        _prune_links(apply=apply)
        return
    project_map = get_path_mappings()
    context_map = get_path_context_mappings()

    if not project_map and not context_map:
        info("No directory links configured")
        info("Use 'sibyl project link' to pin a directory to a project and server")
        return

    # Get current context to highlight it
    _current_project, current_path = get_current_context()

    console.print(f"\n[{ELECTRIC_PURPLE}]Directory Links:[/{ELECTRIC_PURPLE}]\n")

    for mapped_path in sorted(project_map.keys() | context_map.keys()):
        is_current = mapped_path == current_path
        marker = f"[{SUCCESS_GREEN}]* [/{SUCCESS_GREEN}]" if is_current else "  "
        console.print(f"{marker}[{NEON_CYAN}]{escape(mapped_path)}[/{NEON_CYAN}]")
        if project_id := project_map.get(mapped_path):
            console.print(f"    → [{CORAL}]{project_id}[/{CORAL}]")
        if context_name := context_map.get(mapped_path):
            ctx = get_context(context_name)
            server = f" [dim]{escape(ctx.server_url)}[/dim]" if ctx else ""
            console.print(
                f"    → context [{NEON_CYAN}]{escape(context_name)}[/{NEON_CYAN}]{server}"
            )

    if current_path:
        console.print("\n[dim]* = current directory[/dim]")


def _describe_link(project: str | None, context: str | None) -> str:
    parts = [f"project {project}" if project else "", f"context {context}" if context else ""]
    return ", ".join(part for part in parts if part) or "nothing"


def _prune_links(*, apply: bool) -> None:
    actions = plan_link_cleanup()
    changes = [action for action in actions if action.changes]
    for action in actions:
        stored = escape(_describe_link(action.project, action.context))
        kept = escape(_describe_link(action.kept_project, action.kept_context))
        target = escape(str(action.target))
        path = f"[{NEON_CYAN}]{escape(action.path)}[/{NEON_CYAN}]"
        if action.action == "drop_empty":
            console.print(f"  drop  {path}  (empty link)")
        elif action.action == "drop_missing":
            console.print(f"  drop  {path}  (its checkout is gone)")
        elif action.action == "lift":
            console.print(f"  move  {path} → [{NEON_CYAN}]{target}[/{NEON_CYAN}]  ({stored})")
        elif action.action == "drop_redundant":
            console.print(f"  drop  {path}  ({target} already provides {kept})")
        elif action.action == "keep_differs":
            console.print(
                f"  keep  {path}  (pins {stored}, unlike {target} with {kept}; "
                f"remove it with: sibyl project unlink --path {escape(action.path)})"
            )
        elif action.action == "keep_shadowed":
            console.print(
                f"  keep  {path}  (removing it would expose a pin higher up in this worktree)"
            )
        else:
            console.print(f"  keep  {path}  (pins {stored}; other worktrees of {target} disagree)")
    if not changes:
        success("Directory links are already tidy")
        return
    if apply:
        try:
            apply_link_cleanup(actions)
        except LinkCleanupConflictError as exc:
            error(escape(str(exc)))
            raise typer.Exit(1) from exc
        success(f"Applied {len(changes)} link changes")
    else:
        info(f"Dry run: sibyl project links --prune --apply writes these {len(changes)} changes")
