from __future__ import annotations

import base64
import hashlib
import re
import urllib.parse
from typing import Any, Iterable

NON_DOCUMENT_EXTENSIONS = (".pptx", ".ppt", ".pps", ".ppsx", ".xlsx", ".xls", ".csv")
DOCUMENT_EXTENSIONS = (".pdf", ".doc", ".docx", ".rtf", ".odt")
_GUIDANCE_RE = re.compile(r"(?<![a-z])(?:guide|guidance|leaflet|how\s*to)(?![a-z])", re.I)
_COURT_DOCUMENT_RE = re.compile(r"(?<![a-z])(?:order|notice|sealed|directions?)(?![a-z])", re.I)

SAVE, SKIP = "save", "skip"
REJECTION_ECHO = "our_papers_sent_back_nothing_new"
REJECTION_TRIAGE = "triage_court_rejected"


def content_bytes(attachment: dict[str, Any]) -> bytes:
    raw = attachment.get("content_bytes") or attachment.get("contentBytes") or ""
    if isinstance(raw, bytes):
        return raw
    try:
        return base64.b64decode(str(raw).encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return b""


def sha256_of(attachment: dict[str, Any]) -> str:
    return hashlib.sha256(content_bytes(attachment)).hexdigest()


def _words(name: str) -> str:
    return re.sub(r"[\W_]+", " ", str(name or ""))


def names_court_paper(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low or low.endswith(NON_DOCUMENT_EXTENSIONS):
        return False
    return bool(_COURT_DOCUMENT_RE.search(_words(low)))


def _is_inline(attachment: dict[str, Any], body_html: str) -> bool:
    if bool(attachment.get("isInline") or attachment.get("is_inline")):
        return True
    content_id = str(attachment.get("contentId") or attachment.get("content_id") or "").strip().strip("<>")
    return bool(content_id) and f"cid:{content_id}".lower() in str(body_html or "").lower()


def decide(
    attachments: Iterable[dict[str, Any]],
    *,
    sent_hashes: set[str] | None,
    body_html: str = "",
    triage_rejected: bool = False,
    refused: bool = False,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for index, attachment in enumerate(attachments, start=1):
        name = str(attachment.get("name") or "attachment")
        data = content_bytes(attachment)
        digest = hashlib.sha256(data).hexdigest()
        low = name.lower()
        words = _words(name)
        row: dict[str, Any] = {"index": index, "name": name, "sha256": digest, "size": len(data), "action": SKIP, "reason": ""}
        if _is_inline(attachment, body_html):
            row["reason"] = "inline_image"
        elif sent_hashes is not None and data and digest in sent_hashes:
            row["reason"] = "echo_of_our_attachment"
        elif low.endswith(NON_DOCUMENT_EXTENSIONS):
            row["reason"] = "not_a_court_document_type"
        elif _GUIDANCE_RE.search(words) and not _COURT_DOCUMENT_RE.search(words):
            row["reason"] = "guidance_by_name"
        else:
            row.update(action=SAVE, reason="possible_court_document")
            if sent_hashes is None:
                row["flag"] = "echo_check_unavailable"
            elif _GUIDANCE_RE.search(words):
                row["flag"] = "name_says_guidance_and_order"
            elif not low.endswith(DOCUMENT_EXTENSIONS):
                row["flag"] = "unrecognised_type"
        rows.append(row)

    if not refused and any(r["action"] == SAVE and _COURT_DOCUMENT_RE.search(_words(r["name"])) for r in rows):
        for row in rows:
            if row["reason"] == "echo_of_our_attachment":
                row.update(action=SAVE, flag="copy_kept_with_granted_order")
    saved = [r for r in rows if r["action"] == SAVE]
    echoes = [r for r in rows if r["reason"] == "echo_of_our_attachment" and r["action"] == SKIP]
    reason = ""
    if echoes and not saved:
        reason = REJECTION_ECHO
    elif triage_rejected and not saved:
        reason = REJECTION_TRIAGE
    elif triage_rejected:
        for row in saved:
            row.setdefault("flag", "triage_read_the_email_as_a_rejection")
    return {"rejection": bool(reason), "rejection_reason": reason, "attachments": rows}



RED, GREEN, WAITING, UNDECIDED = "red", "green", "waiting", "undecided"

_RED_RULES: tuple[tuple[str, str], ...] = (
    (r"\breturn(?:ed|ing)?\b.{0,40}\b(?:application|papers|documents?|forms?|to you|for correction)\b|\bapplication\b.{0,30}\b(?:is|has been|been)\s+returned\b", "the court has returned the application"),
    (r"\b(?:rejected|rejection|refused)\b", "the court has rejected the application"),
    (r"\bcannot be accepted\b|\bcan ?not accept\b|\bunable to (?:accept|process|issue)\b|\bnot (?:be )?accepted\b", "the court cannot accept or process it"),
    (r"\bincomplete\b|\bnot (?:been )?completed?\b", "the court says the application is incomplete"),
    (r"\bmissing\b|\bnot (?:been )?(?:included|enclosed|attached|provided)\b", "the court says something is missing"),
    (r"\bnot (?:yet )?been issued\b|\bnot yet issued\b", "the court says it has not been issued"),
    (r"\bplease (?:provide|resubmit|re-submit|resend)\b|\bresubmit\b|\bre-submit\b", "the court asks for something to be provided or resubmitted"),
    (r"\b(?:fee|payment)\b.{0,40}\b(?:not (?:been )?(?:paid|received)|outstanding|unpaid)\b|\bunpaid fee\b", "the court says the fee is not paid"),
)
_RED_RES = tuple((re.compile(pattern, re.I | re.S), reason) for pattern, reason in _RED_RULES)
_ORDER_BODY_RE = re.compile(r"\bsealed order\b|\border (?:has been |was )?(?:made|sealed|granted)\b|\bit is ordered\b", re.I)
_ORDER_NAME_RE = re.compile(r"(?<![a-z])(?:order|sealed)(?![a-z])", re.I)
_CASE_NUMBER_RE = re.compile(r"\b(?:case|court)\s*(?:number|no\.?|ref(?:erence)?)\s*(?:is\s*)?[:\-]?\s*([A-Z0-9][A-Z0-9/-]{5,})", re.I)
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_HEARING_DATE_RE = re.compile(
    rf"\bhearing\b[^.\n]{{0,80}}?(\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\s+\d{{4}}|\d{{1,2}}/\d{{1,2}}/\d{{4}})", re.I
)
_RECEIPT_RE = re.compile(
    r"\backnowledg|\breceipt\b|\b(?:we|the court) (?:has|have) received\b|\bthank you for (?:your|the)\b|\bwill be (?:considered|dealt with|processed|passed)\b|\bautomatic(?:ally)?[- ]?(?:generated|reply)\b",
    re.I,
)


def _case_number(text: str) -> str:
    for found in _CASE_NUMBER_RE.finditer(text):
        token = found.group(1).strip(".,;")
        if re.search(r"\d", token):
            return token.upper()
    return ""


_RETURN_SOS_RE = re.compile(
    r"\breturn(?:ed|ing)?\s+(?:(?:a|the|our|your|that|this|one|completed|signed|filled|in)\s+)*(?:statement|fl\s*415)\b[^.]{0,40}", re.I
)
_NOTICE_CONTEXT_RE = re.compile(r"without[\s-]+notice|ex[\s-]*parte|on[\s-]+notice|fl\s*404|non[\s-]?molestation|occupation order", re.I)
_REFUSED_RE = re.compile(r"\brefus(?:ed|al|e|es|ing)\b|not currently think there is enough evidence|\bdeclin(?:ed|es)\b", re.I)


def _sentences(flat: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", flat)


def refusal_of_notice_application(flat: str) -> bool:
    return bool(_REFUSED_RE.search(flat) and _NOTICE_CONTEXT_RE.search(flat))


def _for_red(flat: str) -> str:
    if not refusal_of_notice_application(flat):
        return _RETURN_SOS_RE.sub(" ", flat)
    kept = [x for x in _sentences(flat) if not _REFUSED_RE.search(x)]
    return _RETURN_SOS_RE.sub(" ", " ".join(kept))


def classify_reply(
    subject: str,
    body_text: str,
    attachment_names: Iterable[str] = (),
    attachment_texts: Iterable[str] = (),
) -> dict[str, Any]:
    out = _classify_reply(subject, body_text, attachment_names, attachment_texts)
    flat = re.sub(r"\s+", " ", "\n".join([str(subject or ""), str(body_text or ""), *(str(t or "") for t in attachment_texts)]))
    out["refused"] = refusal_of_notice_application(flat)
    return out


def _classify_reply(
    subject: str,
    body_text: str,
    attachment_names: Iterable[str] = (),
    attachment_texts: Iterable[str] = (),
) -> dict[str, Any]:
    names = [str(n or "") for n in attachment_names]
    flat = re.sub(r"\s+", " ", "\n".join([str(subject or ""), str(body_text or ""), *(str(t or "") for t in attachment_texts)]))
    none = {"case_number": "", "hearing_date": ""}
    red_text = _for_red(flat)
    for pattern, reason in _RED_RES:
        if pattern.search(red_text):
            return {"outcome": RED, "reason": reason, **none}
    case_number = _case_number(flat)
    hearing = _HEARING_DATE_RE.search(flat)
    hearing_date = " ".join(hearing.group(1).split()) if hearing else ""
    order = bool(_ORDER_BODY_RE.search(flat)) or any(
        _ORDER_NAME_RE.search(_words(n)) and not n.lower().endswith(NON_DOCUMENT_EXTENSIONS) for n in names
    )
    if order or case_number or hearing_date:
        what = [w for w, on in (("a sealed order", order), ("a case number", bool(case_number)), ("a hearing date", bool(hearing_date))) if on]
        return {"outcome": GREEN, "reason": "the reply carries " + " and ".join(what), "case_number": case_number, "hearing_date": hearing_date}
    if _RECEIPT_RE.search(flat):
        return {"outcome": WAITING, "reason": "an acknowledgement; waiting for the court's substance", **none}
    return {"outcome": UNDECIDED, "reason": "the rules cannot place this reply; waiting for a person", **none}


def first_page_text(content: bytes) -> str:
    import subprocess

    try:
        done = subprocess.run(["pdftotext", "-l", "1", "-layout", "-", "-"], input=content, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def _plain(html: str) -> str:
    import html as html_lib

    return html_lib.unescape(re.sub(r"<(?:style|script)[^>]*>.*?</(?:style|script)>|<[^>]+>", " ", str(html or ""), flags=re.S | re.I))


def classify_message(message: dict[str, Any], items: list[dict[str, Any]], html: str = "") -> dict[str, Any]:
    own = str(((message.get("body") or {}).get("content")) or "") if isinstance(message.get("body"), dict) else ""
    body = _plain(html or own) or str(message.get("bodyPreview") or "")
    names = [str(i.get("name") or "") for i in items]
    texts = [first_page_text(content_bytes(i)) for i in items if str(i.get("name") or "").lower().endswith(".pdf") and not i.get("isInline")]
    return classify_reply(str(message.get("subject") or ""), body, names, texts)


def skipped(decision: dict[str, Any]) -> list[dict[str, str]]:
    return [{"name": r["name"], "reason": r["reason"]} for r in decision["attachments"] if r["action"] == SKIP]


def flagged(decision: dict[str, Any]) -> list[dict[str, str]]:
    return [{"name": r["name"], "flag": r["flag"]} for r in decision["attachments"] if r["action"] == SAVE and r.get("flag")]


_REASON_WORDS = {
    "inline_image": "a picture in the email (a signature or logo)",
    "echo_of_our_attachment": "our own document sent back",
    "not_a_court_document_type": "a presentation or spreadsheet, not a court document",
    "guidance_by_name": "guidance, not a court document",
}


def reason_words(reason: str) -> str:
    return _REASON_WORDS.get(reason, reason.replace("_", " "))




def _message_path(client: Any, message_id: str, tail: str = "") -> str:
    return client.mailbox_path(f"/messages/{urllib.parse.quote(message_id, safe='')}{tail}")


def all_attachments(client: Any, message_id: str) -> list[dict[str, Any]]:
    listing = client.graph("GET", _message_path(client, message_id, "/attachments"))
    out: list[dict[str, Any]] = []
    for row in (listing or {}).get("value", []) or []:
        if not isinstance(row, dict) or not str(row.get("id") or "").strip():
            continue
        if "contentBytes" not in row:
            row = client.graph("GET", _message_path(client, message_id, "/attachments/" + urllib.parse.quote(str(row["id"]), safe="")))
        kind = str((row or {}).get("@odata.type") or "")
        if (kind and "fileAttachment" not in kind) or not str((row or {}).get("contentBytes") or "").strip():
            continue
        out.append(
            {
                "name": str(row.get("name") or "attachment"),
                "contentBytes": str(row["contentBytes"]),
                "contentType": str(row.get("contentType") or ""),
                "isInline": bool(row.get("isInline")),
                "contentId": str(row.get("contentId") or ""),
            }
        )
    return out


def firm_sent_hashes(client: Any, message: dict[str, Any]) -> set[str]:
    conversation = str(message.get("conversationId") or "").strip()
    if not conversation:
        return set()
    listing = client.graph(
        "GET",
        client.mailbox_path("/messages"),
        params={
            "$filter": f"conversationId eq '{conversation.replace(chr(39), chr(39) * 2)}'",
            "$select": "id,from,sender,hasAttachments,isDraft,parentFolderId",
            "$top": "50",
        },
    )
    from email_sorter_common import is_firm_sent, sent_items_folder_id

    sent_folder = sent_items_folder_id(client)
    hashes: set[str] = set()
    for row in (listing or {}).get("value", []) or []:
        if not isinstance(row, dict) or not is_firm_sent(row, sent_folder) or not row.get("hasAttachments") or row.get("isDraft"):
            continue
        if str(row.get("id") or "") == str(message.get("id") or ""):
            continue
        hashes.update(sha256_of(item) for item in all_attachments(client, str(row["id"])))
    return hashes


def body_html(client: Any, message_id: str) -> str:
    row = client.graph("GET", _message_path(client, message_id), params={"$select": "body"})
    return str((((row or {}).get("body") or {}).get("content")) or "")


def triage_rejected(matter_id: str, message_id: str) -> bool:
    if not str(matter_id or "").strip().isdigit() or not str(message_id or "").strip():
        return False
    try:
        from vergil import attention_store

        key = hashlib.sha1(str(message_id).encode("utf-8")).hexdigest()[:16]
        return any(
            str(item.get("kind") or "") == "court_rejected" and str(item.get("message_key") or "") == key
            for item in attention_store.list_for_matter(str(matter_id).strip())
        )
    except Exception:
        return False


def decide_for_message(
    client: Any,
    message: dict[str, Any],
    attachments: list[dict[str, Any]] | None = None,
    *,
    matter_id: str = "",
    extra_sent_hashes: Iterable[str] = (),
) -> dict[str, Any]:
    message_id = str(message.get("id") or "")
    items = attachments if attachments is not None else all_attachments(client, message_id)
    sent: set[str] | None = None
    html = ""
    if items:
        try:
            sent = firm_sent_hashes(client, message) | set(extra_sent_hashes)
        except Exception:
            sent = None
        try:
            html = body_html(client, message_id)
        except Exception:
            html = ""
    try:
        reply = classify_message(message, items, html)
    except Exception:
        reply = {"outcome": UNDECIDED, "reason": "the reply could not be read", "case_number": "", "hearing_date": "", "refused": False}
    decision = decide(
        items, sent_hashes=sent, body_html=html, triage_rejected=triage_rejected(matter_id, message_id), refused=bool(reply.get("refused"))
    )
    decision["items"] = items
    decision["reply"] = reply
    return decision
