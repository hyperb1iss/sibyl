from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from sibyl.crawler.local import LocalFileCrawler
from sibyl.persistence.content_common import CrawlSourceRecord
from sibyl_core.models import SourceType


def test_local_file_crawler_rejects_paths_outside_source_import_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import_root = tmp_path / "imports"
    outside = tmp_path / "outside"
    import_root.mkdir()
    outside.mkdir()
    monkeypatch.setattr("sibyl.crawler.local.settings.source_import_dir", import_root)

    with pytest.raises(ValueError, match="not in the folder that the server may read"):
        LocalFileCrawler()._parse_path(str(outside))


def test_local_file_crawler_allows_paths_inside_source_import_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import_root = tmp_path / "imports"
    source_dir = import_root / "docs"
    source_dir.mkdir(parents=True)
    monkeypatch.setattr("sibyl.crawler.local.settings.source_import_dir", import_root)

    assert LocalFileCrawler()._parse_path(str(source_dir)) == source_dir.resolve()


def test_local_file_crawler_rejects_symlinks_inside_source_import_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import_root = tmp_path / "imports"
    source_dir = import_root / "docs"
    outside_file = tmp_path / "secret.md"
    source_dir.mkdir(parents=True)
    outside_file.write_text("secret", encoding="utf-8")
    (source_dir / "secret.md").symlink_to(outside_file)
    monkeypatch.setattr("sibyl.crawler.local.settings.source_import_dir", import_root)

    with pytest.raises(ValueError, match=r"symbolic link, which Sibyl refuses: secret\.md"):
        LocalFileCrawler()._parse_path(str(source_dir))


async def test_every_file_of_a_folder_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sibyl.crawler.local.settings.source_import_dir", tmp_path)
    for number in range(120):
        (tmp_path / f"step-{number}.md").write_text(f"# Step {number}", encoding="utf-8")
    source = CrawlSourceRecord(
        organization_id=uuid4(),
        name="Handbook",
        url=f"file://{tmp_path}",
        source_type=SourceType.LOCAL,
    )

    assert len([page async for page in LocalFileCrawler().crawl_source(source)]) == 120


async def test_the_patterns_a_folder_was_stored_with_still_choose_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Versions up to 1.11 let you choose them when you added the folder."""
    monkeypatch.setattr("sibyl.crawler.local.settings.source_import_dir", tmp_path)
    for folder in ("guide", "drafts"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "gates.md").write_text("# Gates", encoding="utf-8")
        (tmp_path / folder / "old.md").write_text("# Old gates", encoding="utf-8")
    source = CrawlSourceRecord(
        organization_id=uuid4(),
        name="Handbook",
        url=f"file://{tmp_path}",
        source_type=SourceType.LOCAL,
        include_patterns=["/guide/"],
        exclude_patterns=[r"old\.md$"],
    )

    pages = [page async for page in LocalFileCrawler().crawl_source(source)]

    assert [page.url.partition("/guide/")[2] for page in pages] == ["gates.md"]
