from __future__ import annotations

import calendar
import datetime as dt
from typing import Iterable

OPENING, COURT_OUTCOME, CLOSING = "opening", "court-outcome", "closing"
WEEK_DAYS = 7
MAX_NOTE_GAP_MONTHS = 6


def add_months(value: dt.date, months: int) -> dt.date:
    index = value.month - 1 + months
    year, month = value.year + index // 12, index % 12 + 1
    return dt.date(year, month, min(value.day, calendar.monthrange(year, month)[1]))


def closing_anchor(last_order: dt.date | None, notes: Iterable[dt.date] = ()) -> dt.date | None:
    ordered = sorted(set(notes))
    if last_order is None:
        if not ordered:
            return None
        anchor, ordered = ordered[0], ordered[1:]
    else:
        anchor = last_order
    for note in ordered:
        if note <= anchor:
            continue
        if note > add_months(anchor, MAX_NOTE_GAP_MONTHS):
            break
        anchor = note
    return anchor


def latest_allowed(kind: str, *, arrival: dt.date | None = None, hearing: dt.date | None = None,
                   last_order: dt.date | None = None, notes: Iterable[dt.date] = ()) -> dt.date | None:
    if kind == OPENING:
        return arrival + dt.timedelta(days=WEEK_DAYS) if arrival else None
    if kind == COURT_OUTCOME:
        return hearing + dt.timedelta(days=WEEK_DAYS) if hearing else None
    if kind == CLOSING:
        anchor = closing_anchor(last_order or hearing, notes)
        return add_months(anchor, 1) if anchor else None
    raise ValueError(f"Unknown letter kind {kind!r}.")


def letter_date(kind: str, today: dt.date, **anchors) -> tuple[dt.date, dt.date | None]:
    cap = latest_allowed(kind, **anchors)
    return (min(today, cap) if cap else today), cap


def earliest_allowed(kind: str, *, arrival: dt.date | None = None, hearing: dt.date | None = None,
                     last_order: dt.date | None = None, notes: Iterable[dt.date] = ()) -> dt.date | None:
    if kind == OPENING:
        return arrival
    if kind == COURT_OUTCOME:
        return hearing
    if kind == CLOSING:
        return closing_anchor(last_order or hearing, notes)
    raise ValueError(f"Unknown letter kind {kind!r}.")


def chosen_date(kind: str, chosen: dt.date, today: dt.date, **anchors) -> dt.date:
    if chosen > today:
        raise ValueError("A letter cannot be dated in the future.")
    cap = latest_allowed(kind, **anchors)
    if cap and chosen > cap:
        raise ValueError(f"This letter cannot carry a date after {cap.day} {cap.strftime('%B %Y')}.")
    floor = earliest_allowed(kind, **anchors)
    if floor and chosen < floor:
        raise ValueError(f"This letter cannot be dated before {floor.day} {floor.strftime('%B %Y')}.")
    return chosen


def date_range(kind: str, today: dt.date, **anchors) -> dict[str, str]:
    default, _cap = letter_date(kind, today, **anchors)
    floor = earliest_allowed(kind, **anchors)
    cap = latest_allowed(kind, **anchors)
    top = min(today, cap) if cap else today
    return {"default": default.isoformat(), "min": floor.isoformat() if floor else "", "max": top.isoformat()}
