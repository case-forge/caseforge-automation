from __future__ import annotations

import contextlib
import html
import io
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, NOT_NEEDED, Context, events, result, step_ref
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import email_button

STEP = "ws_sign"
LEGACY_STEP = "court_pack"
VARIANT = "ws_signing"
ADDRESS_CHECKED = "address_checked"
RETRY = "retry"
LABEL = "The client approved the statement: make the signing version and draft the email"
RESEND_LABEL = "Send approved statement to sign: the approval email, with the original signing link"
TEMPLATE = "ws-signing-to-client.eml"
RESEND_VARIANT = "ws_resend"
SOURCE = "caseflow-ws-signing"
TITLE_PREFIX = "Witness Statement"
DOCUMENT_TYPE = "WS"
LOA_DOCUMENT_TYPE = "LOA"
DOCUMENSO_FAILED = "Documenso did not make the envelope"
NO_ENVELOPE = "No envelope was made"
ENVELOPE_MADE = "Documenso envelope "
PAST_THE_CHECKS = (NO_ENVELOPE, ENVELOPE_MADE)
MAX_PDF_BYTES = 25 * 1024 * 1024
LOA_COMPLETED, LOA_PENDING, LOA_UNKNOWN = "completed", "pending", "unknown"
_TRUTH_RE = re.compile(r"^\s*I\s*believe\s*(?:that\s*)?the\s*facts", re.I)
_TRUTH_HEADING_RE = re.compile(r"^\s*statement\s*of\s*truth\s*:?\s*$", re.I)
_LOA_ENVELOPE_RE = re.compile(r"Letter of Authority envelope ([A-Za-z0-9_\-]{4,})")


def is_variant(variant: str) -> bool:
    return str(variant or "") == VARIANT or str(variant or "").startswith(VARIANT + "_")


def signing_pdf_name(ctx: Context) -> str:
    from onboarding.pipeline import step_statement

    return step_statement.signing_name(ctx)[: -len(".docx")] + ".pdf"


def title(ctx: Context) -> str:
    return f"{TITLE_PREFIX} - {ctx.surname}"




def approved(ctx: Context) -> dict[str, str] | None:
    from vergil import statement_replies

    def read():
        try:
            reply = statement_replies.get_reply(ctx.matter_id)
        except Exception:
            return None
        if reply and reply.get("state") == "approved":
            return reply
        return marked_by_hand(ctx)

    return ctx.cached("ws-signing-approved", read)


def marked_by_hand(ctx: Context) -> dict[str, str] | None:
    from onboarding import pipeline

    try:
        if "amend" not in pipeline.outside_done(ctx.matter_id):
            return None
        mark = next((e for e in events(ctx.matter_id, limit=1000) if e["step"] == "amend" and e["status"] == pipeline.OUTSIDE_EVENT), None)
    except Exception:
        return None
    if not mark:
        return None
    return {"state": "approved", "recorded_utc": str(mark.get("created_utc") or ""), "by_hand": str(mark.get("by") or "a person")}


def attempts(ctx: Context) -> list[dict[str, Any]]:
    return [e for e in events(ctx.matter_id, limit=1000) if e["step"] in (STEP, LEGACY_STEP) and e.get("instance") == VARIANT]


def made(ctx: Context) -> dict[str, Any] | None:
    return next((e for e in attempts(ctx) if e["status"] == "ok"), None)


def recorded_envelope(ctx: Context) -> dict[str, Any] | None:
    from agents import documenso_envelopes as denv

    return denv.find_existing_envelope_by_matter(ctx.matter_id, DOCUMENT_TYPE, strict=True)


def documenso_failed_last(ctx: Context) -> bool:
    for e in attempts(ctx):
        summary = str(e.get("summary") or "")
        if e["status"] == "failed" and summary.startswith(DOCUMENSO_FAILED):
            return True
        if e["status"] == "ok" or summary.startswith(PAST_THE_CHECKS):
            return False
    return False


