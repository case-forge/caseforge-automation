from __future__ import annotations

import base64
import datetime as dt
import html
import re
import tempfile
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from onboarding.pipeline import ACTOR_YOU, NOT_NEEDED, REPO_ROOT_DIR, Context, active_events, events, result, step_ref
from onboarding.pipeline import email_button, step_statement

LOA_BUTTON_LABEL = "Sign your Letter of Authority"
WS_BUTTON_LABEL = "Sign your Witness Statement"
from documents.order_text_case import hyphenate_non_molestation, normalise_order_text, restore_acronyms
import firm_pack

TEMPLATES_DIR = firm_pack.path("templates", "Email Templates")
VARIANT_SPECS: dict[str, dict[str, Any]] = {
    "loa_signing": {
        "template": "loa-envelope-ws-attached-to-client.eml",
        "label": "Draft email",
    },
}
RETIRED_VARIANTS = frozenset({"loa_only", "loa_only_address_checked"})
VARIANTS = [{"key": k, "label": v["label"]} for k, v in VARIANT_SPECS.items()]
AUTO_VARIANT = "loa_signing"
TEMPLATE_FOR = {key: spec["template"] for key, spec in VARIANT_SPECS.items()}
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
LOA_DOCUMENT_TYPE = "LOA"
ENVELOPE_WORDS = "Letter of Authority envelope "
ENVELOPE_MADE = " is made and waiting for the client."
_ENVELOPE_RE = re.compile(re.escape(ENVELOPE_WORDS) + r"([A-Za-z0-9_\-]+)")
NEW, REUSE, REFUSE = "new", "reuse", "refuse"


def _first_name(name: str) -> str:
    return (name.split() or [""])[0].title()


def _full_name(name: str) -> str:
    text = " ".join(str(name or "").split())
    return text.title() if text.isupper() or text.islower() else text


AMEND_PAGE_TEMPLATE = "loa-amend-page-to-client.eml"
AMENDED_PAGE_TEMPLATE = "amended-page-to-client.eml"
AMEND_ONLY_PAGE_TEMPLATE = "amend-only-page-to-client.eml"
AMEND_ONLY_BUTTON_LABEL = "Change your statement"
APPROVE_BUTTON_LABEL = "Approve"
AMEND_PAGE_BUTTON_LABEL = "Amend"
AMEND_BUTTON_LABEL = "Check and sign your documents"
FAQ_BUTTON_LABEL = "Frequently asked questions"


def load_template(variant: str, template: str = "") -> tuple[str, str]:
    message = BytesParser(policy=policy.default).parsebytes((TEMPLATES_DIR / (template or TEMPLATE_FOR[variant])).read_bytes())
    subject = " ".join(str(message.get("Subject") or "").split())
    body = str(message.get_content())
    if not subject or "<html" not in body:
        raise RuntimeError("The email template is missing a subject or HTML body.")
    return subject, body[body.index("<html") :]


def signing_link_paragraph(url: str) -> str:
    return email_button.button(url, LOA_BUTTON_LABEL)


_SMALL_WORDS = {"and", "or", "of", "for", "the", "a", "an", "to", "in", "on", "under"}


def order_name(order_text: str) -> str:
    text = hyphenate_non_molestation(" ".join(str(order_text or "").split()))
    if not text:
        return "court order"
    stored_sentence_case = text == normalise_order_text(text.upper())
    if not (text.isupper() or text.islower() or stored_sentence_case):
        return text
    words = []
    for i, word in enumerate(text.lower().split(" ")):
        if i and word in _SMALL_WORDS:
            words.append(word)
        else:
            words.append("-".join(part[:1].upper() + part[1:] for part in word.split("-")))
    return restore_acronyms(" ".join(words))


def order_article(order: str) -> str:
    return "an" if order[:1].lower() in "aeiou" else "a"


