"""Times in the memory tables are on the reader's own clock."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from sibyl_cli.memory_views import _event_time, _job_time

SENT = "2026-04-13T12:00:07.145121Z"


@pytest.fixture
def in_seattle(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    with monkeypatch.context() as away:
        away.setenv("TZ", "America/Los_Angeles")
        time.tzset()
        yield
    time.tzset()


@pytest.mark.usefixtures("in_seattle")
def test_an_event_and_a_job_show_the_readers_clock() -> None:
    assert _event_time({"created_at": SENT}) == "2026-04-13 05:00:07"
    assert _job_time({"enqueue_time": SENT}) == "2026-04-13 05:00:07"
    assert _event_time({}) == _job_time({}) == ""
