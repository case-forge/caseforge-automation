
from __future__ import annotations

import argparse
import base64
import datetime as dt
import html
import os
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from london_time import london_today
from agents import job_queue
from document_identity import attachment_identity_mismatch
from email_sorter_common import COURT_DOMAINS, REFERRALPARTNER_ADDRESSES, any_address_match, any_domain_match, is_process_server
from env_bootstrap import load_repo_secrets
from graph_mail_safe_ops import GraphClient, _must, _load_signature_html, draft_categories, post_draft_payload
import firm_pack

try:
    from usage.output_feedback import record_output
except Exception:
    record_output = None


JOB_TYPE = "sos-to-court-draft"
TEMPLATE_PATH = firm_pack.path("templates", "Email Templates", "sos-to-court.eml")
MAX_TOTAL_ATTACHMENT_BYTES = 3 * 1024 * 1024
SOS_SIGNAL_RE = re.compile(r"\b(?:statement of service|certificate of service|service statement|\bSOS\b|SOAS)\b", re.IGNORECASE)
CASE_REF_RE = re.compile(r"\b[A-Z]{1,3}\d{2}[A-Z]\d{4,6}\b", re.IGNORECASE)
EMAIL_RE = re.compile(r"(?i)\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9 ._'&()-]+")


def _env_enabled(name: str, *, default: bool = True) -> bool:
    raw = str(os.getenv(name, "")).strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


def bootstrap_runtime_env() -> None:
    load_repo_secrets(repo_root=REPO_ROOT, required_keys=())


def make_graph_client(args: argparse.Namespace | None = None) -> GraphClient:
    args = args or argparse.Namespace()
    bootstrap_runtime_env()
    client_id = (
        str(getattr(args, "client_id", "") or "").strip()
        or os.getenv("GRAPH_MAIL_CLIENT_ID", "").strip()
        or os.getenv("GRAPH_CLIENT_ID", "").strip()
    )
    client_secret = (
        str(getattr(args, "client_secret", "") or "").strip()
        or os.getenv("GRAPH_MAIL_CLIENT_SECRET", "").strip()
        or os.getenv("GRAPH_CLIENT_SECRET", "").strip()
    )
    return GraphClient(
        tenant_id=_must(str(getattr(args, "tenant_id", "") or os.getenv("GRAPH_TENANT_ID", "")), "GRAPH_TENANT_ID"),
        client_id=_must(client_id, "GRAPH_MAIL_CLIENT_ID/GRAPH_CLIENT_ID"),
        client_secret=_must(client_secret, "GRAPH_MAIL_CLIENT_SECRET/GRAPH_CLIENT_SECRET"),
        mailbox_upn=_must(str(getattr(args, "mailbox_upn", "") or os.getenv("GRAPH_MAILBOX_UPN", "")), "GRAPH_MAILBOX_UPN"),
        max_retries=max(0, int(getattr(args, "max_retries", 5) or 5)),
        retry_base_seconds=max(0.1, float(getattr(args, "retry_base_seconds", 0.8) or 0.8)),
    )


def _addr(value: Mapping[str, Any]) -> str:
    email_address = value.get("emailAddress") if isinstance(value.get("emailAddress"), Mapping) else {}
    return str(email_address.get("address") or "").strip().lower()


def _name(value: Mapping[str, Any]) -> str:
    email_address = value.get("emailAddress") if isinstance(value.get("emailAddress"), Mapping) else {}
    return str(email_address.get("name") or "").strip()


def _recipient_rows(addresses: Sequence[str]) -> list[dict[str, dict[str, str]]]:
    rows = []
    for address in addresses:
        clean = str(address or "").strip()
        if clean:
            rows.append({"emailAddress": {"address": clean}})
    return rows