def build_payload(
    variant: str, *, client_name: str, client_email: str, order_text: str, signing_url: str, attachments: list[dict[str, str]], ws_signing_url: str = "",
    template: str = "", fill: dict[str, str] | None = None,
) -> dict[str, Any]:
    from graph_mail_safe_ops import _prepare_draft_body, _recipient_rows, draft_categories

    subject, body = load_template(variant, template)
    for marker, value in (fill or {}).items():
        body = body.replace(marker, value)
    order = order_name(order_text)
    for marker, value in (
        ("{{CLIENT_SALUTATION}}", html.escape(_first_name(client_name))),
        ("{{CLIENT_FULL_NAME}}", html.escape(_full_name(client_name))),
        ("{{TIMELINE}}", email_button.timeline(1)),
        ("{{ORDER_ARTICLE}}", order_article(order)),
        ("{{ORDER_TEXT}}", html.escape(order)),
    ):
        body = body.replace(marker, value)
    body = body.replace("{{SIGNING_LINK_PARAGRAPH}}", signing_link_paragraph(signing_url))
    if ws_signing_url:
        body = body.replace("{{WS_SIGNING_LINK}}", email_button.button(ws_signing_url, WS_BUTTON_LABEL))
    if "{{" in body or "}}" in body:
        raise RuntimeError("An unfilled placeholder was left in the email.")
    prepared = _prepare_draft_body(body, "HTML")
    return {
        "subject": subject,
        "body": {"contentType": "HTML", "content": prepared},
        "toRecipients": _recipient_rows([client_email.strip()]),
        "ccRecipients": [],
        "bccRecipients": [],
        "isDraft": True,
        "categories": draft_categories(),
        "attachments": attachments,
    }


def recipient_check(ctx: Context):
    from recipient_identity import check_client_recipient
    from onboarding.pipeline import email_confirmation
    from clientdb_sql import client_email_owner_lookup

    return check_client_recipient(
        confirmed_addresses=email_confirmation.confirmed_addresses(ctx.matter_id),
        expected_names=[ctx.client_name],
        addresses=[ctx.email],
        owner_lookup=client_email_owner_lookup([ctx.email]),
        expected_matter_id=str(ctx.matter_id or ""),
        respondent_names=[ctx.respondent] if ctx.respondent else [],
        respondent_addresses=_respondent_addresses(ctx),
    )


def _respondent_addresses(ctx: Context) -> list[str]:
    try:
        import clientdb_sql

        return [
            str(p.get("email_primary") or "").strip()
            for p in clientdb_sql.list_parties(str(ctx.matter_id))
            if str(p.get("role") or "").strip().lower() == "respondent" and str(p.get("email_primary") or "").strip()
        ]
    except Exception:
        return []


def address_warning(ctx: Context) -> str:
    if not ctx.email:
        return ""
    from recipient_identity import NEEDS_CONFIRMATION, REFUSE

    check = recipient_check(ctx)
    if check.decision in (NEEDS_CONFIRMATION, REFUSE) or getattr(check, "other_client", False):
        return str(check.reason or "the address needs a check before it is sent.")
    return ""


def _drafted(ctx: Context) -> dict[str, str]:
    for e in active_events(ctx.matter_id):
        if e["step"] != "email" or e["status"] != "ok":
            continue
        if ENVELOPE_MADE in str(e.get("summary") or ""):
            return {}
        return {"Email": e["created_utc"][:16].replace("T", " ")}
    return {}


def logged_envelope(ctx: Context) -> dict[str, str] | None:
    ran: dict[str, str] | None = None
    for e in events(ctx.matter_id, limit=1000):
        if e["step"] != "email":
            continue
        summary = str(e.get("summary") or "")
        if e["status"] == "ok" or (e["status"] == "failed" and summary.startswith(ENVELOPE_WORDS)):
            made = str(e.get("created_utc") or "")[:10]
            found = _ENVELOPE_RE.search(summary)
            if found:
                return {"id": found.group(1), "made": made}
            ran = ran or {"id": "", "made": made}
    return ran


def existing_envelope(ctx: Context) -> dict[str, str] | None:
    from agents import documenso_envelopes as denv

    logged = logged_envelope(ctx)
    if logged and logged["id"]:
        return logged
    row = denv.find_existing_envelope_by_matter(ctx.matter_id, LOA_DOCUMENT_TYPE, strict=True)
    if row:
        return {"id": str(row.get("document_id") or "").strip(), "made": str(row.get("created_utc") or "")[:10]}
    return logged


FIRST_EMAIL_SUBJECT = "Letter of Authority & Statement for Signature"


