"""The dashboard: a plain HTML page with its CSS and JavaScript.

The files live in ``app/static/`` so they can be edited as ordinary
HTML, CSS and JavaScript (no build step, no libraries, works offline).
``server.py`` serves the page at ``/`` and the files listed in
``STATIC_FILES`` at ``/static/<name>``; nothing else in the folder is
served.
"""

from __future__ import annotations

from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent / "static"

# File name -> content type. Only these names are served.
STATIC_TYPES = {
    "dashboard.css": "text/css; charset=utf-8",
    "dashboard.js": "text/javascript; charset=utf-8",
}


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


DASHBOARD_HTML = _read("dashboard.html")
DASHBOARD_CSS = _read("dashboard.css")
DASHBOARD_JS = _read("dashboard.js")

STATIC_FILES = {
    "dashboard.css": DASHBOARD_CSS,
    "dashboard.js": DASHBOARD_JS,
}


def static_file(name: str) -> tuple[str, str] | None:
    """``(text, content_type)`` for ``/static/<name>``, or None if unknown."""
    if name not in STATIC_FILES:
        return None
    return STATIC_FILES[name], STATIC_TYPES[name]
