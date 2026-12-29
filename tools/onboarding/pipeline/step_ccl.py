from __future__ import annotations

import dataclasses
import datetime as dt
import logging
import re
import tempfile
import urllib.error
from pathlib import Path
from typing import Any

import field_shapes

from onboarding.pipeline import Context, active_events, last_ok_event, live_relative, result, step_ref

VARIANTS = [
    {"key": "normal", "label": "Make letter and draft email"},
    {"key": "force", "label": "Make it anyway: skip the 7-day referral check"},
]
FORCE = "force"
AUTO_VARIANT = "normal"
ADDRESS_CHECKED = "address_checked"
ADDRESS_CHECKED_VARIANT = {"key": ADDRESS_CHECKED, "label": "Make it: I have checked the client's email address"}
REGENERATE = "regenerate"

READY, DONE, EXCLUDED, WAITING, NO_FOLDER = "ready", "done", "excluded", "waiting_ws", "no_folder"
MISMATCH, NO_INTRO, BILLED = "folder_mismatch", "no_intro", "billed"
WAITING_COURT = "waiting_court"
NO_APPLICATION, RECORD_GAP, NO_ADVICE = "no_application", "record_gap", "no_advice"
NEEDS_BOTH = "needs_both"

LOG = logging.getLogger(__name__)


REFUSALS = {
    NO_FOLDER: "The client's matter folder could not be found.",
    MISMATCH: "The matter's recorded folder and the folder index disagree, so no letter was made. Check which is right.",
    DONE: "A client care letter was already made for this client. Nothing was made.",
    WAITING: "The client's signed witness statement has not come back yet. Nothing was made.",
    NO_INTRO: "The client care letter needs the client's Intro PDF, and there is none in the client's folder or its Preliminary Docs. Nothing was made.",
}


def _ai():
    from agents import ccl_pipeline

    return ccl_pipeline


def _has_postcode(text: str) -> bool:
    return bool(_ai()._POSTCODE_RE.search(text))


def _statement_address(ctx: Context) -> str:
    ai = _ai()
    folder = ai.MatterFolder(path=ctx.folder_path.rstrip("/"), surname=ctx.surname, matter_id=str(ctx.matter_id))
    token = ctx.token()
    folder = dataclasses.replace(folder, source_path=ai.source_root(folder, token))
    found = ai.find_statement(ctx.client_name, access_token=token, folder=folder)
    if not found:
        return ""
    with tempfile.TemporaryDirectory(prefix="ccl-address-") as tmp:
        out = Path(tmp) / f"ws{Path(str(found['name'])).suffix.lower()}"
        ai.graph_files.download(found["path"], out, token)
        return ai.address_in_statement(ai.statement_text(out))


def _address(ctx: Context) -> str:
    address, postcode = re.sub(r"^\s*w\s*/?\s*h\b[\s.:,-]*", "", ctx.address, flags=re.I).strip(), ctx.postcode.strip()
    if postcode and postcode.replace(" ", "").lower() not in address.replace(" ", "").lower():
        address = f"{address}, {postcode}" if address else postcode
    return address


def book_folder(ctx: Context) -> tuple[Any, str, str]:
    from onboarding.pipeline import billed

    import agwu

    found = agwu.resolve_folder(ctx.matter_id, allow_live_fallback=False, caller="step_ccl.book_folder")
    indexed = str(found.matter_folder_path or "")
    if found.status == "not_found" or not live_relative(indexed):
        return None, NO_FOLDER, "The folder index has no folder for this matter, and the step does not guess one."
    recorded = ctx.folder_path.strip()
    if recorded and live_relative(indexed) != live_relative(recorded):
        return None, MISMATCH, f"Recorded: {' / '.join(recorded.rstrip('/').rsplit('/', 2)[-2:])}. Folder index: {' / '.join(indexed.rstrip('/').rsplit('/', 2)[-2:])}."
    path = recorded or indexed
    is_billed, why = billed.is_billed(ctx.matter_id, recorded, indexed)
    if is_billed:
        return None, BILLED, billed.refusal(why)
    folder = _ai().MatterFolder(
        path=path.rstrip("/"),
        surname=ctx.surname,
        matter_id=str(ctx.matter_id),
        client_email=ctx.email,
        client_address=_address(ctx),
        our_ref=ctx.company_reference,
        order_codes=tuple(_recorded_orders(ctx)),
    )
    return folder, READY, ""


def _recorded_orders(ctx: Context) -> list[str]:
    from onboarding.pipeline import court_common

    return court_common.order_codes(ctx)


