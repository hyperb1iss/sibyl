"""A shared copy that an earlier version hid, because somebody edited it, comes back.

Version 1.10.0 stores an edit of a copy and leaves its proof on the words from
before. The lifecycle repair opens those copies, and only those. Runs on the
embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl.jobs import lifecycle_repair
from sibyl_core.migrate import row_changes
from sibyl_core.migrate.collapse_epics import collapse_epics_in_org
from sibyl_core.projection.repair import LifecycleRepairResult
from sibyl_core.services import edited_copies
from sibyl_core.services.edited_copies import reopen_edited_copies
from tests.test_edited_copies_store import (
    ACTIONS,
    BOUGHT,
    EDITS,
    OTHER_SOURCES,
    READERS,
    _hidden_and_restored,
    _retired,
    by_another_hand,
    capture,
    copy as copy,  # noqa: PLC0414
    desk as desk,  # noqa: PLC0414
    drawn,
    found,
    proof,
    readers,
    share,
    shown_of,
)
from tests.test_every_read_agrees_store import read as read  # noqa: PLC0414
from tests.test_replaced_texts_store import NEW, OLD, correct
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414


# Why else a copy can be closed.
async def _hidden(desk: SimpleNamespace, copy: str) -> None:
    await correct(desk, desk.memory, "hide")


async def _revised(desk: SimpleNamespace, copy: str) -> None:
    await correct(desk, desk.memory, "revise", **ACTIONS["revise"])


async def _for_other_readers(desk: SimpleNamespace, copy: str) -> None:
    place = {"project_id": desk.secret, "scope_key": desk.secret}
    await by_another_hand(desk, copy, metadata=place)


async def _by_somebody_gone(desk: SimpleNamespace, copy: str) -> None:
    await desk.auth.execute_query(
        "DELETE organization_members WHERE user_id = $user;", user=desk.ada
    )


@pytest.mark.parametrize("words", EDITS)
async def test_a_copy_that_an_older_version_hid_comes_back(
    desk: SimpleNamespace, copy: str, words: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await by_another_hand(desk, copy, **EDITS[words])
    # Nothing else is due in this organization.
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=[desk.id]))

    repaired = await lifecycle_repair.repair_lifecycle_all_orgs({})

    assert (repaired["recovered"], repaired["failed_organizations"]) == (1, 0)
    await desk.jobs.run()
    assert await readers(desk, copy) == READERS
    assert copy in await found(desk, "grace", NEW)
    shown = await shown_of(desk, "grace", await drawn(desk, copy))
    assert len(shown) > 1
    if "content" in EDITS[words]:
        assert OLD not in str(shown)
    # It is an ordinary copy again.
    await correct(desk, desk.memory, "hide")
    assert await readers(desk, copy) == ()


async def test_two_servers_that_look_at_once_open_a_copy_once(
    desk: SimpleNamespace, copy: str
) -> None:
    await by_another_hand(desk, copy, **EDITS["all of them"])

    opened = await asyncio.gather(*(reopen_edited_copies(desk.graph) for _server in range(2)))

    assert sorted(each.recovered for each in opened) == [0, 1]
    await desk.jobs.run()
    assert await readers(desk, copy) == READERS
    pieces = await drawn(desk, copy)
    assert len(await shown_of(desk, "grace", pieces)) == len(pieces) > 1


async def test_a_graph_is_looked_through_until_it_worked_once(
    desk: SimpleNamespace, copy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await by_another_hand(desk, copy, **EDITS["all of them"])
    with monkeypatch.context() as patch:
        patch.setattr(edited_copies, "_reopen", AsyncMock(side_effect=RuntimeError("Not now.")))
        assert (await reopen_edited_copies(desk.graph)).failed == 1
    assert (await reopen_edited_copies(desk.graph)).recovered == 1

    asked = AsyncMock(wraps=desk.graph.client.execute_query)
    monkeypatch.setattr(desk.graph.client, "execute_query", asked)
    assert (await reopen_edited_copies(desk.graph)).checked == 0
    # Whether it was looked through, and which copies are still to be drawn.
    assert asked.await_count == 2


@pytest.mark.parametrize(
    "written", [{"metadata": {"decay_score": 0.5}}, {"name": "The newest lamp"}]
)
async def test_a_copy_that_is_written_while_it_is_opened_comes_back_with_the_next_look(
    desk: SimpleNamespace, copy: str, monkeypatch: pytest.MonkeyPatch, written: dict[str, Any]
) -> None:
    await by_another_hand(desk, copy, **EDITS["all of them"])
    write = edited_copies.execute_graph_transaction

    async def after_another_write(*arguments: Any, **named: Any) -> Any:
        monkeypatch.setattr(edited_copies, "execute_graph_transaction", write)
        await by_another_hand(desk, copy, **written)
        return await write(*arguments, **named)

    monkeypatch.setattr(edited_copies, "execute_graph_transaction", after_another_write)

    first = await reopen_edited_copies(desk.graph)

    assert (first.recovered, first.failed) == (0, 1)
    assert await readers(desk, copy) == ()
    assert (await reopen_edited_copies(desk.graph)).recovered == 1
    assert await readers(desk, copy) == READERS


@pytest.mark.parametrize("other", ["another kind", "no title"])
async def test_a_copy_that_does_not_say_what_it_was_stays_closed_and_ends_the_look(
    desk: SimpleNamespace, copy: str, other: str
) -> None:
    await by_another_hand(desk, copy, **EDITS["name"], metadata=OTHER_SOURCES[other])

    assert await reopen_edited_copies(desk.graph) == LifecycleRepairResult(checked=1)

    assert await desk.graph.client.execute_query(edited_copies.LOOKED_AT_STATEMENT) == [True]
    assert await readers(desk, copy) == ()


async def test_an_epic_that_an_older_version_hid_comes_back(
    desk: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD), kind="epic"))
    with monkeypatch.context() as patch:
        patch.setattr(row_changes, "proof_of_change", lambda *_: None)
        await collapse_epics_in_org(desk.graph.client, group_id=desk.id, dry_run=False)
    assert await readers(desk, copy) == ()

    assert (await reopen_edited_copies(desk.graph)).recovered == 1

    assert await readers(desk, copy) == READERS


@pytest.mark.parametrize(
    "another_reason",
    [
        _hidden,
        _hidden_and_restored,
        _revised,
        _for_other_readers,
        _retired,
        _by_somebody_gone,
    ],
)
async def test_a_copy_that_is_closed_for_another_reason_stays_closed(
    desk: SimpleNamespace,
    copy: str,
    another_reason: Callable[[SimpleNamespace, str], Awaitable[None]],
) -> None:
    await by_another_hand(desk, copy, **EDITS["all of them"])
    await another_reason(desk, copy)
    before = await proof(desk, copy)

    assert await reopen_edited_copies(desk.graph) == LifecycleRepairResult(checked=1)

    assert await proof(desk, copy) == before
    assert await readers(desk, copy) == ()


async def test_a_copy_that_nobody_edited_is_left_alone(desk: SimpleNamespace, copy: str) -> None:
    before = await proof(desk, copy)
    revision = (await desk.graph.entity_manager.get(copy)).revision

    assert await reopen_edited_copies(desk.graph) == LifecycleRepairResult(checked=1)

    assert await proof(desk, copy) == before
    assert (await desk.graph.entity_manager.get(copy)).revision == revision
