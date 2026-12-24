"""The home route: what the model is told, when it runs, and what is kept of its answer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.api.routes import home
from sibyl.api.schemas.metrics import ProjectSummary
from sibyl_core.ai.errors import LLMConfigError
from sibyl_core.ai.home_layout import HomeLayout
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.net import NetCursor, NetMessageRecord

NOW = datetime(2026, 12, 24, 9, tzinfo=UTC)
ADA, GRACE = "ada", "grace"


def message(
    author: str, body: str, *, thread: str = "", channel: str = "#reviews", minutes: int = 10
) -> NetMessageRecord:
    return NetMessageRecord(
        id=f"{channel}/{thread}/{body}",
        organization_id="org",
        channel=channel,
        thread=thread,
        kind="note",
        body=body,
        project_id=None,
        author_user_id=author,
        api_key_id=None,
        author_agent=None,
        author_session=None,
        decision_memory_id=None,
        created_at=NOW - timedelta(minutes=minutes),
        cursor=NetCursor(created_ns=1, uuid="1"),
    )


def task(status: str = "doing") -> Entity:
    return Entity(
        id="task_1",
        entity_type=EntityType.TASK,
        name="Backfill the orders",
        metadata={"status": status, "project_id": "p1"},
    )


def situation(**changes: Any) -> home.Situation:
    known: dict[str, Any] = {
        "tasks": [task()],
        "inbox": [message(GRACE, "can it wait?", thread="pr#58", channel="@ada")],
        "threads": {("#reviews", "pr#58"): [message(ADA, "two phases", thread="pr#58")]},
        "projects": [ProjectSummary(id="p1", name="Orders", doing=1)],
        "saved": [],
        "names": {ADA: "Ada", GRACE: "Grace"},
        "user_id": ADA,
    }
    return home.Situation(**{**known, **changes})


def section(part: str, **details: Any) -> dict[str, Any]:
    return {"part": part, "title": part, "width": "full", "why": "their_task", **details}


def tasks_in(project: str | None) -> dict[str, Any]:
    return section("tasks", whose="theirs", status=["doing"], project=project)


def test_sections_about_things_they_were_not_shown_are_dropped() -> None:
    layout = HomeLayout.model_validate(
        {
            "sections": [
                tasks_in("Orders"),
                tasks_in("Payroll"),
                section("conversation", channel="#reviews", thread="pr#58"),
                section("conversation", channel="#founders", thread="pr#58"),
            ]
        }
    )

    kept = home.only_real(layout, situation())

    assert kept is not None
    assert [s.part for s in kept.sections] == ["tasks", "conversation"]
    assert (
        home.only_real(HomeLayout.model_validate({"sections": [tasks_in("Payroll")]}), situation())
        is None
    )


def test_a_letter_waits_until_they_answer_in_its_thread() -> None:
    letter = message(GRACE, "can it wait?", thread="pr#58", channel="@ada", minutes=10)
    notice = message(GRACE, "assigned to you", thread="task:1", channel="@ada")
    own = message(ADA, "note to self", channel="@ada")
    elsewhere = message(ADA, "yes", thread="pr#61", minutes=5)
    earlier = message(ADA, "two phases", thread="pr#58", minutes=60)
    answer = message(ADA, "yes", thread="pr#58", minutes=5)

    letters = [letter, notice, own]
    assert home.unanswered(letters, [elsewhere, earlier], ADA) == [letter]
    assert home.unanswered(letters, [elsewhere, earlier, answer], ADA) == []


def test_only_their_own_day_asks_for_a_new_layout() -> None:
    before = home.fingerprint(situation(), [], now=NOW)
    chatter = {**situation().threads, ("#general", "lunch"): [message(GRACE, "soup")]}

    assert home.fingerprint(situation(threads=chatter), [], now=NOW + timedelta(hours=3)) == before
    assert home.fingerprint(situation(inbox=[]), [], now=NOW) != before
    assert home.fingerprint(situation(tasks=[task("review")]), [], now=NOW) != before
    assert home.fingerprint(situation(), ["reviews first"], now=NOW) != before
    assert home.fingerprint(situation(), [], now=NOW + timedelta(days=1)) != before


def test_the_model_reads_their_day_in_plain_words() -> None:
    saved = home.SavedHome(wishes=["reviews first"], here_at=NOW - timedelta(days=6))

    told = home.describe(situation(), saved, now=NOW)

    assert "last here:\n- 6 days ago" in told
    assert "they told you:\n- reviews first" in told
    assert "- doing, Orders: Backfill the orders" in told
    assert "- thread pr#58, Grace, under an hour ago: can it wait?" in told
    assert "- #reviews thread pr#58, 1 messages, they take part." in told


class Caller:
    """One signed-in person, their stored preferences and a counted model."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.org = SimpleNamespace(id=uuid4())
        self.user = SimpleNamespace(id=uuid4(), preferences={})
        self.answer: HomeLayout | Exception = HomeLayout.model_validate(
            {"sections": [tasks_in("Orders")]}
        )
        self.asked = 0
        self.now = situation()
        monkeypatch.setattr(home, "read_situation", self._read)
        monkeypatch.setattr(home, "home_layout_composer", lambda: self)
        monkeypatch.setattr(home, "merge_user_preferences", self._save)

    async def _read(self, *_args: object, **_kwargs: object) -> home.Situation:
        return self.now

    async def _save(self, *, preferences: dict[str, Any], **_: object) -> None:
        [(organization_id, changed)] = preferences[home.PREFERENCE].items()
        kept = self.user.preferences.get(home.PREFERENCE, {}).get(organization_id, {})
        self.user.preferences = {home.PREFERENCE: {organization_id: {**kept, **changed}}}

    async def extract(self, _prompt: str) -> HomeLayout:
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def opens(self, **said: str) -> home.HomeResponse:
        ctx: Any = SimpleNamespace(user=self.user)
        org: Any = self.org
        return await home.lay_out_home(home.HomeRequest(**said), org=org, ctx=ctx)


