#!/usr/bin/env python3

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import model_backend
from email_sorter_common import (
    CHAMBERS_DOMAINS, COURT_DOMAINS, any_domain_match, care_case_numbers, family_case_numbers, is_firm_sent, match_referral_source,
    message_sender_addresses,
)
from graph_mail_safe_ops import GraphClient, _must
from mail_intake import complaint_severity, reply_trim, secretary_suppression, switchboard, switchboard_reply
from vergil import attention_store, auto_flags, statement_replies
import monitoring.telegram_secretary_alert as telegram_secretary_alert

MAX_BODY_CHARS = 3000

NON_ACTIONABLE_RECOMMENDATIONS = {"processed_no_action"}

ALERT_COMPLAINT_DOMAINS = {"documenso_process"}
_VALID_COMPLAINT_DOMAINS = ALERT_COMPLAINT_DOMAINS | {"ccl_terms", "none", "other"}

SETTLEMENT_STAGES = {"requested", "sent", "signed"}

COUNSEL_RESPONSES = {"accepted", "declined"}

_COUNSEL_KEYS = ', "counsel_response": "accepted|declined|none", "counsel_quote": "<the exact words of the email that decide it, else empty>"'
_COUNSEL_RULES = (
    '"counsel_response" is only about a reply from a barrister or their chambers to a request this '
    'firm made asking them to take, accept or be available for a brief, a hearing or a booking: '
    '"accepted" if they accept, confirm or say they are available; "declined" if they decline, say '
    'they are unavailable, or return the brief; "none" for anything else, including a chambers email '
    'that is not an answer to such a request, a query, a fee note, or a message from opposing '
    'counsel. "counsel_quote" must be the exact words copied from the email that decide it -- if you '
    'cannot copy such words, answer "none". '
)

COURT_RESPONSES = {"order", "rejected"}
COURT_FACE_KINDS = {"order": "court_order", "rejected": "court_rejected"}
_COURT_KEYS = ', "court_response": "order|rejected|none", "court_quote": "<the exact words of the email that decide it, else empty>"'
_COURT_RULES = (
    '"court_response" is only about what a court is telling this firm about an application or papers this '
    'firm sent it: "order" if the court is sending back an order it has made, or says an order or the '
    'sealed or issued application is attached; "rejected" if the court refuses, returns or cannot accept '
    'or process something for any reason (including that it must be made through the online portal and '
    'not by email) or wants it corrected, completed or sent again, or asks for special measures or '
    'further forms; "none" for anything else, including a listing or hearing notice with no order, an '
    'acknowledgement, an automatic reply or a query. "court_quote" must be the exact words copied from '
    'the email that decide it -- if you cannot copy such words, answer "none". '
)

STATEMENT_REPLIES = {"approved", "amend"}
STATEMENT_SUBJECT_RE = re.compile(r"statement\s+for\s+signature\s*(?:&|and)\s*approval", re.I)
_STATEMENT_KEYS = ', "statement_reply": "approved|amend|none", "statement_quote": "<the exact words of the client\'s own new text that decide it, else empty>", "statement_change": "<one line, <=140 chars: what the client wants changed, else empty>"'
_STATEMENT_RULES = (
    '"statement_reply" is only about this client\'s answer to the draft witness statement this firm sent '
    'for their approval. "approved" ONLY if the client\'s own new text is a clear, unambiguous, unconditional '
    'approval and asks for nothing else: no change, no correction, no addition, no question, no new fact, '
    'no request of any kind. A client who says "approve" or "happy" but also lists requests, corrections or '
    'worries is NOT approved. "amend" if they ask for anything in it to be changed, added, removed or '
    'corrected, or give a date, name, place or fact that corrects or clarifies what the statement says, '
    'even if they do not use the word "amend" and even if they also say they are otherwise happy; '
    '"none" for anything else, including a question, a request for more time, an unclear or conditional '
    'answer, or an email that does not answer the draft. "statement_quote" must be the exact words copied '
    'from the client\'s own new text (not the quoted earlier emails below it) that decide it -- if you '
    'cannot copy such words, answer "none". "statement_change" says what they want changed, in your own '
    'words, and is empty unless "statement_reply" is "amend". '
)
APPROVAL_MAX_WORDS = 50
STATEMENT_NOTE_CHARS = 60_000
_QUOTED_REPLY_RE = re.compile(r"(?i)\bfrom:\s|-{3,}\s*original message|\bon [^.]{5,120} wrote:")

