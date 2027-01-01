from __future__ import annotations

import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

SOURCE_URL = "https://www.gov.uk/bank-holidays.json"
DIVISION = "england-and-wales"
SNAPSHOT = Path(__file__).with_name("bank_holidays.json")
YEARS_AHEAD = 5


def _state_path() -> Path:
    base = os.environ.get("CASEFORGE_STATE_DIR") or str(Path.home() / ".local" / "state" / "caseforge")
    return Path(base) / "bank-holidays.json"


def _read(path: Path) -> list[dict[str, str]]:
    try:
        events = json.loads(path.read_text(encoding="utf-8")).get("events", [])
    except (OSError, ValueError):
        return []
    return [e for e in events if isinstance(e, dict) and e.get("date") and e.get("title")]


def easter_sunday(year: int) -> dt.date:
    a, b, c = year % 19, year // 100, year % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    w = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * w) // 451
    month, day = divmod(h + w - 7 * m + 114, 31)
    return dt.date(year, month, day + 1)


def worked_out(year: int) -> dict[str, str]:
    def monday_on_or_after(day: dt.date) -> dt.date:
        return day + dt.timedelta(days=-day.weekday() % 7)

    sunday = easter_sunday(year)
    days = {
        sunday - dt.timedelta(days=2): "Good Friday",
        sunday + dt.timedelta(days=1): "Easter Monday",
        monday_on_or_after(dt.date(year, 5, 1)): "Early May bank holiday",
        monday_on_or_after(dt.date(year, 5, 25)): "Spring bank holiday",
        monday_on_or_after(dt.date(year, 8, 25)): "Summer bank holiday",
    }
    fixed = [(dt.date(year, 1, 1), "New Year\u2019s Day"), (dt.date(year, 12, 25), "Christmas Day"), (dt.date(year, 12, 26), "Boxing Day")]
    days.update({day: name for day, name in fixed if day.weekday() < 5})
    for day, name in fixed:
        if day.weekday() >= 5:
            while day.weekday() >= 5 or day in days:
                day += dt.timedelta(days=1)
            days[day] = f"{name} (substitute)"
    return {day.isoformat(): name for day, name in sorted(days.items())}


def holidays(today: dt.date | None = None) -> dict[str, str]:
    events = _read(_state_path()) or _read(SNAPSHOT)
    listed = {str(e["date"]): str(e["title"]) for e in events}
    if today is None:
        from london_time import london_today

        today = london_today()
    this_year = today.year
    last = int(max(listed)[:4]) if listed else this_year - 2
    for year in range(last + 1, this_year + YEARS_AHEAD + 1):
        listed.update(worked_out(year))
    return listed


def name_on(day: dt.date | str) -> str:
    return holidays().get(day.isoformat() if isinstance(day, dt.date) else str(day)[:10], "")


def between(first: dt.date | str, last: dt.date | str) -> dict[str, str]:
    lo, hi = str(first)[:10], str(last)[:10]
    return {d: n for d, n in sorted(holidays().items()) if lo <= d <= hi}


def refresh(fetch: Any = None) -> int:
    from atomic_json import atomic_write_json

    if fetch is None:
        with urllib.request.urlopen(SOURCE_URL, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    else:
        payload = fetch()
    events = [
        {"date": e["date"], "title": e["title"] + (" (substitute)" if "ubstitute" in str(e.get("notes", "")) else "")}
        for e in payload[DIVISION]["events"]
    ]
    if len(events) < 20:
        raise ValueError("too few bank holidays in the answer; the old copy is kept")
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"source": SOURCE_URL, "division": DIVISION, "events": events})
    return len(events)


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--refresh":
        print(f"bank holidays: {refresh()} events")
        return 0
    for arg in argv:
        print(name_on(arg) or "-")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main(sys.argv[1:]))
