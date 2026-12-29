from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

BLOCKED_NOTICE_KIND = "caseflow_step_blocked"
BACKLOG_NOTICE_KIND = "caseflow_backlog"
HEADER_KINDS = (BLOCKED_NOTICE_KIND, BACKLOG_NOTICE_KIND)
GRACE_MINUTES = 20
BACKLOG_AT = 5

GAVE_UP, LAST_RUN, NEEDS_PERSON, STILL_FAILING = "CF-AUTO-01", "CF-AUTO-02", "CF-AUTO-03", "CF-AUTO-04"
SEND_NOT_LEFT = "CF-SEND-01"
SEND_OVERDUE_MINUTES = 15

CODES: dict[str, tuple[str, str, str]] = {
    "CF-STMT-01": (
        "statement",
        "The witness statement still has placeholder text in it, usually the court heading (IN THE XXX FAMILY COURT) because the court was never set.",
        "Set the court on the client record, or press Clean statement on the Case flow tab: it looks the court up from the client's postcode. Then the email step goes on.",
    ),
    "CF-STMT-02": (
        "statement",
        "A person saved the statement as WS.SURNAME.docx and Case flow has not cleaned it, so it still has the referrer layout and heading.",
        "Press Clean statement on the Case flow tab. The person's copy is kept as WS.SURNAME.before-clean.docx first; nothing is replaced without it.",
    ),
    "CF-STMT-03": (
        "statement",
        "A signed witness statement is already in the client's documents, so Case flow will not make another.",
        "Check which statement is the right one. If the signed one is, nothing more is needed; if a new one is wanted, a person makes it.",
    ),
    "CF-STMT-04": (
        "statement",
        "A kept copy (WS.SURNAME.before-clean.docx) is already in Preliminary Docs, so the clean-up stopped rather than replace anything.",
        "Look at the two files. Remove or rename the old kept copy if the person's version is the one wanted, then press Clean statement again.",
    ),
    "CF-FOLD-01": (
        "folder",
        "The folder check stopped Case flow: the client's folder moved, is missing or does not match the record.",
        "Open the client's Case flow tab and read the folder line. Fix the folder or the record, and Auto goes on by itself.",
    ),
    "CF-SIGN-01": (
        "signing",
        "Documenso, the signing service, is switched off here, so no signing envelope could be made.",
        "Tell the owner. Nothing can be sent for signature until it is switched on.",
    ),
    GAVE_UP: (
        "auto",
        "Auto mode tried the step six times and it failed each time.",
        "Do the step by hand from the Case flow tab, or fix what the step's own message says, then Auto goes on.",
    ),
    STILL_FAILING: (
        "auto",
        "Auto mode has tried the step five times over about two and a half hours and it has failed each time. It tries once more.",
        "Open the Case flow tab and read the step's message. Fix what it names, or do the step by hand; if the last try fails Auto stops and asks for you.",
    ),
    LAST_RUN: (
        "auto",
        "Auto mode's last run of this step stopped, and a person has not looked at it yet.",
        "Open the Case flow tab and read the step's message. Press its button to try again, or do it by hand.",
    ),
    NEEDS_PERSON: (
        "auto",
        "The step says it needs a person to look at it before Auto can go on.",
        "Open the Case flow tab and read the step's message: it names what to check.",
    ),
    SEND_NOT_LEFT: (
        "sending",
        "An email set to send itself (LEAVING SOON) is still waiting well past its send time, and the backup that stops a late draft has not dealt with it either. It has not gone.",
        "Open the draft in Outlook and send it by hand, or stop it and press the step's button for a fresh one. Then tell the owner: the send gate or its timer may be down.",
    ),
}
RETIRED: dict[str, str] = {}

