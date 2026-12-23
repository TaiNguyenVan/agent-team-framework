"""Read JSON files that people write by hand, often on Windows."""
from __future__ import annotations

from pathlib import Path


def read_json_text(path: Path | str) -> str:
    """Text of a JSON (or JSON Lines) file the user may have saved on Windows.

    A UTF-8 byte order mark, which Windows PowerShell 5.1 and some editors
    write, is dropped. A file in another encoding (such as the UTF-16 that
    ``Out-File`` writes) raises ValueError saying to save it as UTF-8.
    """
    data = Path(path).read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ValueError(f"{path} is UTF-16; save it as UTF-8")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path} is not UTF-8 ({exc}); save it as UTF-8") from exc