def _message_fields(message: Mapping[str, Any]) -> list[str]:
    fields = [
        str(message.get("subject") or ""),
        str(message.get("bodyPreview") or ""),
        _addr(message.get("from") or {}),
        _addr(message.get("sender") or {}),
    ]
    for key in ("toRecipients", "ccRecipients", "bccRecipients"):
        for row in message.get(key) or []:
            if isinstance(row, Mapping):
                fields.append(_addr(row))
                fields.append(_name(row).replace("@", " at "))
    return [field for field in fields if field]


def _court_email_from_message(message: Mapping[str, Any]) -> str:
    candidates: list[str] = []
    for row in [message.get("from") or {}, message.get("sender") or {}]:
        if isinstance(row, Mapping):
            candidates.append(_addr(row))
    for key in ("toRecipients", "ccRecipients", "bccRecipients"):
        for row in message.get(key) or []:
            if isinstance(row, Mapping):
                candidates.append(_addr(row))
    for address in candidates:
        if address and any_domain_match([address], COURT_DOMAINS):
            return address
    return ""


def _source_sender_ok(message: Mapping[str, Any]) -> bool:
    senders = [value for value in (_addr(message.get(key) or {}) for key in ("from", "sender")) if value]
    if any_address_match(senders, REFERRALPARTNER_ADDRESSES):
        return True
    return is_process_server(senders, str(message.get("subject") or ""))


def safe_filename(value: str) -> str:
    clean = SAFE_FILENAME_RE.sub(" ", str(value or "attachment")).strip(" .")
    clean = re.sub(r"\s+", " ", clean)
    if clean.lower() == "onedrive - example family law solicitors":
        return "attachment"
    return clean or "attachment"


def fetch_message(client: GraphClient, message_id: str) -> dict[str, Any]:
    quoted = urllib.parse.quote(message_id, safe="")
    row = client.graph(
        "GET",
        client.mailbox_path(f"/messages/{quoted}"),
        params={
            "$select": (
                "id,subject,receivedDateTime,sentDateTime,from,sender,toRecipients,ccRecipients,bccRecipients,"
                "hasAttachments,categories,internetMessageId,conversationId,webLink,bodyPreview,body"
            )
        },
        extra_headers={"Prefer": 'outlook.body-content-type="text"'},
    )
    if not isinstance(row, dict) or not row.get("id"):
        raise RuntimeError("Graph did not return the SOS source message.")
    return row


def fetch_file_attachments(client: GraphClient, message_id: str) -> list[dict[str, Any]]:
    quoted = urllib.parse.quote(message_id, safe="")
    payload = client.graph("GET", client.mailbox_path(f"/messages/{quoted}/attachments"))
    attachments: list[dict[str, Any]] = []
    for row in payload.get("value", []) or []:
        if not isinstance(row, dict) or bool(row.get("isInline")):
            continue
        attachment_id = str(row.get("id") or "").strip()
        if not attachment_id:
            continue
        detail = client.graph(
            "GET",
            client.mailbox_path(f"/messages/{quoted}/attachments/{urllib.parse.quote(attachment_id, safe='')}"),
        )
        if "fileAttachment" not in str(detail.get("@odata.type") or ""):
            continue
        content = str(detail.get("contentBytes") or "").strip()
        if not content:
            continue
        attachments.append(
            {
                "name": safe_filename(str(detail.get("name") or "attachment")),
                "contentBytes": content,
                "contentType": str(detail.get("contentType") or ""),
                "contentId": str(detail.get("contentId") or ""),
                "size": int(detail.get("size") or 0),
            }
        )
    return attachments


def is_sos_candidate(message: Mapping[str, Any], attachments: Sequence[Mapping[str, Any]]) -> bool:
    if not bool(message.get("hasAttachments")) and not attachments:
        return False
    haystack = " ".join(
        [
            str(message.get("subject") or ""),
            str(message.get("bodyPreview") or ""),
            " ".join(str(row.get("name") or "") for row in attachments),
        ]
    )
    return bool(SOS_SIGNAL_RE.search(haystack)) and _source_sender_ok(message)


