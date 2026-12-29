from __future__ import annotations

import re
from typing import Any

from onboarding.pipeline import Context
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import hearings as hh

EMAIL = "email"
EMAIL_VARIANT = {"key": EMAIL, "label": "Draft the email"}
TEMPLATES = {"bundle": "bundle-to-court.eml", "brief": "brief-to-counsel.eml"}
_DRAFT_WORD = re.compile(r"(?<![a-z])draft(?![a-z])", re.I)
_BUNDLE_NAME = re.compile(r"(?<![a-z])bundle(?![a-z])", re.I)


def is_finished(step: str, name: str) -> bool:
    from onboarding.pipeline import step_brief

    low = str(name or "").lower()
    if _DRAFT_WORD.search(low):
        return False
    if step == "bundle":
        return low.endswith(".pdf") and bool(_BUNDLE_NAME.search(low))
    return low.endswith((".docx", ".pdf")) and step_brief._is_brief(name)


def is_drafted_paper(step: str, name: str) -> bool:
    from onboarding.pipeline import step_brief

    low = str(name or "").lower()
    if not _DRAFT_WORD.search(low):
        return False
    return bool(_BUNDLE_NAME.search(low)) if step == "bundle" else step_brief._is_brief(name)


def emailed_key(hearing: dict[str, Any]) -> str:
    return f"{hh.instance(hearing)}/{EMAIL}"


def finished_file(ctx: Context, hearing: dict[str, Any], step: str) -> tuple[str, str]:
    folder = hh.hearing_folder(ctx, hearing)
    if not folder:
        return "", ""
    names = sorted(n for n in cc.files_in(ctx, folder) if is_finished(step, n))
    return (folder, names[0]) if names else ("", "")


def email_due(ctx: Context, step: str, *, db_path: Any = None) -> list[dict[str, Any]]:
    try:
        return _email_due(ctx, step, db_path=db_path)
    except Exception:
        return []


def _email_due(ctx: Context, step: str, *, db_path: Any = None) -> list[dict[str, Any]]:
    done = cc.handled(ctx, step, db_path=db_path)
    today = hh.london_today()
    out = []
    for hearing in hh.all_hearings(ctx):
        day = hh.date_of(hearing)
        if not day or day < today or str(hearing.get("status") or "").lower() == "cancelled" or emailed_key(hearing) in done:
            continue
        if step == "brief" and not cc.counsel_email(hearing):
            continue
        if finished_file(ctx, hearing, step)[1]:
            out.append(hearing)
    return out


def _ordinal(day) -> str:
    suffix = "th" if 11 <= day.day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day.day % 10, "th")
    return f"{day.day}{suffix} {day:%B %Y}"


def _values(ctx: Context, hearing: dict[str, Any]) -> dict[str, str]:
    from onboarding.pipeline import bundle_front

    day = hh.date_of(hearing)
    respondent = str(ctx.respondent or "").strip() or "TBC"
    return {
        "CASE_REF": " | ".join(bundle_front.case_numbers(ctx, hearing)) or "TBC",
        "CASE_NAME": f"{ctx.client_name} -V- {respondent}".upper(),
        "HEARING_DATE": _ordinal(day) if day else "TBC",
        "HEARING_DAY": f"{day:%d.%m.%Y}" if day else "TBC",
        "HEARING_TIME": str(hearing.get("hearing_time") or "").strip() or "TBC",
        "COUNSEL_NAME": str(hearing.get("counsel") or "").strip() or "TBC",
    }


def draft_email(ctx: Context, hearing: dict[str, Any], step: str) -> dict[str, Any]:
    folder, name = finished_file(ctx, hearing, step)
    if not name:
        return {"ok": False, "summary": f"There is no finished {step} in the hearing folder yet (a {step} with DRAFT taken out of its name)."}
    values = _values(ctx, hearing)
    subject, body = cc.load_template(TEMPLATES[step])
    subject, body = cc.fill(subject, values, escape=False), cc.fill(body, values, escape=True)
    files = [(name, cc.download(f"{folder}/{name}"))]
    note = ""
    if step == "bundle":
        from onboarding.matter_court import get_matter_court_email

        court, why = get_matter_court_email(ctx.matter_id, sending=True)
        to = [court] if court else []
        to, cc_list, bcc, counsel = cc.bundle_counsel_bcc(ctx.matter_id, subject, to, [], [])
        if not counsel and (booked := cc.counsel_email(hearing)):
            bcc = [booked]
        if not court:
            note = f" The court's address is not recorded ({why}): add it to the draft and record it on the matter."
        recipients_said = "to the court" + (", counsel's clerks in BCC" if bcc else "")
    else:
        counsel = cc.counsel_email(hearing)
        if not counsel:
            return {"ok": False, "summary": "The brief is finished, but no counsel is booked for this hearing yet: the email waits for counsel's chambers."}
        to, cc_list, bcc = [counsel], [], []
        bundle_folder, bundle = finished_file(ctx, hearing, "bundle")
        if bundle:
            files.append((bundle, cc.download(f"{bundle_folder}/{bundle}")))
        recipients_said = "to counsel's clerks"
    created = cc.make_draft(ctx, subject=subject, html_body=body, to=to, cc=cc_list, bcc=bcc, files=files, source=f"caseflow-{step}-email")
    link = str((created or {}).get("webLink") or "")
    return {
        "ok": True,
        "summary": f"{name} is finished, so its email is drafted {recipients_said} with {len(files)} attachment(s), AI DRAFTED and not sent.{note}",
        "instance": emailed_key(hearing),
        "links": [{"label": "Open the draft in Outlook", "url": link}] if link else [],
    }




