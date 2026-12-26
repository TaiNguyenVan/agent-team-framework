"""The test case table of a run's result, as CSV or JSON.

The ``requirement-analysis`` workflow ends with a Markdown table of test
cases under a ``Test cases`` heading (columns ``TEST_CASE_COLUMNS`` in
app/workflows.py). ``GET /api/runs/{id}/test-cases.csv`` and
``/test-cases.json`` serve that table so it can be opened in a spreadsheet or
read by a test tool. Any result with such a table works, whatever workflow
wrote it.

The model writes the table, so the reader is forgiving: the heading may be
translated or numbered, extra spaces and a missing outer ``|`` are fine, and
``\\|`` is a ``|`` inside a cell. A table counts when its first column is
``ID`` (or ``#``) and its rows start with an id such as ``TC-01``.
"""
from __future__ import annotations

import csv
import io
import re

HEADING = re.compile(r"^\s{0,3}#{1,6}\s*(?:\d+[.)]?\s*)?(.*?)\s*#*\s*$")
TEST_CASE_HEADINGS = ("test case", "testcase", "ca kiểm thử", "kịch bản kiểm thử")
TEST_ID = re.compile(r"^`?(?:TC|T)[-_ ]?\d+", re.IGNORECASE)
SEPARATOR_CELL = re.compile(r"^:?-{2,}:?$")
# Excel and other spreadsheets run a cell that starts with one of these as a
# formula (CSV injection), and a test input such as "-3+4" would show as 1.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def split_row(line: str) -> list[str] | None:
    """Cells of one Markdown table row, or None when the line is no row."""
    text = line.strip()
    if "|" not in text:
        return None
    cells: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\" and i + 1 < len(text) and text[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if char == "|":
            cells.append("".join(current))
            current = []
        else:
            current.append(char)
        i += 1
    cells.append("".join(current))
    if text.startswith("|"):
        cells = cells[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        cells = cells[:-1]
    return [cell.strip() for cell in cells]


def _tables(lines: list[str]) -> list[tuple[int, list[str], list[list[str]]]]:
    """Every Markdown table: (line index, header, rows)."""
    found = []
    i = 0
    while i + 1 < len(lines):
        header = split_row(lines[i])
        separator = split_row(lines[i + 1])
        if (
            header
            and separator
            and len(separator) == len(header)
            and all(SEPARATOR_CELL.match(cell.replace(" ", "")) for cell in separator)
        ):
            rows = []
            j = i + 2
            while j < len(lines) and (row := split_row(lines[j])) is not None:
                rows.append(row)
                j += 1
            found.append((i, header, rows))
            i = j
        else:
            i += 1
    return found


def _is_test_table(header: list[str], rows: list[list[str]]) -> bool:
    ids = [row[0].strip("*` ") for row in rows if row and row[0].strip("*` ")]
    return (
        header[0].strip("*` ").lower() in ("id", "#", "tc", "test id", "mã")
        and bool(ids)
        and all(TEST_ID.match(cell) for cell in ids)
    )


def extract_test_cases(markdown: str) -> tuple[list[str], list[list[str]]] | None:
    """The test case table as (columns, rows), or None when there is none.

    Prefers the first test table after a "Test cases" heading; otherwise the
    first test table anywhere. Rows are padded or cut to the header's width.
    """
    lines = (markdown or "").splitlines()
    tables = [t for t in _tables(lines) if _is_test_table(t[1], t[2])]
    if not tables:
        return None
    headings = [
        i for i, line in enumerate(lines)
        if (m := HEADING.match(line)) and any(h in m.group(1).lower() for h in TEST_CASE_HEADINGS)
    ]
    chosen = tables[0]
    if headings:
        chosen = next((t for t in tables if t[0] > headings[0]), tables[0])
    _, header, rows = chosen
    width = len(header)
    rows = [(row + [""] * width)[:width] for row in rows]
    return header, rows


def _strip_code(cell: str) -> str:
    """`2*(3+4)` -> 2*(3+4): a cell that is all code loses its backticks."""
    if len(cell) >= 2 and cell.startswith("`") and cell.endswith("`") and cell.count("`") == 2:
        return cell[1:-1]
    return cell


def _safe(cell: str) -> str:
    # A lone "-" (no value) is shown as text by spreadsheets.
    return "'" + cell if cell.startswith(FORMULA_START) and cell != "-" else cell


def to_csv(columns: list[str], rows: list[list[str]]) -> str:
    """CSV with a UTF-8 byte order mark, so Excel shows Vietnamese text right.
    A cell that a spreadsheet would run as a formula gets a leading '."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([_safe(c) for c in columns])
    for row in rows:
        writer.writerow([_safe(_strip_code(cell)) for cell in row])
    return "\ufeff" + out.getvalue()


def to_records(columns: list[str], rows: list[list[str]]) -> list[dict[str, str]]:
    return [dict(zip(columns, (_strip_code(cell) for cell in row))) for row in rows]


def csv_filename(run: dict) -> str:
    run_id = re.sub(r"[^A-Za-z0-9_-]", "", str(run.get("id") or "")) or "run"
    return f"test-cases-{run_id}.csv"
