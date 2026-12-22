"""An import takes back out what Sibyl's own rendering proves it said, and nothing else.

The packs here come from the renderers the CLI prints, so a change to either
form that the recognizer does not follow fails these tests.
"""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from typing import Any

import pytest

from sibyl_cli.recall import _compact_context
from sibyl_cli.recalled_text import split_recalled
from sibyl_core.models.context import (
    ContextFacet,
    ContextIntent,
    ContextItem,
    ContextItemQualityMetadata,
    ContextPack,
    ContextRelatedItem,
    ContextSection,
)
from sibyl_core.models.outcome import OUTCOME_METADATA_KEY, OUTCOME_PROJECTION_VERSION
from sibyl_core.tools.context_rendering import context_pack_to_markdown

OUTCOME = {
    "category": "operational_experience",
    "operational_schema_version": OUTCOME_PROJECTION_VERSION,
    OUTCOME_METADATA_KEY: {
        "version": 1,
        "basis": "source_report",
        "scope": "trajectory",
        "present": True,
        "value": "passed",
    },
}


def _item(
    item_id: str, kind: str, facet: ContextFacet, name: str, content: str, **extra: Any
) -> ContextItem:
    return ContextItem(
        id=item_id,
        type=kind,
        name=name,
        content=content,
        score=1.0,
        facet=facet,
        reason="match",
        quality=ContextItemQualityMetadata(
            origin="graph",
            source="agent-memory:0cb24634d2aa:claude-code:324ecdfd7bf2ff24:unlinked",
            updated_at="2026-12-04T10:00:00Z",
        ),
        **extra,
    )


DECISION = _item(
    "decision_663a6ca003a1",
    "decision",
    ContextFacet.DECISIONS,
    "Money moves through the ledger",
    "Balances are never edited by hand.\n\n- Every move posts two rows.",
    related=[
        ContextRelatedItem(
            id="task_3949143952fe",
            type="task",
            name="Ledger",
            relationship="RELATED_TO",
            direction="outgoing",
        )
    ],
)
IMPORTED = _item(
    "raw_memory:6bf5ae34-f5ae-4fad-894b-94829ed6dda2",
    "raw_memory",
    ContextFacet.RECENT_MEMORY,
    "Deploy notes (staging)",
    "Staging deploys on merge. " * 80,
    metadata=OUTCOME,
)
TASK = _item(
    "f1bf234c-ad39-4900-ac7f-cfa268f44c92",
    "task",
    ContextFacet.ACTIVE_WORK,
    "Cap the draft size",
    "Drafts over 40,000 characters fail review.",
    metadata={"status": "doing"},
)
UNTITLED_TASK = _item(
    "task_0123456789ab",
    "task",
    ContextFacet.ACTIVE_WORK,
    "Title only",
    "",
    metadata={"status": "blocked"},
)
PROCEDURE = _item(
    "procedure_ce9c8e3708b1",
    "procedure",
    ContextFacet.PROCEDURES,
    "Rotate the keys",
    "## Steps\n\n1. Stop the worker.\n\n```bash\nrotate --now\n```\n\n- Memory: not a detail",
)


def _pack(*items: ContextItem) -> ContextPack:
    sections: dict[ContextFacet, list[ContextItem]] = {}
    for item in items:
        sections.setdefault(item.facet, []).append(item)
    return ContextPack(
        goal="ship the ledger",
        intent=ContextIntent.BUILD,
        query="ship the ledger",
        domain=None,
        project="project_1138ef699fee",
        sections=[
            ContextSection(facet=facet, title=facet.value.replace("_", " ").title(), items=found)
            for facet, found in sections.items()
        ],
        total_items=len(items),
    )


def _markdown(*items: ContextItem, budget: int | None = 4_000) -> str:
    return context_pack_to_markdown(_pack(*items), token_budget=budget)


def _entry(item: ContextItem) -> str:
    """One entry as the pack prints it, without the pack around it."""
    lines = _markdown(item).split("\n")
    start = next(index for index, line in enumerate(lines) if line.startswith("- **"))
    return "\n".join(lines[start : lines.index("", start) if item is not PROCEDURE else -2])


def _compact(*items: ContextItem) -> str:
    return _compact_context(json.loads(json.dumps(asdict(_pack(*items)))), 4_000)