def _extract_case_ref(*values: str) -> str:
    for value in values:
        match = CASE_REF_RE.search(str(value or ""))
        if match:
            return match.group(0).upper().replace(" ", "")
    return ""


def _message_body_text(message: Mapping[str, Any]) -> str:
    body = message.get("body") if isinstance(message.get("body"), Mapping) else {}
    return "\n".join(
        part
        for part in (
            str(message.get("subject") or ""),
            str(message.get("bodyPreview") or ""),
            str(body.get("content") or ""),
        )
        if part
    )


def _extract_hearing_details(text: str) -> tuple[str, str]:
    hearing_date = ""
    hearing_time = ""
    date_match = re.search(r"\bHearing\s+On\s*:\s*([^\r\n]+)", text, re.IGNORECASE)
    if date_match:
        hearing_date = re.split(r"\s{2,}|\t", date_match.group(1).strip(), maxsplit=1)[0].strip()
    time_match = re.search(r"(?m)^\s*At\s*:\s*([^\r\n]+)", text, re.IGNORECASE)
    if time_match:
        hearing_time = re.split(r"\s{2,}|\t", time_match.group(1).strip(), maxsplit=1)[0].strip()
    return hearing_date, hearing_time


def _normalise_terms(values: Sequence[str]) -> list[str]:
    terms: list[str] = []
    for value in values:
        clean = re.sub(r"\s+", " ", str(value or "")).strip()
        if len(clean) >= 3 and clean not in terms:
            terms.append(clean)
    return terms


