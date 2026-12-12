from __future__ import annotations

import datetime as dt
import re
from typing import Any

ROUTES = ("c100", "fl401")

OPS_CHANGE_LOG_EXCLUDED = {"portal_case_numbers": "the portal case number of each application, one row per matter and application; the row keeps who saved it and when, and the number is re-pastable from the portal"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS portal_case_numbers (
    matter_id TEXT NOT NULL,
    route TEXT NOT NULL,
    case_number TEXT NOT NULL,
    saved_by TEXT NOT NULL DEFAULT '',
    saved_utc TEXT NOT NULL,
    PRIMARY KEY (matter_id, route)
)
"""


class CaseNumberError(ValueError):
    pass


def digits(text: Any) -> str:
    found = re.sub(r"\D", "", str(text or ""))
    return found if len(found) == 16 else ""


def dashed(number: str) -> str:
    return "-".join(number[i : i + 4] for i in range(0, 16, 4)) if len(number) == 16 else number


def _clean_matter(matter_id: Any) -> str:
    key = str(matter_id or "").strip()
    if not key.isdigit():
        raise CaseNumberError("matter_id must be a matter number")
    return key


def get(matter_id: Any, *, db_path: Any = None) -> dict[str, str]:
    import ops_db

    key = _clean_matter(matter_id)
    with ops_db.connect(db_path) as conn:
        conn.execute(_SCHEMA)
        rows = conn.execute("SELECT route, case_number FROM portal_case_numbers WHERE matter_id = ?", (key,)).fetchall()
    return {str(r[0]): dashed(str(r[1])) for r in rows if str(r[0]) in ROUTES}


def save(matter_id: Any, route: str, case_number: Any, by: str = "", *, db_path: Any = None, now: dt.datetime | None = None) -> dict[str, str]:
    import ops_db

    key = _clean_matter(matter_id)
    if route not in ROUTES:
        raise CaseNumberError(f"route must be one of {ROUTES}")
    text = str(case_number or "").strip()
    number = digits(text)
    if text and not number:
        raise CaseNumberError("a portal case number is 16 digits")
    when = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with ops_db.connect(db_path) as conn:
        conn.execute(_SCHEMA)
        if not number:
            conn.execute("DELETE FROM portal_case_numbers WHERE matter_id = ? AND route = ?", (key, route))
        else:
            other = next(r for r in ROUTES if r != route)
            clash = conn.execute("SELECT 1 FROM portal_case_numbers WHERE matter_id = ? AND route = ? AND case_number = ?", (key, other, number)).fetchone()
            if clash:
                raise CaseNumberError(f"that number is already saved as this matter's {other.upper()}: a C100 and an FL401 have different numbers")
            conn.execute(
                "INSERT INTO portal_case_numbers (matter_id, route, case_number, saved_by, saved_utc) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(matter_id, route) DO UPDATE SET case_number = excluded.case_number, saved_by = excluded.saved_by, saved_utc = excluded.saved_utc",
                (key, route, number, str(by or "")[:120], when),
            )
    return get(key, db_path=db_path)