def address_warning(ctx: Context) -> str:
    from onboarding.pipeline import step_email

    return step_email.address_warning(ctx)


def variant_row(ctx: Context) -> dict[str, str]:
    words, said = [VARIANT], []
    if documenso_failed_last(ctx):
        words.append(RETRY)
        said.append("no half-made envelope was left in Documenso")
    if not said:
        return {"key": VARIANT, "label": LABEL}
    return {"key": "_".join(words), "label": "I have checked " + " and ".join(said) + ": make the signing version and draft the email"}


SIGNED, MADE, EXISTS, UNREADABLE = "signed", "made", "exists", "unreadable"


def signed_statement(ctx: Context) -> str:
    from onboarding.pipeline import markers

    if cc.signed_ws(ctx):
        return cc.signed_ws_name(ctx)
    try:
        if markers.on_record(ctx.matter_id, "initial_ws"):
            return cc.signed_ws_name(ctx)
    except Exception:
        pass
    return ""


def unread_statement(ctx: Context) -> str:
    from onboarding.pipeline import markers

    try:
        if markers.on_record(ctx.matter_id, "initial_ws"):
            return ""
        return Path(cc.ws_to_check(ctx)).name
    except Exception:
        return ""


def draft_envelope_out(ctx: Context) -> bool | None:
    try:
        return sends_drafts_for_signing(ctx)
    except Exception:
        return None


def blocker(ctx: Context) -> tuple[str, str]:
    signed = signed_statement(ctx)
    if signed:
        return SIGNED, f"the signed statement ({signed}) is already on file."
    done = made(ctx)
    if done:
        return MADE, f"the signing version was made and the email drafted on {str(done.get('created_utc') or '')[:10]}. It is not made twice."
    logged = next((e for e in attempts(ctx) if str(e.get("summary") or "").startswith(ENVELOPE_MADE)), None)
    if logged:
        return EXISTS, f"a witness statement envelope already exists for this matter (made {str(logged.get('created_utc') or '')[:10]}). A second one is never made."
    try:
        existing = recorded_envelope(ctx)
    except Exception as exc:
        return UNREADABLE, f"the record of Documenso envelopes could not be read ({type(exc).__name__}), so it is not known whether one exists."
    if existing:
        when = str(existing.get("created_utc") or "")[:10] or "an earlier date"
        return EXISTS, f"a witness statement envelope already exists for this matter (made {when}). A second one is never made."
    return "", ""




AUTO_VARIANT = VARIANT
AUTO_VARIANTS = (VARIANT, RESEND_VARIANT)


def auto_blocker(ctx: Context) -> str:
    from agents import documenso_envelopes as denv

    if not denv.api_enabled():
        return "Documenso is switched off here. Wait a minute for the restart, then press again."
    reply = approved(ctx)
    if reply and reply.get("by_hand"):
        return f"{step_ref('amend')} was marked done by a person, not an approving reply: a person presses {step_ref('ws_sign')}."
    return ""


