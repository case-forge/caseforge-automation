#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import html
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_profile
import env_config
from atomic_json import atomic_write_json, file_lock


ENABLE_ENV = "DOCUMENSO_API_ENABLED"
BASE_URL_ENV = "DOCUMENSO_BASE_URL"
DEFAULT_BASE_URL = f"https://{firm_profile.load_profile().hostnames['sign']}"
API_TOKEN_SECRET = "documenso-api-token"

_FIELD_BLOCK_X = 24.3
_FIELD_BLOCK_WIDTH = 31.4
_FIELD_ROW_HEIGHT = 3.0
SIGNATURE_FIELD = {"pageX": _FIELD_BLOCK_X, "pageY": 27.6, "pageWidth": _FIELD_BLOCK_WIDTH, "pageHeight": _FIELD_ROW_HEIGHT}
DATE_FIELD = {"pageX": _FIELD_BLOCK_X, "pageY": 30.8, "pageWidth": _FIELD_BLOCK_WIDTH, "pageHeight": _FIELD_ROW_HEIGHT}
NAME_FIELD = {"pageX": _FIELD_BLOCK_X, "pageY": 34.0, "pageWidth": _FIELD_BLOCK_WIDTH, "pageHeight": _FIELD_ROW_HEIGHT}


class DocumensoError(RuntimeError):

    def __init__(self, message: str, *, status: int = 0):
        super().__init__(message)
        self.status = int(status or 0)


TEMPLATE_KEY_PREFIXES = ("caseforge-form:", "caseforge-pack:", "caseforge-doc:")


def is_template_key(value: Any) -> bool:
    return str(value or "").strip().startswith(TEMPLATE_KEY_PREFIXES)


def require_external_id(external_id: Any) -> str:
    clean = str(external_id or "").strip()
    if not clean:
        raise DocumensoError("No matter number was given for the envelope's externalId; nothing was made.")
    if is_template_key(clean):
        raise DocumensoError(f"{clean!r} is a template key, not a matter number; nothing was made.")
    return clean


@dataclass
class Envelope:
    document_id: Any
    title: str
    label: str
    signing_url: str
    recipient_email: str = ""
    external_id: str = ""
    document_type: str = ""
    envelope_id: str = ""

    def summary(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "title": self.title,
            "label": self.label,
            "signing_url": self.signing_url,
        }


DATE_FORMAT_ENV = "DOCUMENSO_DATE_FORMAT"
DEFAULT_DATE_FORMAT = "dd/MM/yyyy"
DOCUMENT_TIMEZONE = "Europe/London"


QUIET_EMAIL_SETTINGS = {
    "recipientSigningRequest": False,
    "recipientSigned": False,
    "documentPending": False,
    "documentDeleted": False,
    "recipientRemoved": False,
}

NOTIFY_EMAIL_SETTINGS = {
    "documentCompleted": True,
    "ownerDocumentCreated": True,
}


REMINDERS_OFF: dict[str, Any] = {"reminderSettings": None}


