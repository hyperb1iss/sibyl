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
        f"{NEW_FOLDER}. The other is in {old}, where an earlier release has written something "
        "since. It does that each time it starts, even if nobody saves anything.\n\n"
        f"If you saved nothing with the earlier release, go on with the one in {NEW_FOLDER}: move "
        f"{old} to another place. To go on with what the earlier release saved instead, move "
        f"{NEW_FOLDER} to another place. Sibyl then converts the old files again, without what "
        f"was saved in {NEW_FOLDER}."
    )


def ready_folder(folder: Path) -> None:
    """Refuse a database that is still to convert, and make the folder of a new one.

    For whoever opens the files. Only the start of a server converts them, and without this
    everybody else would find an empty database beside the old files.
    """
    if is_to_convert(folder):
        raise EmbeddedFilesError(
            f"The database in {folder} has the files of an earlier release. Start the server "
            "once, and it converts them. Then run this again."
        )
    # The engine lets everybody on the computer read a folder that it makes itself.
    (folder / NEW_FOLDER).mkdir(mode=0o750, parents=True, exist_ok=True)


def refuse_question_mark(folder: Path) -> None:
    """Refuse a database in a folder with a question mark in its path.

    Up to Sibyl 1.10 it was a character like any other. The engine of SDK 3.0 reads options after
    it, so it would open a new and empty database in another folder.
    """
    if (folder / "clog").is_dir():
        raise EmbeddedFilesError(
            f"Sibyl can't open the database in {folder} any more, because there is a question mark "
            "in its path. Rename that folder, and change the setting that names it: "
            "SIBYL_EMBEDDED_DATA_DIR, SIBYL_SURREAL_DATA_DIR or SIBYL_SURREAL_URL."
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


__all__ = [
    "NEW_FOLDER",
    "OLD_FILES",
    "EmbeddedFilesError",
    "is_to_convert",
    "note_conversion",
    "ready_folder",
    "refuse_question_mark",
]