def status(ctx: Context) -> dict[str, Any]:
    code, why = blocker(ctx)
    if code == SIGNED:
        unread = unread_statement(ctx)
        if unread:
            return result(
                "attention",
                f"A person needs to check {unread}: it is on file but could not be read as signed or unsigned (a scan or a protected PDF). Open it and look for the client's signature.",
                can_run=False, actor=ACTOR_YOU,
            )
        return result(NOT_NEEDED, f"Not needed: the client's signed statement is already on file ({signed_statement(ctx)}).", can_run=False, actor="")
    detail: list[str] = []
    newest = next(iter(attempts(ctx)), None)
    if newest and newest["status"] == "failed":
        detail.append(f"Last run: {str(newest.get('summary') or '')[:200]}")
    if code == MADE:
        return result("done", f"Sent for signature: {why}", detail, can_run=False)
    reply = approved(ctx)
    not_needed = (
        f"Not needed: the client signs the statement through the link sent with the draft ({step_ref('email')}) or an amendment round ({step_ref('amend')}). "
        f"This step is only for a client who approved by reply and has no signing link."
    )
    if not reply:
        return result(NOT_NEEDED, not_needed, detail, can_run=False, actor="")
    out = draft_envelope_out(ctx)
    if out is None and not reply.get("by_hand"):
        return result("attention", "Statement for signature: the record of Documenso envelopes could not be read, so it is not known whether the client already has a signing link.", detail, can_run=False, actor=ACTOR_YOU)
    if out:
        sent = resent(ctx, reply)
        if sent:
            return result("done", f"Approved statement re-sent: the original signing link was drafted to the client on {str(sent.get('created_utc') or '')[:10]}. Their signing it completes the statement.", detail, can_run=False)
        by = f"marked done by {reply['by_hand']}" if reply.get("by_hand") else "approved by reply"
        detail += [
            f"The client {by} on {str(reply.get('recorded_utc') or '')[:10]} but has not signed the statement sent with the draft.",
            "Drafts the approval email (thanks for approving, please sign) with the original signing link. No new envelope is made and nothing is sent until a person sends the draft.",
        ]
        return result("todo", "The client approved but has not signed. Send the approved statement to sign: the approval email, with the original link.", detail, can_run=True, run_label=RESEND_LABEL, variants=[{"key": RESEND_VARIANT, "label": RESEND_LABEL}], actor=ACTOR_FLOW)
    if code:
        return result("attention", f"Statement for signature: {why}", detail, can_run=False, actor=ACTOR_YOU)
    row = variant_row(ctx)
    detail += [
        (
            f"{step_ref('amend').capitalize()} was marked done by {reply['by_hand']} on {str(reply.get('recorded_utc') or '')[:10]}: that is the approval. The statement sent is the one in Preliminary Docs."
            if reply.get("by_hand")
            else f"The client approved the statement on {str(reply.get('recorded_utc') or '')[:10]}."
        ),
        "Makes the signing version, one Documenso envelope and an AI DRAFTED email to the client. Nothing is sent to the client until a person sends the drafted email; Documenso sends them nothing.",
    ]
    warning = address_warning(ctx)
    if warning:
        detail.append(f"Worth a look before it is sent: {warning}")
    if row["key"] != VARIANT:
        return result("attention", "The last run stopped while Documenso was making the envelope. Look for a half-made one, then press the button that says you have checked.", detail, can_run=True, run_label=row["label"], variants=[row], actor=ACTOR_YOU)
    return result("todo", "The client has approved the statement and has no signing link. Make the signing version and draft the email.", detail, can_run=True, run_label=row["label"], variants=[row], actor=ACTOR_FLOW)




def _lines(page) -> list[tuple[float, str]]:
    rows: dict[float, list] = {}
    for ch in page.chars:
        rows.setdefault(round(ch["top"], 1), []).append(ch)
    return [(top, "".join(c["text"] for c in sorted(chars, key=lambda c: c["x0"]))) for top, chars in sorted(rows.items())]


def layout_problem(pdf_bytes: bytes) -> str:
    import pdfplumber

    from agents import documenso_envelopes as denv

    block = denv.locate_signature_block(pdf_bytes)
    if not block:
        return "the SIGNED, NAME and DATE lines were not all found in the PDF"
    pages = {int(box["pageNumber"]) for box in block.values()}
    if len(pages) != 1:
        return "the signing block is split across two pages"
    if not block["SIGNATURE"]["pageY"] < block["NAME"]["pageY"] < block["DATE"]["pageY"]:
        return "the signing lines are not in the order SIGNED, NAME, DATE"
    number = pages.pop()
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        page = pdf.pages[number - 1]
        signed_top = block["SIGNATURE"]["pageY"] / 100 * float(page.height)
        above = [(top, text) for top, text in _lines(page) if top < signed_top and text.strip()]
        truth_at = next((i for i, (_top, text) in enumerate(above) if _TRUTH_RE.match(text)), None)
        if truth_at is None:
            return "the signing block is on a page without the statement of truth"
        for later in pdf.pages[number:]:
            if not "".join(c["text"] for c in later.chars).strip() and not later.images:
                return "a blank page follows the signing block"
    return ""




