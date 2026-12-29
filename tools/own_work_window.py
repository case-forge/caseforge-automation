from __future__ import annotations

import datetime as dt

OWN_WORK_WINDOW_MINUTES = 60


def within_window(made_utc: dt.datetime | str, now: dt.datetime | None = None) -> bool:
    if isinstance(made_utc, str):
        try:
            made_utc = dt.datetime.fromisoformat(made_utc.strip().replace("Z", "+00:00"))
        except ValueError:
            return False
    if not isinstance(made_utc, dt.datetime):
        return False
    if made_utc.tzinfo is None:
        made_utc = made_utc.replace(tzinfo=dt.timezone.utc)
    now = now or dt.datetime.now(dt.timezone.utc)
    age = now - made_utc
    return dt.timedelta(0) <= age <= dt.timedelta(minutes=OWN_WORK_WINDOW_MINUTES)
