"""What a write_file call would change, for the approval card.

The user approves a diff against the file as it is now, not the whole new
content. The full content stays in the approval payload too, so nothing is
hidden; only the diff text is shortened when it is very long.
"""
from __future__ import annotations

import difflib
import os
from pathlib import Path
from typing import Any

# Above these the diff text is cut; the counts and the full content are kept.
DIFF_MAX_LINES = 400
DIFF_MAX_CHARS = 40_000
# An existing file larger than this is not read for a diff.
DIFF_MAX_OLD_BYTES = 2_000_000
CONTEXT_LINES = 3
NO_NEWLINE = "\\ No newline at end of file\n"


def _lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def _diff_lines(old: str, new: str, path: str, new_file: bool) -> list[str]:
    lines: list[str] = []
    for line in difflib.unified_diff(
        _lines(old),
        _lines(new),
        fromfile="/dev/null" if new_file else f"a/{path}",
        tofile=f"b/{path}",
        n=CONTEXT_LINES,
    ):
        if line.endswith("\n"):
            lines.append(line)
        else:
            # The last line of one side has no newline: say so, as git does.
            lines.append(line + "\n")
            lines.append(NO_NEWLINE)
    return lines


def _counts(lines: list[str]) -> tuple[int, int]:
    added = removed = 0
    for line in lines:
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def _truncate(lines: list[str]) -> tuple[str, bool, int]:
    kept: list[str] = []
    size = 0
    for line in lines:
        if len(kept) >= DIFF_MAX_LINES or size + len(line) > DIFF_MAX_CHARS:
            return "".join(kept), True, len(lines) - len(kept)
        kept.append(line)
        size += len(line)
    return "".join(kept), False, 0


def write_diff(target: Path, path: str, content: str, secret: bool = False) -> dict[str, Any]:
    """Describe how writing ``content`` to ``target`` changes it.

    ``path`` is the workspace-relative path shown in the diff headers.
    ``secret`` hides the current content of a secret file (.env, keys): the
    diff then shows only the new content, as if the file were new.

    Returns ``text`` (unified diff, maybe cut), ``added``/``removed`` line
    counts of the whole diff, ``new_file``, ``unchanged``, ``truncated`` and
    ``omitted_lines``, and a ``note`` when the diff cannot show everything.
    """
    path = path.replace("\\", "/")
    result: dict[str, Any] = {
        "format": "unified",
        "new_file": not target.exists(),
        "unchanged": False,
        "added": 0,
        "removed": 0,
        "truncated": False,
        "omitted_lines": 0,
        "note": None,
        "text": "",
    }
    old = ""
    shown_old = False
    if not result["new_file"]:
        size = target.stat().st_size
        result["old_size"] = size
        if secret:
            result["note"] = "Secret file: its current content is not shown, only the new content."
        elif size > DIFF_MAX_OLD_BYTES:
            result["note"] = (
                f"The current file is {size} bytes, too large to compare; "
                "the diff shows only the new content."
            )
        else:
            raw = target.read_bytes()
            if b"\0" in raw[:8192]:
                result["note"] = (
                    "The current file looks binary and will be replaced by text; "
                    "the diff shows only the new content."
                )
            else:
                shown_old = True
                try:
                    old = raw.decode("utf-8")
                except UnicodeDecodeError:
                    old = raw.decode("utf-8", errors="replace")
                    result["note"] = "The current file is not valid UTF-8; unreadable bytes show as \ufffd."
                # write_file writes in text mode, so compare without "\r".
                if "\r\n" in old:
                    old = old.replace("\r\n", "\n")
                    if os.name != "nt" and "\r" not in content:
                        result["note"] = "Line endings change from CRLF to LF."
        if old == content and result["note"] is None:
            result["unchanged"] = True
            return result
    lines = _diff_lines(old, content, path, new_file=not shown_old)
    result["added"], result["removed"] = _counts(lines)
    result["text"], result["truncated"], result["omitted_lines"] = _truncate(lines)
    return result