def loa_envelope_id(ctx: Context) -> str:
    for e in events(ctx.matter_id, limit=1000):
        if e["step"] == "email" and e["status"] == "ok":
            found = _LOA_ENVELOPE_RE.search(str(e.get("summary") or ""))
            if found:
                return found.group(1)
    return ""


def loa_state(ctx: Context) -> tuple[str, str]:
    from agents import documenso_envelopes as denv
    from onboarding.pipeline import markers

    try:
        if markers.on_record(ctx.matter_id, "loa"):
            return LOA_COMPLETED, ""
    except Exception:
        pass
    envelope_id = loa_envelope_id(ctx)
    if not envelope_id:
        return LOA_UNKNOWN, ""
    try:
        state = denv.envelope_signing_state(envelope_id)
    except Exception:
        return LOA_UNKNOWN, ""
    if state.get("status") == "COMPLETED":
        return LOA_COMPLETED, ""
    link = str(state.get("signing_url") or "")
    if state.get("status") == "PENDING" and link.startswith("https://"):
        return LOA_PENDING, link
    return LOA_UNKNOWN, ""



DRAFT_DOCUMENT_TYPE = "WS_DRAFT"
DRAFT_ENVELOPE_WORDS = "Witness statement envelope "


class DraftNotSent(Exception):
    pass


def sends_drafts_for_signing(ctx: Context) -> bool:
    from agents import documenso_envelopes as denv

    return bool(denv.matter_envelope_records(ctx.matter_id, DRAFT_DOCUMENT_TYPE, strict=True))


@contextlib.contextmanager
def _own_scratch_delete_approved():
    before = os.environ.get("CASEFORGE_GRAPH_FILE_MOVE_APPROVED")
    os.environ["CASEFORGE_GRAPH_FILE_MOVE_APPROVED"] = "1"
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("CASEFORGE_GRAPH_FILE_MOVE_APPROVED", None)
        else:
            os.environ["CASEFORGE_GRAPH_FILE_MOVE_APPROVED"] = before


def court_hint(ctx: Context, ws_docx: bytes) -> str:
    try:
        import io

        from docx import Document

        from documents import court_of_record
        from documents.ws_cleanup import _distinct_postcodes
        from onboarding.pipeline import step_statement

        postcode = step_statement.client_postcode(ctx)
        if not postcode:
            found = _distinct_postcodes("\n".join(p.text for p in Document(io.BytesIO(ws_docx)).paragraphs))
            postcode = found[0] if len(found) == 1 else ""
        if not postcode:
            return "the court is not set and no postcode was found to look it up from; "
        suggestion = court_of_record.suggest_court([("statement", postcode)], step_statement.service_area(ctx))
        if suggestion.get("status") == "suggested" and suggestion.get("court"):
            return f"the court is not set (the court finder suggests {suggestion['court']} from {postcode}); "
    except Exception:
        return ""
    return ""


def signing_docx(ws_docx: bytes) -> bytes:
    from documents import ws_cleanup

    with tempfile.TemporaryDirectory(prefix="caseflow-ws-docx-") as tmp:
        source, out = Path(tmp) / "draft.docx", Path(tmp) / "signing.docx"
        source.write_bytes(ws_docx)
        try:
            ws_cleanup.add_signing_block(source, out)
        except ws_cleanup.CleanupError as exc:
            raise DraftNotSent(str(exc)) from exc
        return out.read_bytes()


def signing_copies(ctx: Context, token: str, ws_docx: bytes) -> tuple[bytes, bytes]:
    return signing_docx(ws_docx), boxed_pdf(ctx, token, ws_docx)


