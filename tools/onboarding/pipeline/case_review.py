from __future__ import annotations

import datetime as dt
import functools
import io
import json
import re
from pathlib import Path
from typing import Any, Iterator

import ops_db
from onboarding.pipeline import Context, PipelineError, load_context
from documents import doc_properties

_FORMS_PATH = Path(__file__).with_name("case_review_forms.json")
REVIEW, SUMMARY = "review", "summary"
PREFILL_KEYS = frozenset(
    {
        "r_file_reference",
        "r_matter_type",
        "r_date_opened",
        "r_check_conflict",
        "r_check_aml",
        "r_check_id",
        "r_check_address",
        "r_ccl_date",
        "r_tob_date",
        "r_pn_date",
        "r_end_ccl_date",
        "r_client_name",
        "s_client_name",
        "s_matter_number",
        "s_summary",
        "s_source",
        "s_ccl_sent",
        "s_key_dates",
        "s_last_backup",
        "r_last_backup",
        "s_status",
        "s_risk_assigned",
    }
)
PERSON_ONLY_KEYS = frozenset({"r_procedural_reviewer", "r_legal_reviewer"})
_PRESETS: dict[str, list[list[str]]] = {
    "ynna": [["yes", "Yes"], ["no", "No"], ["na", "N/A"]],
    "yn": [["yes", "Yes"], ["no", "No"]],
    "tick": [["yes", "Yes"]],
}
_BLANK = {"value": "", "text": "", "initials": "", "date": ""}
_LIMITS = {"text": 300, "longtext": 4000, "date": 10}
_INITIALS_MAX = 60
_NAME_MAX = 60
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")




@functools.lru_cache(maxsize=1)
def _forms_text() -> str:
    return _FORMS_PATH.read_text(encoding="utf-8")


def forms() -> list[dict[str, Any]]:
    return json.loads(_forms_text())["forms"]


def rows(form_key: str | None = None) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    for form in forms():
        if form_key and form["key"] != form_key:
            continue
        for section in form["sections"]:
            for row in section["rows"]:
                yield form, section, row


def person_only_keys() -> frozenset[str]:
    return PERSON_ONLY_KEYS | {row["key"] for _f, section, row in rows() if section.get("person_only")}


def options_of(row: dict[str, Any]) -> list[list[str]]:
    kind = row["kind"]
    if kind in _PRESETS:
        return _PRESETS[kind]
    opts = [list(o) for o in row.get("options") or []]
    if kind == "signoff" and row.get("na", True):
        opts.append(["na", "N/A"])
    return opts


def answered(row: dict[str, Any], answer: dict[str, Any] | None) -> bool:
    a = {**_BLANK, **(answer or {})}
    kind = row["kind"]
    if kind == "tick":
        return True
    if kind in ("text", "longtext", "date"):
        return bool(str(a["text"]).strip())
    if kind == "signoff":
        if a["value"] == "na" and row.get("na", True):
            return True
        chosen = bool(a["value"]) or not row.get("options")
        return chosen and bool(str(a["initials"]).strip()) and bool(a["date"])
    return bool(a["value"])


