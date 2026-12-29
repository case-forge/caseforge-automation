from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import datetime as dt
from typing import Iterator


@dataclasses.dataclass(frozen=True)
class LetterOptions:
    letter_date: dt.date | None = None
    dated_today: bool = False
    bill: bool = True
    narrative: tuple[str, ...] = ()
    from_file: bool = False


_CURRENT: contextvars.ContextVar[LetterOptions] = contextvars.ContextVar("letter_options", default=LetterOptions())


def current() -> LetterOptions:
    return _CURRENT.get()


def parse_date(value: object) -> dt.date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("The date of the letter must be a real day, as YYYY-MM-DD.") from exc


@contextlib.contextmanager
def using(options: LetterOptions) -> Iterator[LetterOptions]:
    token = _CURRENT.set(options)
    try:
        yield options
    finally:
        _CURRENT.reset(token)