_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("CF-STMT-01", re.compile(r"placeholder text still in the statement|the court is not set", re.I)),
    ("CF-STMT-02", re.compile(r"saved by a person and has not been cleaned|a person saved it", re.I)),
    ("CF-STMT-03", re.compile(r"signed witness statement already exists", re.I)),
    ("CF-STMT-04", re.compile(r"before-clean\.docx is already in Preliminary Docs", re.I)),
    ("CF-FOLD-01", re.compile(r"Folder check: ")),
    ("CF-SIGN-01", re.compile(r"Documenso is switched off", re.I)),
)
_NOT_A_BLOCK = re.compile(r"this was made once already", re.I)


def classify(note: str) -> str:
    from onboarding import pipeline as pl

    text = str(note or "")
    if not text or _NOT_A_BLOCK.search(text):
        return ""
    for code, pattern in _RULES:
        if pattern.search(text):
            return code
    if text.startswith(pl.GAVE_UP_PREFIX):
        return GAVE_UP
    if "the last run stopped" in text:
        return LAST_RUN
    if text.startswith(pl.WAITING_PREFIX):
        return NEEDS_PERSON
    return ""


def describe(code: str) -> dict[str, str]:
    row = CODES.get(code)
    return {"code": code, "area": row[0], "cause": row[1], "fix": row[2]} if row else {}


def _minutes_since(iso: str, now: dt.datetime) -> float:
    try:
        then = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if then.tzinfo is None:
        then = then.replace(tzinfo=dt.timezone.utc)
    return (now - then).total_seconds() / 60


def _dedupe(matter_id: str, key: str, code: str = "") -> str:
    return f"{BLOCKED_NOTICE_KIND}:{matter_id}:{key}" + (f":{code}" if code else "")


def raise_block(matter_id: str, client_name: str, key: str, code: str, note: str, *, db_path: str | Path | None = None) -> bool:
    import robot_notices

    info = describe(code)
    if not info:
        return False
    wanted = _dedupe(matter_id, key, code)
    for notice in robot_notices.open_for(matter_id, BLOCKED_NOTICE_KIND, db_path=db_path):
        if notice["dedupe_key"] == wanted:
            return False
        if notice["dedupe_key"].startswith(_dedupe(matter_id, key)):
            robot_notices.resolve(notice["dedupe_key"], db_path=db_path)
    label = key.replace("_", " ")
    robot_notices.add(
        BLOCKED_NOTICE_KIND,
        f"Case flow is stuck at the {label} step ({code})",
        f"{info['cause']} {info['fix']} The step says: {note}"[:500],
        matter_id=matter_id,
        client_name=client_name,
        dedupe_key=wanted,
        db_path=db_path,
    )
    return True


def watch(ctx: Any, key: str, note: str, *, events: list[dict[str, Any]], now: dt.datetime | None = None, db_path: str | Path | None = None) -> str:
    try:
        code = classify(note)
        if not code or code == GAVE_UP:
            return code
        now = now or dt.datetime.now(dt.timezone.utc)
        first = next((e for e in events if e["step"] == key and e.get("summary") == note[:300]), None)
        if first and _minutes_since(first.get("created_utc", ""), now) < GRACE_MINUTES:
            return code
        raise_block(ctx.matter_id, ctx.client_name, key, code, note, db_path=db_path)
        return code
    except Exception:
        return ""


def clear(matter_id: str, key: str, *, db_path: str | Path | None = None) -> int:
    try:
        import robot_notices

        closed = 0
        for notice in robot_notices.open_for(matter_id, BLOCKED_NOTICE_KIND, db_path=db_path):
            if notice["dedupe_key"].startswith(_dedupe(matter_id, key)):
                closed += robot_notices.resolve(notice["dedupe_key"], db_path=db_path)
        return closed
    except Exception:
        return 0


_SEND_KEY_RE = re.compile(rf":send-(\d+):{SEND_NOT_LEFT}$")


