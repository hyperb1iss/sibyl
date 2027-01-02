"""The made-up team in the public pictures."""

from __future__ import annotations

import re
from pathlib import Path

from tools.showcase.pictures import AGENTS, CROWDED, LIVE, QUIET, TEAM

from sibyl_core.models.entities import EntityType
from sibyl_core.models.tasks import TaskPriority, TaskStatus

ROOT = Path(__file__).resolve().parents[2]
PICTURES = {f"web-{name}.png" for name in (*QUIET, *LIVE, *CROWDED)}


def test_the_command_takes_every_published_picture() -> None:
    published = {path.name for path in (ROOT / "docs/public/screenshots").glob("web-*.png")}
    described = set(re.findall(r"`(web-\w+\.png)`", (ROOT / "docs/SCREENSHOTS.md").read_text()))

    assert published == PICTURES
    assert described == PICTURES


def test_the_team_only_names_projects_it_has() -> None:
    named = {*TEAM["memories"], *TEAM["tasks"], *TEAM["map"]["sizes"]}
    named |= {step[2] for step in TEAM["now"] if step[1] in ("save", "finish")}

    assert named <= set(TEAM["projects"])


def test_the_team_only_uses_kinds_and_states_that_exist() -> None:
    kinds = {row[0] for rows in TEAM["memories"].values() for row in rows}
    kinds |= {*TEAM["map"]["kinds"], *(step[3] for step in TEAM["now"] if step[1] == "save")}
    tasks = [row for rows in TEAM["tasks"].values() for row in rows]
    states = {row[1] for row in tasks} | set(TEAM["more_tasks"]["statuses"])

    assert kinds <= {kind.value for kind in EntityType}
    assert states <= {state.value for state in TaskStatus}
    assert {row[2] for row in tasks} <= {priority.value for priority in TaskPriority}


def test_only_the_two_invented_people_speak() -> None:
    assert {step[0] for step in (*TEAM["earlier"], *TEAM["now"])} == set(AGENTS)