def document_meta(*, emailSettings: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    date_format = os.getenv(DATE_FORMAT_ENV, "").strip() or DEFAULT_DATE_FORMAT
    email = {**NOTIFY_EMAIL_SETTINGS, **(emailSettings or {}), **QUIET_EMAIL_SETTINGS}
    return {"dateFormat": date_format, "timezone": DOCUMENT_TIMEZONE, "emailSettings": email, **extra, **REMINDERS_OFF}


def api_enabled() -> bool:
    return os.getenv(ENABLE_ENV, "").strip() == "1"


def base_url() -> str:
    value = os.getenv(BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL
    return value.rstrip("/")


def api_token() -> str:
    return env_config.get_secret(API_TOKEN_SECRET).reveal()


def _timeout() -> float:
    return max(1.0, float(os.getenv("DOCUMENSO_HTTP_TIMEOUT_SECONDS", "60") or "60"))


_USER_AGENT = f"CaseForge-Automation-Documenso-Client/1.0 (+{firm_profile.load_profile().signing.user_agent_contact})"


def _http_request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("User-Agent", _USER_AGENT)
    for key, value in headers.items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(getattr(response, "status", 200) or 200), response.read()
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read() or b""
        except Exception:
            payload = b""
        return int(exc.code), payload


_SENDING_PATH_ENDINGS = ("/envelope/create", "/envelope/distribute", "/envelope/update", "/document/distribute")


def _no_signing_email(node: Any, path: str) -> Any:
    if isinstance(node, Mapping):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in ("recipientSigningRequest", "sendEmail", "distributeDocument") and value is True:
                raise DocumensoError(f"Refused: {path} asked Documenso to send the client the signing link ({key}=true).")
            out[key] = False if key == "recipientSigningRequest" else _no_signing_email(value, path)
        return out
    if isinstance(node, list):
        return [_no_signing_email(item, path) for item in node]
    return node


def _guard_body(path: str, body: Mapping[str, Any]) -> dict[str, Any]:
    guarded = _no_signing_email(body, path)
    if path.endswith(_SENDING_PATH_ENDINGS):
        meta = guarded.get("meta")
        meta = dict(meta) if isinstance(meta, Mapping) else {}
        email = meta.get("emailSettings")
        meta["emailSettings"] = {**(email if isinstance(email, Mapping) else {}), "recipientSigningRequest": False}
        guarded["meta"] = meta
    return guarded


def _api(method: str, path: str, *, token: str, json_body: Mapping[str, Any] | None = None) -> dict[str, Any]:
    url = f"{base_url()}{path}"
    if json_body is not None:
        json_body = _guard_body(path, json_body)
    headers: dict[str, str] = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    body: bytes | None = None
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, payload = _http_request(method, url, headers=headers, body=body, timeout=_timeout())
    if status >= 400:
        snippet = payload[:300].decode("utf-8", errors="replace")
        raise DocumensoError(f"Documenso API {method} {path} failed: HTTP {status} {snippet}", status=status)
    if not payload:
        return {}
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except Exception as exc:
        raise DocumensoError(f"Documenso API {method} {path} returned non-JSON output.") from exc
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _page_count(pdf_bytes: bytes) -> int:
    try:
        from pypdf import PdfReader

        count = len(PdfReader(io.BytesIO(pdf_bytes)).pages)
    except DocumensoError:
        raise
    except Exception as exc:
        raise DocumensoError(f"Could not read PDF page count for field placement: {type(exc).__name__}") from exc
    if count < 1:
        raise DocumensoError("PDF has no pages; cannot place signature fields.")
    return count


_SIGNATURE_LABELS = ("SIGNED", "DATE", "NAME")
_LABEL_TO_FIELD_TYPE = {"SIGNED": "SIGNATURE", "DATE": "DATE", "NAME": "NAME"}


def locate_signature_block(pdf_bytes: bytes) -> dict[str, dict[str, float]] | None:
    import pdfplumber

    from agents import signature_box

    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        pages = pdf.pages
        for page_index in range(len(pages) - 1, -1, -1):
            candidate_pages = [pages[page_index]]
            if page_index + 1 < len(pages):
                candidate_pages.append(pages[page_index + 1])
            found: dict[str, dict[str, float]] = {}
            for page in candidate_pages:
                lines: dict[float, list] = {}
                for ch in page.chars:
                    lines.setdefault(round(ch["top"], 1), []).append(ch)
                for line_chars in lines.values():
                    line_chars.sort(key=lambda c: c["x0"])
                    text = "".join(c["text"] for c in line_chars).upper()
                    for label in _SIGNATURE_LABELS:
                        if label in found or not text.startswith(label + ":"):
                            continue
                        colon_char = line_chars[len(label)]
                        rest = line_chars[len(label) + 1 :]
                        x0 = colon_char["x1"]
                        x1 = max((c["x1"] for c in rest), default=x0 + 150)
                        top = min(c["top"] for c in line_chars)
                        bottom = max(c["bottom"] for c in line_chars)
                        pad = 1.0
                        found[label] = {
                            "pageNumber": page.page_number,
                            "pageX": x0 / page.width * 100,
                            "pageY": max(0.0, top - pad) / page.height * 100,
                            "pageWidth": (x1 - x0) / page.width * 100,
                            "pageHeight": (bottom - top + 2 * pad) / page.height * 100,
                        }
                        if label == "SIGNED":
                            found[label] = signature_box.enlarged(found[label], page_width=page.width, page_height=page.height, chars=page.chars)
            if len(found) == len(_SIGNATURE_LABELS):
                return {_LABEL_TO_FIELD_TYPE[label]: box for label, box in found.items()}
    return None


def _generic_signature_block(pdf_bytes: bytes) -> dict[str, dict[str, float]]:
    last_page = _page_count(pdf_bytes)
    return {
        field_type: {"pageNumber": last_page, **placement}
        for field_type, placement in (("SIGNATURE", SIGNATURE_FIELD), ("DATE", DATE_FIELD), ("NAME", NAME_FIELD))
    }


def legacy_document_id(envelope_id: str, *, token: str) -> int | None:
    try:
        envelope = _api("GET", f"/api/v2/envelope/{envelope_id}", token=token)
    except DocumensoError:
        return None
    secondary = str(envelope.get("secondaryId") or "").strip()
    prefix, _, number = secondary.partition("_")
    return int(number) if prefix == "document" and number.isdigit() else None


def read_envelope(envelope_id: Any, *, token: str) -> dict[str, Any]:
    text = str(envelope_id).strip()
    path = f"/api/v2/document/{text}" if text.isdigit() else f"/api/v2/envelope/{text}"
    return _api("GET", path, token=token)


def envelope_problems(envelope: Mapping[str, Any], *, external_id: str = "") -> list[str]:
    stored = envelope.get("documentMeta")
    meta: Mapping[str, Any] = stored if isinstance(stored, Mapping) else {}
    want = document_meta()
    problems: list[str] = []
    if meta.get("dateFormat") != want["dateFormat"]:
        problems.append(f"date format is {meta.get('dateFormat')!r}, not {want['dateFormat']!r}")
    if meta.get("timezone") != want["timezone"]:
        problems.append(f"time zone is {meta.get('timezone')!r}, not {want['timezone']!r}")
    if meta.get("reminderSettings"):
        problems.append("Documenso reminders are on")
    email = meta.get("emailSettings")
    email = email if isinstance(email, Mapping) else {}
    for key in QUIET_EMAIL_SETTINGS:
        if email.get(key) is not False:
            problems.append(f"emailSettings.{key} is {email.get(key)!r}, not false")
    if external_id and str(envelope.get("externalId") or "") != str(external_id):
        problems.append(f"externalId is {envelope.get('externalId')!r}, not {external_id!r}")
    return problems


def verify_envelope(envelope_id: Any, *, token: str, external_id: str = "") -> None:
    try:
        stored = read_envelope(envelope_id, token=token)
    except DocumensoError as exc:
        raise DocumensoError(f"Documenso envelope {envelope_id} was made but could not be read back to check it: {exc}") from exc
    _refuse_if_signing_email_on(envelope_id, stored)
    problems = envelope_problems(stored, external_id=external_id)
    if problems:
        raise DocumensoError(f"Documenso envelope {envelope_id} reads back wrong: " + "; ".join(problems) + ".")


def _refuse_if_signing_email_on(envelope_id: Any, stored: Mapping[str, Any]) -> None:
    meta = stored.get("documentMeta")
    email = meta.get("emailSettings") if isinstance(meta, Mapping) else None
    if isinstance(email, Mapping) and email.get("recipientSigningRequest") is True:
        exc = DocumensoError(
            f"Documenso envelope {envelope_id} reads back with recipientSigningRequest true: Documenso may have emailed "
            "the client the signing link. Stop, void the envelope and tell the owner."
        )
        record_failure_telemetry(exc, documents=0, stage="signing-request-email-on")
        raise exc


def verify_no_signing_email(envelope_id: Any, *, token: str) -> None:
    try:
        stored = read_envelope(envelope_id, token=token)
    except DocumensoError as exc:
        raise DocumensoError(f"Documenso envelope {envelope_id} was distributed but could not be read back to check it sent the client nothing: {exc}") from exc
    _refuse_if_signing_email_on(envelope_id, stored)


def envelope_signing_state(envelope_id: str, *, token: str | None = None) -> dict[str, str]:
    key = str(envelope_id or "").strip()
    if not key:
        raise DocumensoError("No envelope id was given to read.")
    envelope = read_envelope(key, token=token or api_token())
    signing_url = ""
    for row in envelope.get("recipients") or []:
        if not isinstance(row, Mapping) or str(row.get("role") or "SIGNER").upper() != "SIGNER":
            continue
        signing_url = str(row.get("signingUrl") or "").strip()
        signer_token = str(row.get("token") or "").strip()
        if not signing_url and signer_token:
            signing_url = f"{base_url()}/sign/{signer_token}"
        break
    return {
        "status": str(envelope.get("status") or "").strip().upper(),
        "signing_url": signing_url if signing_url.startswith("https://") else "",
    }


def create_envelope(
    *,
    title: str,
    label: str,
    pdf_bytes: bytes,
    recipient_name: str,
    recipient_email: str,
    token: str | None = None,
    external_id: str = "",
    document_type: str = "",
    fields: Sequence[Mapping[str, Any]] | None = None,
) -> Envelope:
    external_id = require_external_id(external_id)
    if fields is not None and not fields:
        raise DocumensoError("No fields were given to place; nothing was created.")
    if fields is None and not locate_signature_block(pdf_bytes):
        print(
            f"documenso_envelopes: no SIGNED:/DATE:/NAME: line found in {title!r}; "
            "falling back to a generic last-page block - check placement before sending.",
            file=sys.stderr,
        )
    token_value = token or api_token()
    envelope_id, signing_url = _create_and_distribute_v2(
        title=title,
        documents=[(title, pdf_bytes)],
        recipient_name=recipient_name,
        recipient_email=recipient_email,
        token=token_value,
        external_id=external_id,
        fallback_block=True,
        fields=fields,
    )
    document_id = legacy_document_id(envelope_id, token=token_value)
    if document_id is None:
        print(
            f"documenso_envelopes: envelope {envelope_id} has no document number; recording it by envelope id.",
            file=sys.stderr,
        )
    return Envelope(
        document_id=document_id if document_id is not None else envelope_id,
        title=title,
        label=label,
        signing_url=signing_url,
        recipient_email=recipient_email,
        external_id=external_id,
        document_type=document_type,
        envelope_id=envelope_id,
    )


def create_envelopes_for_pack(
    *,
    documents: Sequence[tuple[str, str, str, bytes]],
    recipient_name: str,
    recipient_email: str,
    token: str | None = None,
    external_id: str = "",
) -> list[Envelope]:
    if not documents:
        raise DocumensoError("No PDF documents were supplied for Documenso envelopes.")
    external_id = require_external_id(external_id)
    token_value = token or api_token()
    envelopes = [
        create_envelope(
            title=title,
            label=label,
            pdf_bytes=pdf_bytes,
            recipient_name=recipient_name,
            recipient_email=recipient_email,
            token=token_value,
            external_id=external_id,
            document_type=document_type,
        )
        for title, label, document_type, pdf_bytes in documents
    ]
    record_open_envelopes(envelopes)
    return envelopes


_V2_API_TOKEN_HEADER = "Bearer {token}"


def _multipart_encode(payload: Mapping[str, Any], files: Sequence[tuple[str, bytes]] = ()) -> tuple[bytes, str]:
    boundary = f"caseforgedocumenso{uuid.uuid4().hex}"
    parts: list[bytes] = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="payload"\r\n'
        f"Content-Type: application/json\r\n\r\n".encode("utf-8")
        + json.dumps(payload).encode("utf-8")
        + b"\r\n"
    ]
    for filename, content in files:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{filename}"\r\n'
            f"Content-Type: application/pdf\r\n\r\n".encode("utf-8")
            + content
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _api_v2_multipart(
    path: str, *, token: str, payload: Mapping[str, Any], files: Sequence[tuple[str, bytes]] = ()
) -> dict[str, Any]:
    body, content_type = _multipart_encode(_guard_body(path, payload), files)
    url = f"{base_url()}{path}"
    status, response_body = _http_request(
        "POST",
        url,
        headers={
            "Authorization": _V2_API_TOKEN_HEADER.format(token=token),
            "Accept": "application/json",
            "Content-Type": content_type,
        },
        body=body,
        timeout=_timeout(),
    )
    if status >= 400:
        snippet = response_body[:300].decode("utf-8", errors="replace")
        raise DocumensoError(f"Documenso API POST {path} failed: HTTP {status} {snippet}", status=status)
    if not response_body:
        return {}
    try:
        parsed = json.loads(response_body.decode("utf-8"))
    except Exception as exc:
        raise DocumensoError(f"Documenso API POST {path} returned non-JSON output.") from exc
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def create_multi_document_envelope(
    *,
    title: str,
    documents: Sequence[tuple[str, bytes]],
    recipient_name: str,
    recipient_email: str,
    token: str | None = None,
    external_id: str = "",
    document_type: str = "",
) -> Envelope:
    if not documents:
        raise DocumensoError("No PDF documents were supplied for a Documenso v2 envelope.")
    external_id = require_external_id(external_id)
    token_value = token or api_token()
    envelope_id, signing_url = _create_and_distribute_v2(
        title=title,
        documents=documents,
        recipient_name=recipient_name,
        recipient_email=recipient_email,
        token=token_value,
        external_id=external_id,
        fallback_block=False,
    )
    return Envelope(
        document_id=envelope_id,
        title=title,
        label=title,
        signing_url=signing_url,
        recipient_email=recipient_email,
        external_id=external_id,
        document_type=document_type,
        envelope_id=envelope_id,
    )


def _create_and_distribute_v2(
    *,
    title: str,
    documents: Sequence[tuple[str, bytes]],
    recipient_name: str,
    recipient_email: str,
    token: str,
    external_id: str,
    fallback_block: bool,
    fields: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[str, str]:
    if fields is not None and len(documents) != 1:
        raise DocumensoError("Caller-placed fields need exactly one document.")
    token_value = token
    create_payload: dict[str, Any] = {
        "title": title, "type": "DOCUMENT", "meta": document_meta(), "externalId": require_external_id(external_id),
    }
    created = _api_v2_multipart("/api/v2/envelope/create", token=token_value, payload=create_payload)
    envelope_id = str(created.get("id") or "")
    if not envelope_id:
        raise DocumensoError("Documenso v2 envelope create response is missing an id.")

    item_created = _api_v2_multipart(
        "/api/v2/envelope/item/create-many",
        token=token_value,
        payload={"envelopeId": envelope_id},
        files=[(f"{item_title}.pdf", pdf_bytes) for item_title, pdf_bytes in documents],
    )
    items = [row for row in (item_created.get("data") or []) if isinstance(row, Mapping)]
    if len(items) != len(documents):
        raise DocumensoError(
            f"Documenso v2 envelope item create returned {len(items)} item(s) for {len(documents)} uploaded PDF(s)."
        )
    items_by_order = sorted(items, key=lambda row: row.get("order", 0))

    recipient_created = _api(
        "POST",
        "/api/v2/envelope/recipient/create-many",
        token=token_value,
        json_body={
            "envelopeId": envelope_id,
            "data": [{"name": recipient_name, "email": recipient_email, "role": "SIGNER"}],
        },
    )
    recipients = [row for row in (recipient_created.get("data") or []) if isinstance(row, Mapping)]
    if not recipients:
        raise DocumensoError(f"Documenso v2 envelope {envelope_id} recipient create returned no recipients.")
    recipient_id = recipients[0].get("id")

    field_payload: list[dict[str, Any]] = []
    for item_row, (item_title, pdf_bytes) in zip(items_by_order, documents):
        if fields is not None:
            placed = [(str(box["type"]), box) for box in fields]
        else:
            block = locate_signature_block(pdf_bytes)
            if not block and fallback_block:
                block = _generic_signature_block(pdf_bytes)
            placed = list((block or {}).items())
        if not placed:
            print(
                f"documenso_envelopes: no SIGNED:/DATE:/NAME: line found in item {item_title!r}; "
                "no fields placed on this item -- check before sending.",
                file=sys.stderr,
            )
            continue
        for field_type, box in placed:
            field_payload.append(
                {
                    "type": field_type,
                    "recipientId": recipient_id,
                    "envelopeItemId": item_row.get("id"),
                    "page": box["pageNumber"],
                    "positionX": box["pageX"],
                    "positionY": box["pageY"],
                    "width": box["pageWidth"],
                    "height": box["pageHeight"],
                }
            )
    if field_payload:
        _api(
            "POST",
            "/api/v2/envelope/field/create-many",
            token=token_value,
            json_body={"envelopeId": envelope_id, "data": field_payload},
        )

    distributed = _api(
        "POST",
        "/api/v2/envelope/distribute",
        token=token_value,
        json_body={
            "envelopeId": envelope_id,
            "meta": document_meta(),
        },
    )
    signing_url = ""
    for row in distributed.get("recipients") or []:
        if isinstance(row, Mapping) and row.get("id") == recipient_id:
            signing_url = str(row.get("signingUrl") or "")
            break
    if not signing_url:
        raise DocumensoError(f"Documenso v2 distribute response for envelope {envelope_id} has no signingUrl.")
    verify_envelope(envelope_id, token=token_value, external_id=external_id)
    return envelope_id, signing_url



def _template_recipient_id(template_id: int, *, token: str) -> int:
    listing = _api("GET", "/api/v1/templates", token=token)
    for row in listing.get("templates") or []:
        if row.get("id") == template_id:
            recipients = row.get("Recipient") or []
            if recipients:
                return recipients[0]["id"]
            break
    raise DocumensoError(f"Documenso template {template_id} has no recipient placeholder to override.")


def use_template_as_draft(
    template_id: int,
    *,
    recipient_name: str,
    recipient_email: str,
    external_id: str = "",
    token: str | None = None,
    title: str = "",
) -> dict[str, Any]:
    external_id = require_external_id(external_id)
    token_value = token or api_token()
    recipient_id = _template_recipient_id(template_id, token=token_value)
    body: dict[str, Any] = {
        "templateId": template_id,
        "recipients": [{"id": recipient_id, "email": recipient_email, "name": recipient_name}],
        "distributeDocument": False,
        "externalId": external_id,
    }
    if title.strip():
        body["title"] = title.strip()
    return _api("POST", "/api/v2/template/use", token=token_value, json_body=body)


def signing_links_paragraph_html(envelopes: Sequence[Envelope]) -> str:
    from onboarding.pipeline.email_button import button

    def label(envelope: Envelope) -> str:
        if re.search(r"client care letter", f"{envelope.label} {envelope.title}", re.I):
            return "Sign your client care letter"
        return f"Sign your {envelope.label}" if envelope.label else "Sign your document"

    return "<div><br></div>".join(f"<div>{button(e.signing_url, label(e))}</div>" for e in envelopes if e.signing_url)


def record_failure_telemetry(exc: BaseException, *, documents: int, stage: str) -> None:
    try:
        from telemetry_sqlite import record_runtime_event, utc_now_z

        record_runtime_event(
            {
                "timestamp": utc_now_z(),
                "event_name": "documenso_envelopes",
                "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", ""),
                "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                "command": f"{stage} envelope-failure",
                "files_read": [],
                "files_written": [],
                "metrics": {
                    "error_type": type(exc).__name__,
                    "status": int(getattr(exc, "status", 0) or 0),
                    "documents": int(documents),
                    "fallback": "print-and-sign draft",
                },
            }
        )
    except Exception:
        pass



def _state_path() -> Path:
    override = os.getenv("DOCUMENSO_ENVELOPES_STATE", "").strip()
    if override:
        return Path(override)
    return REPO_ROOT / "telemetry" / "documenso-envelopes.json"


def _load_state() -> list[dict[str, Any]]:
    try:
        rows = json.loads(_state_path().read_text(encoding="utf-8"))
    except Exception:
        return []
    return [dict(row) for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []


def load_state_strict() -> list[dict[str, Any]]:
    try:
        text = _state_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise DocumensoError(f"envelope record unreadable ({type(exc).__name__})") from exc
    try:
        rows = json.loads(text)
    except ValueError as exc:
        raise DocumensoError("envelope record is not valid JSON") from exc
    if not isinstance(rows, list):
        raise DocumensoError("envelope record is not a list")
    return [dict(row) for row in rows if isinstance(row, Mapping)]


def _save_state(rows: Sequence[Mapping[str, Any]]) -> None:
    atomic_write_json(_state_path(), list(rows))


FINAL_STATUSES = ("COMPLETED", "VOIDED")


def _update_recorded(changes: Mapping[str, Mapping[str, Any]]) -> None:
    if not changes:
        return
    with file_lock(_state_path()):
        rows = load_state_strict()
        changed = False
        for row in rows:
            for key in (str(row.get("document_id")), str(row.get("envelope_id") or "")):
                if key and key in changes:
                    change = dict(changes[key])
                    final = str(row.get("status") or "").upper() in FINAL_STATUSES
                    if final and str(change.get("status") or "").upper() not in FINAL_STATUSES:
                        change.pop("status", None)
                    row.update(change)
                    changed = True
                    break
        if changed:
            _save_state(rows)


def record_open_envelopes(envelopes: Sequence[Envelope]) -> None:
    try:
        with file_lock(_state_path()):
            _record_open_envelopes_locked(envelopes)
    except Exception:
        pass


def _record_open_envelopes_locked(envelopes: Sequence[Envelope]) -> None:
    rows = load_state_strict()
    known = {str(row.get("document_id")) for row in rows}
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for envelope in envelopes:
        if str(envelope.document_id) in known:
            continue
        rows.append(
            {
                "document_id": envelope.document_id,
                "title": envelope.title,
                "status": "PENDING",
                "created_utc": now,
                "checked_utc": "",
                "external_id": envelope.external_id,
                "document_type": envelope.document_type,
                "envelope_id": envelope.envelope_id,
            }
        )
    _save_state(rows)


def find_existing_envelope(title: str) -> dict[str, Any] | None:
    target = title.strip().lower()
    if not target:
        return None
    candidates = [row for row in _load_state() if str(row.get("title", "")).strip().lower() == target]
    if not candidates:
        return None
    candidates.sort(key=lambda row: str(row.get("created_utc", "")))
    return candidates[-1]


def find_existing_envelope_by_matter(external_id: str, document_type: str, *, strict: bool = False) -> dict[str, Any] | None:
    candidates = matter_envelope_records(external_id, document_type, strict=strict)
    return candidates[-1] if candidates else None


def matter_envelope_records(external_id: str, document_type: str, *, strict: bool = False) -> list[dict[str, Any]]:
    clean_id = str(external_id or "").strip()
    clean_type = str(document_type or "").strip().lower()
    if not clean_id or not clean_type:
        return []
    candidates = [
        row
        for row in (load_state_strict() if strict else _load_state())
        if str(row.get("external_id") or "").strip() == clean_id
        and str(row.get("document_type") or "").strip().lower() == clean_type
    ]
    candidates.sort(key=lambda row: str(row.get("created_utc", "")))
    return candidates


UNSENT_STATUSES = frozenset({"DRAFT", "PENDING"})


def matter_envelopes(external_id: str, *, token: str | None = None) -> list[dict[str, Any]]:
    clean = str(external_id or "").strip()
    if not clean:
        return []
    token_value = token or api_token()
    found: list[dict[str, Any]] = []
    page = 1
    while True:
        body = _api("GET", f"/api/v2/envelope?page={page}&perPage=100", token=token_value)
        found.extend(row for row in body.get("data") or [] if isinstance(row, Mapping) and str(row.get("externalId") or "").strip() == clean)
        if page >= int(body.get("totalPages") or 1):
            return found
        page += 1


def completed_envelopes(*, token: str | None = None) -> list[dict[str, Any]]:
    token_value = token or api_token()
    found: list[dict[str, Any]] = []
    page = 1
    while True:
        body = _api("GET", f"/api/v2/envelope?page={page}&perPage=100", token=token_value)
        for row in body.get("data") or []:
            if not isinstance(row, Mapping) or str(row.get("status") or "").upper() != "COMPLETED":
                continue
            if str(row.get("type") or "DOCUMENT").upper() == "TEMPLATE":
                continue
            prefix, _, number = str(row.get("secondaryId") or "").strip().partition("_")
            found.append(
                {
                    "envelope_id": str(row.get("id") or ""),
                    "document_id": number if prefix == "document" and number.isdigit() else "",
                    "external_id": str(row.get("externalId") or "").strip(),
                    "completed_at": str(row.get("completedAt") or row.get("updatedAt") or ""),
                }
            )
        if page >= int(body.get("totalPages") or 1):
            return found
        page += 1


def void_envelope(envelope_id: str, *, token: str | None = None) -> None:
    _api("POST", "/api/v2/envelope/delete", token=token or api_token(), json_body={"envelopeId": str(envelope_id)})
    _mark_recorded_voided(envelope_id)


def void_unsent_matter_envelopes(external_id: str, *, token: str | None = None) -> list[dict[str, str]]:
    token_value = token or api_token()
    voided: list[dict[str, str]] = []
    for envelope in matter_envelopes(external_id, token=token_value):
        status = str(envelope.get("status") or "").upper()
        if status not in UNSENT_STATUSES:
            continue
        envelope_id = str(envelope.get("id") or "")
        if not envelope_id:
            continue
        void_envelope(envelope_id, token=token_value)
        voided.append({"id": envelope_id, "title": str(envelope.get("title") or ""), "status": status})
    return voided


def _envelope_is_gone(exc: DocumensoError) -> bool:
    return exc.status == 404 or "could not be found" in str(exc).lower()


def _mark_recorded_voided(envelope_id: str) -> None:
    try:
        _update_recorded({str(envelope_id): {"status": "VOIDED"}})
    except Exception:
        pass


def void_unsigned_recorded_envelopes(external_id: str, document_type: str, *, token: str | None = None) -> list[str]:
    voided: list[str] = []
    token_value = token
    for row in matter_envelope_records(external_id, document_type, strict=True):
        if str(row.get("status") or "").upper() in ("VOIDED", "COMPLETED"):
            continue
        token_value = token_value or api_token()
        key = str(row.get("envelope_id") or "").strip() or str(row.get("document_id") or "").strip()
        if not key.startswith("envelope_"):
            raise DocumensoError(f"Envelope {key or '(no number)'} has no envelope id on record, so it cannot be cancelled.")
        try:
            status = envelope_signing_state(key, token=token_value)["status"]
        except DocumensoError as exc:
            if not _envelope_is_gone(exc):
                raise
            _mark_recorded_voided(key)
            continue
        if status == "COMPLETED":
            raise DocumensoError(f"Envelope {key} is already signed, so it is not cancelled. A person decides what happens next.")
        if status in UNSENT_STATUSES:
            void_envelope(key, token=token_value)
            voided.append(key)
    return voided


def _all_envelopes(*, token: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page = 1
    while True:
        body = _api("GET", f"/api/v2/envelope?page={page}&perPage=100", token=token)
        rows.extend(row for row in body.get("data") or [] if isinstance(row, Mapping))
        if page >= int(body.get("totalPages") or 1):
            return rows
        page += 1


def _recipient_emails(row: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(sorted(str(r.get("email") or "").strip().lower() for r in row.get("recipients") or [] if isinstance(r, Mapping)))


def stale_envelopes(rows: Sequence[Mapping[str, Any]], closed_matters: Collection[str]) -> list[tuple[str, str]]:
    groups: dict[tuple[str, str, tuple[str, ...]], list[Mapping[str, Any]]] = {}
    for row in rows:
        ext = str(row.get("externalId") or "").strip()
        if ext.isdigit():
            groups.setdefault((ext, str(row.get("title") or ""), _recipient_emails(row)), []).append(row)
    live = UNSENT_STATUSES | {"COMPLETED"}
    found: list[tuple[str, str]] = []
    for (ext, _title, _emails), members in groups.items():
        for row in members:
            if str(row.get("status") or "").upper() not in UNSENT_STATUSES or not row.get("id"):
                continue
            if any(isinstance(r, Mapping) and r.get("signedAt") for r in row.get("recipients") or []):
                continue
            created = str(row.get("createdAt") or "")
            if ext in closed_matters:
                reason = "its matter is closed, transferred or dropped out"
            elif any(str(m.get("status") or "").upper() == "COMPLETED" for m in members):
                reason = "the same document was signed in another envelope"
            elif any(str(m.get("createdAt") or "") > created and str(m.get("status") or "").upper() in live for m in members):
                reason = "a newer envelope of the same document replaced it"
            else:
                continue
            found.append((str(row["id"]), reason))
    return found


def sweep_stale_envelopes(closed_matters: Collection[str], *, token: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    token_value = token or api_token()
    rows = _all_envelopes(token=token_value)
    stale = stale_envelopes(rows, {str(m) for m in closed_matters})
    voided: list[str] = []
    failed = 0
    if not dry_run:
        for envelope_id, _reason in stale:
            try:
                void_envelope(envelope_id, token=token_value)
                voided.append(envelope_id)
            except DocumensoError:
                failed += 1
    unmatched = sum(
        1
        for row in rows
        if str(row.get("status") or "").upper() in UNSENT_STATUSES and not str(row.get("externalId") or "").strip().isdigit()
    )
    return {"stale": len(stale), "voided": voided, "failed": failed, "unmatched": unmatched}


def poll_envelopes(document_ids: Sequence[Any] = (), *, token: str | None = None) -> list[dict[str, Any]]:
    token_value = token or api_token()
    rows = _load_state()
    wanted: dict[str, dict[str, Any]] = {}
    for row in rows:
        if str(row.get("status", "")).upper() in FINAL_STATUSES:
            continue
        key = str(row.get("document_id") or row.get("envelope_id") or "")
        if key:
            wanted[key] = row
    for document_id in document_ids:
        wanted.setdefault(str(document_id), {"document_id": document_id, "title": "", "status": ""})
    results: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for key, row in wanted.items():
        path = f"/api/v2/envelope/{key}" if key.startswith("envelope_") else f"/api/v1/documents/{key}"
        document = _api("GET", path, token=token_value)
        status = str(document.get("status") or "UNKNOWN")
        results.append(
            {
                "document_id": row.get("document_id") or row.get("envelope_id"),
                "title": str(document.get("title") or row.get("title") or ""),
                "status": status,
            }
        )
        seen[key] = {"status": status, "checked_utc": now}
    try:
        _update_recorded(seen)
    except Exception:
        pass
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Documenso envelopes for the onboarding LoA/WS pack (#142 phase 2).")
    sub = parser.add_subparsers(dest="command", required=True)
    poll_parser = sub.add_parser("poll", help="List statuses of open Documenso envelopes.")
    poll_parser.add_argument(
        "--document-id",
        action="append",
        default=[],
        help="Additional document id to check (repeatable); open envelopes from the local state file are always included.",
    )
    poll_parser.add_argument("--json", action="store_true", help="Emit JSON instead of a table.")
    args = parser.parse_args(argv)
    if args.command == "poll":
        results = poll_envelopes(args.document_id)
        if args.json:
            print(json.dumps(results, indent=2))
        elif not results:
            print("No open Documenso envelopes recorded.")
        else:
            for row in results:
                print(f"{row['document_id']}\t{row['status']}\t{row['title']}")
        return 0
    parser.error("Unknown command.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
