from __future__ import annotations

import datetime as dt
import re
from typing import Any

from onboarding.pipeline import Context

PREFIX = "hearing:"


def london_today() -> dt.date:
    from zoneinfo import ZoneInfo

    return dt.datetime.now(ZoneInfo("Europe/London")).date()


def is_working_day(day: dt.date) -> bool:
    from vergil.hearings import working_days_between

    return working_days_between(day - dt.timedelta(days=1), day) == 1


def add_working_days(start: dt.date, days: int) -> dt.date:
    day, counted = start, 0
    while counted < days:
        day += dt.timedelta(days=1)
        if is_working_day(day):
            counted += 1
    return day


def previous_working_day(day: dt.date) -> dt.date:
    day -= dt.timedelta(days=1)
    while not is_working_day(day):
        day -= dt.timedelta(days=1)
    return day


def is_live(hearing: dict[str, Any]) -> bool:
    status = str(hearing.get("status") or "scheduled").strip().lower()
    review = str(hearing.get("review_state") or "ok").strip().lower()
    return status == "scheduled" and review != "dismissed"


def _order_key(hearing: dict[str, Any]) -> tuple[Any, ...]:
    time = str(hearing.get("hearing_time") or "").strip() or "99:99"
    try:
        hid = int(hearing.get("hearing_id") or 0)
    except (TypeError, ValueError):
        hid = 0
    return (date_of(hearing) or dt.date.max, time, hid)


def ordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted((h for h in rows if is_live(h)), key=_order_key)


def _read(ctx: Context) -> list[dict[str, Any]]:
    from hearing_calendar import hearing_store

    return ordered(hearing_store.list_hearings("2000-01-01", "2100-12-31", matter_id=int(ctx.matter_id)))


def all_hearings(ctx: Context) -> list[dict[str, Any]]:
    return ctx.cached("matter-hearings", lambda: _read(ctx))


def instance(hearing: dict[str, Any]) -> str:
    return f"{PREFIX}{hearing['hearing_id']}"


_EX_PARTE_RE = re.compile(r"ex[\s-]*parte|without\s+notice", re.I)


def is_ex_parte(hearing: dict[str, Any]) -> bool:
    return hearing.get("notice") == "without notice" or bool(_EX_PARTE_RE.search(str(hearing.get("hearing_type") or "")))


def date_of(hearing: dict[str, Any]) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(hearing.get("hearing_date") or "")[:10])
    except ValueError:
        return None


def last_date_of(hearing: dict[str, Any]) -> dt.date | None:
    from hearing_calendar import hearing_dates as hd

    return hd.last_day(hearing) or date_of(hearing)


def upcoming(ctx: Context, today: dt.date | None = None) -> list[dict[str, Any]]:
    today = today or london_today()
    return [h for h in ordered(all_hearings(ctx)) if (last_date_of(h) or dt.date.min) >= today]


def past(ctx: Context, today: dt.date | None = None) -> list[dict[str, Any]]:
    today = today or london_today()
    return [h for h in ordered(all_hearings(ctx)) if date_of(h) and (last_date_of(h) or date_of(h)) < today]


def next_hearing(ctx: Context, today: dt.date | None = None) -> dict[str, Any] | None:
    found = upcoming(ctx, today)
    return found[0] if found else None


def chosen_time(ctx: Context, today: dt.date | None = None) -> str:
    try:
        nearest = next_hearing(ctx, today or london_today())
    except Exception:
        return ""
    found = str((nearest or {}).get("hearing_time") or "").strip()[:5]
    return found if re.fullmatch(r"\d{2}:\d{2}", found) else ""


def no_hearing(ctx: Context, today: dt.date | None = None) -> str:
    if upcoming(ctx, today):
        return ""
    held = past(ctx, today)
    if held:
        return f"No upcoming hearing is listed; the last was on {long_date(held[-1])}."
    return "No hearing is listed yet."


def counsel_booked(hearing: dict[str, Any]) -> bool:
    return bool(str(hearing.get("counsel") or "").strip())


def long_date(hearing: dict[str, Any]) -> str:
    from hearing_calendar import hearing_dates as hd

    day = date_of(hearing)
    return hd.long_label(hearing) if day else str(hearing.get("hearing_date") or "")


def date_label(hearing: dict[str, Any]) -> str:
    from hearing_calendar import hearing_dates as hd

    return hd.folder_label(hearing)


def folder_name(ctx: Context, hearing: dict[str, Any]) -> str:
    from hearing_calendar import hearing_dates as hd

    return hd.folder_name(hearing, ctx.surname)


def hearing_folder(ctx: Context, hearing: dict[str, Any]) -> str:
    from onboarding.pipeline import court_common as cc

    day = date_of(hearing)
    from hearing_calendar import hearing_dates as hd

    iso = hd.folder_label(hearing)
    found = [n for n in cc.folder_names(ctx) if day and (kind := cc.kind_of(n)).kind == "hearing" and kind.date == day]
    found.sort(key=lambda name: 0 if name.startswith(iso) else 1 if re.match(r"\d{4}-\d{2}-\d{2} hearing", name, re.I) else 2)
    return f"{ctx.folder_path}/{found[0]}" if found else ""


def by_instance(ctx: Context, key: str) -> dict[str, Any] | None:
    return next((h for h in all_hearings(ctx) if instance(h) == key), None)


FOLDER_FLAG = "The hearing date was taken from the hearing folder, not the hearing calendar: check it before sending."


def chosen_hearing(ctx: Context, today: dt.date | None = None) -> tuple[str, str, str]:
    from onboarding.pipeline import court_common as cc

    today = today or london_today()
    try:
        nearest = next_hearing(ctx, today)
    except Exception:
        return "", "", "The hearing calendar could not be read, so the hearing date is not known."
    if nearest is not None and date_of(nearest):
        return long_date(nearest), "calendar", ""
    folder_day = cc.hearing_folder_date(ctx)
    if folder_day and folder_day > today:
        return cc.long_day(folder_day), "folder", ""
    if folder_day:
        return "", "", f"No upcoming hearing is on the hearing calendar, and the newest hearing folder ({cc.long_day(folder_day)}) is not in the future."
    return "", "", "The hearing date is not on record."