def boxed_pdf(ctx: Context, token: str, ws_docx: bytes) -> bytes:
    import graph_files
    from documents import ws_cleanup
    from documents.placeholder_check import attachment_text, heading_placeholders
    from onboarding.pipeline import step_statement

    name = step_statement.signing_copy_name(ctx)
    copy_path = cc.guarded_path(f"{step_statement.prelim_path(ctx)}/{name}")
    with tempfile.TemporaryDirectory(prefix="caseflow-ws-copy-") as tmp:
        source, local, pdf_path = Path(tmp) / "draft.docx", Path(tmp) / name, Path(tmp) / "ws.pdf"
        source.write_bytes(ws_docx)
        try:
            ws_cleanup.add_signing_block(source, local)
        except ws_cleanup.CleanupError as exc:
            raise DraftNotSent(str(exc)) from exc
        graph_files.upload(local, copy_path, token, conflict_behavior="replace")
        try:
            graph_files.convert_to_pdf(copy_path, pdf_path, token)
        finally:
            with _own_scratch_delete_approved():
                graph_files.delete_item(copy_path, token)
        pdf = pdf_path.read_bytes()
    if not pdf.startswith(b"%PDF-") or len(pdf) > MAX_PDF_BYTES:
        raise DraftNotSent("the statement did not print to a PDF this can send")
    unnamed = heading_placeholders(attachment_text("signing.pdf", pdf))
    if unnamed:
        raise DraftNotSent(f"{court_hint(ctx, ws_docx)}placeholder text still in the statement: {'; '.join(unnamed)}")
    problem = layout_problem(pdf)
    if problem:
        raise DraftNotSent(f"{problem}. Put the last page of the statement right, then press again")
    return pdf


def void_earlier_drafts(ctx: Context) -> list[str]:
    from agents import documenso_envelopes as denv

    try:
        return denv.void_unsigned_recorded_envelopes(ctx.matter_id, DRAFT_DOCUMENT_TYPE)
    except Exception as exc:
        raise DraftNotSent(f"the earlier statement signing link was not cancelled ({' '.join(str(exc).split())[:160] or type(exc).__name__})") from exc


def refuse_if_earlier_signed(ctx: Context) -> None:
    from agents import documenso_envelopes as denv

    try:
        for row in denv.matter_envelope_records(ctx.matter_id, DRAFT_DOCUMENT_TYPE, strict=True):
            if str(row.get("status") or "").upper() in ("VOIDED", "COMPLETED"):
                continue
            key = str(row.get("envelope_id") or "").strip() or str(row.get("document_id") or "").strip()
            if key.startswith("envelope_") and denv.envelope_signing_state(key)["status"] == "COMPLETED":
                raise DraftNotSent(f"the earlier statement signing link was not cancelled (envelope {key} is already signed, so it is not cancelled. A person decides what happens next.)")
    except DraftNotSent:
        raise
    except Exception:
        return


def send_draft_for_signing(ctx: Context, ws_docx: bytes, *, token: str, pdf: bytes | None = None) -> tuple[Any, list[str]]:
    from agents import documenso_envelopes as denv
    from onboarding.pipeline import markers

    if markers.on_record(ctx.matter_id, "initial_ws") or cc.signed_ws(ctx):
        raise DraftNotSent("the client's signed statement is already on file")
    if not denv.api_enabled():
        raise DraftNotSent("Documenso is switched off here")
    pdf = pdf if pdf is not None else boxed_pdf(ctx, token, ws_docx)
    refuse_if_earlier_signed(ctx)
    try:
        envelope = denv.create_envelope(
            title=title(ctx),
            label=TITLE_PREFIX,
            pdf_bytes=pdf,
            recipient_name=ctx.client_name,
            recipient_email=ctx.email,
            external_id=ctx.matter_id,
            document_type=DRAFT_DOCUMENT_TYPE,
        )
    except Exception as exc:
        denv.record_failure_telemetry(exc, documents=1, stage="caseflow_ws_draft")
        raise DraftNotSent(f"{DOCUMENSO_FAILED} for the statement ({type(exc).__name__}): look in Documenso for a half-made one") from exc
    try:
        voided = void_earlier_drafts(ctx)
    finally:
        denv.record_open_envelopes([envelope])
    return envelope, voided