def second_press(ctx: Context) -> tuple[str, str, str]:
    from agents import documenso_envelopes as denv
    from onboarding.pipeline import markers

    try:
        if markers.on_record(ctx.matter_id, "loa"):
            return REFUSE, "the signed Letter of Authority is already on file.", ""
        existing = existing_envelope(ctx)
    except Exception as exc:
        return REFUSE, f"it could not be read whether this matter already has a Letter of Authority envelope ({type(exc).__name__}). A second one is never made on a guess.", ""
    if not existing:
        return NEW, "", ""
    when = existing["made"] or "an earlier date"
    number = existing["id"]
    if not number:
        return REFUSE, f"this matter already has a Letter of Authority envelope (made {when}) and its number is not on record. A second one is never made: copy its link from Documenso.", ""
    try:
        state = denv.envelope_signing_state(number)
    except Exception as exc:
        return REFUSE, f"this matter's Letter of Authority envelope {number} (made {when}) could not be read from Documenso ({type(exc).__name__}). A second one is never made: try again, or copy its link from Documenso.", ""
    status, link = str(state.get("status") or ""), str(state.get("signing_url") or "")
    if status == "COMPLETED":
        return REFUSE, f"the client has already signed the Letter of Authority (envelope {number}).", ""
    if status == "PENDING" and link.startswith("https://"):
        return REUSE, number, link
    said = f"is {status}" if status else "has no state"
    return REFUSE, f"this matter's Letter of Authority envelope {number} (made {when}) {said} in Documenso, with no signing link to use. A second one is never made: open it in Documenso.", ""


def auto_blocker(ctx: Context) -> str:
    from agents import documenso_envelopes as denv

    try:
        found = denv.find_existing_envelope_by_matter(ctx.matter_id, "LOA", strict=True)
    except Exception as exc:
        return f"the record of Letter of Authority envelopes could not be read ({type(exc).__name__})."
    return "a Letter of Authority envelope already exists for this matter, made outside Caseflow." if found else ""


def status(ctx: Context) -> dict[str, Any]:
    docs, _files = step_statement.docx_candidates(ctx)
    ws_ready = bool(docs) and any(d["name"].lower() == step_statement.output_name(ctx).lower() for d in docs)
    problems = []
    if not ctx.email:
        problems.append("the client has no email address on record")
    if not ws_ready:
        problems.append(f"{step_statement.output_name(ctx)} is not in Preliminary Docs yet ({step_ref('statement')})")
    elif step_statement.hand_saved(ctx) is not None:
        problems.append(f"{step_statement.output_name(ctx)} was saved by a person and has not been cleaned ({step_ref('statement')})")
    drafted = _drafted(ctx)
    detail = [f"To: {ctx.email or 'no email on record'}", "The email carries the statement to sign online (signing it is approval), attached in Word and PDF to read.", "A run makes an AI DRAFTED draft. On Auto it is armed to leave 15 minutes later; on Manual it stays a draft. One Letter of Authority envelope per matter, never a second."]
    detail += [f"{k} drafted at {v} UTC" for k, v in drafted.items()]
    try:
        from onboarding import pipeline as pl
        from onboarding.pipeline import send_guard

        detail += send_guard.lines(ctx.matter_id, FIRST_EMAIL_SUBJECT, 0, manual=pl.effective_mode(ctx.matter_id) != "auto")
    except Exception:
        pass
    if not ws_ready and not drafted:
        signed_name = step_statement.signed_on_file(ctx)
        if signed_name:
            return result(NOT_NEEDED, step_statement.signed_not_needed(signed_name), ["No Letter of Authority email with a statement attached is drafted."], can_run=False, actor="")
    if problems:
        return result("blocked", "Not ready: " + "; ".join(problems) + ".", detail, can_run=False, variants=VARIANTS)
    warning = address_warning(ctx)
    if warning:
        detail.append(f"Worth a look before it is sent: {warning}")
    if drafted:
        return result("done", "The email is drafted. Running it again drafts it with the same Letter of Authority envelope, never a second one; a statement to sign online gets a new link and the earlier one is cancelled.", detail, can_run=True, run_label="Draft email", variants=VARIANTS)
    signed = step_statement.signed_ws_exists(ctx)
    if signed:
        step_statement.flag_signed_ws(ctx, signed, "email")
        return result("attention", step_statement.signed_ws_message(ctx, signed, "email"), ["No Letter of Authority email with a statement attached is drafted."], can_run=False, actor=ACTOR_YOU)
    return result("todo", "Ready to draft the email.", detail, can_run=True, run_label="Draft email", variants=VARIANTS)