def _made_before(matter_id: str | None, name: str) -> dict[str, Any] | None:
    if matter_id and (event := last_ok_event(str(matter_id), "ccl")):
        return event
    return None


def _letter_exists(ai, name: str, token: str, folder) -> bool | None:
    try:
        return ai.ccl_already_exists(name, access_token=token, folder=folder)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def _when(event: dict[str, Any]) -> str:
    return str(event.get("created_utc") or "")[:16].replace("T", " ")


def check(
    name: str, *, token: str, folder, matter_id: str | None = "", regenerate: bool = False, not_due: str = ""
) -> dict[str, Any]:
    ai = _ai()
    surname = folder.surname
    excluded = ai._load_excluded_clients()
    if name in excluded:
        return result("blocked", f"Held back on the owner's instruction: {excluded[name]}", can_run=False, code=EXCLUDED)

    exists = False if regenerate else _letter_exists(ai, name, token, folder)
    if exists is None:
        return result("unknown", "The client's folder could not be found just now.", can_run=False, code=NO_FOLDER)
    made = None if exists or regenerate else _made_before(matter_id, name)
    if exists or made:
        detail = []
        if exists:
            detail.append("A client care letter is already in the client's folder or in Client's-Docs.")
        if made:
            detail.append(f"Made through this flow at {_when(made)} UTC.")
        return result("done", "A client care letter already exists, so a second one is not made.", detail, can_run=False, code=DONE)

    detail = [
        "Makes the Word letter in the client's folder, then a PDF, a Documenso envelope and an AI DRAFTED email.",
        "Nothing is sent. The letter is checked against the referral and the signed statement first.",
    ]
    if not_due:
        return result("blocked", not_due, detail, can_run=False, code=WAITING_COURT)
    if not ai.find_statement(name, access_token=token, folder=folder):
        return result(
            "blocked",
            f"Waiting for the client's signed witness statement in Client's-Docs-{surname}: its return is what starts the letter.",
            detail,
            can_run=False,
            code=WAITING,
        )
    if not folder.intro_path and not ai.find_intro_file(name, access_token=token, folder=folder):
        return result(
            "blocked",
            f"Waiting for the client's Intro PDF (Intro.{surname}.pdf): every client care letter needs it. "
            f"Save it in the client's folder or in Preliminary-Docs-{surname}.",
            detail,
            can_run=False,
            code=NO_INTRO,
        )
    stop = _build_stop(ai, name, token, folder)
    if stop:
        return result("blocked", stop[1], detail, can_run=False, code=stop[0])
    from agents import auto_draft_hold

    held, why = auto_draft_hold.is_held()
    if held:
        detail.append(f"Automatic drafting is on hold ({why}). Pressing the button here is manual and still runs.")
    variants = list(VARIANTS)
    stale, unconfirmed = _needs_a_person(ai, name, folder)
    summary = "Ready to make the letter."
    if stale:
        summary += f' The referral is {stale} days old, so the ordinary button stops: use "Make it anyway" once you have decided the client is still current.'
    if unconfirmed:
        detail.append("Worth a look before it is sent: the client's email address needs a check. The letter and draft are made all the same.")
    return result("todo", summary, detail, can_run=True, run_label="Make letter", variants=variants, code=READY)


def _build_stop(ai, name: str, token: str, folder) -> tuple[str, str] | None:
    if gap := ai.matter_record_problem(folder):
        return RECORD_GAP, f"Not ready: {gap}. Put it right on the matter record, then look again."
    problem, forms = ai.application_problem(name, access_token=token, folder=folder)
    if problem:
        return NO_APPLICATION, f"Not ready: {problem}."
    recorded = tuple(folder.order_codes)
    if missing := ai.missing_advice_blocks(ai.possible_order_types(forms, recorded)):
        return NO_ADVICE, f"Not ready: {ai.advice_missing_message(missing)}."
    return None


def _needs_a_person(ai, name: str, folder) -> tuple[int, bool]:
    from recipient_identity import NEEDS_CONFIRMATION, REFUSE, check_client_recipient

    age = ai._referral_age_days({"referral_received_utc": f"{ai.reference_day(folder).isoformat()}T00:00:00+00:00"}) or 0
    decision = check_client_recipient(expected_names=[name], addresses=[folder.client_email.strip()]).decision
    return (int(age) if age > ai.STALE_REFERRAL_DAYS else 0), decision in (NEEDS_CONFIRMATION, REFUSE)