def voided_words(voided: list[str]) -> str:
    if not voided:
        return ""
    return f", the earlier statement signing link{'s' if len(voided) > 1 else ''} cancelled ({', '.join(voided)})"




LOA_BUTTON_LABEL = "Sign your Letter of Authority"
WS_BUTTON_LABEL = "Sign your Witness Statement"


def statement_lines(docx: bytes | None) -> list[str]:
    if not docx:
        return []
    try:
        import io

        from docx import Document

        lines: list[str] = []
        started = False
        for p in Document(io.BytesIO(docx)).paragraphs:
            text = " ".join(p.text.split())
            if not text or set(text) <= {"_", "-", " ", "."}:
                continue
            started = started or bool(re.match(r"^\d+\.?\s", text))
            if started and not re.match(r"^(signed|name|date)\b\s*:?$", text, re.I):
                lines.append(text)
        return lines
    except Exception:
        return []


def approved_statement_lines(ctx: Context) -> list[str]:
    from onboarding.pipeline import step_statement

    try:
        return statement_lines(cc.download(f"{cc.prelim_path(ctx)}/{step_statement.output_name(ctx)}"))
    except Exception:
        return []


def signing_area(signing_url: str, loa: str, loa_url: str = "", paragraphs: list[str] | None = None) -> dict[str, str]:
    pending = loa == LOA_PENDING and bool(loa_url)
    shown = bool([p for p in paragraphs or [] if str(p).strip()])
    return {
        "block": email_button.statement_block(signing_url, WS_BUTTON_LABEL, loa_url if pending else "", LOA_BUTTON_LABEL, paragraphs),
        "intro": "sign your Witness Statement online using the button at the top or the bottom of it below." if shown else "sign your Witness Statement online using the button below.",
        "loa_note": (
            "We have not yet received your signed <b>Letter of Authority</b>. Please sign it too, using the button next to your Witness Statement button."
            if pending
            else ""
        ),
    }


def email(ctx: Context, signing_url: str, loa: str, loa_url: str = "", statement_paragraphs: list[str] | None = None) -> tuple[str, str]:
    from onboarding.pipeline import step_email

    subject, body = cc.load_template(TEMPLATE)
    area = signing_area(signing_url, loa, loa_url, statement_paragraphs)
    if not area["loa_note"]:
        body = cc.drop_lines(body, ["LOA_NOTE"])
    values = {
        "CLIENT_SALUTATION": html.escape(step_email._first_name(ctx.client_name)),
        "LOA_THANKS": ", and for signing the Letter of Authority" if loa == LOA_COMPLETED else "",
        "SIGN_INTRO": area["intro"],
        "SIGNING_LINK_PARAGRAPH": area["block"],
        "LOA_NOTE": area["loa_note"],
    }
    return subject, cc.fill(body, values, escape=False)


def resent(ctx: Context, reply: dict[str, str] | None = None) -> dict[str, Any] | None:
    reply = reply or approved(ctx)
    since = str((reply or {}).get("recorded_utc") or "")
    for e in events(ctx.matter_id, limit=1000):
        if e["step"] == STEP and e.get("instance") == RESEND_VARIANT and e["status"] == "ok" and str(e.get("created_utc") or "") >= since:
            return e
    return None


