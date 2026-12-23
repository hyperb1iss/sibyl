"""E2E test that a remembered memory keeps its original text."""

import pytest


@pytest.mark.cli
def test_remember_keeps_the_original_text(cli, unique_id) -> None:
    """The raw copy named in the receipt opens with `sibyl show`."""
    title = f"E2E raw copy {unique_id}"
    content = f"Raw content {unique_id}"

    remembered = cli.remember(title, content, kind="episode")
    assert remembered.success, f"Remember failed: {remembered.stderr}"
    receipt = remembered.json()
    assert receipt.get("name") == title
    assert receipt.get("metadata", {}).get("capture_surface") == "cli"

    shown = cli.run("show", f"raw_memory:{receipt['raw_memory_id']}", "--json")
    assert shown.success, f"Show failed: {shown.stderr}"
    raw = shown.json()
    assert raw["id"] == receipt["raw_memory_id"]
    assert raw["title"] == title
    assert raw["raw_content"] == content
    assert raw["capture_surface"] == "cli"