def attempt(
    name: str,
    *,
    force: bool = False,
    dry_run: bool = False,
    matter_id: str | None = None,
    recipient_confirmed: bool = False,
    folder,
    save_as=None,
) -> dict[str, Any]:
    options: dict[str, Any] = {"dry_run": dry_run, "folder": folder}
    if force:
        options["force"] = True
    if matter_id and str(matter_id).isdigit():
        options["matter_id"] = str(matter_id)
    if recipient_confirmed:
        options["recipient_confirmed"] = True
    if save_as is not None:
        options["save_as"] = save_as
    return _ai().build_and_save(name, **options)


def summary_of(out: dict[str, Any], *, again: bool = False) -> dict[str, Any]:
    state = out.get("status")
    if state == "done":
        if out.get("finalise_error"):
            return {"ok": False, "summary": f"The Word letter was saved, but its PDF did not finish: {str(out['finalise_error'])[:160]}. Nothing was sent."}
        made = out.get("finalise") or {}
        parts = ["Client care letter saved in the client's Lexcel folder as Word and PDF"]
        if again:
            parts = [f"New client care letter saved beside the earlier one, as {str(out.get('saved_path') or '').rsplit('/', 1)[-1]}"]
        if made.get("skipped"):
            parts.append("no signing and no email: a person sends it")
        warning = f" Check the address before sending: {out['address_warning']}" if out.get("address_warning") else ""
        kept = " The earlier letter is left as it is." if again else ""
        return {"ok": True, "summary": ("; ".join(parts) + ". Nothing was sent." + kept + warning)[:300], "links": made_links(out)}
    if state == "blocked":
        reason = str(out.get("reason") or "blocked")
        hint = ' Use "Make it anyway" if you have decided this client is still current.' if "days old" in reason else ""
        if _ai().RECIPIENT_CHECK_MARKER in reason:
            hint = " Check the address, then use \"Make it: I have checked the client's email address\"."
        return {"ok": False, "summary": f"Not made: {reason}.{hint}"[:300]}
    return {"ok": False, "summary": f"Not made: the letter pipeline gave an unexpected answer ({state})."}


def made_links(out: dict[str, Any]) -> list[dict[str, str]]:
    links = []
    try:
        import graph_files

        url = graph_files.short_link_for_path(str(out.get("saved_path") or ""))
        if url:
            links.append({"label": "Open the letter in SharePoint", "url": url})
    except Exception:
        pass
    draft = str((out.get("finalise") or {}).get("draft_web_link") or "")
    if draft:
        links.append({"label": "Open the draft in Outlook", "url": draft})
    return links


def _not_here(code: str, why: str) -> dict[str, Any]:
    if code == BILLED:
        return result("blocked", REFUSALS.get(code) or why, [why], can_run=False, code=code)
    if code == MISMATCH:
        summary = "The matter's recorded folder and the folder index disagree. Nothing is made until they agree."
        return result("attention", summary, [why], can_run=False, code=code)
    return result("unknown", "The client's matter folder could not be found in the folder index.", [why], can_run=False, code=code)


def _refusal(code: str, summary: str) -> str:
    if code == NO_FOLDER:
        return "The client's matter folder could not be found, so no letter was made."
    if code in (NO_APPLICATION, RECORD_GAP, NO_ADVICE, NEEDS_BOTH):
        return f"{summary} Nothing was made."
    return REFUSALS.get(code) or summary


DAYS_AFTER_COURT_EMAIL = 3


def court_stage(ctx: Context) -> tuple[bool, str]:
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import hearings as hh
    from onboarding.pipeline import step_court_email

    if cc.handled(ctx, "court_reply"):
        return True, "the first court order is filed"
    day, how = step_court_email.gone_to_court(ctx)
    if not how:
        return False, f"Waiting: the client care letter follows the first court order, or 3 working days after the court email is sent ({step_ref('court_email')}), and neither has happened yet."
    try:
        sent_on = dt.date.fromisoformat(day)
    except ValueError:
        return False, "Waiting: the date the application went to the court could not be read, so the letter's due date cannot be worked out. It is still due at the first court order."
    due_on = hh.add_working_days(sent_on, DAYS_AFTER_COURT_EMAIL)
    if hh.london_today() >= due_on:
        return True, f"{DAYS_AFTER_COURT_EMAIL} working days have passed since {how} on {sent_on:%d/%m/%Y}"
    return False, (
        f"Waiting: the client care letter is due on {due_on.day} {due_on:%B %Y}, {DAYS_AFTER_COURT_EMAIL} working days after {how} "
        f"on {sent_on.day} {sent_on:%B %Y}, or sooner if the first court order comes."
    )


AUTO_CANCELLED, AUTO_RESUMED = "auto_cancelled", "auto_resumed"


