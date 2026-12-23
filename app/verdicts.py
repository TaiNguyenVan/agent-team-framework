"""Read a test or QA step's verdict from its answer.

Gate steps of a workflow's fix loop (see ``FixLoop`` in app/workflows.py)
are asked to end with ``VERDICT: PASS`` or ``VERDICT: FAIL``. QA prompts
also ask for GO, GO WITH RISKS or NO-GO, so NO-GO counts as a failure when
no VERDICT line is found. An answer with neither counts as no verdict, which
the workflow treats like a pass, as it did before the fix loop existed.
"""
from __future__ import annotations

import re

PASS = "pass"
FAIL = "fail"

VERDICT_INSTRUCTION = (
    "End your answer with one last line that is exactly `VERDICT: PASS` or `VERDICT: FAIL`. "
    "Write FAIL when a test or check you ran failed, or when the change does not meet the "
    "acceptance criteria; the Developer then gets your report and fixes the code, so say "
    "exactly what failed and how to reproduce it. Write PASS otherwise, also when you could "
    "only plan tests, and say above the verdict what was not checked."
)

_VERDICT = re.compile(r"\bVERDICT\b[\s*_`:]*\b(PASS|FAIL)\b", re.IGNORECASE)
# Upper case only, so ordinary words such as "go" in a sentence never count.
_GO = re.compile(r"\b(NO[- ]GO|GO WITH RISKS|GO)\b")
_GO_TAIL_LINES = 5


def has_verdict_line(text: str | None) -> bool:
    """Whether the answer has an explicit ``VERDICT: PASS|FAIL`` line.

    Unlike parse_verdict, GO / NO-GO does not count: the eval uses this to
    measure how reliably a model follows VERDICT_INSTRUCTION.
    """
    return bool(text and _VERDICT.search(text))


def parse_verdict(text: str | None) -> str | None:
    """``"pass"``, ``"fail"``, or None when the answer gives no verdict.

    The last ``VERDICT:`` line wins. Without one, the last GO / GO WITH
    RISKS / NO-GO in the last few non-empty lines is used.
    """
    if not text:
        return None
    matches = _VERDICT.findall(text)
    if matches:
        return FAIL if matches[-1].upper() == "FAIL" else PASS
    lines = [line for line in text.splitlines() if line.strip()]
    tail = "\n".join(lines[-_GO_TAIL_LINES:])
    found = _GO.findall(tail)
    if not found:
        return None
    return FAIL if found[-1].startswith("NO") else PASS
