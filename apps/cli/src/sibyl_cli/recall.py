"""Root commands for context recall."""

from __future__ import annotations

import sys
from textwrap import shorten
from typing import Annotated, Any

import typer

from sibyl_cli import capture_support, memory_views
from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import console, error, handle_client_error, print_json, run_async
from sibyl_cli.config_store import resolve_effective_context, resolve_project_from_cwd
from sibyl_cli.net import _one_line, _strip_controls
from sibyl_cli.project_scope import resolve_recall_project
from sibyl_core.models.context import ContextIntent
from sibyl_core.models.outcome import outcome_context

COMPACT_TOKEN_BUDGET = 800
CHARS_PER_TOKEN = 4
CONTEXT_INTENT_VALUES = [intent.value for intent in ContextIntent]
ADVERTISED_CONTEXT_INTENT_VALUES = ("build", "plan", "review", "debug", "general")
CONTEXT_INTENT_HELP = f"Agent intent: {', '.join(ADVERTISED_CONTEXT_INTENT_VALUES)}"


def normalize_context_intent(value: str) -> str:
    """Normalize a context intent for Typer option callbacks."""
    normalized = value.strip().lower()
    if normalized in CONTEXT_INTENT_VALUES:
        return normalized
    choices = ", ".join(CONTEXT_INTENT_VALUES)
    raise typer.BadParameter(f"{value!r} is not one of: {choices}")


def _compact_reference(item: dict[str, Any], project: str | None) -> str:
    """Keep identifiers and provenance indivisible, even on a tight budget."""
    metadata = item.get("metadata") or {}
    quality = item.get("quality") or {}
    parts = [item["id"], item["type"]]
    if status := metadata.get("status"):
        parts.append(status)
    sources = (
        item.get("source"),
        quality.get("source"),
        metadata.get("source_id"),
        metadata.get("raw_memory_id"),
    )
    for source in sources:
        if source and source != item["id"] and f"src={source}" not in parts:
            parts.append(f"src={source}")
    if revision := item.get("source_revision"):
        parts.append(f"rev={revision}")
    if (origin := quality.get("origin")) and origin != "graph":
        parts.append(origin)
    if url := quality.get("url"):
        parts.append(url)
    if valid := quality.get("valid_at"):
        parts.append(f"valid={valid}")
    if updated := quality.get("updated_at") or quality.get("created_at"):
        parts.append(f"as_of={updated}")
    item_project = quality.get("project_id") or metadata.get("project_id")
    if item_project and item_project != project:
        parts.append(f"project={item_project}")
    if scope := metadata.get("memory_scope"):
        parts.append(f"scope={scope}")
    if expires := metadata.get("expires_at"):
        parts.append(f"expires={expires}")
    for related in item.get("related", []):
        parts.append(f"{related['relationship']}={related['id']}")
    if outcome := outcome_context(metadata):
        parts.append(outcome)
    return " ".join(_one_line(part) for part in parts)


def _compact_context(pack: dict[str, Any], budget: int) -> str:
    """Budget the actual stdout, including the scope, separators and final newline."""
    project = pack.get("project")
    header = f"project={_one_line(project)}\n" if project else "Scope: all accessible projects\n"
    items = [item for section in pack["sections"] for item in section["items"]]
    # A relative cutoff only makes sense for a positive peak. Reranker scores can be negative.
    best_score = max((item["score"] for item in items), default=0)
    selected = [
        item
        for item in items
        if best_score <= 0
        or item["score"] >= best_score / 4
        or item.get("facet") in {"active_work", "constraints"}
        or item["id"] in pack["goal"].split()
    ]
    notice = "Raise --budget for omitted items.\n"
    remaining = budget * CHARS_PER_TOKEN - len(header) - len(notice)
    if remaining < 0:
        return notice
    lines = [header]
    if not items:
        return header + "No matching memories.\n"
    omitted = False
    for index, item in enumerate(selected):
        reference = _compact_reference(item, project)
        name = shorten(_one_line(item["name"]), width=100, placeholder="...")
        line = f"{reference} | {name}"
        content = item["content"]
        if item["type"] == "procedure" and content.strip():
            # Preserve conditions and indentation together or omit the entire procedure.
            line += f"\n{_strip_controls(content)}"
        elif content.strip() and content.strip() != name:
            share = remaining // (len(selected) - index)
            width = min(240, max(60, share - len(line) - 4), remaining - len(line) - 4)
            if width >= 4:
                line += " | " + shorten(_one_line(content), width=width, placeholder="...")
        if len(line) + 1 > remaining:
            omitted = True
            continue
        lines.append(line + "\n")
        remaining -= len(line) + 1
    if omitted:
        lines.append(notice)
    return "".join(lines)


def brief_context(
    goal: str = typer.Argument(..., help="Subagent goal or task"),
    intent: str = typer.Option(
        "build",
        "--intent",
        "-i",
        callback=normalize_context_intent,
        help=CONTEXT_INTENT_HELP,
    ),
    project: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    all_projects: bool = typer.Option(False, "--all", "-a", help="Use all accessible projects"),
    budget: int = typer.Option(
        1500,
        "--budget",
        min=100,
        max=32_000,
        help="Token budget for the rendered brief",
    ),
) -> None:
    """One-shot lean context brief for injecting into a subagent prompt.

    Prints wake-layer markdown only: no skill ceremony, no related-graph
    expansion, no JSON envelope. Pipe or paste straight into a worker
    agent's prompt.
    """
    effective_project = resolve_recall_project(
        project,
        all_projects,
        resolve_linked=resolve_project_from_cwd,
        resolve_context=resolve_effective_context,
    )

    @run_async
    async def run_brief() -> None:
        try:
            async with get_client() as client:
                pack = await client.context_pack(
                    goal=goal,
                    intent=intent,
                    layer="wake",
                    project=effective_project,
                    limit=8,
                    include_related=False,
                    related_limit=0,
                    markdown_token_budget=budget,
                )
            sys.stdout.write((pack.get("markdown") or "") + "\n")
        except SibylClientError as e:
            handle_client_error(e)

    run_brief()