def run(ctx: Context, *, variant: str = AUTO_VARIANT, by: str = "") -> dict[str, Any]:
    import graph_files
    from agents import documenso_form_templates as forms

    signed = [] if _drafted(ctx) else step_statement.signed_ws_exists(ctx)
    if signed:
        step_statement.flag_signed_ws(ctx, signed, "email")
        return {"ok": False, "summary": "Refused: " + step_statement.signed_ws_message(ctx, signed, "email")}
    variant = variant or AUTO_VARIANT
    if variant in RETIRED_VARIANTS:
        return {"ok": False, "summary": "That email style is retired: nothing was drafted. Draft email with the statement to sign online."}
    if VARIANT_SPECS.get(variant) is None:
        return {"ok": False, "summary": "Choose which email to draft."}
    if not ctx.email:
        return {"ok": False, "summary": "The client has no email address on record."}
    if str(by or "").strip().lower() in ("", "auto"):
        from onboarding.pipeline import send_guard

        already = send_guard.already_made(ctx.matter_id, FIRST_EMAIL_SUBJECT, 0)
        if already:
            return {"ok": False, "summary": f"Nothing was drafted: {already}. A person can draft it again with the button."[:300]}
    warning = address_warning(ctx)
    note = f" Check the address before sending: {warning}" if warning else ""
    press, word, link = second_press(ctx)
    if press == REFUSE:
        return {"ok": False, "summary": f"Nothing was made: {word}"[:300]}
    token = graph_files.token()
    ws_docx = step_statement._download({"_dir": step_statement.prelim_path(ctx), "name": step_statement.output_name(ctx)})
    from onboarding.pipeline import ws_signing

    try:
        attach_docx, ws_pdf = ws_signing.signing_copies(ctx, token, ws_docx)
        if len(attach_docx) + len(ws_pdf) > MAX_ATTACHMENT_BYTES:
            return {"ok": False, "summary": "The statement is too large to attach to a draft."}
        ws_envelope, voided = ws_signing.send_draft_for_signing(ctx, ws_docx, token=token, pdf=ws_pdf)
    except ws_signing.DraftNotSent as exc:
        return {"ok": False, "summary": f"No email was drafted: {exc}. Fix that, then press again."[:300]}
    ws_words = f" {ws_signing.DRAFT_ENVELOPE_WORDS}{ws_envelope.envelope_id or ws_envelope.document_id} for the statement to sign online{ws_signing.voided_words(voided)}."
    if press == REUSE:
        envelope_id = word
    else:
        draft = forms.instantiate("loa", recipient_name=ctx.client_name, recipient_email=ctx.email, prefill=None, external_id=ctx.matter_id, title=f"Letter of Authority - {ctx.surname}")
        envelope_id = str(draft.get("envelopeId") or "")
        try:
            forms.send(draft)
        except Exception as exc:
            return {"ok": False, "summary": f"{ENVELOPE_WORDS}{envelope_id} was made, but not sent for signing ({type(exc).__name__}). A second envelope is never made: press again."[:300]}
    from onboarding import pipeline as pl

    pl.log_event(
        ctx.matter_id, "email", "ok", f"{ENVELOPE_WORDS}{envelope_id}{ENVELOPE_MADE}{ws_words}", by or "Case flow",
        "auto" if str(by or "").strip().lower() in ("", "auto") else "manual", instance=variant,
    )
    from onboarding.pipeline import board_email

    try:
        report = board_email.make(ctx, step="email", watch_round=0, arm_when_fits=True)
    except Exception as exc:
        return {"ok": False, "summary": f"{ENVELOPE_WORDS}{envelope_id} was made, but the email was not drafted ({type(exc).__name__}: {str(exc)[:140]}). A second envelope is never made: press again to draft it with the same one."[:400]}
    first = (f"Email drafted again with the same {ENVELOPE_WORDS}{envelope_id}: no second envelope was made."
             if press == REUSE else f"Email drafted: {ENVELOPE_WORDS}{envelope_id}.")
    return {
        "ok": True,
        "summary": (f"{first}{ws_words} Page link ends {report.get('link_ends', '')[:10]}. "
                    f"Find it in Drafts, marked AI DRAFTED. On Auto the send gate sends it after its countdown; on Manual it waits for a person.{note}")[:600],
    }


def _attachment(name: str, data: bytes) -> dict[str, str]:
    return {"@odata.type": "#microsoft.graph.fileAttachment", "name": name, "contentBytes": base64.b64encode(data).decode("ascii")}
