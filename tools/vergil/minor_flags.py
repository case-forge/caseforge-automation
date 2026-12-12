
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Callable

CHILD_FLAG = "child"
ADULT_AGE = 18

_REF_DATE = re.compile(r"^\s*(\d{2})(\d{2})(\d{2})/")


def parse_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return None


def age_on(dob: dt.date, on: dt.date) -> int:
    years = on.year - dob.year
    if (on.month, on.day) < (dob.month, dob.day):
        years -= 1
    return years


def start_date(company_reference: Any, created: Any) -> dt.date | None:
    match = _REF_DATE.match(str(company_reference or ""))
    if match:
        yy, mm, dd = (int(part) for part in match.groups())
        try:
            return dt.date(2000 + yy, mm, dd)
        except ValueError:
            pass
    return parse_date(created)


def was_child_at_start(dob: Any, company_reference: Any, created: Any) -> bool:
    born, began = parse_date(dob), start_date(company_reference, created)
    return bool(born and began and age_on(born, began) < ADULT_AGE)


Fetch = Callable[[list[int]], dict[int, dict[str, Any]]]


def fetch_matter_facts(matter_ids: list[int] | None) -> dict[int, dict[str, Any]]:
    ids = None if matter_ids is None else sorted({int(m) for m in matter_ids})
    if ids == []:
        return {}
    import clientdb_sql

    sql = (
        "SELECT m.matter_id AS matter_id, p.dob_iso AS dob, m.company_reference AS company_reference, "
        "m.created_utc AS created, m.closed_at AS closed_at "
        "FROM matters m LEFT JOIN people p ON p.person_id = m.primary_person_id"
    )
    if ids is not None:
        sql += f" WHERE m.matter_id IN ({', '.join(str(i) for i in ids)})"
    with clientdb_sql.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(sql)
        rows = clientdb_sql._rows_as_dicts(cursor)
    return {int(row["matter_id"]): row for row in rows}


def derived_flags(matter_ids: list[str], *, fetch: Fetch | None = None) -> dict[str, dict[str, bool]]:
    numeric = [int(m) for m in matter_ids if str(m).strip().isdigit()]
    if not numeric:
        return {}
    try:
        facts = (fetch or fetch_matter_facts)(numeric)
    except Exception:
        return {}
    return {
        str(matter_id): {CHILD_FLAG: True}
        for matter_id, row in facts.items()
        if was_child_at_start(row.get("dob"), row.get("company_reference"), row.get("created"))
    }
