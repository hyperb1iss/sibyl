"""Help an agent can read cheaply, and old command names that say where they went."""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from typer._click import Command
from typer.main import get_command
from typer.testing import CliRunner

from sibyl_cli.client import SibylClientError
from sibyl_cli.main import app
from sibyl_cli.root_group import MOVED, PANELS

# Commands this CLI shipped once and dropped. Instructions written for an older
# release still name them, so each one has to keep pointing somewhere.
DROPPED = """
archive; archive show; auth clear-token; config context pack; config init; crawl;
crawl add; crawl ingest; crawl list; crawl show; crawl stats; entity create;
entity related; entity show; epic roadmap; epic tasks;
explore path; explore traverse; local start; local stop; login; logout; logs stats;
project progress; recall; stats; version; whoami
""".replace("\n", " ").split(";")


def _lookup(words: list[str]) -> Command | None:
    """The command these words name in the live tree."""
    command: Any = get_command(app)
    for word in words:
        command = getattr(command, "commands", {}).get(word)
        if command is None:
            return None
    return command


@pytest.mark.parametrize("old", [name.strip() for name in DROPPED])
def test_every_dropped_command_names_a_replacement(old: str) -> None:
    assert old in MOVED


@pytest.mark.parametrize("old", MOVED)
def test_an_old_name_says_what_to_run_instead(old: str) -> None:
    result = CliRunner().invoke(app, [*old.split(), "some-argument"])

    assert result.exit_code == 2
    assert f"'sibyl {old}' is now: sibyl {MOVED[old]}" in result.stderr


@pytest.mark.parametrize("old", MOVED)
def test_every_replacement_is_a_command_that_exists(old: str) -> None:
    assert not _lookup(old.split()), f"{old} still exists"
    words = re.match(r"(?:[a-z][a-z-]*(?: |$))*", MOVED[old])
    assert words
    command = _lookup(words.group().split())
    assert command
    known = {option for param in command.params for option in param.opts}
    assert set(re.findall(r"--[a-z-]+", MOVED[old])) <= known


@patch("sibyl_cli.recall.get_client", side_effect=SibylClientError("stop here"))
def test_an_old_name_inside_an_argument_is_left_alone(get_client: MagicMock) -> None:
    result = CliRunner().invoke(app, ["context", "stats", "--all"])

    get_client.assert_called_once()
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