def find_court_email(client: GraphClient, *, message: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    explicit = str(payload.get("court_email") or "").strip().lower()
    if explicit and any_domain_match([explicit], COURT_DOMAINS):
        return explicit
    direct = _court_email_from_message(message)
    if direct:
        return direct
    terms = _normalise_terms(
        [
            str(payload.get("case_ref") or ""),
            str(payload.get("court_case_ref") or ""),
            str(payload.get("client_name") or ""),
            str(payload.get("case_name") or ""),
            str(message.get("subject") or ""),
        ]
    )
    for term in terms[:5]:
        try:
            result = client.graph(
                "GET",
                client.mailbox_path("/messages"),
                params={
                    "$top": "15",
                    "$search": f'"{term.replace(chr(34), " ")}"',
                    "$select": "id,subject,from,sender,toRecipients,ccRecipients,bccRecipients,receivedDateTime,sentDateTime",
                },
                extra_headers={"ConsistencyLevel": "eventual"},
            )
        except Exception:
            continue
        rows = [row for row in result.get("value", []) or [] if isinstance(row, dict)]
        rows.sort(key=lambda row: str(row.get("sentDateTime") or row.get("receivedDateTime") or ""), reverse=True)
        for row in rows:
            court_email = _court_email_from_message(row)
            if court_email:
                return court_email
    return ""


def _template_html() -> str:
    raw = TEMPLATE_PATH.read_text(encoding="utf-8")
    match = re.search(r"Content-Type:\s*text/html;[^\n]*\n\n(?P<body>.*?)(?:\n--_000_TEMPLATE_BOUNDARY_|$)", raw, re.S | re.I)
    body = match.group("body").strip() if match else ""
    if not body:
        body = (
            "<html><body><div>Please find attached the Statement of Service for filing. "
            "Should the court require anything else, please let us know.</div></body></html>"
        )
    signature = _load_signature_html()
    body = body.replace("<div>Kind regards,</div>", signature)
    return body


def build_draft_payload(
    *,
    court_email: str,
    message: Mapping[str, Any],
    payload: Mapping[str, Any],
    attachments: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    subject = str(message.get("subject") or "")
    case_ref = str(payload.get("case_ref") or "").strip() or _extract_case_ref(subject, str(payload.get("case_name") or ""))
    case_name = str(payload.get("case_name") or payload.get("client_name") or "").strip() or "[case name to confirm]"
    extracted_hearing_date, extracted_hearing_time = _extract_hearing_details(_message_body_text(message))
    hearing_date = str(payload.get("hearing_date") or extracted_hearing_date or "[to confirm]").strip()
    hearing_time = str(payload.get("hearing_time") or extracted_hearing_time or "[to confirm]").strip()
    replacements = {
        "{{COURT_EMAIL}}": court_email,
        "{{CASE_REF}}": case_ref or "[court reference to confirm]",
        "{{CASE_NAME}}": case_name,
        "{{HEARING_DATE}}": hearing_date,
        "{{HEARING_TIME}}": hearing_time,
        "{{DATE}}": london_today().isoformat(),
    }
    body_html = _template_html()
    draft_subject = "{{CASE_REF}} || Filing Statement of Service to Court || {{CASE_NAME}}"
    for key, value in replacements.items():
        body_html = body_html.replace(key, html.escape(value))
        draft_subject = draft_subject.replace(key, value)

    categories = draft_categories()

    graph_attachments: list[dict[str, Any]] = []
    total_bytes = 0
    for row in attachments:
        content = str(row.get("contentBytes") or row.get("content_bytes") or "").strip()
        if not content:
            continue
        try:
            size = int(row.get("size") or len(base64.b64decode(content.encode("ascii"), validate=False)))
        except Exception:
            size = 0
        total_bytes += max(0, size)
        graph_attachments.append(
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": safe_filename(str(row.get("name") or "Statement of Service.pdf")),
                "contentBytes": content,
            }
        )
    if not graph_attachments:
        raise RuntimeError("No real SOS attachment was available for the draft.")
    if total_bytes > MAX_TOTAL_ATTACHMENT_BYTES:
        raise RuntimeError("SOS attachment payload is too large for direct draft creation; manual review required.")

    mismatch = attachment_identity_mismatch(body_html, [str(row.get("name") or "") for row in attachments])
    if mismatch:
        raise RuntimeError(f"SOS draft attachment/body mismatch: {mismatch}.")

    return {
        "subject": draft_subject,
        "body": {"contentType": "HTML", "content": body_html},
        "toRecipients": _recipient_rows([court_email]),
        "ccRecipients": [],
        "bccRecipients": [],
        "isDraft": True,
        "categories": categories,
        "attachments": graph_attachments,
    }


def create_draft(client: GraphClient, draft_payload: Mapping[str, Any], *, matter_id: str = "") -> dict[str, Any]:
    result = post_draft_payload(client, dict(draft_payload), matter_id=matter_id, source="sos-to-court")
    if not isinstance(result, dict) or not result.get("id"):
        raise RuntimeError("Graph did not return the created SOS draft id.")
    return result


def update_existing_draft(client: GraphClient, draft_id: str, draft_payload: Mapping[str, Any]) -> dict[str, Any]:
    if not str(draft_id or "").strip():
        raise RuntimeError("draft_id is required")
    patch = {
        key: draft_payload[key]
        for key in ("subject", "body", "toRecipients", "ccRecipients", "bccRecipients", "categories")
        if key in draft_payload
    }
    result = client.graph(
        "PATCH",
        client.mailbox_path(f"/messages/{urllib.parse.quote(str(draft_id), safe='')}"),
        json_body=patch,
    )
    return result if isinstance(result, dict) else {}


def _record_output_feedback(draft: Mapping[str, Any], payload: Mapping[str, Any], attachment_count: int) -> None:
    if record_output is None:
        return
    try:
        record_output(
            {
                "artefact_type": "sos_to_court_email",
                "client_name": str(payload.get("client_name") or "").strip(),
                "matter_ref": str(payload.get("matter_id") or payload.get("case_ref") or "").strip(),
                "path_or_message_id": str(draft.get("id") or "").strip(),
                "template_used": str(TEMPLATE_PATH.relative_to(REPO_ROOT)),
                "title_or_subject": str(draft.get("subject") or "").strip(),
                "prompt_summary": "automatic Statement of Service court filing draft",
                "agent_version": "sos_to_court_draft.py",
                "metadata": {
                    "draft_only": True,
                    "attachment_count": attachment_count,
                    "web_link": str(draft.get("webLink") or "").strip(),
                },
            }
        )
    except Exception:
        pass


def _permission_enabled(matter_id: str) -> bool:
    if not _env_enabled("CASEFORGE_SOS_TO_COURT_DRAFTS", default=False):
        return False
    if not matter_id:
        return True
    try:
        from clientdb_sql import get_sos_to_court_draft_permission

        return get_sos_to_court_draft_permission(matter_id) is not False
    except Exception:
        return False


def process_job_payload(
    payload: Mapping[str, Any],
    *,
    client: GraphClient,
    dry_run: bool = False,
) -> dict[str, Any]:
    message_id = str(payload.get("message_id") or "").strip()
    if not message_id:
        raise RuntimeError("SOS draft job missing message_id.")
    matter_id = str(payload.get("matter_id") or "").strip()
    if not _permission_enabled(matter_id):
        return {"created": False, "blocked": True, "reason": "sos_to_court_draft_not_opted_in", "matter_id": matter_id}

    message = fetch_message(client, message_id)
    attachments = fetch_file_attachments(client, message_id) if bool(message.get("hasAttachments")) else []
    if not is_sos_candidate(message, attachments):
        return {"created": False, "blocked": True, "reason": "not_sos_candidate", "message_id": message_id}
    court_email = find_court_email(client, message=message, payload=payload)
    if not court_email:
        return {"created": False, "blocked": True, "reason": "court_email_not_verified", "message_id": message_id}

    draft_payload = build_draft_payload(
        court_email=court_email,
        message=message,
        payload=payload,
        attachments=attachments,
    )
    if dry_run:
        return {
            "created": False,
            "dry_run": True,
            "court_email": court_email,
            "subject": draft_payload["subject"],
            "attachment_count": len(draft_payload.get("attachments") or []),
            "attachment_names": [str(row.get("name") or "") for row in draft_payload.get("attachments") or []],
            "categories": draft_payload.get("categories") or [],
        }
    draft = create_draft(client, draft_payload, matter_id=matter_id)
    _record_output_feedback(draft, payload, len(draft_payload.get("attachments") or []))
    return {
        "created": True,
        "draft_id": str(draft.get("id") or ""),
        "web_link": str(draft.get("webLink") or ""),
        "court_email": court_email,
        "subject": str(draft.get("subject") or draft_payload["subject"]),
        "attachment_count": len(draft_payload.get("attachments") or []),
        "attachment_names": [str(row.get("name") or "") for row in draft_payload.get("attachments") or []],
        "categories": draft_payload.get("categories") or [],
    }


def run_sos_to_court_draft_job(job: dict[str, Any], *, db_path: str | Path | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    client = make_graph_client()
    dry_run = bool(payload.get("dry_run", False))
    try:
        result = process_job_payload(payload, client=client, dry_run=dry_run)
    except Exception as exc:
        job_queue.update_job(
            str(job["job_id"]),
            status="failed",
            error_text=str(exc),
            event_type="failed",
            event_message=str(exc),
            db_path=db_path,
        )
        raise
    status = "blocked" if result.get("blocked") else "done"
    job_queue.add_artifact(str(job["job_id"]), "sos-to-court-draft-result", "SOS to court draft result", result, db_path=db_path)
    return job_queue.update_job(
        str(job["job_id"]),
        status=status,
        state=result,
        blocker_text=str(result.get("reason") or "") if status == "blocked" else "",
        event_type=status,
        event_message="SOS to court draft blocked" if status == "blocked" else "SOS to court draft completed",
        event_payload=result,
        db_path=db_path,
    )
