from __future__ import annotations

import re
from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, NOT_NEEDED, Context, result, step_ref
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import hearings
from onboarding.pipeline import step_sos_received as received

STEP = "sos_to_court"
TEMPLATE = "sos-to-court.eml"


def pending(ctx: Context, *, db_path: Any = None) -> list[dict[str, Any]]:
    filed = cc.handled(ctx, received.STEP, db_path=db_path)
    sent = cc.handled(ctx, STEP, db_path=db_path)
    return [
        t
        for t in cc.triggers(ctx, received.KIND, db_path=db_path)
        if received.instance(t) in filed and received.instance(t) not in sent
    ]


SUBJECT_MARK = "Filing Statement of Service to Court"


def unsent(ctx: Context, *, db_path: Any = None) -> list[str]:
    drafted = [e["instance"] for e in cc.handled_events(ctx, STEP, db_path=db_path) if e["status"] == "ok"]
    name = cc.case_name(ctx)
    if not drafted or not name:
        return drafted
    to, _reason = ctx.cached("court-email", lambda: _court_email(ctx))
    hits = cc.sent_matching(ctx, cc.case_name_forms(ctx), subject_has=SUBJECT_MARK, to=to or "") or []
    return drafted[len(hits):]


def pending_instances(ctx: Context, *, db_path: Any = None) -> list[str]:
    return [received.instance(t) for t in pending(ctx, db_path=db_path)] + unsent(ctx, db_path=db_path)


def on_marked_done(ctx: Context, instances: list[str], *, db_path: Any = None) -> None:
    for item in instances:
        cc.consume(int(item.split(":", 1)[1]), db_path=db_path)


def sos_files(ctx: Context, n: int) -> list[str]:
    pattern = re.compile(rf"^SOS {n}-\d+ ", re.I)
    out = []
    for folder in cc.court_orders_folders(ctx):
        out += [f"{folder}/{name}" for name in cc.files_in(ctx, folder) if pattern.match(name)]
    return out


def _left_out(ctx: Context) -> dict[str, str]:
    out = {}
    if not cc.court_case_number(ctx):
        out["CASE_REF"] = "the court case number"
    out["HEARING_TIME"] = "the hearing time"
    return out


def _no_date(why: str, extra: list[str]) -> dict[str, Any]:
    return result(
        "attention",
        f"{why} The hearing date in the statement of service email is never guessed.",
        ["Record the hearing on the hearing calendar, then look again.", *extra],
        can_run=False,
        actor=ACTOR_YOU,
    )


def status(ctx: Context) -> dict[str, Any]:
    waiting = pending(ctx)
    sent = cc.handled(ctx, STEP)
    if not waiting:
        to_send = unsent(ctx)
        if to_send:
            return result(
                "attention",
                f"{len(to_send)} statement(s) of service drafted to court and not yet sent. Review them in Drafts and send them.",
                ["Done once each is in the sent folder, or mark it done."],
                can_run=False,
                actor=ACTOR_YOU,
                idle=True,
            )
        if sent:
            return result("done", f"{len(sent)} statement(s) of service sent to court.", can_run=False)
        return result(NOT_NEEDED, f"Not needed yet: no statement of service has been filed ({step_ref('sos_received')}).", can_run=False, actor="", idle=True)
    note = received.counsel_note(ctx)
    extra = [note] if note else []
    to, reason = ctx.cached("court-email", lambda: _court_email(ctx))
    if not to:
        return result("attention", "The court's email is not recorded, so the statement cannot be emailed yet.", [reason, f"Confirm the court at {step_ref('court_email')}.", *extra], can_run=False, actor=ACTOR_YOU)
    if not cc.case_name(ctx):
        return result("attention", "The respondent is not recorded on the matter.", extra, can_run=False, actor=ACTOR_YOU)
    date, source, why = hearings.chosen_hearing(ctx)
    if not date:
        return _no_date(why, extra)
    from_folder = source == "folder"
    gaps = _left_out(ctx)
    where = "the hearing folder" if from_folder else "the hearing calendar"
    detail = [f"{len(waiting)} waiting; one email to {to} each. Hearing date: {date} (from {where}).", *([hearings.FOLDER_FLAG] if from_folder else []), *extra]
    if gaps:
        detail.append("Not on record, left out of the email for you to add: " + ", ".join(gaps.values()) + ".")
    summary = "Ready to draft the statement of service to court."
    if from_folder:
        summary = f"{summary} {hearings.FOLDER_FLAG}"
    return result("todo", summary, detail, can_run=True, run_label="Draft email to court", actor=ACTOR_FLOW)


def _court_email(ctx: Context) -> tuple[str | None, str]:
    from onboarding.matter_court import get_matter_court_email

    return get_matter_court_email(ctx.matter_id, mailbox_search=False, sending=True)


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from documents.placeholder_check import PlaceholderInDraft

    waiting = pending(ctx)
    if not waiting:
        return {"ok": False, "summary": "No filed statement of service is waiting to go to court."}
    to, reason = _court_email(ctx)
    if not to:
        return {"ok": False, "summary": f"Nothing was drafted: {reason}"}
    if not cc.case_name(ctx):
        return {"ok": False, "summary": "Nothing was drafted: the respondent is not recorded on the matter."}
    date, source, why = hearings.chosen_hearing(ctx)
    if not date:
        return {"ok": False, "summary": f"Nothing was drafted: {why}"}
    trigger = waiting[0]
    n = cc.ordinal(cc.triggers(ctx, received.KIND, include_consumed=True), trigger["trigger_id"])
    paths = sos_files(ctx, n)
    if not paths:
        return {"ok": False, "summary": f"Nothing was drafted: statement of service {n} is not in the Court-Orders folder (SOS {n}-1 ...). If it went by hand, mark this step done."}
    subject, body = cc.load_template(TEMPLATE)
    gaps = _left_out(ctx)
    body = cc.drop_lines(body, gaps)
    if "CASE_REF" in gaps:
        subject = subject.replace("{{CASE_REF}} || ", "")
    values = {"CASE_REF": cc.court_case_number(ctx), "CASE_NAME": cc.case_name(ctx), "HEARING_DATE": date}
    subject = cc.fill(subject, values, escape=False)
    body = cc.fill(body, values, escape=True)
    files = [(p.rsplit("/", 1)[-1], cc.download(p)) for p in paths]
    try:
        cc.make_draft(ctx, subject=subject, html_body=body, to=[to], files=files, source="caseflow-sos-to-court")
    except PlaceholderInDraft as exc:
        return {"ok": False, "summary": cc.placeholder_refusal(exc)}
    cc.consume(trigger["trigger_id"])
    from_folder = source == "folder"
    flag = f" {hearings.FOLDER_FLAG}" if from_folder else ""
    tail = f" Add before sending: {', '.join(gaps.values())}." if gaps else ""
    return {
        "ok": True,
        "summary": f"Statement of service {n} drafted to {to} with the hearing date {date}.{flag} Find it in Drafts, marked AI DRAFTED. Nothing was sent.{tail}"[:400],
        "instance": received.instance(trigger),
    }
