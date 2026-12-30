"""Which files in the folder of an embedded database count.

Up to Sibyl 1.10 the engine of SDK 2.0 kept them in the folder itself. The engine of SDK
3.0 can't read those, so its files are in a folder of their own beside them. The old ones
stay after the conversion, and an earlier release can still write to them.
"""

from __future__ import annotations

from pathlib import Path

NEW_FOLDER = "surrealdb-4"
OLD_FILES = ("clog", "manifest")
_NOTE = "converted-from"


class EmbeddedFilesError(RuntimeError):
    """Sibyl doesn't open the database as it is. The message says why, and what to do."""


def is_to_convert(folder: Path) -> bool:
    """Whether the database is in the old files only."""
    new = folder / NEW_FOLDER
    if not (folder / "clog").is_dir():
        return False
    if not new.exists() or not any(new.iterdir()):
        return True
    if _noted(new) == _length(folder):
        return False
    old = " and ".join(OLD_FILES)
    raise EmbeddedFilesError(
        f"There are two databases in {folder}, and Sibyl can't bring them together. One is in "
        f"{NEW_FOLDER}, which Sibyl converted. The other is in {old}: an earlier release has "
        "saved something there since.\n\n"
        f"To go on with the converted one, move {old} to another place. To go on with what the "
        f"earlier release saved, move {NEW_FOLDER} to another place. Sibyl then converts the "
        "old files again."
    )


def note_conversion(folder: Path, new: Path) -> None:
    """Write down in the new files which state of the old ones they are made from."""
    (new / _NOTE).write_text(str(_length(folder)))


def _noted(new: Path) -> int | None:
    try:
        return int((new / _NOTE).read_text())
    except (FileNotFoundError, ValueError):
        return None


def _length(folder: Path) -> int:
    """How long the old log is. Its engine appends to it whatever it saves."""
    return sum(file.stat().st_size for file in (folder / "clog").iterdir())


__all__ = ["NEW_FOLDER", "OLD_FILES", "EmbeddedFilesError", "is_to_convert", "note_conversion"]
