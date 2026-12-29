from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from onboarding.pipeline import REPO_ROOT_DIR, Context

CONFIG_PATH: Path | None = None
PORTAL_LOGIN_URL = "https://manage-case.platform.hmcts.net/"
PORTAL_NOTE = "takes applications only through the online portal, which only a person can use"
PORTAL_NOTICE_TITLE = "Use the online portal for this court"
PORTAL_FLAG_REASON = "Court takes applications only through the online portal: no court email"


def _rows(field: str, path: Path | None) -> list[dict[str, Any]] | None:
    from counsel import omni_list

    return omni_list.court_rules(field, path or CONFIG_PATH)


def _clean_match(row: dict[str, Any]) -> list[list[str]]:
    match = [[str(w).lower() for w in words if str(w).strip()] for words in row.get("match") or []]
    return [words for words in match if words]


def load(path: Path | None = None) -> list[dict[str, Any]]:
    out = []
    for row in _rows("portal_only", path) or []:
        name = " ".join(str(row.get("name") or "").split())
        match = _clean_match(row)
        if name and match:
            out.append({"name": name, "match": match})
    return out


class PortalCourtsUnreadable(RuntimeError):
    pass


def load_strict(path: Path | None = None) -> list[dict[str, Any]]:
    rows = _rows("portal_only", path)
    if rows is None:
        raise PortalCourtsUnreadable("the portal-only court list could not be read or is not the expected shape")
    courts = load(path)
    if len(courts) != len(rows):
        raise PortalCourtsUnreadable("the portal-only court list has an entry with no name or no words to match")
    return courts


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w]


def portal_court(court_name: str, *, path: Path | None = None, strict: bool = False) -> str:
    words = _words(court_name)
    for row in load_strict(path) if strict else load(path):
        for wanted in row["match"]:
            n = len(wanted)
            if any(words[i : i + n] == wanted for i in range(len(words) - n + 1)):
                return row["name"]
    return ""


def recorded_court(matter_id: str) -> str:
    try:
        from onboarding import matter_court

        return matter_court.recorded_court(matter_id)
    except Exception:
        return ""


def portal_matters(matter_ids: list[str], *, path: Path | None = None) -> set[str]:
    try:
        from documents.court_of_record import hearing_courts_for_matters, recorded_courts_for_matters

        courts: dict[str, set[str]] = {mid: {court} for mid, court in recorded_courts_for_matters(matter_ids).items()}
        for mid, names in hearing_courts_for_matters(matter_ids).items():
            courts.setdefault(mid, set()).update(names)
    except Exception:
        return set()
    return {mid for mid, names in courts.items() if any(portal_court(name, path=path) for name in names)}


def for_matter(ctx: Context) -> str:
    return ctx.cached("portal-court", lambda: portal_court(recorded_court(ctx.matter_id)))


def for_matter_strict(ctx: Context, *, path: Path | None = None) -> str:
    from onboarding import matter_court

    try:
        court = matter_court.recorded_court(ctx.matter_id)
    except Exception as exc:
        raise PortalCourtsUnreadable(f"the matter's court could not be read ({type(exc).__name__})") from exc
    return portal_court(court, path=path, strict=True)


def load_call_first(path: Path | None = None) -> list[dict[str, Any]]:
    out = []
    for row in _rows("call_first", path) or []:
        name = " ".join(str(row.get("name") or "").split())
        phone = " ".join(str(row.get("phone") or "").split())
        match = _clean_match(row)
        if name and phone and match:
            out.append({
                "name": name, "match": match, "phone": phone,
                "attendance": " ".join(str(row.get("attendance") or "").split()),
                "note": " ".join(str(row.get("note") or "").split()),
            })
    return out


def load_slow(path: Path | None = None) -> list[dict[str, Any]]:
    out = []
    for row in _rows("slow", path) or []:
        name = " ".join(str(row.get("name") or "").split())
        match = _clean_match(row)
        days = row.get("nudge_working_days")
        if name and match and isinstance(days, int) and not isinstance(days, bool) and days >= 1:
            out.append({"name": name, "match": match, "nudge_working_days": days, "note": " ".join(str(row.get("note") or "").split())})
    return out


def _entry_for(rows: list[dict[str, Any]], court_name: str) -> dict[str, Any] | None:
    words = _words(court_name)
    for row in rows:
        for wanted in row["match"]:
            n = len(wanted)
            if any(words[i : i + n] == wanted for i in range(len(words) - n + 1)):
                return row
    return None