@pytest.fixture
def caller(monkeypatch: pytest.MonkeyPatch) -> Caller:
    return Caller(monkeypatch)


async def test_an_unchanged_day_keeps_the_layout_without_asking_again(caller: Caller) -> None:
    first = await caller.opens()
    again = await caller.opens()

    assert first.layout is not None
    assert again == first
    assert caller.asked == 1

    caller.now = situation(inbox=[])
    await caller.opens()
    assert caller.asked == 2


async def test_wishes_are_kept_and_can_be_dropped(caller: Caller) -> None:
    assert (await caller.opens(wish="  reviews first ")).wishes == ["reviews first"]
    assert (await caller.opens(wish="reviews first")).wishes == ["reviews first"]
    assert (await caller.opens(forget="reviews first")).wishes == []


async def test_a_wish_made_while_a_layout_is_on_its_way_survives_it(caller: Caller) -> None:
    slow, answer = home.HomeRequest(), caller.answer
    before: Any = SimpleNamespace(id=caller.user.id, preferences=dict(caller.user.preferences))

    async def wish_first(_prompt: str) -> HomeLayout:
        caller.extract = Caller.extract.__get__(caller)
        await caller.opens(wish="reviews first")
        assert isinstance(answer, HomeLayout)
        return answer

    caller.extract = wish_first
    org: Any = caller.org
    ctx: Any = SimpleNamespace(user=before)
    await home.lay_out_home(slow, org=org, ctx=ctx)

    assert (await caller.opens()).wishes == ["reviews first"]


async def test_without_a_model_the_wish_stays_and_the_page_shows_its_standard_home(
    caller: Caller,
) -> None:
    caller.answer = LLMConfigError("no language model")

    answer = await caller.opens(wish="reviews first")

    assert answer.layout is None
    assert answer.wishes == ["reviews first"]


async def test_a_failing_model_leaves_the_last_layout_up(caller: Caller) -> None:
    first = await caller.opens()
    stored = dict(caller.user.preferences)
    caller.answer, caller.now = LLMConfigError("gone"), situation(inbox=[])

    assert (await caller.opens()).layout == first.layout
    # Nothing is written, so a newer layout from another tab is not undone.
    assert caller.user.preferences == stored


@pytest.mark.parametrize("stored", [None, "x", {"layout": {"sections": [{"part": "script"}]}}])
def test_a_stored_home_that_does_not_fit_is_ignored(stored: object) -> None:
    assert home._saved_home({home.PREFERENCE: {"org": stored}}, "org") == home.SavedHome()
