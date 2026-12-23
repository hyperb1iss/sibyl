"""`sibyl context` prints short previews unless asked for the whole pack."""

import json
from collections.abc import Iterator
from dataclasses import asdict
from functools import partial
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from typer.testing import CliRunner

from sibyl_cli.client import SibylClient
from sibyl_cli.main import app
from sibyl_core.models.context import (
    ContextFacet,
    ContextIntent,
    ContextItem,
    ContextItemQualityMetadata,
    ContextPack,
    ContextSection,
)
from sibyl_core.tools.context_rendering import render_context_pack


def _sample() -> dict[str, Any]:
    pack = ContextPack(
        goal="rotate the signing key",
        query="rotate the signing key",
        intent=ContextIntent.BUILD,
        domain=None,
        project="project_keys",
        sections=[
            ContextSection(
                ContextFacet.ACTIVE_WORK,
                "Active work",
                [
                    ContextItem(
                        id="task_7ac18034",
                        type="task",
                        name="Rotate keys",
                        content="Verify the staging issuer.",
                        score=0.0,
                        facet=ContextFacet.ACTIVE_WORK,
                        reason="direct lookup",
                        metadata={"active_lookup": True, "status": "doing"},
                    )
                ],
            ),
            ContextSection(
                ContextFacet.DECISIONS,
                "Decisions",
                [
                    ContextItem(
                        id="decision_1ecbb173",
                        type="decision",
                        name="Overlap",
                        content="Keep both keys for 24h.",
                        score=0.037,
                        facet=ContextFacet.DECISIONS,
                        reason="matched",
                        source="raw_memory:1ecbb173-88ce-43c6-96cb-ac2ec7d66e10",
                        quality=ContextItemQualityMetadata(source="docs/keys.md", origin="graph"),
                        source_revision=3,
                    ),
                    ContextItem(
                        id="decision_36cb2091",
                        type="decision",
                        name="Key bindings",
                        content="Use vim shortcuts.",
                        score=0.001,
                        facet=ContextFacet.DECISIONS,
                        reason="weak match",
                    ),
                ],
            ),
            ContextSection(
                ContextFacet.PROCEDURES,
                "Procedures",
                [
                    ContextItem(
                        id="procedure_18bb4504",
                        type="procedure",
                        name="Retire the old key",
                        content="If all tokens expired:\n    Remove the old key.",
                        score=0.033,
                        facet=ContextFacet.PROCEDURES,
                        reason="matched",
                    )
                ],
            ),
        ],
        total_items=4,
    )
    rendered = render_context_pack(pack, token_budget=200)
    return {
        **asdict(pack),
        "markdown": rendered.markdown,
        "render_receipt": asdict(rendered.receipt),
    }


@pytest.fixture
def request_pack() -> Iterator[AsyncMock]:
    with patch("sibyl_cli.recall.get_client") as get_client:
        client = Mock(spec_set=["_request", "context_pack"])
        client._request = AsyncMock(return_value=_sample())
        client.context_pack = partial(SibylClient.context_pack, client)
        get_client.return_value.__aenter__.return_value = client
        yield client._request


def test_compact_sample_size_and_recall(request_pack: AsyncMock) -> None:
    args = ["rotate the signing key", "-p", "project_keys", "--budget", "200"]
    runner = CliRunner()
    result = runner.invoke(app, ["context", *args])
    assert result.exit_code == 0, result.output
    request_pack.assert_awaited_once()
    # `search` is the name agents guess, `--compact` what installed skills pass.
    for spelling in (["search", *args], ["context", *args, "--compact"]):
        same = runner.invoke(app, spelling)
        assert same.exit_code == 0, same.output
        assert same.stdout == result.stdout
    first, *others = request_pack.await_args_list
    assert others == [first, first]
    call = request_pack.await_args
    assert call.args == ("POST", "/context/pack")
    assert call.kwargs["_replay_pending"] is False
    payload = call.kwargs["json"]
    # The previews drop matches the server returned, which nobody then saw.
    assert payload["record_exposure"] is False
    assert payload["include_related"] is False
    assert payload["project"] == "project_keys"
    assert payload["markdown_token_budget"] == 200

    expected = {
        "task_7ac18034": "Verify the staging issuer.",
        "decision_1ecbb173": "Keep both keys for 24h.",
        "procedure_18bb4504": "If all tokens expired:\n    Remove the old key.",
    }
    markdown = request_pack.return_value["markdown"] + "\n"
    for mode, output in (("markdown", markdown), ("compact", result.stdout)):
        hits = sum(key in output and fact in output for key, fact in expected.items())
        print(
            f"{mode}: {len(output)} chars, {(len(output) + 3) // 4} est tokens, "
            f"recall {hits}/{len(expected)}\n{output}"
        )
        assert hits == len(expected)
    assert len(result.stdout) < len(markdown)
    assert "decision_36cb2091" in markdown
    assert "decision_36cb2091" not in result.stdout
    assert "raw_memory:1ecbb173-88ce-43c6-96cb-ac2ec7d66e10" in result.stdout
    assert "docs/keys.md" in result.stdout
    assert "rev=3" in result.stdout
    assert "doing" in result.stdout
    assert "project_keys" in result.stdout