def _send_due(row: dict[str, Any]) -> dt.datetime | None:
    from onboarding.pipeline import sent_watch

    def parse(value: Any) -> dt.datetime | None:
        try:
            then = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
        return then if then.tzinfo else then.replace(tzinfo=dt.timezone.utc)

    if row.get("sends_at") and parse(row["sends_at"]):
        return parse(row["sends_at"])
    armed = parse(row.get("armed_utc") or "")
    return armed + dt.timedelta(minutes=sent_watch.SEND_WINDOW_MINUTES) if armed else None


def watch_sends(now: dt.datetime | None = None, *, db_path: str | Path | None = None) -> dict[str, int]:
    out = {"overdue": 0, "raised": 0, "closed": 0}
    try:
        import robot_notices
        from onboarding.pipeline import sent_watch

        now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
        info = describe(SEND_NOT_LEFT)
        overdue: dict[str, dict[str, Any]] = {}
        for row in sent_watch.open_rows(auto_send_only=True, db_path=db_path):
            due = _send_due(row) if row.get("armed_utc") else None
            if due and now >= due + dt.timedelta(minutes=SEND_OVERDUE_MINUTES):
                overdue[_dedupe(str(row["matter_id"]), f"send-{row['watch_id']}", SEND_NOT_LEFT)] = row
        out["overdue"] = len(overdue)
        open_keys = {n["dedupe_key"] for n in robot_notices.list_open(limit=500, db_path=db_path)
                     if n["kind"] == BLOCKED_NOTICE_KIND and _SEND_KEY_RE.search(n["dedupe_key"])}
        for key in open_keys - set(overdue):
            out["closed"] += robot_notices.resolve(key, db_path=db_path)
        for key, row in overdue.items():
            if key in open_keys:
                continue
            robot_notices.add(
                BLOCKED_NOTICE_KIND,
                f"An email set to send itself has not left ({SEND_NOT_LEFT})",
                f"{info['cause']} {info['fix']} It was due at {_send_due(row):%H:%M} UTC on {_send_due(row):%d %b}.",
                matter_id="" if sent_watch.is_pending(row["matter_id"]) else str(row["matter_id"]),
                dedupe_key=key,
                db_path=db_path,
            )
            out["raised"] += 1
    except Exception:
        pass
    return out


def backlog(*, db_path: str | Path | None = None) -> bool:
    try:
        import robot_notices

        stuck = {n["matter_id"] for n in robot_notices.list_open(limit=500, db_path=db_path) if n["kind"] == BLOCKED_NOTICE_KIND}
        bucket = len(stuck) // BACKLOG_AT * BACKLOG_AT
        open_now = [n for n in robot_notices.list_open(limit=500, db_path=db_path) if n["kind"] == BACKLOG_NOTICE_KIND]
        wanted = f"{BACKLOG_NOTICE_KIND}:{bucket}" if bucket >= BACKLOG_AT else ""
        for notice in open_now:
            if notice["dedupe_key"] != wanted:
                robot_notices.resolve(notice["dedupe_key"], db_path=db_path)
        if not wanted or any(n["dedupe_key"] == wanted for n in open_now):
            return False
        robot_notices.add(
            BACKLOG_NOTICE_KIND,
            f"{len(stuck)} clients are stuck in Case flow",
            "Several clients are held up at once, which usually means one cause. Open the Automation notices, or run the troubleshooter, to see the codes together.",
            dedupe_key=wanted,
            db_path=db_path,
        )
        return True
    except Exception:
        return False


def explain(matter_id: str, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    from onboarding import pipeline as pl

    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for e in pl.active_events(str(matter_id), db_path=db_path):
        if e["step"] in seen:
            continue
        seen.add(e["step"])
        if e["status"] not in (pl.WAITING, "failed"):
            continue
        note = str(e.get("summary") or "")
        code = classify(note) or (LAST_RUN if e["status"] == "failed" else "")
        if code:
            out.append({"step": e["step"], "note": note, **describe(code)})
    return out


def explain_code(code: str) -> dict[str, str]:
    return describe(str(code or "").strip().upper())
