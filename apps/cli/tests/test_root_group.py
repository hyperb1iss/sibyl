"""Help an agent can read cheaply, and old command names that say where they went."""

from __future__ import annotations

import re

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from sibyl_cli.main import app
from sibyl_cli.root_group import MOVED, PANELS


def _lookup(words: list[str]) -> bool:
    """Whether the leading command words all exist in the live tree."""
    command = get_command(app)
    for word in words:
        command = getattr(command, "commands", {}).get(word)
        if command is None:
            return False
    return True


@pytest.mark.parametrize("old", MOVED)
def test_an_old_name_says_what_to_run_instead(old: str) -> None:
    result = CliRunner().invoke(app, [*old.split(), "some-argument"])

    assert result.exit_code == 2
    assert f"'sibyl {old}' is now: sibyl {MOVED[old]}" in result.stderr


@pytest.mark.parametrize("old", MOVED)
def test_every_replacement_is_a_command_that_exists(old: str) -> None:
    assert not _lookup(old.split()), f"{old} still exists"
    command = re.match(r"[a-z][a-z-]*(?: [a-z][a-z-]*(?= |$))*", MOVED[old])
    assert command or MOVED[old] == "--version"
    assert not command or _lookup(command.group().split())


def test_an_old_name_inside_an_argument_is_left_alone() -> None:
    result = CliRunner().invoke(app, ["skill", "list", "recall"])

    assert "is now" not in result.stderr


def test_a_plain_typo_still_gets_a_suggestion() -> None:
    result = CliRunner().invoke(app, ["contxt", "goal"])

    assert result.exit_code == 2
    assert "Did you mean 'context'?" in result.stderr


def test_help_lists_every_command_once_under_the_sections_in_order() -> None:
    result = CliRunner().invoke(app, ["--help"])
    listed = re.findall(r"^  ([a-z][a-z-]*) {2,}", result.stdout, re.MULTILINE)
    headings = re.findall(r"^([A-Z][A-Za-z ]+):$", result.stdout, re.MULTILINE)

    visible = {name for name, sub in get_command(app).commands.items() if not sub.hidden}
    assert sorted(listed) == sorted(visible)
    assert headings == ["Options", *PANELS]
    assert not re.search("[│╭╰]", result.stdout)