OWN = (
    "# Fixed the draft limit\n\n"
    "The user asked why Sibyl drafts fail. I ran `sibyl context` first.\n\n"
    "## What I did\n\n"
    "- Raised the limit in `limits.py`.\n"
    "- **Verified** (tests) `uv run pytest` passed.\n\n\n"
    "Next: watch the nightly run."
)


@pytest.mark.parametrize("budget", [4_000, None, 100])
def test_a_whole_pack_leaves_nothing(budget: int | None) -> None:
    items = (DECISION, IMPORTED, TASK, UNTITLED_TASK, PROCEDURE)
    own, recalled = split_recalled(_markdown(*items, budget=budget))
    assert own == ""
    assert recalled == (1 if budget == 100 else len(items))


def test_a_pack_that_left_a_procedure_out_leaves_nothing() -> None:
    long = replace(PROCEDURE, content="1. Stop the worker.\n" * 40)
    printed = _markdown(DECISION, long, budget=None)
    assert "Procedures omitted" in printed
    assert split_recalled(printed) == ("", 1)


@pytest.mark.parametrize("item", [DECISION, IMPORTED, TASK, PROCEDURE], ids=lambda item: item.type)
def test_one_quoted_entry_is_taken_out_of_the_agents_account(item: ContextItem) -> None:
    before, after = OWN.split("\n\n## What I did\n\n")
    text = f"{before}\n\n## Prior decisions\n\n{_entry(item)}\n\n## What I did\n\n{after}"
    assert split_recalled(text) == (OWN, 1)


def test_compact_entries_are_taken_out_line_by_line() -> None:
    printed = _compact(DECISION, IMPORTED, TASK)
    entries = [line for line in printed.split("\n") if " as_of=" in line]
    assert len(entries) == 3
    quoted = "\n".join(f"- {line}" for line in entries)
    assert split_recalled(f"{OWN}\n\n{quoted}\n") == (OWN, 3)


def test_the_agents_own_note_under_an_entry_stays() -> None:
    text = f"{_entry(DECISION)}\n  - Note: this turned out to be wrong for refunds.\nI fixed it."
    own, recalled = split_recalled(text)
    assert own.split("\n") == ["- Note: this turned out to be wrong for refunds.", "I fixed it."]
    assert recalled == 1


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(OWN, id="an account that mentions sibyl"),
        pytest.param(
            "Sibyl decision `decision_663a6ca003a1` says balances are never edited by hand, so I "
            "posted two rows instead. Closed task f1bf234c-ad39-4900-ac7f-cfa268f44c92.",
            id="a paraphrase that cites its source",
        ),
        pytest.param(
            "## Tasks I closed\n\n"
            "- **Cap the draft size** (task · done) `f1bf234c-ad39-4900-ac7f-cfa268f44c92`\n"
            "- **Money moves through the ledger** (decision) `decision_663a6ca003a1`\n"
            "  - I reversed this one after the refund bug.",
            id="a list of pointers",
        ),
        pytest.param(
            "Worked on Sibyl's renderer. An entry looks like:\n\n"
            "- **Title** (type) `id` _updated=DATE_\n  - Memory: the text",
            id="the format described with placeholders",
        ),
        pytest.param(
            "- **Heap growth** (memory) `worker-3`\n  - Memory: 2 GiB after an hour",
            id="a memory reading that is not sibyl's",
        ),
        pytest.param(
            "Changed the header `# Sibyl Context Pack: goal` to carry the scope.\n"
            "# Sibyl Context Pack: notes\nIntent: explain the header\n",
            id="notes titled like a pack",
        ),
        pytest.param(
            "decision_663a6ca003a1 decision as_of=2026-12-04 was the last word on refunds.",
            id="a compact reference in a sentence",
        ),
        pytest.param("| id | kind |\n| --- | --- |\n| task_0123456789ab | task |", id="a table"),
    ],
)
def test_the_agents_own_words_come_back_untouched(text: str) -> None:
    assert split_recalled(text) == (text, 0)


def test_a_procedure_cut_off_before_its_end_is_left_alone() -> None:
    # Without the closing fence, nothing says where the recalled text stops.
    text = _entry(PROCEDURE).rsplit("\n", 1)[0] + "\n\nThen I rotated them myself."
    assert split_recalled(text) == (text, 0)