def auto_cancel(matter_id: str, by: str, *, resume: bool = False, db_path=None) -> dict[str, Any]:
    from onboarding.pipeline import log_event

    who = " ".join(str(by or "").split())
    if not who:
        return {"ok": False, "message": "A name is needed."}
    if resume:
        log_event(str(matter_id), "ccl", AUTO_RESUMED, f"The automatic client care letter was switched back on by {who}.", who, "manual", db_path=db_path)
        return {"ok": True, "message": "The automatic client care letter is back on."}
    log_event(
        str(matter_id), "ccl", AUTO_CANCELLED,
        f"The automatic client care letter was cancelled by {who}. Make now still makes it.", who, "manual", db_path=db_path,
    )
    return {"ok": True, "message": "Cancelled: Case flow will not make the letter by itself. Make now still makes it."}


def auto_cancelled(matter_id: str, *, db_path=None) -> dict[str, Any] | None:
    for e in active_events(str(matter_id), db_path=db_path):
        if e["step"] == "ccl" and e["status"] in (AUTO_CANCELLED, AUTO_RESUMED):
            return e if e["status"] == AUTO_CANCELLED else None
    return None


def auto_blocker(ctx: Context) -> str:
    from onboarding.pipeline import ccl_switch

    if not ccl_switch.is_on():
        return ccl_switch.OFF_SUMMARY
    cancel = auto_cancelled(ctx.matter_id)
    if cancel:
        return f"the automatic client care letter was cancelled by {cancel.get('by') or 'a person'}. Press Make now to make it."
    return ""


def countdown(ctx: Context) -> dict[str, Any]:
    from agents import auto_draft_hold
    from onboarding.pipeline import hearings as hh
    from onboarding.pipeline import step_court_email

    held, why_held = auto_draft_hold.is_held()
    cancel = auto_cancelled(ctx.matter_id)
    base: dict[str, Any] = {"held": bool(held), "held_why": str(why_held or "") if held else "", "cancelled": bool(cancel),
                            "cancelled_by": str((cancel or {}).get("by") or "")}
    due, why = court_stage(ctx)
    if due:
        return {**base, "state": "due", "days_left": 0, "why": why}
    day, how = step_court_email.gone_to_court(ctx)
    try:
        sent_on = dt.date.fromisoformat(day) if how else None
    except ValueError:
        sent_on = None
    if sent_on is None:
        return {**base, "state": "waiting", "why": why.removeprefix("Waiting: ")}
    due_on = hh.add_working_days(sent_on, DAYS_AFTER_COURT_EMAIL)
    today, left = hh.london_today(), 0
    while hh.add_working_days(today, left) < due_on:
        left += 1
    return {**base, "state": "counting", "days_left": max(left, 1), "due_on": due_on.isoformat(), "why": why.removeprefix("Waiting: ")}


def _court_stage(ctx: Context) -> tuple[bool, str]:
    return ctx.cached("ccl-court-stage", lambda: court_stage(ctx))


def status(ctx: Context) -> dict[str, Any]:
    view = _status(ctx)
    if view.get("status") in ("done", "blocked", "unknown") or view.get("code") in (BILLED, MISMATCH):
        return view
    due, why = _court_stage(ctx)
    if not due:
        return result("blocked", why, list(view.get("detail") or []), can_run=False, code=WAITING_COURT)
    return {**view, "detail": [*view.get("detail", []), f"Due: {why}."]}


def _status(ctx: Context) -> dict[str, Any]:
    due, why = _court_stage(ctx)
    waiting = "" if due else why
    folder, code, why = ctx.cached("ccl-book-folder", lambda: book_folder(ctx))
    if folder is None:
        return _not_here(code, why)
    return check(ctx.client_name, token=ctx.token(), matter_id=ctx.matter_id, folder=folder, not_due=waiting)


def run_for_client(
    name: str, *, token: str, folder, matter_id: str | None = "", variant: str = "", save_as=None
) -> dict[str, Any]:
    again = save_as is not None
    verdict = check(name, token=token, matter_id=matter_id, regenerate=again, folder=folder)
    if verdict["code"] != READY:
        return {"ok": False, "summary": _refusal(verdict["code"], verdict["summary"])}
    out = attempt(
        name,
        force=(variant == FORCE or again),
        matter_id=matter_id,
        recipient_confirmed=(variant == ADDRESS_CHECKED),
        save_as=save_as,
        folder=folder,
    )
    if out.get("status") == "done":
        record_letter(out, name, matter_id=folder.matter_id, variant=variant)
    return summary_of(out, again=again)


ARTEFACT_TYPE = "opening_letter"


