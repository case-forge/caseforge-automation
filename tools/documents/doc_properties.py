from __future__ import annotations

import datetime as dt
import io
from pathlib import Path
from typing import Any

AUTHOR_ENV = "CASEFORGE_DOC_AUTHOR"
DEFAULT_AUTHOR = "CaseForge"
PYTHON_DOCX_TEMPLATE_DATE = dt.datetime(2013, 12, 23, 23, 15, tzinfo=dt.timezone.utc)


def author() -> str:
    try:
        from firm_profile import box_setting
    except ImportError:
        from tools.firm_profile import box_setting
    return (box_setting(AUTHOR_ENV) or "").strip() or DEFAULT_AUTHOR


def moment_on(day: dt.date | None = None, *, now: dt.datetime | None = None) -> dt.datetime:
    try:
        from london_time import LONDON
    except ImportError:
        from tools.london_time import LONDON
    current = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    local = current.astimezone(LONDON)
    if day is None or day == local.date():
        return current
    return dt.datetime.combine(day, local.timetz().replace(tzinfo=None), tzinfo=LONDON).astimezone(dt.timezone.utc)


def _is_template_date(value: Any) -> bool:
    return value is None or abs((value.replace(tzinfo=value.tzinfo or dt.timezone.utc) - PYTHON_DOCX_TEMPLATE_DATE).total_seconds()) < 3600


def stamp(document: Any, *, when: dt.datetime | None = None, created: bool = False) -> Any:
    props = document.core_properties
    moment = (when or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc).replace(microsecond=0)
    name = author()
    props.author = name
    props.last_modified_by = name
    props.modified = moment
    if created or _is_template_date(props.created):
        props.created = moment
    return document


def stamp_file(path: str | Path, *, when: dt.datetime | None = None, created: bool = False) -> None:
    import docx

    document = docx.Document(str(path))
    stamp(document, when=when, created=created)
    document.save(str(path))


def stamp_bytes(data: bytes, *, when: dt.datetime | None = None, created: bool = False) -> bytes:
    import docx

    document = docx.Document(io.BytesIO(data))
    stamp(document, when=when, created=created)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