def slow_court(court_name: str, *, path: Path | None = None) -> dict[str, Any] | None:
    return _entry_for(load_slow(path), court_name)


def hearing_and_case_number_known(matter_id: str) -> bool:
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT case_ref FROM matter_hearings WHERE matter_id = ? AND status <> 'vacated' "
                "AND hearing_date IS NOT NULL AND CAST(hearing_date AS TEXT) <> ''",
                (str(matter_id).strip(),),
            )
            refs = [str(r[0] or "").strip() for r in cur.fetchall()]
            if not refs:
                return False
            if any(refs):
                return True
            cur.execute(
                "SELECT 1 FROM matter_references WHERE matter_id = ? AND ref_type IN ('court_family', 'court_children') AND TRIM(ref_value) <> ''",
                (str(matter_id).strip(),),
            )
            return cur.fetchone() is not None
    except Exception:
        return False


def court_route_view(matter_id: str, *, path: Path | None = None) -> dict[str, Any]:
    row = call_first_court(recorded_court(matter_id), path=path)
    if not row:
        return {"call_first": None, "show": False, "called": False, "called_by": "", "called_at": ""}
    known = hearing_and_case_number_known(matter_id)
    mark = called_mark(matter_id)
    return {
        "call_first": {"name": row["name"], "phone": row["phone"], "note": row["note"], "attendance": row.get("attendance") or ""},
        "show": not known,
        "called": bool(mark), "called_by": (mark or {}).get("by", ""), "called_at": (mark or {}).get("at", ""),
    }


CALLED_STEP, CALLED_ON, CALLED_OFF = "court_email", "court-called", "court-called-undone"


def called_mark(matter_id: str, *, db_path: Any = None) -> dict[str, str] | None:
    from onboarding import pipeline as pl

    for e in pl.active_events(str(matter_id), limit=1000, db_path=db_path):
        if e["step"] != CALLED_STEP:
            continue
        if e.get("instance") == CALLED_ON:
            return {"by": str(e.get("by") or ""), "at": str(e.get("created_utc") or "")}
        if e.get("instance") == CALLED_OFF:
            return None
    return None


def set_called(matter_id: str, called: bool, by: str, *, db_path: Any = None) -> dict[str, Any]:
    from onboarding import pipeline as pl

    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        raise ValueError("matter_id must be a matter number")
    row = call_first_court(recorded_court(mid))
    if not row:
        raise ValueError("this matter is not at a call-first court")
    who = " ".join(str(by or "").split())[:60] or "unknown"
    pl.log_event(
        mid, CALLED_STEP, "info", f"Called {row['name']} court to book a hearing slot." if called else f"Un-ticked the call to {row['name']} court.",
        who, pl.get_mode(db_path=db_path), db_path=db_path, instance=CALLED_ON if called else CALLED_OFF,
    )
    return court_route_view(mid, path=None)


def call_first_court(court_name: str, *, path: Path | None = None) -> dict[str, Any] | None:
    return _entry_for(load_call_first(path), court_name)


def call_first_for_matter(ctx: Context) -> dict[str, Any] | None:
    return ctx.cached("call-first-court", lambda: call_first_court(recorded_court(ctx.matter_id)))


def call_first_line(row: dict[str, Any]) -> str:
    attendance = row.get("attendance")
    said = f". {attendance}" if attendance else "; no attendance is needed for a without-notice application."
    return f"Call {row['phone']} to book a hearing slot before sending{said} {row['note']}".strip()


def notify(ctx: Context, *, db_path: Any = None) -> None:
    try:
        import robot_notices

        portal = for_matter(ctx)
        if portal:
            robot_notices.add(
                "court_route", PORTAL_NOTICE_TITLE,
                f"{portal} {PORTAL_NOTE}. The forms are made to copy from. Use the online portal; a court email is drafted only if a person presses Draft the court email anyway.",
                matter_id=ctx.matter_id, client_name=ctx.client_name, dedupe_key=f"court-route:{ctx.matter_id}:portal:{portal}",
                db_path=db_path,
            )
            from vergil import auto_flags

            auto_flags.raise_flag(ctx.matter_id, PORTAL_FLAG_REASON, db_path=db_path)
    except Exception:
        return