def record_letter(out: dict[str, Any], name: str, *, matter_id: str | None = "", variant: str = "") -> int | None:
    try:
        from usage.output_feedback import record_output

        made = out.get("finalise") or {}
        saved_path = str(out.get("saved_path") or "")
        pdf = made.get("saved_pdf") or {}
        return record_output(
            {
                "artefact_type": ARTEFACT_TYPE,
                "client_name": name,
                "matter_ref": str(matter_id or ""),
                "path_or_message_id": saved_path,
                "template_used": "ccl_pipeline.build_and_save",
                "title_or_subject": saved_path.rsplit("/", 1)[-1],
                "prompt_summary": f"Case flow {step_ref('ccl')} client care letter",
                "agent_version": "step_ccl.py",
                "metadata": {
                    "source": "caseflow-ccl",
                    "variant": variant or "normal",
                    "pdf_item_id": str(pdf.get("item_id") or "") if isinstance(pdf, dict) else "",
                    "pdf_path": str(pdf.get("path") or "") if isinstance(pdf, dict) else "",
                    "draft_id": str(made.get("draft_id") or ""),
                    "documenso_envelopes": len(made.get("documenso_envelopes") or []),
                    "finalised": bool(made) and not out.get("finalise_error"),
                },
            }
        )
    except Exception as exc:
        LOG.warning("CCL made but not recorded in output feedback: %s", type(exc).__name__)
        return None


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    due, why = court_stage(ctx)
    if not due:
        return {"ok": False, "summary": f"Not made: {why}"[:300]}
    return run_on_request(ctx, variant=variant, by=by)


def run_on_request(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    if variant == REGENERATE:
        return regenerate(ctx, by=by)
    from onboarding.pipeline import client_letters, letter_options

    if letter_options.current().from_file:
        ctx = dataclasses.replace(ctx, email=field_shapes.known_value(ctx.email), address=field_shapes.known_value(ctx.address))
        ctx, _notes = client_letters.with_file_details(ctx)
        if not ctx.address.strip() or not _has_postcode(_address(ctx)):
            ctx = dataclasses.replace(ctx, address=_statement_address(ctx) or ctx.address)
        ctx, _notes = client_letters.with_placeholders(ctx)
    folder, code, why = book_folder(ctx)
    if folder is None:
        return {"ok": False, "summary": f"{_refusal(code, '')} {why}"}
    if letter_options.current().from_file:
        folder = dataclasses.replace(folder, source_path=_ai().source_root(folder, ctx.token()))
    return run_for_client(ctx.client_name, token=ctx.token(), matter_id=ctx.matter_id, variant=variant, folder=folder)


def letter_email_subject() -> str:
    from agents import opening_letter_finalise

    subject, _body = opening_letter_finalise.load_email_template()
    return subject.split("|", 1)[0].strip()


def regenerate_lock(ctx: Context) -> str:
    from agents import documenso_envelopes as denv
    from onboarding.pipeline import court_common as cc

    for row in reversed(denv.matter_envelope_records(str(ctx.matter_id), "CCL")):
        status = str(row.get("status") or "").upper()
        if status != "COMPLETED" and denv.api_enabled():
            try:
                status = denv.envelope_signing_state(str(row.get("document_id") or "")).get("status") or status
            except Exception:
                pass
        if status == "COMPLETED":
            return "The client has signed the opening client care letter in Documenso, so it is not made again."
    sent = cc.sent_matching(ctx, ctx.client_name, subject_has=letter_email_subject(), to=ctx.email)
    if sent is None:
        return "The sent folder could not be read to check the letter has not been sent, so it is not made again just now. Try again shortly."
    if sent:
        day = str(sent[0].get("sentDateTime") or "")[:10]
        try:
            sent_on = dt.date.fromisoformat(day)
            when = f" on {sent_on.day} {sent_on:%B %Y}"
        except ValueError:
            when = ""
        return f"The opening client care letter was sent to the client{when}, so it is not made again."
    return ""


def regenerate(ctx: Context, *, by: str = "") -> dict[str, Any]:
    from onboarding.pipeline import client_letters as cl

    lock = regenerate_lock(ctx)
    if lock:
        return {"ok": False, "summary": f"Not made: {lock}"}

    def save_as(file_name: str) -> str:
        return cl.regenerated_name(ctx, file_name)

    folder, code, why = book_folder(ctx)
    if folder is None:
        return {"ok": False, "summary": f"{_refusal(code, '')} {why}"}
    return run_for_client(ctx.client_name, token=ctx.token(), matter_id=ctx.matter_id, variant=REGENERATE, folder=folder, save_as=save_as)
