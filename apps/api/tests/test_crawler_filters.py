"""Which links a crawl follows for a source's include and exclude patterns."""

from uuid import uuid4

import pytest

from sibyl.crawler.service import _crawl_filters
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