_PROMPT_TEMPLATE = """You are reading one inbound email to a UK family law firm's mailbox so a \
human caseworker never misses what the sender is actually asking for. This is not a routing \
decision -- the email has already been filed -- you are reading its content for meaning.

Subject: {subject}
From: {sender_domain}
{matter_line}{prior_line}
Body:
{body}

Reply with strict JSON only, no markdown fences, no other text:
{{"action_needed": true|false, "summary": "<one line, <=140 chars, what the sender wants or is \
telling us, in your own words>", "filing_name": "<2-6 plain words naming what this email is, for a file name>", "explicit_deadline": "<a date/deadline ONLY if the email states \
one in plain words, else empty string>", "complaint_domain": "none|ccl_terms|documenso_process|other", \
"complaint_topic": "<2-6 plain words naming what the complaint is about, else empty string>", \
"is_scope_creep": true|false, "new_referral": true|false, \
"employment_settlement": "none|requested|sent|signed", "care_proceedings": <true|false>, "urgency": "urgent|routine|none", "confidence": <0.0-1.0>{counsel_keys}{court_keys}{statement_keys}}}

Rules: "urgency" is "urgent" ONLY if the email itself states a deadline, a hearing within the next 7 days, \
or the sender says it is urgent; "none" for pure FYI, acknowledgement or automated mail with nothing to \
action; otherwise "routine". Never infer urgency from tone alone. "action_needed" is true only if the sender is asking for something, reporting a problem, or \
stating a change (e.g. new address, wants a document amended, disputes a fee, chasing a reply) -- \
false for pure FYI/acknowledgement/automated notices with nothing to action. "summary" must be \
grounded only in this email's own text -- never guess or infer facts the text does not state. \
"filing_name" is two to six plain words that name the email for a file name (for example "request for \
updated address"), with no person's name, no case number and no punctuation. "explicit_deadline" is empty \
unless the sender's own words name one -- never infer urgency from tone alone. "complaint_domain" is "none" unless the sender is complaining, unhappy, or disputing \
something -- if they are, classify which: "ccl_terms" only for a complaint about the terms this \
firm has *already agreed* to act on for them -- their existing Client Care Letter's fees, the scope \
it already sets out, or its retainer terms (never an ordinary CCL question); "documenso_process" \
only for a complaint about the signing/e-signature process itself -- cannot open or use a signing \
link, chasing whether a document has been received or signed, says they never received a document \
to sign, or says the wrong document was sent -- this is about the delivery/signing mechanism, not \
what the document says; "other" for any other genuine complaint (delay, conduct, a fee outside the \
CCL/retainer, anything else). Never "ccl_terms" or "documenso_process" for a complaint about \
something else entirely, and never for a request for work the firm was never retained to do (that \
is "is_scope_creep", not a complaint domain, even though both can involve the word "scope"). \
"complaint_topic" is a short free-text label of two to six plain words for what the complaint is \
about (for example "delay in replying"), in addition to and never instead of "complaint_domain"; \
it is empty when "complaint_domain" is "none". \
"is_scope_creep" is true only if the sender is asking this firm to take on something beyond what it \
is currently retained to do for them -- a different area of law entirely (e.g. divorce/financial \
proceedings, employment, housing, immigration, a criminal matter) or substantially more than their \
current instructions cover. Deciding whether to take on that extra work is never this classifier's \
call and never the model's -- it only flags that the ask exists. A sender unhappy that the firm will \
not take on new work is scope creep, not a complaint domain, even if they express it as a complaint \
seeking to instruct this firm as a new client -- describing a legal problem and asking for help, \
representation, or advice -- never true for an existing client's own follow-up, a vendor or business \
pitch, an automated notice, or anything unrelated to seeking legal representation. \
"employment_settlement" is "none" unless the email is about an employment settlement agreement \
(a settlement agreement ending or resolving an employment dispute): "requested" when someone asks \
this firm for one, "sent" when this firm's own email is sending one out, "signed" when someone is \
returning their signed settlement agreement or signed details for it. An employment settlement is \
work this firm wants, so it is never a complaint and never scope creep, so report it here even if \
"action_needed" is false, and only for a settlement agreement, never for employment law in general. \
"care_proceedings" is true only if the email is about care proceedings, meaning public law proceedings \
brought by a local authority about a child (a care order, supervision order, interim care order, \
emergency protection order, a pre-proceedings or Public Law Outline letter, or a section 31 Children \
Act application), including a request for this firm to act in them. It is never true for private law \
disputes between parents (child arrangements, prohibited steps, non-molestation) or for care in any \
other sense. Care proceedings are work this firm wants, so they are never scope creep or a complaint, \
and are reported here even if "action_needed" is false. \
{counsel_rules}{court_rules}{statement_rules}If the email is \
empty or unreadable, reply {{"action_needed": false, "summary": "", "explicit_deadline": "", \
"complaint_domain": "none", "is_scope_creep": false, "new_referral": false, \
"employment_settlement": "none", "care_proceedings": false, "urgency": "none", "confidence": 0.0}}."""


URGENCY_VALUES = {"urgent", "routine", "none"}
URGENCY_IMPORTANCE = {"urgent": "high", "routine": "normal", "none": "low"}