def counts(answers: dict[str, dict[str, Any]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for form, _section, row in rows():
        c = out.setdefault(form["key"], {"total": 0, "answered": 0, "unanswered": 0})
        if row.get("optional"):
            continue
        c["total"] += 1
        c["answered" if answered(row, answers.get(row["key"])) else "unanswered"] += 1
    return out




def _iso_date(value: Any) -> str:
    text = str(value or "").strip()[:10]
    try:
        return dt.date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def long_date(iso: str) -> str:
    day = dt.date.fromisoformat(iso)
    return f"{day.day} {day:%B %Y}"


def _today() -> dt.date:
    from onboarding.pipeline import hearings

    return hearings.london_today()


def _referral_source(matter_id: str) -> str:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT referral_source FROM dbo.matters WHERE matter_id = ?", (int(matter_id),))
        row = cur.fetchone()
    return str((row[0] if row else "") or "").strip()


_REFERENCE_DAY = re.compile(r"^(\d{2})(\d{2})(\d{2})/")


def _onboarded(matter_id: str, reference: str) -> tuple[str, str]:
    import clientdb_sql
    from export_board.snapshot import london_date

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT source_email_sent_at, referral_sent_at FROM dbo.matters WHERE matter_id = ?", (int(matter_id),))
        row = cur.fetchone()
    email, sent = (london_date(row[0]), london_date(row[1])) if row else ("", "")
    if email:
        return email, "The date of the referral email, on the matter record. Not the date the client was entered on the system."
    if sent:
        return sent, "The date the referral was sent, on the matter record. Not the date the client was entered on the system."
    found = _REFERENCE_DAY.match(reference.strip())
    if found:
        try:
            day = dt.date(2000 + int(found.group(1)), int(found.group(2)), int(found.group(3))).isoformat()
        except ValueError:
            return "", ""
        return day, "The date in the firm's reference, which is the day the referral came in. The matter record holds no referral email date."
    return "", ""


def _hearings(ctx: Context) -> list[dict[str, Any]]:
    from onboarding.pipeline import hearings

    return list(hearings.all_hearings(ctx))


def _quiet(read, default):
    try:
        return read()
    except Exception:
        return default


def facts(matter_id: str, *, ctx: Context | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    from onboarding.pipeline import accreditation

    ctx = ctx or load_context(matter_id)
    mid = ctx.matter_id
    return {
        "client_name": ctx.client_name.strip(),
        "reference": ctx.company_reference.strip(),
        "order_text": ctx.order_text.strip(),
        "onboarded": _quiet(lambda: _onboarded(mid, ctx.company_reference), ("", "")),
        "referral_source": _quiet(lambda: _referral_source(mid), ""),
        "letters": {row["kind"]: row for row in _quiet(lambda: accreditation.state(mid, db_path=db_path)["letters"], [])},
        "hearings": _quiet(lambda: _hearings(ctx), None),
        "last_backup": _quiet(_last_backup_day, ""),
    }


def _last_backup_day() -> str:
    snapshot = Path(__file__).resolve().parents[3] / "telemetry" / "backup-status.json"
    rows = json.loads(snapshot.read_text(encoding="utf-8")).get("rows") or []
    days = [_iso_date(r.get("last_good")) for r in rows if str(r.get("name") or "").startswith("caseforgeclientdb-pgdump")]
    return max((d for d in days if d), default="")


def _is_referral_partner(source: str) -> bool:
    return "referralpartner" in re.sub(r"[^a-z]", "", source.lower())


def _hearing_line(hearing: dict[str, Any]) -> tuple[str, str, str]:
    day = _iso_date(hearing.get("hearing_date"))
    when = long_date(day) if day else ""
    time = str(hearing.get("hearing_time") or "").strip()[:5]
    kind = str(hearing.get("hearing_type") or "").strip() or "Hearing"
    court = str(hearing.get("court") or "").strip()
    return when, (f"{when}, {time}" if when and time else when), (f"{kind}, {court}" if court else kind)


def _letter_note(letter: dict[str, Any] | None, name: str) -> str:
    if not letter:
        return ""
    if not letter.get("made"):
        return f"Lexcel record: no {name} is recorded as made by the system (one made by hand is not recorded)."
    day = _iso_date(letter.get("made_utc"))
    return f"Lexcel record: {name} made{' on ' + long_date(day) if day else ''}, as a draft. The date it was sent is not recorded."


def prefill(known: dict[str, Any], *, today: dt.date | None = None) -> dict[str, Any]:
    today = today or _today()
    answers: dict[str, dict[str, str]] = {}
    sources: dict[str, str] = {}
    notes: dict[str, str] = {}

    def fill(key: str, source: str, **fields: str) -> None:
        if key not in PREFILL_KEYS or key in person_only_keys():
            raise AssertionError(f"{key} is not a row the system may fill")
        if any(str(v).strip() for v in fields.values()):
            answers[key] = {**_BLANK, **fields}
            sources[key] = source

    name, ref, order = known.get("client_name", ""), known.get("reference", ""), known.get("order_text", "")
    fill("r_client_name", "The client's name on the matter record.", text=name)
    fill("s_client_name", "The client's name on the matter record.", text=name)
    fill("r_file_reference", "The firm's reference on the matter record.", text=ref)
    fill("s_matter_number", "The firm's reference on the matter record.", text=ref)
    fill("r_matter_type", "The order sought on the matter record.", text=order)
    fill("s_summary", "The order sought on the matter record. Add the rest of the summary by hand.", text=f"Order sought: {order}" if order else "")
    onboarded_day, onboarded_source = known.get("onboarded") or ("", "")
    fill("r_date_opened", onboarded_source, text=onboarded_day)
    referral_partner = _is_referral_partner(known.get("referral_source", ""))
    if referral_partner:
        import firm_profile

        fill("s_source", "The referral source on the matter record.", text=f"{firm_profile.load_profile().referrer_name()} referral")
        for key, check in (("r_check_conflict", "conflict of interest check"), ("r_check_aml", "AML check"), ("r_check_id", "ID check"), ("r_check_address", "address check")):
            fill(key, f"Tied to the referrer intro: the {check} is dated the day the referral email arrived. Check it.", text=onboarded_day)
    fill("s_risk_assigned", "Every file starts at Normal. Change it to High if it is.", value="normal")

    letters = known.get("letters") or {}
    opening, closing = letters.get("opening"), letters.get("closing")
    if opening and opening.get("made") and _iso_date(opening.get("made_utc")):
        fill(
            "s_ccl_sent",
            "Lexcel record: the date the opening client care letter was made, as a draft. The date it was sent is not recorded: check it, then initial.",
            date=_iso_date(opening.get("made_utc")),
        )
        for key, paper in (("r_ccl_date", "opening client care letter"), ("r_tob_date", "Terms of Business, sent with it"), ("r_pn_date", "Privacy Notice, sent with it")):
            fill(
                key,
                f"Lexcel record: the date the {paper} was made, as a draft. The date it was sent is not recorded: check it.",
                text=_iso_date(opening.get("made_utc")),
            )
    if closing and closing.get("made") and _iso_date(closing.get("made_utc")):
        fill(
            "r_end_ccl_date",
            "Lexcel record: the date the closing client care letter was made, as a draft. The date it was sent is not recorded: check it.",
            text=_iso_date(closing.get("made_utc")),
        )
    for group, note in (
        ("Date issued to the client", _letter_note(opening, "opening client care letter")),
        ("End of Case Client Care Letter", _letter_note(closing, "closing letter")),
    ):
        if note:
            notes[group] = note

    last_backup = known.get("last_backup") or ""
    for key in ("r_last_backup", "s_last_backup"):
        fill(key, "The newest nightly backup of the client database (03:15 every night), which holds this matter's record. Folder documents are in OneDrive and not part of it.", text=last_backup)

    held = known.get("hearings")
    if held:
        lines = [_hearing_line(h) for h in held]
        fill("s_key_dates", "The hearings on the hearing calendar.", text="\n".join(f"{when}: {what}" for _day, when, what in lines))
        past = [line for h, line in zip(held, lines) if (_iso_date(h.get("hearing_date")) or "9999") < today.isoformat()]
        fill(
            "s_status",
            "Hearings on the hearing calendar whose date has passed. Check each one took place.",
            text="\n".join(f"{what}: {day}" for day, _when, what in past),
        )
    if held is not None:
        n = len(held)
        notes["Key Dates"] = f"Hearing calendar: {n} hearing{'' if n == 1 else 's'} recorded for this matter."
    return {"answers": answers, "sources": sources, "notes": notes}




def _matter(matter_id: str) -> str:
    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        raise PipelineError("matter_id must be a matter number")
    return mid


def _review_date(value: str, today: dt.date) -> str:
    text = str(value or "").strip()
    if not text:
        return today.isoformat()
    if not _DATE_RE.match(text) or not _iso_date(text):
        raise PipelineError("the review date must be a date")
    if text > today.isoformat():
        raise PipelineError("the review date cannot be in the future")
    return text


def _stored(mid: str, db_path: str | Path | None) -> list[dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        found = conn.execute(
            "SELECT review_date, answers, saved_by, saved_utc, first_saved_by, first_saved_utc, saves FROM matter_audits "
            "WHERE matter_id = ? ORDER BY review_date DESC",
            (mid,),
        ).fetchall()
    out = []
    for r in found:
        try:
            answers = json.loads(r[1])
        except ValueError:
            answers = {}
        out.append(
            {
                "review_date": r[0],
                "answers": answers if isinstance(answers, dict) else {},
                "saved_by": r[2],
                "saved_utc": r[3],
                "first_saved_by": r[4],
                "first_saved_utc": r[5],
                "saves": int(r[6]),
            }
        )
    return out


def _clean_answer(row: dict[str, Any], raw: Any) -> dict[str, str]:
    raw = raw if isinstance(raw, dict) else {}
    kind = row["kind"]
    out = dict(_BLANK)
    value = str(raw.get("value") or "").strip()
    if kind in ("text", "longtext", "date"):
        text = str(raw.get("text") or "").strip()
        if kind == "date" and text and not (_DATE_RE.match(text) and _iso_date(text)):
            raise PipelineError(f"{row['label']}: that is not a date")
        out["text"] = text[: _LIMITS[kind]]
        return out
    if value and value not in {o[0] for o in options_of(row)}:
        raise PipelineError(f"{row['label']}: that is not one of its answers")
    out["value"] = value
    if kind == "signoff":
        day = str(raw.get("date") or "").strip()
        if day and not (_DATE_RE.match(day) and _iso_date(day)):
            raise PipelineError(f"{row['label']}: that is not a date")
        out["initials"], out["date"] = str(raw.get("initials") or "").strip()[:_INITIALS_MAX], day
    return out


def _same(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    return {**_BLANK, **(a or {})} | {"source": ""} == {**_BLANK, **(b or {})} | {"source": ""}


def _draft(stored: list[dict[str, Any]], filled: dict[str, Any]) -> dict[str, dict[str, str]]:
    answers = {key: {**ans, "source": filled["sources"][key]} for key, ans in filled["answers"].items()}
    earlier = stored[0] if stored else None
    if earlier:
        note = f"Carried over from the review of {long_date(earlier['review_date'])}."
        for _form, _section, row in rows(SUMMARY):
            before = earlier["answers"].get(row["key"])
            if before and any(str(before.get(f) or "").strip() for f in _BLANK) and not _same(before, answers.get(row["key"])):
                answers[row["key"]] = {**_BLANK, **{f: str(before.get(f) or "") for f in _BLANK}, "source": note}
    return answers


def view(matter_id: str, review_date: str = "", *, ctx: Context | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    mid = _matter(matter_id)
    today = _today()
    stored = _stored(mid, db_path)
    wanted = _review_date(review_date, today) if review_date or not stored else stored[0]["review_date"]
    saved = next((s for s in stored if s["review_date"] == wanted), None)
    filled = prefill(facts(mid, ctx=ctx, db_path=db_path), today=today)
    answers = saved["answers"] if saved else _draft(stored, filled)
    return {
        "matter_id": mid,
        "review_date": wanted,
        "today": today.isoformat(),
        "saved": saved is not None,
        "saved_by": saved["saved_by"] if saved else "",
        "saved_utc": saved["saved_utc"] if saved else "",
        "first_saved_by": saved["first_saved_by"] if saved else "",
        "first_saved_utc": saved["first_saved_utc"] if saved else "",
        "forms": forms(),
        "answers": answers,
        "notes": filled["notes"],
        "counts": counts(answers),
        "versions": [
            {"review_date": s["review_date"], "saved_by": s["saved_by"], "saved_utc": s["saved_utc"], "counts": counts(s["answers"])}
            for s in stored
        ],
    }


def save(
    matter_id: str, review_date: str, answers: Any, by: str, *, ctx: Context | None = None, db_path: str | Path | None = None
) -> dict[str, Any]:
    mid = _matter(matter_id)
    name = str(by or "").strip()[:_NAME_MAX]
    if not name:
        raise PipelineError("type your name first")
    if not isinstance(answers, dict):
        raise PipelineError("the answers could not be read")
    today = _today()
    day = _review_date(review_date, today)
    stored = _stored(mid, db_path)
    before = next((s for s in stored if s["review_date"] == day), None)
    others = [s for s in stored if s["review_date"] != day]
    supplied = _draft(others, prefill(facts(mid, ctx=ctx, db_path=db_path), today=today))
    clean: dict[str, dict[str, str]] = {}
    for _form, _section, row in rows():
        key = row["key"]
        if key not in answers:
            continue
        ans = _clean_answer(row, answers[key])
        if not any(ans.values()):
            continue
        source = ""
        for origin in (supplied.get(key), (before or {}).get("answers", {}).get(key)):
            if origin and origin.get("source") and _same(ans, origin):
                source = str(origin["source"])
                break
        clean[key] = {**ans, "source": source}
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO matter_audits (matter_id, review_date, answers, saved_by, saved_utc, first_saved_by, first_saved_utc, saves) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1) "
            "ON CONFLICT(matter_id, review_date) DO UPDATE SET answers = excluded.answers, saved_by = excluded.saved_by, "
            "saved_utc = excluded.saved_utc, saves = matter_audits.saves + 1",
            (mid, day, json.dumps(clean, sort_keys=True), name, now, name, now),
        )
    return view(mid, day, ctx=ctx, db_path=db_path)




def _shown(row: dict[str, Any], answer: dict[str, Any] | None) -> str:
    a = {**_BLANK, **(answer or {})}
    kind = row["kind"]
    if kind == "tick":
        return str(row["tick_on"] if a["value"] == "yes" else row["tick_off"])
    if kind == "date":
        return long_date(a["text"]) if _iso_date(a["text"]) else ""
    if kind in ("text", "longtext"):
        return str(a["text"])
    label = next((o[1] for o in options_of(row) if o[0] == a["value"]), "")
    if kind != "signoff":
        return label
    bits = [label] if label else []
    if a["initials"]:
        bits.append(str(a["initials"]))
    if _iso_date(a["date"]):
        bits.append(long_date(a["date"]))
    return ", ".join(bits)


def _table(doc, widths: tuple[float, ...]):
    from docx.shared import Cm

    table = doc.add_table(rows=0, cols=len(widths))
    table.style = "Table Grid"
    table.autofit = False
    return table, [Cm(w) for w in widths]


def _add_row(table, widths, cells: list[str], *, bold: bool = False) -> None:
    line = table.add_row().cells
    for cell, width, text in zip(line, widths, cells):
        cell.width = width
        cell.text = ""
        run = cell.paragraphs[0].add_run(text)
        run.bold = bold


def export_docx(
    matter_id: str, form: str, review_date: str = "", *, ctx: Context | None = None, db_path: str | Path | None = None
) -> tuple[str, bytes]:
    from docx import Document
    from docx.shared import Pt

    ctx = ctx or load_context(_matter(matter_id))
    data = view(matter_id, review_date, ctx=ctx, db_path=db_path)
    chosen = next((f for f in data["forms"] if f["key"] == str(form or "").strip().lower()), None)
    if not chosen:
        raise PipelineError("say which form: review or summary")
    answers = data["answers"]
    doc = Document()
    doc.styles["Normal"].font.size = Pt(10)
    doc.add_heading(chosen["title"], level=1)
    if chosen["key"] == REVIEW:
        doc.add_paragraph(f"Date file review conducted: {long_date(data['review_date'])}")
    else:
        doc.add_paragraph(chosen["note"])
    for section in chosen["sections"]:
        doc.add_heading(section["title"], level=2)
        choice_grid = section["key"] in ("procedural", "legal")
        if choice_grid:
            table, widths = _table(doc, (4.0, 8.0, 1.2, 1.2, 1.2))
            _add_row(table, widths, ["", "", "Yes", "No", "N/A"], bold=True)
        else:
            table, widths = _table(doc, (7.5, 8.5))
        group = None
        for row in section["rows"]:
            ans = answers.get(row["key"])
            if not choice_grid:
                _add_row(table, widths, [row["label"], _shown(row, ans)])
                continue
            heading = row.get("group", "")
            first = heading if heading != group else ""
            group = heading
            if row["kind"] == "ynna":
                value = (ans or {}).get("value", "")
                _add_row(table, widths, [first, row["label"], *("X" if value == v else "" for v in ("yes", "no", "na"))])
            elif heading:
                cells = table.add_row().cells
                merged = cells[2].merge(cells[4])
                cells[0].text = first
                cells[1].text = row["label"]
                merged.text = _shown(row, ans)
            else:
                cells = table.add_row().cells
                merged = cells[1].merge(cells[4])
                cells[0].width = widths[0]
                cells[0].text = row["label"]
                merged.text = _shown(row, ans)
    if data["saved"]:
        doc.add_paragraph(f"Saved in the CRM by {data['saved_by']} on {long_date(_iso_date(data['saved_utc']) or data['review_date'])}.")
    out = io.BytesIO()
    doc_properties.stamp(doc, created=True)
    doc.save(out)
    surname = re.sub(r"[^A-Za-z0-9-]", "", ctx.surname) or data["matter_id"]
    stem = "File-Review" if chosen["key"] == REVIEW else "File-Summary-Sheet"
    return f"{stem}-{surname}-{data['review_date']}.docx", out.getvalue()