@pytest.mark.parametrize("include_active_work", [False, True])
def test_compact_keeps_negative_match_without_positive_scores(
    request_pack: AsyncMock, include_active_work: bool
) -> None:
    pack = request_pack.return_value
    active, decisions, _ = pack["sections"]
    decision = decisions["items"][0]
    decision["score"] = -1.0
    decisions["items"] = [decision]
    pack["sections"] = [active, decisions] if include_active_work else [decisions]

    result = CliRunner().invoke(app, ["search", "keys", "-p", "project_keys"])
    assert result.exit_code == 0, result.output
    assert decision["id"] in result.stdout
    assert decision["content"] in result.stdout


def test_json_keeps_the_complete_pack(request_pack: AsyncMock) -> None:
    result = CliRunner().invoke(app, ["context", "keys", "--all", "--json", "--audit"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == request_pack.return_value
    request_pack.assert_awaited_once()
    payload = request_pack.await_args.kwargs["json"]
    assert payload.get("project") is None
    assert payload["audit"] is True
    assert payload["include_related"] is True
    assert "markdown_token_budget" not in payload
    assert payload["record_exposure"] is True
    assert request_pack.await_args.kwargs["_replay_pending"] is False


def test_compact_procedure_preserves_indentation_without_controls(request_pack: AsyncMock) -> None:
    item = request_pack.return_value["sections"][2]["items"][0]
    item["content"] = "When ready:\n    Check\x1b[2J\x07"
    result = CliRunner().invoke(app, ["search", "keys", "-p", "project_keys"])
    assert result.exit_code == 0, result.output
    assert "When ready:\n    Check[2J" in result.stdout


def test_a_passage_preview_starts_after_its_title(request_pack: AsyncMock) -> None:
    item = _sample()["sections"][1]["items"][0]
    title = "Signing keys " * 7 + "· passage 2/3"
    item |= {"type": "passage", "name": title, "content": f"{title}\n\nKeep both for a day."}
    pack = _sample()
    pack["sections"] = [{"title": "Notes", "facet": "decisions", "items": [item]}]
    request_pack.return_value = pack

    result = CliRunner().invoke(app, ["context", "rotate", "--project", "project_keys"])

    assert result.exit_code == 0, result.output
    assert result.stdout.rstrip().endswith("| Keep both for a day.")


def test_budget_never_splits_provenance_or_procedures(request_pack: AsyncMock) -> None:
    pack = request_pack.return_value
    pack["sections"][0]["items"][0]["content"] = "issuer " * 500
    pack["sections"][1]["items"][0]["source"] = "raw_memory:" + "a" * 400
    pack["sections"][2]["items"][0]["content"] = "Run only after verification.\n" * 100
    result = CliRunner().invoke(app, ["search", "keys", "-p", "project_keys", "--budget", "100"])
    assert result.exit_code == 0, result.output
    assert len(result.stdout) <= 400
    assert "task_7ac18034" in result.stdout
    assert "issuer..." in result.stdout
    assert "raw_memory:" not in result.stdout
    assert "decision_1ecbb173" not in result.stdout
    assert "Run only" not in result.stdout
    assert "--budget" in result.stdout


def test_explicit_id_and_cross_project_sources_survive(request_pack: AsyncMock) -> None:
    pack = request_pack.return_value
    pack.update(project=None, scope="all_projects", goal="decision_36cb2091")
    item = pack["sections"][1]["items"][1]
    item["quality"].update(project_id="project_editors", url="https://example.org/vim")
    item["metadata"].update(memory_scope="team", source_revision=99)
    item["related"] = [{"relationship": "DERIVED_FROM", "id": "episode_aa1222aa"}]
    result = CliRunner().invoke(app, ["search", pack["goal"], "--all", "--related"])
    assert result.exit_code == 0, result.output
    assert "all accessible projects" in result.stdout
    assert item["id"] in result.stdout
    assert "project_editors" in result.stdout
    assert "scope=team" in result.stdout
    assert "rev=99" not in result.stdout
    assert "https://example.org/vim" in result.stdout
    assert "DERIVED_FROM=episode_aa1222aa" in result.stdout
    payload = request_pack.await_args.kwargs["json"]
    assert payload["include_related"] is True
    assert payload["related_limit"] == 3
    assert payload["markdown_token_budget"] == 800


def test_search_refuses_unlinked_read(request_pack: AsyncMock) -> None:
    with (
        patch("sibyl_cli.recall.resolve_project_from_cwd", return_value=None),
        patch("sibyl_cli.recall.resolve_effective_context", return_value=None),
        patch("sibyl_cli.project_scope.get_default_project", return_value=None),
    ):
        result = CliRunner().invoke(app, ["search", "keys"])
    assert result.exit_code == 1
    assert "sibyl project list" in result.output
    request_pack.assert_not_called()
