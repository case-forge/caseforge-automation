from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

F_COURT, F_CHILDREN, F_PERSON, F_DETAILS = "Text1", "Text3", "Text4", "Text5"
F_REFUGE_YES = "Check Box 31"
F_DATE = "Text Field 92"

_IN_REFUGE_RE = re.compile(
    r"(?i)\b(?:i\s+am|i['’]m|we\s+are|we['’]re|currently|now)\s+(?:\w+\s+){0,3}?(?:in|at)\s+(?:a|an|the|my)?\s*(?:[\w'’-]+\s+){0,2}?refuge\b|\bin\s+hiding\b"
)
_MOVING_RE = re.compile(r"(?i)\b(?:to|towards|into)\s+(?:a|an|the)\s+(?:[\w'’-]+\s+){0,2}?refuge\b")


def refuge_in_statement(text: str) -> bool:
    for sentence in re.split(r"(?<=[.!?])\s+", str(text or "")):
        if _IN_REFUGE_RE.search(sentence) and not _MOVING_RE.search(sentence):
            return True
    return False


def contact_lines(address: str, phone: str, email: str) -> str:
    rows = [("Address", address), ("Telephone number", phone), ("Email address", email)]
    return "\n".join(f"{label}: {str(value).strip()}" for label, value in rows if str(value or "").strip())


def facts(*, court_place: str, children: list[str], client: str, address: str, phone: str, email: str, refuge_yes: bool, today: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        F_COURT: f"The Family Court at {court_place}" if court_place else "",
        F_CHILDREN: " and ".join(n for n in children if str(n or "").strip()),
        F_PERSON: client,
        F_DETAILS: contact_lines(address, phone, email),
        F_DATE: today,
    }
    if refuge_yes:
        out[F_REFUGE_YES] = True
    return {k: v for k, v in out.items() if v}


def _phone(matter_id: str) -> str:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT p.phone_primary FROM dbo.matters m JOIN dbo.people p ON p.person_id = m.primary_person_id WHERE m.matter_id = ?", (int(matter_id),))
        row = cur.fetchone()
    return str(row[0] or "").strip() if row else ""


def _statement_text(ctx: Any, names: set[str]) -> str:
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import step_statement

    name = step_statement.output_name(ctx)
    if name.lower() not in names:
        signed = cc.signed_ws(ctx)
        return cc.file_text(ctx, signed) if signed else ""
    try:
        from docx import Document

        with tempfile.TemporaryDirectory(prefix="caseflow-c8-") as tmp:
            path = Path(tmp) / name
            path.write_bytes(cc.download(f"{cc.prelim_path(ctx)}/{name}"))
            return "\n".join(p.text for p in Document(str(path)).paragraphs)
    except Exception:
        return ""


def make(ctx: Any, token: str, made: list[str], problems: list[str]) -> None:
    from documents import form_standing_answers, sot_signature
    from documents.court_heading import court_place
    from documents.court_of_record import recorded_court_name
    from documents.london_time import london_today
    from onboarding import notice_of_acting
    from onboarding.pipeline import court_common as cc

    name = f"C8.{ctx.surname}.pdf"
    if cc.find_file(ctx, cc.form_paths(ctx), name):
        return
    if not shutil.which("pdftocairo"):
        problems.append(f"{name}: pdftocairo (poppler) is not installed on this box, so the C8 cannot be printed flat")
        return
    names = {n.lower() for n in cc.files_in(ctx, cc.prelim_path(ctx))}
    details = notice_of_acting.fetch_matter_details(ctx.matter_id, {"matter_id": ctx.matter_id})
    try:
        place = court_place(recorded_court_name(str(ctx.matter_id)))
    except Exception:
        place = ""
    today = london_today()
    values = facts(
        court_place=place,
        children=list(details.get("child_names") or []),
        client=str(ctx.client_name or "").strip(),
        address=ctx.address,
        phone=_phone(ctx.matter_id),
        email=str(ctx.email or ""),
        refuge_yes=refuge_in_statement(_statement_text(ctx, names)),
        today=today.strftime("%d%m%Y"),
    )
    with tempfile.TemporaryDirectory(prefix="caseflow-c8-") as tmp:
        soft, flat = Path(tmp) / f"soft-{name}", Path(tmp) / name
        report = form_standing_answers.fill_blank("c8", soft, facts=values)
        subprocess.run(["pdftocairo", "-pdf", str(soft), str(flat)], check=True, timeout=120)
        if cc.upload_new(flat.read_bytes(), f"{cc.prelim_path(ctx)}/{name}", token) == "created":
            note = sot_signature.unsigned_note(report.get("signature"))
            made.append(f"{name} ({note.rstrip('.')})" if note else name)
