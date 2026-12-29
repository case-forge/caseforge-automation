from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")


def london_now() -> dt.datetime:
    return dt.datetime.now(LONDON)


def london_today() -> dt.date:
    return london_now().date()


def parse_utc(value: object) -> dt.datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def london_date_of_utc(value: str) -> str:
    parsed = parse_utc(value)
    return parsed.astimezone(LONDON).date().isoformat() if parsed else ""