def resend(ctx: Context) -> dict[str, Any]:
    from agents import documenso_envelopes as denv
    from documents.placeholder_check import PlaceholderInDraft
    def stopped(summary: str) -> dict[str, Any]:
        return {"ok": False, "summary": summary[:300], "instance": RESEND_VARIANT}

    try:
        if signed_statement(ctx):
            return stopped(f"Nothing was drafted: the signed statement ({signed_statement(ctx)}) is already on file.")
        reply = approved(ctx)
        if not reply:
            return stopped("Nothing was drafted: the client's reply to the draft statement is not recorded as approved.")
        if resent(ctx, reply):
            return stopped("Nothing was drafted: the approved statement's signing link was already drafted after this approval.")
        if not ctx.email:
            return stopped("Nothing was drafted: the client has no email address on record.")
        if not denv.api_enabled():
            return stopped("Nothing was drafted: Documenso is switched off here.")
        records = denv.matter_envelope_records(ctx.matter_id, DRAFT_DOCUMENT_TYPE, strict=True)
        if not records:
            return stopped("Nothing was drafted: no statement envelope was sent to this client, so there is no original link to send again.")
        envelope_id = str(records[-1].get("envelope_id") or records[-1].get("document_id") or "")
        state = denv.envelope_signing_state(envelope_id)
        if state["status"] == "COMPLETED":
            return stopped("Nothing was drafted: Documenso shows the client has already signed the statement. Its signed copy has not been filed yet.")
        if state["status"] != "PENDING" or not state["signing_url"]:
            return stopped(f"Nothing was drafted: the statement envelope is not waiting for the client's signature (Documenso says {state['status'] or 'nothing'}).")
        loa, loa_url = loa_state(ctx)
        subject, body = email(ctx, state["signing_url"], loa, loa_url, approved_statement_lines(ctx))
        cc.make_draft(ctx, subject=subject, html_body=body, to=[ctx.email], files=[], source=SOURCE)
    except PlaceholderInDraft as exc:
        return stopped(f"Nothing was drafted: {str(exc).split(': ', 1)[-1]}.")
    except Exception as exc:
        return stopped(f"Stopped: {' '.join(str(exc).split())[:200] or type(exc).__name__}")
    return {"ok": True, "summary": "The approval email, with the original signing link, is in Drafts, marked AI DRAFTED: read it and send it. No new envelope was made.", "instance": RESEND_VARIANT}




def _signing_docx(ctx: Context, token: str) -> tuple[str, bool]:
    from documents import ws_cleanup
    from onboarding.pipeline import step_statement

    prelim = cc.prelim_path(ctx)
    name = step_statement.signing_name(ctx)
    path = f"{prelim}/{name}"
    if name.lower() in {n.lower() for n in cc.files_in(ctx, prelim)}:
        return path, False
    with tempfile.TemporaryDirectory(prefix="caseflow-ws-signing-") as tmp:
        source, out = Path(tmp) / "approved.docx", Path(tmp) / name
        source.write_bytes(cc.download(f"{prelim}/{step_statement.output_name(ctx)}"))
        ws_cleanup.add_signing_block(source, out)
        return path, cc.upload_new(out.read_bytes(), path, token) == "created"