def recall_context(
    goal: str = typer.Argument(..., help="Agent goal or user task"),
    intent: str = typer.Option(
        "build",
        "--intent",
        "-i",
        callback=normalize_context_intent,
        help=CONTEXT_INTENT_HELP,
    ),
    layer: str = typer.Option(
        "recall",
        "--layer",
        help="Context depth: wake, recall, deep_search",
    ),
    domain: str | None = typer.Option(None, "--domain", "-d", help="Domain/category"),
    project: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    agent: str | None = typer.Option(None, "--agent", help="Agent diary identity to include"),
    all_projects: bool = typer.Option(False, "--all", "-a", help="Use all accessible projects"),
    limit: int = typer.Option(12, "--limit", "-l", min=1, max=50, help="Maximum context items"),
    related: bool | None = typer.Option(
        None,
        "--related/--no-related",
        help="Include one-hop context (off by default for compact reads)",
    ),
    compact: bool = typer.Option(
        False,
        "--compact",
        help="Read short agent previews with exact IDs and sources (about 800 tokens)",
    ),
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Output full JSON, no preview cap"
    ),
    audit: bool = typer.Option(
        False,
        "--audit",
        help="Include full retrieval metadata per item (for auditing noisy packs)",
    ),
    budget: int | None = typer.Option(
        None,
        "--budget",
        min=100,
        max=32_000,
        help="Size rendered text to roughly this many tokens (4 characters per token)",
    ),
    raw: bool = typer.Option(False, "--raw", help="Recall verbatim raw memories"),
    diary: bool = typer.Option(False, "--diary", help="Recall a private agent diary"),
    memory_scope: str = typer.Option(
        "private",
        "--scope",
        callback=capture_support.normalize_memory_scope,
        help=capture_support.MEMORY_SCOPE_HELP,
    ),
    scope_key: str | None = typer.Option(None, "--scope-key", help="Project/team/shared scope key"),
    participant: Annotated[
        list[str] | None,
        typer.Option("--participant", help="Filter raw imports by participant"),
    ] = None,
    label: Annotated[
        list[str] | None,
        typer.Option("--label", help="Filter raw imports by adapter label"),
    ] = None,
    thread_id: str | None = typer.Option(None, "--thread", help="Filter raw imports by thread"),
    occurred_after: str | None = typer.Option(
        None,
        "--occurred-after",
        help="Filter raw imports after an ISO timestamp",
    ),
    occurred_before: str | None = typer.Option(
        None,
        "--occurred-before",
        help="Filter raw imports before an ISO timestamp",
    ),
    as_of: str | None = typer.Option(
        None,
        "--as-of",
        help="Filter raw memory by validity timestamp",
    ),
) -> None:
    """Recall a compact working context pack for an agent."""
    if compact and (raw or diary):
        raise typer.BadParameter(
            'Compact output excludes raw and diary reads. Use sibyl context "<goal>" --raw '
            'or sibyl context "<goal>" --diary --agent <id>.'
        )
    effective_project = resolve_recall_project(
        project,
        all_projects,
        resolve_linked=resolve_project_from_cwd,
        resolve_context=resolve_effective_context,
    )

    @run_async
    async def run_recall() -> None:
        try:
            async with get_client() as client:
                if diary and not agent:
                    error("Provide --agent when using --diary.")
                    raise typer.Exit(code=1)
                if raw or diary:
                    recall_kwargs: dict[str, Any] = {}
                    if participant:
                        recall_kwargs["participants"] = participant
                    if label:
                        recall_kwargs["labels"] = label
                    if thread_id:
                        recall_kwargs["thread_id"] = thread_id
                    if occurred_after:
                        recall_kwargs["occurred_after"] = occurred_after
                    if occurred_before:
                        recall_kwargs["occurred_before"] = occurred_before
                    if as_of:
                        recall_kwargs["as_of"] = as_of
                    data = await client.recall_raw_memory(
                        query=goal,
                        memory_scope=memory_scope,
                        scope_key=scope_key,
                        diary=diary,
                        agent_id=agent if diary else None,
                        project_id=effective_project if diary else None,
                        limit=limit,
                        **recall_kwargs,
                    )
                    if json_output:
                        print_json(data)
                        return
                    memories = data.get("memories", [])
                    memory_views.print_raw_memory_results(
                        memories if isinstance(memories, list) else []
                    )
                    return

                include_related = related if related is not None else not compact
                options: dict[str, Any] = {
                    "goal": goal,
                    "intent": intent,
                    "layer": layer,
                    "domain": domain,
                    "project": effective_project,
                    "agent_id": agent,
                    "limit": limit,
                    "include_related": include_related,
                    "related_limit": 0 if compact and not include_related else 3,
                    "audit": audit,
                    "markdown_token_budget": budget,
                }
                if compact:
                    # context_pack() records exposure and replays buffered writes by default.
                    options["record_exposure"] = False
                    options["markdown_token_budget"] = budget or COMPACT_TOKEN_BUDGET
                    pack = await client._request(
                        "POST", "/context/pack", json=options, _replay_pending=False
                    )
                else:
                    pack = await client.context_pack(**options)

            if json_output:
                print_json(pack)
                return
            if compact:
                sys.stdout.write(_compact_context(pack, budget or COMPACT_TOKEN_BUDGET))
                return
            console.print(pack.get("markdown") or "", markup=False, soft_wrap=True)
        except SibylClientError as e:
            handle_client_error(e)

    run_recall()
