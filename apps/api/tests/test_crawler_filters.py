"""What a crawl reads for a source's patterns and page limit."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.crawler import service as crawler_service
from sibyl.crawler.discovery import DiscoveryResult
from sibyl.crawler.service import CrawlerService, _crawl_filters
from sibyl.persistence.content_common import CrawlSourceRecord

SITE = "https://docs.example.com"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("include", "exclude", "followed"),
    [
        ([], [], ["/guide/start", "/api/auth", "/guide/old/setup", "/blog/news"]),
        # Alternatives: a page matches one of them, never all of them.
        (["*/guide/*", "*/api/*"], [], ["/guide/start", "/api/auth", "/guide/old/setup"]),
        (["*/guide/*"], ["*/old/*"], ["/guide/start"]),
        ([], ["*/old/*", "*/blog/*"], ["/guide/start", "/api/auth"]),
    ],
)
async def test_a_crawl_follows_any_include_and_no_exclude(
    include: list[str], exclude: list[str], followed: list[str]
) -> None:
    source = CrawlSourceRecord(
        uuid4(), "docs", SITE, include_patterns=include, exclude_patterns=exclude
    )
    chain = _crawl_filters(source)
    paths = ["/guide/start", "/api/auth", "/guide/old/setup", "/blog/news"]

    assert [path for path in paths if await chain.apply(SITE + path)] == followed
    assert not await chain.apply("http://localhost:3000/guide/start")


def _llms_file(name: str, *, sections: int = 0, links: list[str]) -> DiscoveryResult:
    text = "".join(f"# Part {n}\n\n{'words about it ' * 30}\n\n" for n in range(sections))
    return DiscoveryResult(
        url=f"{SITE}/{name}.txt",
        file_type=name,
        content=text,
        links=[SITE + path for path in links],
        is_link_collection=not sections,
    )


async def _read(
    monkeypatch: pytest.MonkeyPatch,
    found: DiscoveryResult,
    *,
    max_pages: int,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """The parts of the file that were stored, and the pages opened, start page included."""
    source = CrawlSourceRecord(
        uuid4(), "docs", SITE, include_patterns=include or [], exclude_patterns=exclude or []
    )
    opened: list[str] = []
    service = CrawlerService()

    async def open_page(url: str) -> SimpleNamespace:
        opened.append(url.removeprefix(SITE))
        return SimpleNamespace(success=True, url=url)

    async def deep_crawl(*_args: object, **_kwargs: object):
        yield SimpleNamespace(title="start page")

    monkeypatch.setattr(crawler_service.DiscoveryService, "discover", AsyncMock(return_value=found))
    monkeypatch.setattr(crawler_service, "broadcast_event", AsyncMock())
    monkeypatch.setattr(service, "_crawler", object())
    monkeypatch.setattr(service, "crawl_page", open_page)
    monkeypatch.setattr(service, "crawl_source", deep_crawl)
    monkeypatch.setattr(
        service, "result_to_document", lambda result, _source: SimpleNamespace(title=result.url)
    )
    titles = [doc.title async for doc in service.crawl_with_discovery(source, max_pages=max_pages)]
    return [title for title in titles if not title.startswith(SITE)], opened


async def test_the_sections_of_one_file_count_as_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    found = _llms_file("llms-full", sections=10, links=["/a", "/b", "/c"])

    assert await _read(monkeypatch, found, max_pages=3) == (["Part 0", "Part 1", "Part 2"], [])
    stored, opened = await _read(monkeypatch, found, max_pages=12)
    assert (len(stored), opened) == (10, ["/a", "/b"])


async def test_patterns_decide_about_the_pages_a_file_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    links = ["/docs/start", "/docs/old/setup", "/blog/news"]

    for name in ("llms", "llms-full"):
        found = _llms_file(name, sections=0, links=links)
        read = await _read(
            monkeypatch, found, max_pages=50, include=["/docs/*"], exclude=["*/old/*"]
        )
        assert read == ([], ["/docs/start"])


async def test_a_file_the_patterns_leave_nothing_of_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = _llms_file("llms-full", sections=4, links=["/blog/news"])

    read = await _read(monkeypatch, found, max_pages=50, include=["/docs/*"])

    assert read == (["start page"], [])
