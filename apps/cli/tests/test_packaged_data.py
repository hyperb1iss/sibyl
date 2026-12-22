"""Tests that packaged CLI assets stay in sync with repo-local sources."""

import re
from pathlib import Path

import pytest
import typer
import yaml

from sibyl_cli.main import app

REPO_ROOT = Path(__file__).resolve().parents[3]
STALE_AGENT_COMMAND = re.compile(
    r"(?m)^\s*sibyl (?:"
    r"add|blame|recall|search|"
    r"context(?:\s*(?:#.*)?$| (?:--quick|pack|list|show|create|use|update|delete|clear))|"
    r"memory-(?:audit|inspect|import-status|promote|share|space|review)|"
    r"context[^\n]*(?:--type|--graph-only|--docs-only)|"
    r"remember[^\n]*(?:--type|--category|--language|--title|--skip-conflicts)"
    r")(?:\s|$)"
)


def test_packaged_skill_and_hook_assets_match_repo_sources() -> None:
    """Embedded stub and hook assets should mirror repo-local copies exactly."""
    file_pairs = [
        (
            REPO_ROOT / "skills" / "sibyl" / "SKILL.md",
            REPO_ROOT
            / "apps"
            / "cli"
            / "src"
            / "sibyl_cli"
            / "data"
            / "skills"
            / "sibyl"
            / "SKILL.md",
        ),
        (
            REPO_ROOT / "hooks" / "session-start.py",
            REPO_ROOT
            / "apps"
            / "cli"
            / "src"
            / "sibyl_cli"
            / "data"
            / "hooks"
            / "session-start.py",
        ),
    ]

    mismatches = [
        f"{source.relative_to(REPO_ROOT)} != {packaged.relative_to(REPO_ROOT)}"
        for source, packaged in file_pairs
        if source.read_text() != packaged.read_text()
    ]

    assert mismatches == []


@pytest.mark.parametrize(
    "path",
    [
        *sorted(REPO_ROOT.glob("skills/*/SKILL.md")),
        *sorted(REPO_ROOT.glob("apps/cli/src/sibyl_cli/data/skills/*/SKILL.md")),
    ],
    ids=lambda path: str(path.relative_to(REPO_ROOT)),
)
def test_skill_frontmatter_is_strict_yaml(path: Path) -> None:
    """Agents that parse frontmatter strictly drop the whole skill when it is invalid."""
    before, frontmatter, _ = path.read_text(encoding="utf-8").split("---\n", 2)
    metadata = yaml.safe_load(frontmatter)

    assert before == ""
    assert metadata["name"] == path.parent.name
    assert isinstance(metadata["description"], str)
    assert 0 < len(metadata["description"]) <= 1024


def test_cli_bundle_contains_versioned_skill_packs() -> None:
    """Full skill guidance should live in packaged markdown packs."""
    pack_dir = REPO_ROOT / "apps" / "cli" / "src" / "sibyl_cli" / "data" / "skill-packs"

    assert (pack_dir / "core.md").read_text().startswith("# Sibyl")
    contract = (pack_dir / "contract.md").read_text()
    assert contract.startswith("# Sibyl Agent Contract")
    assert "## Five verbs" in contract
    assert "## Five hard rules" in contract
    assert len(contract.split()) < 1400
    assert "Agent Rules (READ FIRST)" in (pack_dir / "core.md").read_text()
    assert "Sibyl CLI Workflows" in (pack_dir / "workflows.md").read_text()
    assert "Sibyl CLI Examples" in (pack_dir / "examples.md").read_text()
    assert "migration" in (pack_dir / "migration.md").read_text().lower()


def test_skill_packs_only_teach_converged_agent_commands() -> None:
    pack_dir = REPO_ROOT / "apps" / "cli" / "src" / "sibyl_cli" / "data" / "skill-packs"

    stale_examples = {
        path.name: STALE_AGENT_COMMAND.findall(path.read_text())
        for path in pack_dir.glob("*.md")
        if STALE_AGENT_COMMAND.search(path.read_text())
    }

    assert stale_examples == {}


def test_current_docs_only_teach_converged_cli_commands() -> None:
    excluded = {
        Path("docs/cli/add.md"),
        Path("docs/cli/recall.md"),
        Path("docs/cli/search.md"),
    }
    doc_paths = [REPO_ROOT / "README.md", REPO_ROOT / "apps" / "cli" / "README.md"]
    doc_paths.extend(
        path
        for path in (REPO_ROOT / "docs").rglob("*.md")
        if "_archive" not in path.parts
        and "research" not in path.parts
        and ".vitepress" not in path.parts
        and path.relative_to(REPO_ROOT) not in excluded
    )
    stale_examples = []
    for path in doc_paths:
        content = path.read_text()
        stale_examples.extend(
            f"{path.relative_to(REPO_ROOT)}:{content.count(chr(10), 0, match.start()) + 1}: "
            f"{match.group(0).strip()}"
            for match in STALE_AGENT_COMMAND.finditer(content)
        )

    assert stale_examples == []


_AGENT_GUIDANCE = (
    *sorted((REPO_ROOT / "apps/cli/src/sibyl_cli/data/skill-packs").glob("*.md")),
    REPO_ROOT / "skills/sibyl/SKILL.md",
)
_TAUGHT_COMMAND = re.compile(r"sibyl (net|task) ([a-z]+)([^\n`|]*)")
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
_FLAG = re.compile(r"(?<!\S)(--[a-z][a-z-]*|-[a-zA-Z])(?=[\s=]|$)")


def _commands(group: str) -> dict[str, set[str]]:
    """Each command under `sibyl <group>` with its options.

    main.py attaches some commands to their group, so a group module imported
    by itself is missing them. The assembled CLI is what an agent runs.
    """
    root = typer.main.get_command(app)
    return {
        name: {opt for param in command.params for opt in (*param.opts, *param.secondary_opts)}
        for name, command in root.commands[group].commands.items()  # type: ignore[attr-defined]
    }


def test_agent_guidance_only_teaches_net_and_handoff_commands_that_exist() -> None:
    """An agent runs what the packs print, so a flag that is not there is a failed command."""
    surfaces = {group: _commands(group) for group in ("net", "task")}
    unknown = []
    for path in _AGENT_GUIDANCE:
        for group, name, rest in _TAUGHT_COMMAND.findall(path.read_text()):
            if group == "task" and name not in {"assign", "unassign"}:
                continue
            options = surfaces[group].get(name)
            if options is None:
                unknown.append(f"{path.name}: sibyl {group} {name}")
                continue
            arguments = _QUOTED.sub("", rest.split(" #")[0])
            unknown.extend(
                f"{path.name}: sibyl {group} {name} {flag}"
                for flag in _FLAG.findall(arguments)
                if flag not in options
            )

    assert unknown == []


def test_core_pack_teaches_every_net_command() -> None:
    core = (REPO_ROOT / "apps/cli/src/sibyl_cli/data/skill-packs/core.md").read_text()

    untaught = [name for name in _commands("net") if f"sibyl net {name}" not in core]

    assert untaught == []


def test_contract_card_points_agents_at_their_inbox() -> None:
    contract = (REPO_ROOT / "apps/cli/src/sibyl_cli/data/skill-packs/contract.md").read_text()

    assert "sibyl net read @me" in contract
    assert "sibyl task assign" in contract
