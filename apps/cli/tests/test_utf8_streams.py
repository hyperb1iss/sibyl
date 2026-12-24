"""The CLI reads and writes UTF-8 even where the locale names another encoding."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

RUN = "from sibyl_cli.entrypoint import main; main()"


def _run(tmp_path: Path, script: str, *args: str, stdin: bytes = b"") -> str:
    """Run with the streams Windows gives a redirected process: cp1252, strict."""
    environ = {
        **{key: value for key, value in os.environ.items() if not key.startswith("SIBYL_")},
        "HOME": str(tmp_path),
        "PYTHONIOENCODING": "cp1252",
        "PYTHONUTF8": "0",
    }
    result = subprocess.run(
        [sys.executable, "-c", script, *args],
        env=environ,
        input=stdin,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    return result.stdout.decode("utf-8")


def test_a_check_mark_prints_to_a_stream_that_cannot_hold_one(tmp_path: Path) -> None:
    create = ("config", "context", "create", "café", "--server", "http://127.0.0.1:9")

    assert "✓ Created context 'café'" in _run(tmp_path, RUN, *create)


def test_piped_text_keeps_its_letters(tmp_path: Path) -> None:
    script = (
        "from sibyl_cli import main as cli\n"
        "from sibyl_cli.common import read_content_file\n"
        "cli.app = lambda: print(ascii(read_content_file('-')))\n"
        "cli.main()\n"
    )

    assert _run(tmp_path, script, stdin="café → tea".encode()).strip() == ascii("café → tea")