def run(ctx: Context, *, variant: str = VARIANT, by: str = "") -> dict[str, Any]:
    from agents import documenso_envelopes as denv
    from documents.placeholder_check import PlaceholderInDraft, attachment_text, heading_placeholders
    from documents.ws_cleanup import CleanupError
    from onboarding.pipeline import step_statement

    def stopped(summary: str) -> dict[str, Any]:
        return {"ok": False, "summary": summary[:300], "instance": VARIANT}

    if str(variant or "") == RESEND_VARIANT:
        return resend(ctx)
    words = set(str(variant or "").split("_")) if is_variant(variant) else set()
    vouched_retry = RETRY in words
    try:
        _code, why = blocker(ctx)
        if why:
            return stopped(f"Nothing was made: {why}")
        if not approved(ctx):
            return stopped("Nothing was made: the client's reply to the draft statement is not recorded as approved.")
        if documenso_failed_last(ctx) and not vouched_retry:
            return stopped("Nothing was made: Documenso failed on the last run. Look in Documenso for a half-made envelope, then press the button that says you have checked.")
        if not denv.api_enabled():
            return stopped("Nothing was made: Documenso is switched off here.")
        if not ctx.email:
            return stopped("Nothing was made: the client has no email address on record.")
        prelim = cc.prelim_path(ctx)
        approved_name = step_statement.output_name(ctx)
        if approved_name.lower() not in {n.lower() for n in cc.files_in(ctx, prelim)}:
            return stopped(f"Nothing was made: {approved_name} is not in Preliminary Docs ({step_ref('statement')}).")
        subject, _body = cc.load_template(TEMPLATE)

        token = ctx.token()
        try:
            docx_path, docx_made = _signing_docx(ctx, token)
        except CleanupError as exc:
            return stopped(f"Nothing was made: {exc}")
        signing = step_statement.signing_name(ctx)
        pdf = cc.pdf_of(docx_path, token)
        if not pdf.startswith(b"%PDF-") or len(pdf) > MAX_PDF_BYTES:
            return stopped(f"{NO_ENVELOPE}: {signing} did not print to a PDF this can send.")
        unnamed = heading_placeholders(attachment_text("signing.pdf", pdf))
        if unnamed:
            return stopped(f"{NO_ENVELOPE}: placeholder text still in it: {'; '.join(unnamed)}. Put the court right in {signing} in Preliminary Docs, then press again.")
        problem = layout_problem(pdf)
        if problem:
            return stopped(f"{NO_ENVELOPE}: {problem}. Open {signing} in Preliminary Docs, put the last page right, then press again.")
        try:
            drafts_voided = void_earlier_drafts(ctx)
        except DraftNotSent as exc:
            return stopped(f"{NO_ENVELOPE}: {exc}.")
        pdf_kept = cc.upload_new(pdf, f"{prelim}/{signing_pdf_name(ctx)}", token) == "exists"
        loa, loa_url = loa_state(ctx)

        try:
            envelope = denv.create_envelope(
                title=title(ctx),
                label=TITLE_PREFIX,
                pdf_bytes=pdf,
                recipient_name=ctx.client_name,
                recipient_email=ctx.email,
                external_id=ctx.matter_id,
                document_type=DOCUMENT_TYPE,
            )
        except Exception as exc:
            denv.record_failure_telemetry(exc, documents=1, stage="caseflow_ws_signing")
            return stopped(f"{DOCUMENSO_FAILED} ({type(exc).__name__}): look in Documenso for a half-made one before pressing again.")
        denv.record_open_envelopes([envelope])
        number = envelope.envelope_id or envelope.document_id
        made_words = f"{ENVELOPE_MADE}{number} made for {signing}"
        try:
            subject, body = email(ctx, envelope.signing_url, loa, loa_url, approved_statement_lines(ctx))
            cc.make_draft(ctx, subject=subject, html_body=body, to=[ctx.email], files=[], source=SOURCE)
        except PlaceholderInDraft as exc:
            return stopped(f"{made_words}, but the email was not drafted: {str(exc).split(': ', 1)[-1]}. Copy the signing link from Documenso.")
        except Exception as exc:
            return stopped(f"{made_words}, but the email to the client was not drafted ({type(exc).__name__}). Copy the signing link from Documenso.")
    except Exception as exc:
        return stopped(f"Stopped: {' '.join(str(exc).split())[:200] or type(exc).__name__}")
    cc.made_link(ctx, docx_path, f"Open {signing}")
    notes = []
    if loa == LOA_PENDING:
        notes.append("the email carries the Letter of Authority's existing link as a reminder")
    elif loa == LOA_UNKNOWN:
        notes.append("the Letter of Authority's state could not be read, so the email leaves it out: check before sending")
    if not docx_made:
        notes.append("the signing version already there was used")
    if pdf_kept:
        notes.append("an earlier PDF was kept")
    if drafts_voided:
        notes.append(voided_words(drafts_voided).lstrip(", "))
    warning = address_warning(ctx)
    if warning:
        notes.insert(0, f"check the address before sending: {warning.rstrip('.')}")
    tail = (" Note: " + "; ".join(notes) + ".") if notes else ""
    summary = f"{made_words}. The email is in Drafts, marked AI DRAFTED: read it and send it.{tail}"
    return {"ok": True, "summary": summary[:300], "instance": VARIANT}
