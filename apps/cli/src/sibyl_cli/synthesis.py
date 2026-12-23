"""Source-grounded synthesis CLI commands."""

from __future__ import annotations

from typing import Any, cast

import typer

from sibyl_cli import command_support
from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import error, handle_client_error, print_json_result, run_async
from sibyl_cli.config_store import resolve_effective_context, resolve_project_from_cwd
from sibyl_cli.memory_views import (
    print_synthesis_draft,
    print_synthesis_plan,
    print_synthesis_saved,
)
from sibyl_cli.project_scope import resolve_recall_project

app = typer.Typer(help="Build documents from stored sources")

_SOURCE_KINDS = ("decision", "task", "artifact")


def _parse_section_specs(value: str | None) -> list[dict[str, object]]:
    sections: list[dict[str, object]] = []
    for spec in (value or "").split("|"):
        title, _, rest = spec.strip().partition("::")
        if not title:
            continue
        prompt, _, required_source_ids = rest.partition("::")
        section: dict[str, object] = {"title": title.strip()}
        if prompt.strip():
            section["prompt"] = prompt.strip()
        if required_source_ids.strip():
            section["required_source_ids"] = command_support.parse_csv_ids(required_source_ids)
        sections.append(section)
    return sections


def _sources(value: str | None) -> dict[str, list[str]]:
    """The request lists sources by kind, which an ID already says."""
    ids = command_support.parse_csv_ids(value)
    kinds = {
        kind: [i for i in ids if i.startswith((f"{kind}_", f"{kind}:"))] for kind in _SOURCE_KINDS
    }
    named = {f"{kind}_ids": found for kind, found in kinds.items()}
    known = {source_id for found in kinds.values() for source_id in found}
    return {**named, "entity_ids": [i for i in ids if i not in known]}


@app.command("draft")
def draft_document(
    goal: str = typer.Argument(..., help="What the document should cover"),
    output_type: str = typer.Option("documentation", "--type", help="Kind of document"),
    audience: str | None = typer.Option(None, "--audience", help="Intended audience"),
    seed_query: str | None = typer.Option(None, "--seed", help="Search for this, not the goal"),
    sources: str | None = typer.Option(
        None, "--from", help="Comma-separated IDs of memories or tasks to start from"
    ),
    project: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    all_projects: bool = typer.Option(
        False, "--all", "-a", help="Search every project, not just the linked one"
    ),
    sections: str | None = typer.Option(
        None,
        "--section",
        help="Pipe-separated Title::Prompt::source-id specs",
    ),
    max_sections: int = typer.Option(6, "--max-sections", min=1, max=12, help="Most sections"),
    neighborhoods: bool = typer.Option(
        True, "--neighborhoods/--no-neighborhoods", help="Also use what the sources link to"
    ),
    outline: bool = typer.Option(
        False, "--outline", help="Only list the sections and the sources of each"
    ),
    strict: bool = typer.Option(
        False, "--strict", help="Exit 1 when a section has no source or a doubtful one"
    ),
    save: bool = typer.Option(False, "--save", help="Save the draft as a memory"),
    memory_scope: str = typer.Option("private", "--scope", help="With --save, who can read it"),
    scope_key: str | None = typer.Option(None, "--scope-key", help="With --save, the scope's key"),
    tags: str | None = typer.Option(None, "--tags", help="With --save, comma-separated tags"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Print JSON"),
) -> None:
    """Write a document from stored memories, with a source for each part."""
    if outline and (save or strict):
        error("--outline only lists the sections: leave out --save and --strict")
        raise typer.Exit(1)
    options: dict[str, Any] = {
        "goal": goal,
        "output_type": output_type,
        "audience": audience,
        "seed_query": seed_query,
        "project": resolve_recall_project(
            project,
            all_projects,
            resolve_linked=resolve_project_from_cwd,
            resolve_context=resolve_effective_context,
        ),
        **_sources(sources),
        "required_sections": _parse_section_specs(sections),
        "max_sections": max_sections,
        "include_neighborhoods": neighborhoods,
    }

    @run_async
    async def run_draft() -> None:
        try:
            async with get_client() as client:
                if outline:
                    data = await client.synthesis_plan(**options)
                elif save:
                    data = await client.synthesis_draft(
                        **options,
                        remember=True,
                        memory_scope=memory_scope,
                        scope_key=scope_key,
                        tags=command_support.parse_csv_ids(tags),
                    )
                else:
                    data = await client.synthesis_draft(**options)
        except SibylClientError as e:
            handle_client_error(e)
            return
        artifact = cast("dict[str, object]", data.get("artifact") or {})
        verification = cast("dict[str, object]", data.get("verification") or {})
        verified = not strict or verification.get("status") == "pass"
        saved = not save or bool(artifact.get("remembered_memory_id"))
        if json_output:
            print_json_result(data, succeeded=saved and verified)
        elif outline:
            print_synthesis_plan(cast("dict[str, object]", data))
        else:
            print_synthesis_draft(cast("dict[str, object]", data))
            if save:
                print_synthesis_saved(cast("dict[str, object]", data))
            if not (saved and verified):
                raise typer.Exit(1)

    run_draft()
