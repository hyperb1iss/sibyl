"""Tell what an agent wrote from what Sibyl told it.

An agent copies recalled text into its own notes, and Codex distills notes from
tool output, so an import can meet Sibyl's answers again and store them as new
evidence. This module takes out only what Sibyl's own rendering proves: an
entry that names a memory by type and ID and carries that memory's text, in the
two forms ``sibyl context`` prints. A mention of Sibyl, a memory ID on its own,
and a paraphrase are the agent's words and stay.

``sibyl show`` and complete procedures in the compact form print a memory's text
with nothing to mark where it ends, so those are not recognized.
"""

from __future__ import annotations

import re

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_ID = rf"(?:(?:[a-z][a-z_]*[:_])?{_UUID}|[a-z][a-z_]*_[0-9a-f]{{12}})"

# `- **Title** (decision) `decision_0123456789ab` _updated=2026-01-01_`
_ENTRY = re.compile(
    rf"^(?P<indent>\s*)[-*] \*\*.+\*\* \([a-z][a-z_]*(?: · [^()]+)?\) `{_ID}`(?: _.+_)?\s*$"
)
# The lines under an entry. Only `Memory` carries the recalled text.
_DETAIL = re.compile(
    r"^(?P<indent>\s+)[-*] (?P<label>Memory|Related|Source-reported trajectory outcome):"
    r"(?P<text>.*)$"
)
_FENCE = re.compile(r"^(`{3,})markdown\s*$")
# `<id> decision as_of=2026-01-01T00:00:00Z | Title | text`
_COMPACT_ENTRY = re.compile(
    rf"^\s*(?:[-*] )?{_ID} [a-z][a-z_]* (?:[^|]* )?as_of=\d{{4}}-\d\d-\d\d[^|]* \| [^|]+ \| \S.*$"
)
_PACK_TITLE = "# Sibyl Context Pack: "
_PACK_FIELDS = ("Intent: ", "Layer: ", "Query: ", "Domain: ", "Project: ", "Scope: ")
_PACK_TRAILER = re.compile(
    r"^_(?:Hint: Use this as the working context pack\.|Trimmed to ~\d+ tokens;"
    r"|Procedures omitted by content limit;).*_\s*$"
)


def split_recalled(text: str) -> tuple[str, int]:
    """The agent's own text, and how many recalled memories were taken out of it.

    Text with nothing recalled in it comes back exactly as it was given.
    """
    lines = text.split("\n")
    # None stands where something was taken out.
    kept: list[str | None] = []
    recalled = index = 0
    in_pack = False
    while index < len(lines):
        line = lines[index]
        end = _pack_header_end(lines, index)
        if end is not None:
            in_pack = True
        elif in_pack and _PACK_TRAILER.match(line):
            end = index + 1
        elif _COMPACT_ENTRY.match(line):
            end = index + 1
            recalled += 1
        elif entry := _ENTRY.match(line):
            end = _entry_end(lines, index, len(entry["indent"]))
            # A title and an ID alone are a pointer an agent may well have
            # written, unless they sit in a pack quoted from its first line.
            if end is None and in_pack:
                end = index + 1
            recalled += end is not None
        else:
            in_pack = in_pack and (not line.strip() or line.startswith("## "))
        kept.append(line if end is None else None)
        index = index + 1 if end is None else end
    if None not in kept:
        return text, 0
    return _join(kept), recalled


def _pack_header_end(lines: list[str], start: int) -> int | None:
    if not lines[start].startswith(_PACK_TITLE):
        return None
    end = start + 1
    while end < len(lines) and lines[end].startswith(_PACK_FIELDS):
        end += 1
    # A title alone can be quoted in prose; the fields under it cannot.
    return end if end >= start + 3 else None


def _entry_end(lines: list[str], start: int, indent: int) -> int | None:
    """The line after an entry, or None when it carries no memory's text."""
    end = start + 1
    has_text = False
    text_column = 0
    while end < len(lines):
        line = lines[end]
        depth = len(line) - len(line.lstrip())
        if (detail := _DETAIL.match(line)) and depth > indent:
            end += 1
            text_column = depth + 2
            if detail["label"] == "Memory":
                closed = end if detail["text"].strip() else _fenced_end(lines, end)
                if closed is None:
                    break
                end = closed
                has_text = True
        elif text_column and line.strip() and depth >= text_column:
            # The rest of the detail above, wrapped.
            end += 1
        else:
            break
    return end if has_text else None


def _fenced_end(lines: list[str], start: int) -> int | None:
    """The line after a procedure's fenced body, which follows a blank line."""
    while start < len(lines) and not lines[start].strip():
        start += 1
    fence = _FENCE.match(lines[start]) if start < len(lines) else None
    if fence is None:
        return None
    try:
        return lines.index(fence[1], start + 1) + 1
    except ValueError:
        return None


def _join(kept: list[str | None]) -> str:
    """Rejoin what was kept, without the gaps and headings left with nothing under them."""
    own: list[str] = []
    after_removal = False
    for index, line in enumerate(kept):
        if line is None or (line.startswith("## ") and _only_recalled_below(kept, index)):
            after_removal = True
        elif line.strip():
            own.append(line)
            after_removal = False
        elif not after_removal or (own and own[-1].strip()):
            own.append(line)
    return "\n".join(own).strip()


def _only_recalled_below(kept: list[str | None], heading: int) -> bool:
    removed = False
    for line in kept[heading + 1 :]:
        if line is None:
            removed = True
        elif line.strip():
            return removed and line.startswith(("# ", "## "))
    return removed
