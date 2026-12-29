from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, Context, result, step_ref
from onboarding.pipeline import client_letters as cl
from onboarding.pipeline import court_common as cc
from hearing_calendar import hearing_dates as hd
from onboarding.pipeline import hearings as hh

STEP = "mid_letter"

AUTO_OFF_SUMMARY = "automatic court outcome letters are switched off. Press the button to make one."


NO_OUTCOME_SUMMARY = (
    "No letter was made: no court document on file shows what the court decided at the hearing on {day}. "
    "File the court's order or notice in the client's folder, then press again."
)


def switch_path() -> Path:
    override = os.environ.get("MID_LETTER_SWITCH_PATH", "").strip()
    return Path(override) if override else Path(__file__).resolve().parents[3] / "telemetry" / "mid-letter-switch.json"


def auto_is_on() -> bool:
    try:
        state = json.loads(switch_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(state, dict) and state.get("on") is True


def auto_blocker(ctx: Context) -> str:
    return "" if auto_is_on() else AUTO_OFF_SUMMARY


def letter_name(ctx: Context, hearing: dict[str, Any]) -> str:
    return f"{hd.short_date(hh.date_of(hearing))}-Court-Outcome-Letter-{ctx.surname}.docx"


def older_letter_name(ctx: Context, hearing: dict[str, Any]) -> str:
    day = hh.date_of(hearing)
    return f"Client Care Letter - Court Outcome ({day:%d.%m.%y}) - {ctx.surname}.docx"


def present_name(ctx: Context, hearing: dict[str, Any], names: set[str] | None = None) -> str:
    folder = {n.lower(): n for n in (cc.files_in(ctx, ctx.folder_path) if names is None else names)}
    for candidate in (*cc.finished_name_aliases(letter_name(ctx, hearing)), older_letter_name(ctx, hearing).lower()):
        if candidate in folder:
            return folder[candidate]
    return letter_name(ctx, hearing)


def is_there(ctx: Context, hearing: dict[str, Any], names: set[str]) -> bool:
    lowered = {n.lower() for n in names}
    return any(alias in lowered for alias in cc.finished_name_aliases(letter_name(ctx, hearing))) or older_letter_name(ctx, hearing).lower() in lowered


def heard(ctx: Context) -> list[dict[str, Any]]:
    return [h for h in hh.past(ctx) if not h.get("is_final")]


def pending(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    done = cc.handled(ctx, STEP, db_path=db_path)
    there = set(cc.files_in(ctx, ctx.folder_path))
    return [h for h in heard(ctx) if hh.instance(h) not in done and not is_there(ctx, h, there)]


EMAIL = "email"
HEARING_PREFIX = "hearing:"
EMAIL_VARIANT = {"key": EMAIL, "label": "I have fixed the letter: draft the email"}
TEMPLATE = "court-outcome-letter-to-client.eml"
LINT_MARK = "Fix before sending"


def email_key(hearing: dict[str, Any]) -> str:
    return f"{hh.instance(hearing)}/{EMAIL}"


def _newest(ctx: Context, *, db_path: Any = None) -> dict[str, dict[str, Any]]:
    return {e["instance"]: e for e in cc.handled_events(ctx, STEP, db_path=db_path)}


def email_due(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    newest = _newest(ctx, db_path=db_path)
    names = set(cc.files_in(ctx, ctx.folder_path))
    made = set(newest) | {hh.instance(h) for h in heard(ctx) if is_there(ctx, h, names)}
    return [h for h in heard(ctx) if hh.instance(h) in made and email_key(h) not in newest]


def subject_mark(hearing: dict[str, Any]) -> str:
    return f"Court Outcome {hh.long_date(hearing)}"


def unsent(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    newest = _newest(ctx, db_path=db_path)
    drafted = [h for h in heard(ctx) if (newest.get(email_key(h)) or {}).get("status") == "ok"]
    return [h for h in drafted if not cc.sent_matching(ctx, "Court Outcome", subject_has=subject_mark(h), to=ctx.email)]


def pending_instances(ctx: Context, *, db_path: Any = None) -> list[str]:
    return [hh.instance(h) for h in pending(ctx, db_path=db_path)] + [
        email_key(h) for h in email_due(ctx, db_path=db_path) + unsent(ctx, db_path=db_path)
    ]


def _lint_flagged(ctx: Context, hearing: dict[str, Any]) -> bool:
    event = _newest(ctx).get(hh.instance(hearing)) or {}
    return LINT_MARK in str(event.get("summary") or "")


def status(ctx: Context) -> dict[str, Any]:
    waiting = pending(ctx)
    if not waiting:
        due = email_due(ctx)
        if due:
            h = due[0]
            if _lint_flagged(ctx, h):
                return result(
                    "attention",
                    f"The outcome letter for the hearing on {hh.long_date(h)} needs fixing before it goes: lint flagged it.",
                    ["Fix the Word letter in the client's folder, then press the button to draft the email."],
                    can_run=True,
                    run_label="Draft email",
                    variants=[EMAIL_VARIANT],
                    actor=ACTOR_YOU,
                    idle=True,
                )
            return result("todo", f"Ready to draft the email to the client with the outcome letter for the hearing on {hh.long_date(h)}.", ["Nothing is sent."], can_run=True, run_label="Draft email", actor=ACTOR_FLOW)
        to_send = unsent(ctx)
        if to_send:
            return result(
                "attention",
                f"The outcome letter email for the hearing on {hh.long_date(to_send[0])} is drafted. Review it in Drafts and send it.",
                ["Done once it is in the sent folder, or mark it done."],
                can_run=False,
                actor=ACTOR_YOU,
                idle=True,
            )
        if heard(ctx):
            return result("done", "The outcome letter is sent for every hearing that has happened.", can_run=False, idle=True)
        return result("blocked", "No hearing has happened yet.", can_run=False, actor=ACTOR_FLOW, idle=True)
    h = waiting[0]
    files = cl.court_files_since(ctx, str(h.get("hearing_date") or "")[:10])
    if not files:
        return result("blocked", f"Waiting for the court's order from the hearing on {hh.long_date(h)} to be filed ({step_ref('court_reply')}).", can_run=False, actor=ACTOR_FLOW, idle=True)
    if not ctx.address or not ctx.email:
        return result("attention", "The client's address and email are needed for the letter, and the matter does not give both.", can_run=False, actor=ACTOR_YOU, idle=True)
    return result(
        "todo",
        f"Ready to draft the court outcome letter for the hearing on {hh.long_date(h)}.",
        [f"From {len(files)} court document(s) filed since the hearing.", f"Saved as {letter_name(ctx, h)}. Nothing is sent."],
        can_run=True,
        run_label="Draft outcome letter",
        actor=ACTOR_FLOW,
    )


_HEARING_WORD_RE = re.compile(r"\b(?:hearing|directions|fhdra|dra|return|review|final|fact[\s-]?finding|cmh|case management|pre[\s-]?trial|appointment)\b", re.I)


def hearing_word(hearing: dict[str, Any]) -> str:
    kind = " ".join(str(hearing.get("hearing_type") or "").split())
    if not kind or not _HEARING_WORD_RE.search(kind) or re.search(r"\b(?:bundle|brief|deadline|filing|statement)\b", kind, re.I):
        return "Hearing"
    return kind if kind.isupper() else kind.capitalize()


def _email(ctx: Context, *, person: bool) -> dict[str, Any]:
    from documents.placeholder_check import PlaceholderInDraft
    from documents import letterhead

    due = email_due(ctx)
    if not due:
        return {"ok": False, "summary": "No outcome letter is waiting for its email."}
    h = due[0]
    if _lint_flagged(ctx, h) and not person:
        return {"ok": False, "summary": "The letter was flagged by lint: a person fixes it and presses the button."}
    on_file = present_name(ctx, h)
    path = cc.find_file(ctx, [ctx.folder_path], on_file)
    if not path:
        return {"ok": False, "summary": f"{on_file} is not in the client's folder. Nothing was drafted."}
    if not ctx.email:
        return {"ok": False, "summary": "The client has no email address on record. Nothing was drafted."}
    subject, body = cc.load_template(TEMPLATE)
    ref = str(h.get("case_ref") or "").strip() or cc.court_case_number(ctx)
    if not ref:
        subject = subject.replace(" || {{CASE_REFERENCE}}", "")
    values = {"CASE_REFERENCE": ref, "HEARING_DATE": hh.long_date(h), "CLIENT_NAME": letterhead.salutation_for_name(ctx.client_name)}
    subject = cc.fill(subject, values, escape=False)
    body = cc.fill(body, values, escape=True)
    pdf = cc.pdf_of(path, ctx.token())
    try:
        cc.make_draft(ctx, subject=subject, html_body=body, to=[ctx.email], files=[(on_file[: -len(".docx")] + ".pdf", pdf)], source="caseflow-outcome-letter")
    except PlaceholderInDraft as exc:
        return {"ok": False, "summary": cc.placeholder_refusal(exc)}
    return {"ok": True, "summary": f"Email to the client with the outcome letter for the hearing on {hh.long_date(h)} drafted. Nothing was sent.", "instance": email_key(h)}


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    import graph_files

    if variant == EMAIL:
        return _email(ctx, person=True)
    chosen = ""
    regenerate = variant == cl.REGENERATE
    if regenerate:
        done = heard(ctx)
        if not done:
            return {"ok": False, "summary": "No hearing that has happened is on the calendar."}
        waiting = [done[-1]]
    elif variant.startswith(HEARING_PREFIX):
        chosen = variant[len(HEARING_PREFIX):]
        picked = [x for x in heard(ctx) if hh.instance(x) == chosen]
        if not picked:
            return {"ok": False, "summary": "That hearing is not on the calendar as one that has happened."}
        waiting = picked
    else:
        waiting = pending(ctx)
    if not waiting:
        return _email(ctx, person=False) if email_due(ctx) else {"ok": False, "summary": "No hearing is waiting for an outcome letter."}
    h = waiting[0]
    files = cl.court_files_since(ctx, str(h.get("hearing_date") or "")[:10])
    ctx, notes = cl.with_file_details(ctx)
    ctx, filled = cl.with_placeholders(ctx)
    notes = [*notes, *filled]
    about = f"HEARING REPORTED: {hearing_word(h)} at {h.get('court') or 'court'} on {hh.long_date(h)}"
    paragraphs = (
        cl.draft_paragraphs(ctx, "court-outcome", about=about, needed="what the court decided at that hearing", files=files) if files else None
    )
    if paragraphs is None:
        return {"ok": False, "summary": NO_OUTCOME_SUMMARY.format(day=hh.long_date(h))}
    title = f"{hearing_word(h)} - {cc.order_phrase(cc.order_codes(ctx))}, {hh.long_date(h)}"
    name = present_name(ctx, h)
    if (regenerate or chosen) and name.lower() in {n.lower() for n in cc.files_in(ctx, ctx.folder_path)}:
        name = cl.regenerated_name(ctx, name)
    on, anchor = cl.dated_for(ctx, "court-outcome", hearing=hh.date_of(h))
    data, errors = cl.make_letter(ctx, "court-outcome", cl.letter_data(ctx, title, paragraphs, on=on), name, final_hearing_date=anchor, on=on)
    try:
        saved = cc.upload_new(data, f"{ctx.folder_path}/{name}", ctx.token())
    except graph_files.GraphFileSafetyError:
        return {"ok": False, "summary": cc.GUARD_REFUSED}
    cc.made_link(ctx, f"{ctx.folder_path}/{name}", "Open the letter in SharePoint")
    cc.alert(f"Case flow: a court outcome letter for matter {ctx.matter_id} is drafted in the client's folder. Review it and send it.", ctx.matter_id)
    lint = f" {LINT_MARK}: {'; '.join(errors)}." if errors else " The letter linted clean."
    head = "Drafted" if saved == "created" else "Already there:"
    return {"ok": True, "summary": f"{head} {name}. Nothing was sent.{lint}{''.join(' ' + n for n in notes)}"[:400], "instance": hh.instance(h)}
