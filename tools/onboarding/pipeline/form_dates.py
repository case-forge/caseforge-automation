from __future__ import annotations

import datetime as dt
import io
import re
import time
from typing import Callable

_CACHE: dict[tuple[str, str], tuple[float, dt.date | None]] = {}
CACHE_SECONDS = 600.0

_TRUTH_RE = re.compile(r"(?i)statement\s+of\s+truth")
_BOXES_RE = re.compile(r"(?is)Day\s+Month\s+Year(.{0,400})")
_WRITTEN_RE = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")


def _date(day: str, month: str, year: str) -> dt.date | None:
    try:
        return dt.date(int(year), int(month), int(day))
    except ValueError:
        return None


def statement_of_truth_date(text: str) -> dt.date | None:
    for match in reversed(list(_TRUTH_RE.finditer(text or ""))):
        after = text[match.end(): match.end() + 2500]
        boxes = _BOXES_RE.search(after)
        if boxes:
            digits = re.findall(r"\d", re.split(r"(?i)full\s+name", boxes.group(1))[0])
            if len(digits) >= 8:
                found = _date("".join(digits[0:2]), "".join(digits[2:4]), "".join(digits[4:8]))
                if found:
                    return found
        written = _WRITTEN_RE.search(after[:1500])
        if written and _date(*written.groups()):
            return _date(*written.groups())
    return None


_FIELD_PARTS = ("DD", "MM", "YYYY")


def field_date(data: bytes) -> dt.date | None:
    from pypdf import PdfReader

    try:
        fields = PdfReader(io.BytesIO(data)).get_fields() or {}
    except Exception:
        return None
    values = {part: str((fields.get(f"Statement of truth signed date - {part}") or {}).get("/V") or "").strip() for part in _FIELD_PARTS}
    return _date(values["DD"], values["MM"], values["YYYY"]) if all(values.values()) else None


def pdf_text(data: bytes) -> str:
    import shutil
    import subprocess
    import tempfile

    exe = shutil.which("pdftotext")
    if not exe:
        return ""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(data)
        handle.flush()
        try:
            return subprocess.run([exe, "-layout", handle.name, "-"], capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            return ""


def form_date(data: bytes) -> dt.date | None:
    return field_date(data) or statement_of_truth_date(pdf_text(data))


def stale_dates(paths: list[str], today: dt.date, download: Callable[[str], bytes], *, version: Callable[[str], str] = lambda p: "") -> list[str]:
    out = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        if not name.lower().endswith(".pdf"):
            continue
        key = (path, version(path))
        hit = _CACHE.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            found = hit[1]
        else:
            try:
                found = form_date(download(path))
            except Exception:
                continue
            _CACHE[key] = (time.monotonic(), found)
        if found and found != today:
            out.append(f"{name} is dated {found:%d/%m/%Y}, not today: re-date the statement of truth before sending.")
    return out