SEEN_TABLE = (
    "CREATE TABLE IF NOT EXISTS finished_paper_seen (drive_id TEXT NOT NULL, item_id TEXT NOT NULL, matter_id TEXT NOT NULL, "
    "step TEXT NOT NULL, folder_name TEXT NOT NULL, name TEXT NOT NULL, seen_utc TEXT NOT NULL, PRIMARY KEY (drive_id, item_id))"
)


def _papers_in_hearing_folders(conn) -> list[tuple[str, str, str, str, str, str]]:
    from onboarding.pipeline import step_brief

    rows = conn.execute(
        "SELECT f.drive_id, f.item_id, r.matter_id, h.name, f.name FROM matter_onedrive_roots r "
        "JOIN onedrive_items h ON h.drive_id = COALESCE(r.drive_id, h.drive_id) AND h.parent_item_id = r.folder_item_id "
        "AND h.item_type = 'folder' AND h.deleted_at_utc IS NULL "
        "JOIN onedrive_items f ON f.drive_id = h.drive_id AND f.parent_item_id = h.item_id AND f.item_type = 'file' "
        "AND f.deleted_at_utc IS NULL"
    ).fetchall()
    out = []
    for drive_id, item_id, matter_id, folder_name, name in rows:
        if cc.kind_of(folder_name).kind != "hearing":
            continue
        low = str(name).lower()
        step = "brief" if step_brief._is_brief(name) else "bundle" if _BUNDLE_NAME.search(low) and low.endswith(".pdf") else ""
        if step:
            out.append((drive_id, item_id, str(matter_id), step, folder_name, name))
    return out


def scan_renamed(*, db_path: Any = None, draft=None) -> dict[str, Any]:
    import ops_db
    from agents import auto_draft_hold
    from onboarding import pipeline as pl

    draft = draft or _draft_for_renamed
    summary = {"tracked": 0, "finished": 0, "drafted": 0, "failed": 0, "held": 0}
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        conn.execute(SEEN_TABLE)
        seen = {(d, i): name for d, i, name in conn.execute("SELECT drive_id, item_id, name FROM finished_paper_seen")}
        current = _papers_in_hearing_folders(conn)
        turned = [row for row in current if (row[0], row[1]) in seen and is_drafted_paper(row[3], seen[(row[0], row[1])]) and is_finished(row[3], row[5])]
        for drive_id, item_id, matter_id, step, folder_name, name in current:
            conn.execute(
                "INSERT INTO finished_paper_seen (drive_id, item_id, matter_id, step, folder_name, name, seen_utc) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (drive_id, item_id) DO UPDATE SET name = excluded.name, folder_name = excluded.folder_name, seen_utc = excluded.seen_utc",
                (drive_id, item_id, matter_id, step, folder_name, name, now),
            )
        summary["tracked"] = len(current)
    summary["finished"] = len(turned)
    for _drive, _item, matter_id, step, folder_name, _name in turned:
        if auto_draft_hold.is_held()[0]:
            summary["held"] += 1
            continue
        try:
            out = draft(matter_id, step, folder_name, db_path=db_path)
        except Exception as exc:
            out = {"ok": False, "summary": f"the email could not be drafted ({type(exc).__name__})"}
        if out.get("skipped"):
            continue
        summary["drafted" if out.get("ok") else "failed"] += 1
        pl.log_event(matter_id, step, "ok" if out.get("ok") else "failed", str(out.get("summary") or ""), "Case flow", "auto",
                     db_path=db_path, instance=str(out.get("instance") or ""), links=out.get("links") or None)
    return summary


def _draft_for_renamed(matter_id: str, step: str, folder_name: str, *, db_path: Any = None) -> dict[str, Any]:
    from onboarding import pipeline as pl

    ctx = pl.load_context(matter_id)
    for hearing in hh.all_hearings(ctx):
        folder = hh.hearing_folder(ctx, hearing)
        if folder and folder.rsplit("/", 1)[-1] == folder_name:
            if emailed_key(hearing) in cc.handled(ctx, step, db_path=db_path):
                return {"skipped": True}
            out = draft_email(ctx, hearing, step)
            return out if out.get("ok") or "no counsel is booked" not in str(out.get("summary")) else {"skipped": True}
    return {"skipped": True}
