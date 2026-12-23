"""Tests that packaged CLI assets stay in sync with repo-local sources."""

import ast
import re
import shlex
from pathlib import Path

import pytest
import typer
import yaml
from typer._click import exceptions as click_errors

from sibyl_cli.main import app
from sibyl_cli.root_group import MOVED
from sibyl_cli.skill import SKILL_PACKS
from sibyl_core.integration import AGENT_PROMPT_SNIPPET, agent_setup_markdown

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


def test_every_pack_ships_and_the_contract_stays_small() -> None:
    """A host can load the contract into every session, so its size is a cost on all of them."""
    pack_dir = REPO_ROOT / "apps" / "cli" / "src" / "sibyl_cli" / "data" / "skill-packs"

    assert {path.name for path in pack_dir.iterdir()} == {
        pack.filename for pack in SKILL_PACKS.values()
    }
    assert len((pack_dir / "contract.md").read_text().split()) < 700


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
_ROOT = typer.main.get_command(app)
_CODE_SPAN = re.compile(r"`(sibyl [^`]+)`")
_FLAG = re.compile(r"^(--[a-z][a-z-]*|-[a-zA-Z])(?==|$)")


def _taught_commands(text: str) -> list[str]:
    """Every command in the text: inline code, and lines of a code block."""
    found, in_block = [], False
    for line in text.replace("\\\n", " ").splitlines():
        if line.lstrip().startswith("```"):
            in_block = not in_block
        elif in_block and found and found[-1].count('"') % 2:
            # The quoted text goes on for another line.
            found[-1] += f" {line.strip()}"
        elif in_block:
            found.extend(re.findall(r"^\s*(sibyl .+)$", line))
        else:
            found.extend(_CODE_SPAN.findall(line.replace("\\|", "|")))
    return found


def _problem(taught: str) -> str | None:
    """What an agent that runs this exact text would hit first, if anything."""
    words = shlex.split(re.split(r"\s(?:#|\||[<>]\s)", taught.replace("<<", " # "))[0])
    command = _ROOT
    arguments: list[str] = []
    options = {"--help"}
    skip_value = False
    for word in words[1:]:
        options |= {opt for param in command.params for opt in (*param.opts, *param.secondary_opts)}
        flag = _FLAG.match(word)
        if flag and flag[1] not in options:
            return f"{taught}: no {flag[1]}"
        children = getattr(command, "commands", None)
        if flag or skip_value or children is None:
            skip_value = word in {"-C", "--context"}
            arguments += [word] if children is None else []
            continue
        if word.startswith("<"):
            # A placeholder for any command.
            return None
        if word not in children:
            return f"{taught}: no command {word}"
        command = children[word]
    if not arguments:
        # The command's name on its own, as prose mentions it.
        return None
    try:
        command.make_context(command.name, arguments)
    except (click_errors.MissingParameter, click_errors.NoSuchOption) as exc:
        return f"{taught}: {exc.format_message()}"
    except typer.Exit:
        # It asks for --help.
        return None
    except (click_errors.BadParameter, click_errors.BadOptionUsage):
        # A placeholder such as <n> for a number, or an option named without its value.
        return None
    except click_errors.UsageError as exc:
        return f"{taught}: {exc.format_message()}"
    return None


def _published_docs() -> list[Path]:
    paths = [
        *(REPO_ROOT / "docs").rglob("*.md"),
        *(REPO_ROOT / name for name in ("README.md", "apps/cli/README.md", "hooks/README.md")),
    ]
    # .vitepress holds the built site's copies, which a build deletes and rewrites.
    skipped = {"architecture", "research", "testing", "_archive", "node_modules", ".vitepress"}
    return [path for path in paths if not skipped & set(path.relative_to(REPO_ROOT).parts)]


def test_the_docs_only_teach_commands_that_exist() -> None:
    problems = [
        f"{path.relative_to(REPO_ROOT)}: {problem}"
        for path in _published_docs()
        for command in _taught_commands(path.read_text())
        if (problem := _problem(command))
    ]

    # Prose may name an option without the command's arguments.
    assert [problem for problem in problems if ": no " in problem] == []


def test_no_doc_has_a_box_the_formatter_joined_to_its_text() -> None:
    """VitePress reads a box only when its opening and closing lines stand alone."""
    joined = [
        f"{path.relative_to(REPO_ROOT)}: {line[:80]}"
        for path in _published_docs()
        for line in path.read_text().splitlines()
        if re.search(r"\S\s*:::$", line) or re.match(r"::: \w+ .{80,}", line)
    ]

    assert joined == []


@pytest.mark.parametrize("path", _AGENT_GUIDANCE, ids=lambda path: path.name)
def test_agent_guidance_only_teaches_commands_that_exist(path: Path) -> None:
    """An agent runs what the packs print, so a flag that is not there is a failed command."""
    taught = _taught_commands(path.read_text())

    assert len(taught) >= 5
    assert [problem for command in taught if (problem := _problem(command))] == []


def test_the_setup_texts_only_teach_commands_that_exist() -> None:
    """The block `doctor` adds to an agent's instructions, and the page an agent sets up from."""
    page = agent_setup_markdown(
        "https://sibyl.example.com", minimum_client_version="1.0.0", sso=False
    )
    taught = [*_taught_commands(AGENT_PROMPT_SNIPPET), *_taught_commands(page)]

    assert len(taught) >= 10
    assert [problem for command in taught if (problem := _problem(command))] == []


def _commands_the_end_to_end_tests_run() -> list[str]:
    """Those tests need a running server, so a pull request does not run them."""
    commands = []
    for path in sorted((REPO_ROOT / "apps/e2e/tests").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "run":
                arguments = node.args
            elif isinstance(node, ast.List):
                arguments = node.elts
            else:
                continue
            words = [str(getattr(item, "value", "VALUE")) for item in arguments]
            if words and (words[0] in _ROOT.commands or words[0] in MOVED):
                commands.append(shlex.join(["sibyl", *words]))
    return commands


def test_the_end_to_end_tests_only_run_commands_that_exist() -> None:
    commands = _commands_the_end_to_end_tests_run()

    assert len(commands) >= 30
    problems = [problem for command in commands if (problem := _problem(command))]
    # A starred argument is one word here and may be several options there.
    assert [problem for problem in problems if ": no " in problem] == []


def test_a_command_that_does_not_exist_is_caught() -> None:
    assert _problem("sibyl task show <id>") is None
    assert _problem("sibyl -C team context '<topic>'") is None
    assert _problem("sibyl task finish <id>") == "sibyl task finish <id>: no command finish"
    assert _problem("sibyl task show <id> --nope") == "sibyl task show <id> --nope: no --nope"
    assert _problem("sibyl publish") is None
    assert "--title" in (_problem("sibyl publish report.md") or "")
    assert "extra argument" in (_problem("sibyl health <id>") or "")


def test_the_net_pack_teaches_every_net_command() -> None:
    net = (REPO_ROOT / "apps/cli/src/sibyl_cli/data/skill-packs/net.md").read_text()

    assert [name for name in _ROOT.commands["net"].commands if f"net {name}" not in net] == []


def test_the_contract_points_agents_at_their_inbox() -> None:
    contract = (REPO_ROOT / "apps/cli/src/sibyl_cli/data/skill-packs/contract.md").read_text()

    assert "sibyl net read @me" in contract
    assert "sibyl skill get net" in contract