def clean_urgency(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in URGENCY_VALUES else "routine"


class EmailTaskTriageError(RuntimeError):
    pass


def triage_enabled() -> bool:
    return os.getenv("CASEFORGE_MAIL_TASK_TRIAGE_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}


def _clean(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _sender_text(message: dict[str, Any]) -> str:
    node = message.get("from") or message.get("sender") or {}
    addr = (node or {}).get("emailAddress") or {}
    name = str(addr.get("name") or "").strip()
    email = str(addr.get("address") or "").strip()
    if name and email:
        return f"{name} <{email}>"
    return email or name


def _sender_domain(sender_text: str) -> str:
    match = re.search(r"@([A-Za-z0-9.-]+\.[A-Za-z]{2,})", sender_text)
    return match.group(1).lower() if match else ""


def _is_chambers_domain(domain: str) -> bool:
    d = (domain or "").strip().lower()
    return bool(d) and any(d == c.lower() or d.endswith("." + c.lower()) for c in CHAMBERS_DOMAINS)


def complaint_origin_allowed(*, client_sender_confirmed: bool) -> bool:
    return bool(client_sender_confirmed)


def origin_label(*, route: str, domain: str, referral_source: str) -> str:
    if referral_source:
        return referral_source
    if route == "Counsel" or _is_chambers_domain(domain):
        return "Counsel"
    if route == "Court" or _is_court_domain(domain):
        return "Court"
    if route == "Process Server":
        return "Process server"
    return ""


def _prior_summary(conversation_id: str, message_key: str) -> str:
    try:
        return attention_store.latest_conversation_summary(conversation_id, exclude_message_key=message_key)
    except Exception:
        return ""


def _record_attention(**fields: Any) -> dict[str, Any] | None:
    try:
        return attention_store.record(**fields)
    except Exception as exc:
        return {"created": False, "error": str(exc)[:200]}


def _counsel_reading(body: str) -> dict[str, str]:
    try:
        from counsel import reply_reader

        return {
            "counsel_names": "; ".join(reply_reader.accepted_names(body)),
            "chambers_name": reply_reader.chambers_from_text(body),
        }
    except Exception:
        return {}


def _is_court_domain(domain: str) -> bool:
    d = (domain or "").strip().lower()
    return bool(d) and any_domain_match([f"sender@{d}"], COURT_DOMAINS)


def _prompt_for(
    subject: str,
    sender_domain: str,
    body: str,
    matter_label: str,
    *,
    counsel_context: bool = False,
    statement_context: bool = False,
    court_context: bool = False,
    prior_summary: str = "",
) -> str:
    matter_line = f"Matter: {matter_label}" if matter_label else ""
    prior_line = f"\nEarlier in this conversation: {_clean(prior_summary, 300)}" if prior_summary else ""
    return _PROMPT_TEMPLATE.format(
        prior_line=prior_line,
        subject=subject[:300] or "(no subject)",
        sender_domain=sender_domain or "(unknown)",
        matter_line=matter_line,
        body=body[:MAX_BODY_CHARS] or "(no body text)",
        counsel_keys=_COUNSEL_KEYS if counsel_context else "",
        counsel_rules=_COUNSEL_RULES if counsel_context else "",
        court_keys=_COURT_KEYS if court_context else "",
        court_rules=_COURT_RULES if court_context else "",
        statement_keys=_STATEMENT_KEYS if statement_context else "",
        statement_rules=_STATEMENT_RULES if statement_context else "",
    )


FILING_NAME_CHARS = 60


def clean_filing_name(value: Any, client_name: str = "") -> str:
    text = re.sub(r"[^A-Za-z0-9 \-]+", " ", str(value or ""))
    names = {part.lower() for part in re.split(r"[^A-Za-z]+", client_name or "") if len(part) >= 3}
    words = [word for word in text.split() if word.strip("-") and word.lower() not in names]
    return " ".join(words)[:FILING_NAME_CHARS].strip(" -")


COMPLAINT_TOPIC_CHARS = 60


def clean_complaint_topic(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(" " if ch.isspace() else ch for ch in value if ch.isprintable() or ch.isspace())
    text = text.replace("<", "").replace(">", "")
    return " ".join(text.split())[:COMPLAINT_TOPIC_CHARS].strip()


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _grounded_counsel_response(parsed: dict[str, Any], subject: str, body: str) -> str:
    response = str(parsed.get("counsel_response") or "none").strip().lower()
    if response not in COUNSEL_RESPONSES:
        return "none"
    quote = _squash(parsed.get("counsel_quote"))
    if len(quote) < 4:
        return "none"
    return response if quote in _squash(f"{subject} {body}") else "none"


def _grounded_court_response(parsed: dict[str, Any], subject: str, body: str) -> str:
    response = str(parsed.get("court_response") or "none").strip().lower()
    if response not in COURT_RESPONSES:
        return "none"
    quote = _squash(parsed.get("court_quote"))
    if len(quote) < 4:
        return "none"
    return response if quote in _squash(f"{subject} {body}") else "none"


def _grounded_statement_reply(parsed: dict[str, Any], body: str) -> str:
    reply = str(parsed.get("statement_reply") or "none").strip().lower()
    if reply not in STATEMENT_REPLIES:
        return "none"
    quote = _squash(parsed.get("statement_quote"))
    if len(quote) < 4:
        return "none"
    own_text = _QUOTED_REPLY_RE.split(body, maxsplit=1)[0]
    if reply == "approved" and len(own_text.split()) > APPROVAL_MAX_WORDS:
        return "none"
    return reply if quote in _squash(own_text) else "none"


def statement_sent_for_approval(matter_id: str, subject: str) -> bool:
    if not str(matter_id or "").strip().isdigit():
        return False
    if STATEMENT_SUBJECT_RE.search(subject or ""):
        return True
    try:
        from onboarding import pipeline

        return pipeline.last_ok_event(str(matter_id).strip(), "email") is not None
    except Exception:
        return False


TRIAGE_CACHE_DAYS = 30
TRIAGE_CACHE_PREFIX = "email_triage:"


def _triage_cache_key(prompt: str) -> str:
    return TRIAGE_CACHE_PREFIX + hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _cached_reading(key: str) -> dict[str, Any] | None:
    try:
        import ops_db

        cached = ops_db.get_meta(key, None)
    except Exception:
        return None
    return cached if isinstance(cached, dict) else None


def _remember_reading(key: str, parsed: dict[str, Any]) -> None:
    try:
        import ops_db

        ops_db.set_meta(key, parsed)
        ops_db.prune_meta(TRIAGE_CACHE_PREFIX, older_than_days=TRIAGE_CACHE_DAYS)
    except Exception:
        pass


def extract_email_signal(
    subject: str,
    sender_domain: str,
    body: str,
    *,
    matter_label: str = "",
    counsel_context: bool = False,
    statement_context: bool = False,
    court_context: bool = False,
    model_body: str | None = None,
    note_body: str | None = None,
    prior_summary: str = "",
) -> dict[str, Any]:
    prompt = _prompt_for(
        subject, sender_domain, model_body if model_body is not None else reply_trim.trim_quoted_reply(body), matter_label,
        counsel_context=counsel_context, statement_context=statement_context, court_context=court_context,
        prior_summary=prior_summary,
    )
    cache_key = _triage_cache_key(prompt)
    parsed = _cached_reading(cache_key)
    if parsed is None:
        result = model_backend.run_model(model_backend.ROLE_EMAIL_TASK_TRIAGE, prompt, backend="openrouter", timeout=45)
        if not result.ok:
            raise EmailTaskTriageError(
                f"email signal extraction failed: {result.attempts[-1].error if result.attempts else 'unknown'}"
            )
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", result.text.strip(), flags=re.MULTILINE).strip()
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise EmailTaskTriageError(
                f"email signal extraction did not return valid JSON: {exc}. Raw: {raw[:300]!r}"
            ) from exc
        if isinstance(parsed, dict):
            _remember_reading(cache_key, parsed)
    confidence_raw = parsed.get("confidence")
    domain_raw = str(parsed.get("complaint_domain") or "none").strip().lower()
    complaint_domain = domain_raw if domain_raw in _VALID_COMPLAINT_DOMAINS else "other"
    stage_raw = str(parsed.get("employment_settlement") or "none").strip().lower()
    settlement_stage = stage_raw if stage_raw in SETTLEMENT_STAGES else "none"
    statement_reply = _grounded_statement_reply(parsed, body) if statement_context else "none"
    return {
        "action_needed": bool(parsed.get("action_needed")),
        "summary": str(parsed.get("summary") or "").strip()[:200],
        "filing_name": clean_filing_name(parsed.get("filing_name"), matter_label),
        "explicit_deadline": str(parsed.get("explicit_deadline") or "").strip()[:60],
        "complaint_domain": complaint_domain,
        "complaint_topic": clean_complaint_topic(parsed.get("complaint_topic")) if complaint_domain != "none" else "",
        "is_scope_creep": bool(parsed.get("is_scope_creep")),
        "new_referral": bool(parsed.get("new_referral")),
        "employment_settlement": settlement_stage,
        "care_proceedings": bool(parsed.get("care_proceedings")),
        "urgency": clean_urgency(parsed.get("urgency")),
        "counsel_response": _grounded_counsel_response(parsed, subject, body) if counsel_context else "none",
        "court_response": _grounded_court_response(parsed, subject, body) if court_context else "none",
        "statement_reply": statement_reply,
        "statement_note": _clean(_QUOTED_REPLY_RE.split(body if note_body is None else note_body, maxsplit=1)[0], STATEMENT_NOTE_CHARS) if statement_reply == "amend" else "",
        "confidence": max(0.0, min(1.0, float(confidence_raw))) if isinstance(confidence_raw, (int, float)) else 0.0,
    }


def is_eligible(classification: dict[str, Any], junk_routes: set[str]) -> bool:
    route = str(classification.get("deterministic", {}).get("route") or "")
    if not route or route in junk_routes or route.lower().endswith("unknown"):
        return False
    if (classification.get("automatic_reply") or {}).get("reasons"):
        return False
    action = str(classification.get("recommendation", {}).get("action") or "")
    if action in NON_ACTIONABLE_RECOMMENDATIONS:
        return False
    return True


def _sha1_hex(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()


def _make_draft_client(mailbox: str) -> GraphClient:
    return GraphClient(
        tenant_id=_must(os.getenv("GRAPH_TENANT_ID", ""), "GRAPH_TENANT_ID"),
        client_id=_must(os.getenv("GRAPH_MAIL_CLIENT_ID", os.getenv("GRAPH_CLIENT_ID", "")), "GRAPH_MAIL_CLIENT_ID or GRAPH_CLIENT_ID"),
        client_secret=_must(os.getenv("GRAPH_MAIL_CLIENT_SECRET", os.getenv("GRAPH_CLIENT_SECRET", "")), "GRAPH_MAIL_CLIENT_SECRET or GRAPH_CLIENT_SECRET"),
        mailbox_upn=_must(mailbox, "GRAPH_MAILBOX_UPN"),
        max_retries=5,
        retry_base_seconds=0.8,
    )


def _create_task_from_signal(message: dict[str, Any], classification: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
    message_id = str(message.get("id") or "").strip()
    if not message_id:
        return {"created": False, "reason": "no_message_id"}

    subject = _clean(message.get("subject"), 300)
    body_obj = message.get("body") if isinstance(message.get("body"), dict) else {}
    raw_body = (body_obj or {}).get("content") or message.get("bodyPreview")
    body = _clean(raw_body, MAX_BODY_CHARS)
    model_body = _clean(reply_trim.trim_quoted_reply(str(raw_body or "")), MAX_BODY_CHARS)
    sender = _sender_text(message)
    domain = _sender_domain(sender)
    matter = classification.get("matter", {}) or {}
    matter_label = str(matter.get("client_name") or matter.get("root_label") or "")

    mailbox = os.getenv("GRAPH_MAILBOX_UPN", "").strip()
    if not mailbox:
        return {"created": False, "reason": "no_mailbox_configured"}

    route = str(classification.get("deterministic", {}).get("route") or "")
    counsel_context = route == "Counsel" or _is_chambers_domain(domain)
    matter_id = str(matter.get("matter_id") or "").strip()
    court_context = not counsel_context and (route == "Court" or _is_court_domain(domain))
    senders = message_sender_addresses(message)
    statement_context = (
        not counsel_context
        and not court_context
        and bool(matter.get("client_sender_confirmed"))
        and statement_sent_for_approval(matter_id, subject)
        and statement_replies.sender_is_client(matter_id, senders)
    )
    signal = extract_email_signal(
        subject, domain, body, matter_label=matter_label,
        counsel_context=counsel_context, statement_context=statement_context, court_context=court_context,
        model_body=model_body,
        note_body=_clean(raw_body, STATEMENT_NOTE_CHARS),
        prior_summary=_prior_summary(str(message.get("conversationId") or ""), _sha1_hex(message_id)[:16]),
    )
    message_key = _sha1_hex(message_id)[:16]

    court_kind = COURT_FACE_KINDS.get(str(signal.get("court_response") or "none"))
    if court_kind and not dry_run:
        recorded = _record_attention(
            kind=court_kind, message_key=message_key, matter_id=matter_id, who=matter_label or domain or "unknown sender",
            subject=subject, summary=signal["summary"], sender_domain=domain, web_link=str(message.get("webLink") or ""),
        )
        if recorded and recorded.get("error"):
            return {"created": False, "reason": "attention_store_failed", "error": recorded["error"]}
        if recorded and not recorded["created"]:
            return {"created": False, "reason": "existing_task", "task_id": attention_store.item_task_id(recorded["item_id"])}
        return {
            "created": True, "task_id": attention_store.item_task_id(recorded["item_id"]) if recorded else "",
            "kind": court_kind, "summary": signal["summary"], "importance": "normal",
        }

    statement_reply = str(signal.get("statement_reply") or "none")
    statement_recorded = ""
    if statement_reply in STATEMENT_REPLIES and not dry_run:
        try:
            outcome = statement_replies.record_auto_reply(
                matter_id, statement_reply, signal.get("statement_note") or signal["summary"], message_key,
                senders=senders, received_utc=str(message.get("receivedDateTime") or ""),
            )
            statement_recorded = outcome["result"]
        except Exception as exc:
            statement_recorded = f"failed: {type(exc).__name__}"
        if statement_recorded != statement_replies.SENDER_NOT_CLIENT:
            try:
                statement_replies.record_message_reply(message_key, statement_reply)
            except Exception:
                pass

    counsel_response = str(signal.get("counsel_response") or "none")
    if counsel_response in {"accepted", "declined"} and not dry_run:
        kind = "counsel_accepted" if counsel_response == "accepted" else "counsel_rejected"
        recorded = _record_attention(
            kind=kind, message_key=message_key, matter_id=matter_id, who=matter_label or domain or "unknown sender",
            subject=subject, summary=signal["summary"], sender_domain=domain, web_link=str(message.get("webLink") or ""),
            **(_counsel_reading(model_body) if kind == "counsel_accepted" else {}),
        )
        if recorded and recorded.get("error"):
            return {"created": False, "reason": "attention_store_failed", "error": recorded["error"]}
        if recorded and not recorded["created"]:
            return {"created": False, "reason": "existing_task", "task_id": attention_store.item_task_id(recorded["item_id"])}
        return {
            "created": True, "task_id": attention_store.item_task_id(recorded["item_id"]) if recorded else "",
            "kind": kind, "summary": signal["summary"], "importance": "normal",
        }
    is_client = bool(matter_id)
    complaint_domain = str(signal.get("complaint_domain") or "none")
    if complaint_domain != "none" and not complaint_origin_allowed(
        client_sender_confirmed=bool(matter.get("client_sender_confirmed"))
    ):
        complaint_domain = "none"
        signal["complaint_domain"] = "none"
        signal["complaint_topic"] = ""
    referral_source = match_referral_source([sender])
    new_referral = bool(signal.get("new_referral")) and not is_client and not match_referral_source([sender])

    pointer = f"matter {matter_id}" if matter_id else "an unmatched sender"
    if complaint_domain in ALERT_COMPLAINT_DOMAINS:
        label = "Documenso complaint"
        telegram_secretary_alert.send_secretary_alert(
            f"{label} -- {pointer}. Check the client viewer for detail."
        )
    if new_referral:
        telegram_secretary_alert.send_secretary_alert(
            f"New referral enquiry -- {pointer}. Check the client viewer for detail."
        )

    settlement_stage = str(signal.get("employment_settlement") or "none")
    is_settlement = settlement_stage != "none" and complaint_domain == "none"
    is_care = bool(signal.get("care_proceedings")) and complaint_domain == "none" and not is_settlement
    green_stage = settlement_stage if is_settlement else ("care" if is_care else "none")

    if not signal.get("action_needed") and not is_settlement and not is_care and statement_reply == "none":
        return {"created": False, "reason": "no_action_needed", "confidence": signal.get("confidence", 0.0)}

    is_scope_creep = bool(signal.get("is_scope_creep")) and not is_settlement and not is_care
    urgency_importance = URGENCY_IMPORTANCE[clean_urgency(signal.get("urgency"))]
    if is_scope_creep:
        importance = "low"
    elif signal.get("explicit_deadline") or urgency_importance == "high":
        importance = "high"
    elif urgency_importance == "low":
        importance = "low"
    else:
        importance = "normal"
    who = matter_label or domain or "unknown sender"
    switchboard_codes = (
        switchboard.codes(subject, model_body, complaint_domain)
        if complaint_domain != "none" and not (is_settlement or is_care or new_referral or is_scope_creep)
        else []
    )
    title_prefix = (
        "[SETTLEMENT] " if is_settlement
        else "[CARE PROCEEDINGS] " if is_care
        else "[NEW REFERRAL] " if new_referral
        else "[SCOPE CREEP] " if is_scope_creep
        else "[SWITCHBOARD] " if switchboard_codes
        else "[COMPLAINT] " if complaint_domain != "none"
        else "" if is_client
        else "[PROSPECT] "
    )
    if statement_reply != "none" and not signal["summary"]:
        signal["summary"] = "Client has approved the witness statement" if statement_reply == "approved" else "Client wants changes to the witness statement"

    item_id = ""
    attention_error = ""
    switchboard_note = ""
    if not dry_run:
        kind = (
            "settlement" if title_prefix in ("[SETTLEMENT] ", "[CARE PROCEEDINGS] ")
            else "scope_creep" if title_prefix == "[SCOPE CREEP] "
            else "switchboard" if title_prefix == "[SWITCHBOARD] "
            else "complaint" if title_prefix == "[COMPLAINT] "
            else "update"
        )
        recorded = _record_attention(
            kind=kind, message_key=message_key, matter_id=matter_id, who=who, subject=subject,
            summary=signal["summary"], deadline=signal.get("explicit_deadline", ""), importance=importance,
            label=title_prefix.strip().strip("[]")
            or origin_label(route=route, domain=domain, referral_source=referral_source),
            complaint_domain=complaint_domain if kind in ("complaint", "switchboard") else "",
            complaint_topic=(
                switchboard.topic(switchboard_codes) if kind == "switchboard"
                else str(signal.get("complaint_topic") or "") if kind == "complaint" else ""
            ),
            settlement_stage=green_stage if green_stage != "none" else "", sender_domain=domain,
            web_link=str(message.get("webLink") or ""),
            conversation_id=str(message.get("conversationId") or ""), received_utc=str(message.get("receivedDateTime") or ""),
            severity=(
                complaint_severity.SOFT if kind == "switchboard"
                else complaint_severity.severity(subject, model_body, complaint_domain) if kind == "complaint" else ""
            ),
        )
        if recorded and recorded.get("error"):
            attention_error = recorded["error"]
        elif recorded:
            item_id = str(recorded["item_id"])
            if not recorded["created"]:
                return {"created": False, "reason": "existing_task", "task_id": attention_store.item_task_id(item_id)}
            if kind == "complaint" and matter_id and recorded.get("severity") != "soft":
                auto_flags.raise_flag(str(matter_id), auto_flags.COMPLAINT_REASON)
            if kind == "switchboard" and matter_id:
                drafted = switchboard_reply.draft_for(
                    lambda: _make_draft_client(os.getenv("GRAPH_MAILBOX_UPN", "").strip()), message,
                    matter_id=matter_id, client_name=matter_label or "", codes=switchboard_codes,
                )
                switchboard_note = "reply drafted" if drafted.get("drafted") else ""

    result_extra = {"attention_item_id": item_id} if item_id else {}
    if switchboard_note:
        result_extra["switchboard"] = switchboard_note
    if signal.get("filing_name"):
        result_extra["filing_name"] = signal["filing_name"]
    if attention_error:
        result_extra["attention_error"] = attention_error
    if not item_id and not dry_run:
        return {"created": False, "reason": "attention_store_failed", "error": attention_error}
    task_id = attention_store.item_task_id(item_id) if item_id else "dry-run"
    return {
        **result_extra,
        "created": True,
        "task_id": task_id,
        "importance": importance,
        "summary": signal["summary"],
        "is_scope_creep": is_scope_creep,
        "complaint_domain": complaint_domain,
        "new_referral": new_referral,
        "settlement_stage": green_stage,
        **({"statement_reply": statement_reply, "statement_reply_recorded": statement_recorded} if statement_reply != "none" else {}),
    }


def flag_care_case_number(
    message: dict[str, Any],
    classification: dict[str, Any],
    *,
    junk_routes: set[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    try:
        matter_id = str(((classification.get("matter") or {}).get("matter_id")) or "").strip()
        if not matter_id:
            return {"flagged": False, "reason": "no_matter"}
        route = str((classification.get("deterministic") or {}).get("route") or "")
        if route in junk_routes:
            return {"flagged": False, "reason": "junk_route"}
        if is_firm_sent(message):
            return {"flagged": False, "reason": "firm_sent"}
        body_obj = message.get("body") if isinstance(message.get("body"), dict) else {}
        text = " ".join(
            str(part or "") for part in (message.get("subject"), (body_obj or {}).get("content"), message.get("bodyPreview"))
        )
        numbers = care_case_numbers(text)
        if not numbers:
            return {"flagged": False, "reason": "no_care_case_number"}
        if not dry_run:
            auto_flags.raise_flag(matter_id, auto_flags.CARE_CASE_NUMBER_REASON)
        return {"flagged": True, "matter_id": matter_id, "count": len(numbers)}
    except Exception as exc:
        return {"flagged": False, "error": type(exc).__name__}


_CASE_REF_TYPES = {"F": "court_family", "P": "court_children"}
CASE_NUMBER_SOURCE = "mail_intake"


def record_family_case_number(
    message: dict[str, Any],
    classification: dict[str, Any],
    *,
    junk_routes: set[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    try:
        matter_id = str(((classification.get("matter") or {}).get("matter_id")) or "").strip()
        if not matter_id.isdigit():
            return {"recorded": False, "reason": "no_matter"}
        if str((classification.get("deterministic") or {}).get("route") or "") in junk_routes:
            return {"recorded": False, "reason": "junk_route"}
        if is_firm_sent(message) or not _is_court_domain(_sender_domain(_sender_text(message))):
            return {"recorded": False, "reason": "not_from_court"}
        body_obj = message.get("body") if isinstance(message.get("body"), dict) else {}
        text = " ".join(
            str(part or "") for part in (message.get("subject"), (body_obj or {}).get("content"), message.get("bodyPreview"))
        )
        found = [(n, letter) for n, letter in family_case_numbers(text) if letter in _CASE_REF_TYPES]
        if not found:
            return {"recorded": False, "reason": "no_case_number"}
        if len({letter for _n, letter in found}) != len(found):
            return {"recorded": False, "reason": "several_case_numbers", "count": len(found)}
        import clientdb_sql
        from datetime import datetime, timezone

        outcomes: list[dict[str, Any]] = []
        with clientdb_sql.get_connection() as conn:
            cursor = conn.cursor()
            for number, letter in found:
                ref_type = _CASE_REF_TYPES[letter]
                cursor.execute(
                    "SELECT matter_id, ref_type, ref_value_normalised FROM matter_references "
                    "WHERE ref_type IN ('court_family', 'court_children') AND (matter_id = ? OR ref_value_normalised = ?)",
                    (int(matter_id), number),
                )
                rows = cursor.fetchall()
                if any(str(r[2]) == number and str(r[0]) != matter_id for r in rows):
                    outcomes.append({"recorded": False, "reason": "held_by_another_matter"})
                elif any(str(r[0]) == matter_id and str(r[2]) == number for r in rows):
                    outcomes.append({"recorded": False, "reason": "already_recorded"})
                elif any(str(r[0]) == matter_id and r[1] == ref_type for r in rows):
                    outcomes.append({"recorded": False, "reason": "different_number_on_record"})
                elif dry_run:
                    outcomes.append({"recorded": False, "reason": "dry_run", "would_record": True})
                else:
                    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                    cursor.execute(
                        "INSERT INTO matter_references (matter_id, ref_type, ref_value, ref_value_normalised, source, notes, "
                        "is_primary, created_utc, updated_utc) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)",
                        (int(matter_id), ref_type, number, number, CASE_NUMBER_SOURCE, "From the court's email on the matter", now, now),
                    )
                    outcomes.append({"recorded": True, "matter_id": matter_id, "ref_type": ref_type})
        written = [o for o in outcomes if o.get("recorded")]
        if written:
            return {"recorded": True, "matter_id": matter_id, "ref_type": "+".join(o["ref_type"] for o in written)}
        return outcomes[0]
    except Exception as exc:
        return {"recorded": False, "error": type(exc).__name__}


_ALREADY_URGENT_KINDS = {"court_order", "court_rejected", "counsel_accepted", "counsel_rejected", "complaint", "settlement"}


def court_paper_names(message: dict[str, Any]) -> list[str]:
    from agents import court_attachment_rules

    return [
        str(row.get("name") or "")
        for row in message.get("_attachment_files") or []
        if isinstance(row, dict) and court_attachment_rules.names_court_paper(str(row.get("name") or ""))
    ]


def surface_for_review(
    message: dict[str, Any],
    classification: dict[str, Any],
    triage_result: dict[str, Any] | None = None,
    *,
    junk_routes: set[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    try:
        message_id = str(message.get("id") or "").strip()
        if not message_id:
            return {"raised": False, "reason": "no_message_id"}
        route = str((classification.get("deterministic") or {}).get("route") or "")
        if route in junk_routes or (classification.get("automatic_reply") or {}).get("reasons"):
            return {"raised": False, "reason": "junk_or_automatic"}
        if is_firm_sent(message):
            return {"raised": False, "reason": "firm_sent"}
        matter = classification.get("matter") or {}
        matter_id = str(matter.get("matter_id") or "").strip() if matter.get("matched") else ""
        same_client = [str(m) for m in matter.get("same_client_matters") or []] if not matter_id else []
        domain = _sender_domain(_sender_text(message))
        papers: list[str] = []
        if _is_court_domain(domain):
            from mail_intake import sender_auth

            if not sender_auth.sender_failed_authentication(message):
                papers = court_paper_names(message)
        if not papers and not same_client:
            return {"raised": False, "reason": "not_court_papers"}
        case = "court_papers" if papers else "same_client_matters"
        placed = "matter" if matter_id else ("client" if same_client else "unplaced")
        out = {"case": case, "placed": placed, "matter_ids": [matter_id] if matter_id else same_client}
        if str((triage_result or {}).get("kind") or "") in _ALREADY_URGENT_KINDS:
            return {"raised": False, "reason": "already_urgent", **out}
        if dry_run:
            return {"raised": False, "reason": "dry_run", "would_raise": True, **out}
        message_key = _sha1_hex(message_id)[:16]
        if attention_store.make_urgent(message_key, label="Court" if papers else ""):
            return {"raised": True, "how": "existing_item_made_urgent", **out}
        what = (
            f"The court has sent papers that read as an order or a notice of hearing ({len(papers)} attached)."
            if papers
            else "This email fits more than one of this client's matters."
        )
        where = (
            "Check them today and file the court's reply in Case flow." if matter_id
            else f"It could be for any of this client's matters: {', '.join(same_client)}. Choose the matter." if same_client
            else "No matter was found for it. Find the client and place it by hand."
        )
        recorded = attention_store.record(
            kind="update", message_key=message_key, matter_id=matter_id,
            who=str(matter.get("client_name") or matter.get("same_client_name") or domain or "unknown sender"),
            subject=_clean(message.get("subject"), 300), summary=f"{what} {where}", importance="high",
            label="Court" if papers else origin_label(route=route, domain=domain, referral_source=match_referral_source([_sender_text(message)])),
            sender_domain=domain, web_link=str(message.get("webLink") or ""),
            conversation_id=str(message.get("conversationId") or ""), received_utc=str(message.get("receivedDateTime") or ""),
        )
        return {"raised": bool(recorded.get("created")), "how": "item_made" if recorded.get("created") else "item_already_there", **out}
    except Exception as exc:
        return {"raised": False, "error": type(exc).__name__}


def maybe_create_task(
    message: dict[str, Any],
    classification: dict[str, Any],
    *,
    junk_routes: set[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    if not triage_enabled():
        return {"created": False, "reason": "disabled"}
    try:
        if not is_eligible(classification, junk_routes):
            return {"created": False, "reason": "not_eligible"}
        domain = _sender_domain(_sender_text(message))
        matched = bool((classification.get("matter") or {}).get("matched"))
        if domain and not matched and secretary_suppression.is_suppressed(domain):
            return {"created": False, "reason": "sender_suppressed", "domain": domain}
        return _create_task_from_signal(message, classification, dry_run=dry_run)
    except Exception as exc:
        return {"created": False, "error": str(exc)[:400]}
