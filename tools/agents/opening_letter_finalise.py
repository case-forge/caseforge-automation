#!/usr/bin/env python3

from __future__ import annotations

import datetime as dt
import html
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from documents import ccl_status
import graph_files
from field_shapes import known_value
from agents import documenso_envelopes
from env_bootstrap import load_repo_secrets
from graph_mail_safe_ops import (
    GraphClient,
    _must,
    _prepare_draft_body,
    _recipient_rows,
    draft_categories,
)
import firm_pack


EMAIL_TEMPLATE = firm_pack.path("templates", "Email Templates", "client-care-letter-to-client.eml")
EMAIL_RE = re.compile(r"(?i)\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
FIRM_EMAIL_DOMAIN = "example.org"


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def known_text(value: Any) -> str:
    return clean_text(known_value(value))


def safe_filename(value: str) -> str:
    name = clean_text(value).replace("\\", "-").replace("/", "-")
    name = re.sub(r"[\x00-\x1f<>:\"|?*]+", "-", name)
    name = re.sub(r"\s+", " ", name).strip(" .-")
    return name or "Attachment.pdf"


def surname_label(name: str) -> str:
    bits = [part for part in clean_text(name).split() if part]
    return bits[-1].upper() if bits else "CLIENT"


def graph_mail_client_from_env() -> GraphClient:
    load_repo_secrets(repo_root=REPO_ROOT, required_keys=())
    return GraphClient(
        tenant_id=_must(os.getenv("GRAPH_TENANT_ID", ""), "GRAPH_TENANT_ID"),
        client_id=_must(os.getenv("GRAPH_MAIL_CLIENT_ID", os.getenv("GRAPH_CLIENT_ID", "")), "GRAPH_MAIL_CLIENT_ID or GRAPH_CLIENT_ID"),
        client_secret=_must(os.getenv("GRAPH_MAIL_CLIENT_SECRET", os.getenv("GRAPH_CLIENT_SECRET", "")), "GRAPH_MAIL_CLIENT_SECRET or GRAPH_CLIENT_SECRET"),
        mailbox_upn=_must(os.getenv("GRAPH_MAILBOX_UPN", ""), "GRAPH_MAILBOX_UPN"),
        max_retries=max(0, int(os.getenv("CASEFORGE_CCL_FINALISE_MAX_RETRIES", "3") or "3")),
        retry_base_seconds=max(0.1, float(os.getenv("CASEFORGE_CCL_FINALISE_RETRY_BASE_SECONDS", "0.8") or "0.8")),
    )


def drive_item_for_payload(payload: Mapping[str, Any], *, db_path: str | Path | None = None) -> dict[str, str]:
    word_item_id = clean_text(payload.get("word_item_id"))
    item = ccl_status.indexed_drive_item_for_word(word_item_id, db_path=db_path)
    if item.get("drive_id") and item.get("item_id"):
        return item
    return {
        "drive_id": clean_text(payload.get("drive_id")),
        "item_id": word_item_id,
        "path": clean_text(payload.get("word_path")),
        "name": clean_text(payload.get("word_name")),
    }


def drive_item_content_url(item: Mapping[str, str], *, pdf: bool = False) -> str:
    drive_id = urllib.parse.quote(clean_text(item.get("drive_id")), safe="")
    item_id = urllib.parse.quote(clean_text(item.get("item_id")), safe="")
    suffix = "?format=pdf" if pdf else ""
    return f"{graph_files.GRAPH}/drives/{drive_id}/items/{item_id}/content{suffix}"


def convert_word_pdf(item: Mapping[str, str], access_token: str) -> bytes:
    return graph_files.graph_bytes(drive_item_content_url(item, pdf=True), access_token)


def pdf_destination_path(item: Mapping[str, str], pdf_name: str) -> str:
    source_path = clean_text(item.get("path"))
    parent, _sep, _name = source_path.rpartition("/")
    if not parent:
        return ""
    return f"{parent}/{safe_filename(pdf_name)}"


def save_pdf_copy(
    item: Mapping[str, str],
    *,
    pdf_name: str,
    pdf_bytes: bytes,
    access_token: str,
) -> dict[str, str]:
    destination = pdf_destination_path(item, pdf_name)
    if not destination:
        raise RuntimeError("OneDrive destination path for the CCL PDF copy could not be resolved.")
    with tempfile.TemporaryDirectory(prefix="caseforge-ccl-pdf-copy-") as tmp:
        local_pdf = Path(tmp) / safe_filename(pdf_name)
        local_pdf.write_bytes(pdf_bytes)
        uploaded = graph_files.upload(local_pdf, destination, access_token=access_token, conflict_behavior="replace")
    return {
        "name": safe_filename(pdf_name),
        "path": destination,
        "item_id": clean_text(uploaded.get("id")),
        "web_url": clean_text(uploaded.get("webUrl")),
    }


def docx_text(docx_bytes: bytes) -> str:
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError("python-docx is required to read the CCL .docx") from exc
    document = Document(BytesIO(docx_bytes))
    parts: list[str] = []
    parts.extend(para.text for para in document.paragraphs if clean_text(para.text))
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                cell_text = clean_text(cell.text)
                if cell_text:
                    parts.append(cell_text)
    return "\n".join(parts)


def first_party_name(parties: Sequence[Mapping[str, str]], role_words: Sequence[str]) -> str:
    needles = tuple(word.lower() for word in role_words)
    for party in parties:
        role = clean_text(party.get("role")).lower()
        name = known_text(party.get("display_name"))
        if name and any(needle in role for needle in needles):
            return name
    return ""


def ccl_signing_link_html(envelope: documenso_envelopes.Envelope) -> str:
    if not envelope.signing_url:
        return ""
    from onboarding.pipeline import email_button

    return email_button.button(envelope.signing_url, "Sign your client care letter")


def load_email_template() -> tuple[str, str]:
    message = BytesParser(policy=policy.default).parsebytes(EMAIL_TEMPLATE.read_bytes())
    subject = clean_text(message.get("Subject"))
    html_body = ""
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/html":
                html_body = str(part.get_content())
                break
    elif message.get_content_type() == "text/html":
        html_body = str(message.get_content())
    if not subject or not html_body:
        raise RuntimeError("Client care letter email template is missing a subject or HTML body.")
    return subject, html_body


def build_draft_payload(
    *,
    client_name: str,
    client_email: str,
    case_title: str,
    word_path: str = "",
    signing_links_html: str,
) -> dict[str, Any]:
    if not signing_links_html:
        raise RuntimeError(
            "build_draft_payload requires a Documenso signing_links_html -- "
            "there is no attach-the-PDFs fallback any more."
        )
    from onboarding.pipeline import court_common, standing_papers

    subject_template, html_template = load_email_template()
    case_title = court_common.full_name_title_of(case_title)
    replacements = {
        "{{CLIENT_EMAIL}}": client_email,
        "{{CLIENT_NAME}}": clean_text(client_name),
        "{{CASE_NAME}}": clean_text(case_title),
        "{{DATE}}": dt.datetime.now(dt.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000"),
    }
    subject = subject_template
    body_html = html_template
    for marker, value in replacements.items():
        subject = subject.replace(marker, clean_text(value))
        body_html = body_html.replace(marker, html.escape(clean_text(value)))
    body_html = body_html.replace("{{SIGNING_LINKS_HTML}}", signing_links_html)
    return {
        "subject": clean_text(subject),
        "body": {"contentType": "HTML", "content": _prepare_draft_body(body_html, "HTML")},
        "toRecipients": _recipient_rows([client_email]),
        "ccRecipients": [],
        "bccRecipients": [],
        "isDraft": True,
        "categories": draft_categories(),
        "attachments": standing_papers.attachments(),
    }
