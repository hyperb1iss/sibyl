"""Local file system crawler for markdown directories.

This module provides local file ingestion support, allowing Sibyl to
ingest markdown files from local directories.
"""

import os
from collections.abc import AsyncIterator
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlparse

import structlog

from sibyl.config import settings
from sibyl.ingestion.parser import ParsedDocument, parse_directory
from sibyl.persistence.content_common import CrawledDocumentRecord, CrawlSourceRecord

log = structlog.get_logger()


class LocalFileCrawler:
    """Reads the Markdown files of a folder on the server."""

    def _parse_path(self, url: str) -> Path:
        """Parse a file:// URL or path into a Path object.

        Args:
            url: Either a file:// URL or an absolute/relative path

        Returns:
            Resolved Path object

        Raises:
            ValueError: If the folder can't be read. The message is shown to
                people, so it never names a path that they did not enter.
        """
        # Handle file:// URLs
        if url.startswith("file://"):
            parsed = urlparse(url)
            # urlparse treats ~ as netloc in file://~/path
            # Reconstruct path with netloc if it's ~
            if parsed.netloc == "~":
                path = Path("~") / parsed.path.lstrip("/")
            else:
                path = Path(parsed.path)
        else:
            path = Path(url)

        # Expand ~ and resolve
        path = path.expanduser().resolve()
        import_root = settings.source_import_dir.expanduser().resolve()
        try:
            path.relative_to(import_root)
        except ValueError as exc:
            raise ValueError(
                "This is not in the folder that the server may read, which SIBYL_SOURCE_IMPORT_DIR names."
            ) from exc

        if not path.exists():
            raise ValueError("The server has no folder with this path.")
        if not path.is_dir():
            raise ValueError("This path is a file, not a folder.")
        if not os.access(path, os.R_OK | os.X_OK):
            raise ValueError("The server has no permission to read this folder.")
        for child in path.rglob("*"):
            if child.is_symlink():
                raise ValueError(
                    f"The folder has a symbolic link, which Sibyl refuses: {child.relative_to(path)}"
                )

        return path

    def _to_crawled_document(
        self,
        parsed: ParsedDocument,
        source: CrawlSourceRecord,
        base_path: Path,
    ) -> CrawledDocumentRecord:
        """Convert a ParsedDocument to a CrawledDocument.

        Args:
            parsed: The parsed markdown document
            source: The source this document belongs to
            base_path: Base directory for relative path calculation

        Returns:
            CrawledDocument ready for storage
        """
        # Create a file:// URL for the document
        file_url = f"file://{parsed.file_path}"

        # Calculate relative path for hierarchy
        try:
            relative_path = parsed.file_path.relative_to(base_path)
            parent_dir = relative_path.parent
            parent_url = f"file://{base_path / parent_dir}" if parent_dir != Path(".") else None
        except ValueError:
            parent_url = None

        # Content hash for deduplication
        content_hash = sha256(parsed.raw_content.encode()).hexdigest()

        # Extract metadata from path structure
        # e.g., docs/wisdom/languages/typescript.md -> section_path: [docs, wisdom, languages]
        path_parts = list(parsed.file_path.relative_to(base_path).parts[:-1])

        # Extract headings from sections
        headings = [s.title for s in parsed.all_sections_flat if s.title]

        # Extract code languages from code blocks
        code_languages: list[str] = []
        for section in parsed.all_sections_flat:
            for block in section.code_blocks:
                if block.language and block.language not in code_languages:
                    code_languages.append(block.language)

        return CrawledDocumentRecord(
            source_id=source.id,
            organization_id=source.organization_id,
            url=file_url,
            title=parsed.title or parsed.file_path.stem,
            raw_content=parsed.raw_content,
            content=parsed.raw_content,  # Already markdown, no extraction needed
            content_hash=content_hash,
            parent_url=parent_url,
            section_path=path_parts,
            depth=len(path_parts),
            word_count=parsed.word_count,
            headings=headings,
            code_languages=code_languages,
            has_code=len(code_languages) > 0,
        )

    async def crawl_source(
        self,
        source: CrawlSourceRecord,
        *,
        max_pages: int | None = None,
    ) -> AsyncIterator[CrawledDocumentRecord]:
        """Crawl a local directory and yield documents.

        Args:
            source: CrawlSource with file:// URL or local path
            max_pages: Maximum files to process. Default: every file

        Yields:
            CrawledDocument for each markdown file found

        Raises:
            ValueError: If the folder can't be read
        """
        base_path = self._parse_path(source.url)

        log.info(
            "crawling_local_directory",
            path=str(base_path),
            source_id=str(source.id),
            max_pages=max_pages,
        )

        # Parse all markdown files
        # Include .md and common template extensions
        patterns = ["**/*.md", "**/*.template"]
        all_docs: list[ParsedDocument] = []

        for pattern in patterns:
            docs = parse_directory(base_path, pattern)
            all_docs.extend(docs)

        # Apply include/exclude patterns if configured
        if source.include_patterns:
            import re

            include_regexes = [re.compile(p) for p in source.include_patterns]
            all_docs = [
                d for d in all_docs if any(r.search(str(d.file_path)) for r in include_regexes)
            ]

        if source.exclude_patterns:
            import re

            exclude_regexes = [re.compile(p) for p in source.exclude_patterns]
            all_docs = [
                d for d in all_docs if not any(r.search(str(d.file_path)) for r in exclude_regexes)
            ]

        if max_pages is not None:
            all_docs = all_docs[:max_pages]

        log.info(
            "found_local_documents",
            count=len(all_docs),
            path=str(base_path),
        )

        # Yield documents
        for parsed in all_docs:
            try:
                doc = self._to_crawled_document(parsed, source, base_path)
                yield doc
            except Exception as e:
                log.warning(
                    "failed_to_convert_document",
                    file=str(parsed.file_path),
                    error=str(e),
                )

        log.info(
            "local_crawl_complete",
            source_id=str(source.id),
            documents=len(all_docs),
        )
