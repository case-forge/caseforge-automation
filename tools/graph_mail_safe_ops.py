#!/usr/bin/env python3

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import firm_profile
import graph_cooldown
from env_bootstrap import load_repo_secrets
from telemetry_sqlite import record_graph_api_call
import firm_pack

try:
    from usage.output_feedback import find_output_id, record_feedback, record_output, record_output_once
except Exception:
    find_output_id = None
    record_feedback = None
    record_output = None
    record_output_once = None


GRAPH_BASE = "https://graph.microsoft.com/v1.0"
HTML_TAG_RE = re.compile(r"<[a-z][^>]*>", re.IGNORECASE)
HIDDEN_STATE_GUID = "7c9e0f50-3ef0-4c0c-a1aa-6f6fd2d6f9a3"
HIDDEN_STATE_DOMAIN_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_FIRM = firm_profile.load_profile()
DEFAULT_SIGNATURE_TEXT = f"\n\nKind regards,\n\n{_FIRM.firm_name}\n{_FIRM.legal_rep_email}"
DEFAULT_HTML_BODY_STYLE = "font-family: Arial, sans-serif; font-size: 12pt; color: #000000;"
DEFAULT_SIGNATURE_HTML = (
    "<br><br>Kind regards,<br><br>"
    f"<strong>{html.escape(_FIRM.firm_name)}</strong><br>"
    f'<a href="mailto:{html.escape(_FIRM.legal_rep_email)}">{html.escape(_FIRM.legal_rep_email)}</a>'
)

AI_DRAFTED = "AI DRAFTED"
LEAVING_SOON = "LEAVING SOON"
AUTO_SENT = "AUTO-SENT"
SEND_STOPPED = "SEND STOPPED"
DRAFT_CATEGORIES: Tuple[str, ...] = (AI_DRAFTED,)
APPROVED_MAIL_CATEGORIES: Tuple[str, ...] = (AI_DRAFTED, LEAVING_SOON, AUTO_SENT, SEND_STOPPED)
APPROVED_MAIL_CATEGORY_MAP = {category.lower(): category for category in APPROVED_MAIL_CATEGORIES}
APPROVED_MAIL_CATEGORY_SET = set(APPROVED_MAIL_CATEGORIES)
GUID_RE = re.compile(r"(?i)^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
OPAQUE_ID_RE = re.compile(r"(?i)^AAMk[A-Za-z0-9%+=_-]{12,}$|^[A-Za-z0-9%+=_-]{48,}$")
EMAIL_RE = re.compile(r"(?i)^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
CASE_REF_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z]?\d{4,}\b")
PARTY_LINE_RE = re.compile(r"([A-Z][A-Z .'/\-]{2,})\s+-V-\s+([A-Z][A-Z .'/\-]{2,})")
MAIL_ENV_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("GRAPH_TENANT_ID",),
    ("GRAPH_MAILBOX_UPN",),
    ("GRAPH_MAIL_CLIENT_ID", "GRAPH_CLIENT_ID"),
    ("GRAPH_MAIL_CLIENT_SECRET", "GRAPH_CLIENT_SECRET"),
)


class GraphError(RuntimeError):
    def __init__(self, message: str, status: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


RETIRED_GRAPH_WRITE_SURFACE_RE = re.compile(
    r"/(?:users/[^/]+|me)/(?:todo|onenote|events|calendar|calendars|calendargroups)(?:/|$)",
    re.IGNORECASE,
)


def hidden_state_property_id(domain: str) -> str:
    clean = HIDDEN_STATE_DOMAIN_RE.sub("-", str(domain or "").strip())
    clean = clean.strip("-.")
    if not clean:
        raise ValueError("Hidden-state domain must not be empty.")
    return f"String {{{HIDDEN_STATE_GUID}}} Name CaseForge.Hidden.{clean}"


def _parse_hidden_state_value(raw: str) -> Dict[str, Any]:
    value = str(raw or "").strip()
    if not value:
        return {}
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError("Hidden state payload must decode to a JSON object.")
    return parsed


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _env_group_present(group: Sequence[str]) -> bool:
    return any(os.getenv(key, "").strip() for key in group)


def bootstrap_runtime_env() -> List[str]:

    if all(_env_group_present(group) for group in MAIL_ENV_GROUPS):
        return []
    return load_repo_secrets(repo_root=_repo_root(), required_keys=())


def _signature_html_path() -> Path:
    return firm_pack.path("templates", "Email Templates", "CaseForge-Standard-Signature.html")


def _signature_image_url_path() -> Path:
    return _repo_root() / "context" / "brand" / "CaseForge-signature-url.txt"


def signature_image_url() -> str:
    url = os.getenv("CASEFORGE_SIGNATURE_IMAGE_URL", "").strip()
    if not url:
        try:
            url = _signature_image_url_path().read_text(encoding="utf-8").strip()
        except OSError:
            url = ""
    return url if url.startswith("https://") else ""


def _load_signature_image_tag() -> str:
    url = signature_image_url()
    if not url:
        return ""
    return (
        '<img height="120" width="623" alt="{0}" '
        'src="{1}" '
        'style="width:623px; height:120px; margin-top:0px; margin-bottom:0px">'.format(
            html.escape(_FIRM.firm_name), html.escape(url, quote=True)
        )
    )


def _load_signature_html() -> str:
    path = _signature_html_path()
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        raw = ""
    html_text = raw or DEFAULT_SIGNATURE_HTML
    image_tag = _load_signature_image_tag()
    if "{{SIGNATURE_IMAGE}}" in html_text:
        html_text = html_text.replace("{{SIGNATURE_IMAGE}}", image_tag)
    if "{{SIGNATURE_IMAGE_URL}}" in html_text:
        html_text = html_text.replace("{{SIGNATURE_IMAGE_URL}}", html.escape(signature_image_url(), quote=True))
    elif image_tag and "<img" not in html_text.lower():
        html_text += image_tag
    return html_text


def _monitor_root() -> Path:
    raw = os.getenv("CASEFORGE_TELEMETRY_ROOT", "").strip()
    if raw:
        return Path(raw)
    raw = os.getenv("CASEFORGE_MONITOR_ROOT", "").strip()
    if raw:
        return Path(raw)
    return _repo_root() / "telemetry"


def _acquire_lock(lock_path: Path, timeout_seconds: float = 8.0):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+b")
    if os.name == "nt":
        import msvcrt
        start = time.time()
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return fh
            except OSError:
                if (time.time() - start) >= timeout_seconds:
                    fh.close()
                    raise
                time.sleep(0.05)
    else:
        import fcntl
        start = time.time()
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fh
            except BlockingIOError:
                if (time.time() - start) >= timeout_seconds:
                    fh.close()
                    raise
                time.sleep(0.05)


def _release_lock(fh) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def _append_jsonl_locked(path: Path, row: Dict[str, Any], *, durable: bool = True) -> None:
    encoded = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_fh = _acquire_lock(lock_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "ab") as f:
            f.write(encoded)
            f.flush()
            if durable:
                os.fsync(f.fileno())
    finally:
        _release_lock(lock_fh)


def _read_jsonl_tail(
    path: Path, *, limit: Optional[int] = None, since: str = ""
) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        file_size = path.stat().st_size
    except OSError:
        return []
    if file_size == 0:
        return []

    results: List[Dict[str, Any]] = []
    block_size = 8192
    position = file_size
    carry = b""
    with path.open("rb") as fh:
        while position > 0:
            read_size = min(block_size, position)
            position -= read_size
            fh.seek(position)
            chunk = fh.read(read_size) + carry
            parts = chunk.split(b"\n")
            if position > 0:
                carry = parts[0]
                complete = parts[1:]
            else:
                carry = b""
                complete = parts
            for raw in reversed(complete):
                text = raw.strip()
                if not text:
                    continue
                try:
                    record = json.loads(text)
                except json.JSONDecodeError:
                    continue
                ts = str(record.get("ts") or "")
                if since and ts and ts < since:
                    return results
                results.append(record)
                if limit is not None and len(results) >= limit:
                    return results
            block_size *= 2
    return results


def _response_header(headers: Any, key: str) -> str:
    if headers is None:
        return ""
    try:
        value = headers.get(key, "")
    except Exception:
        value = ""
    return str(value or "").strip()


def _audit_enabled() -> bool:
    return os.getenv("CASEFORGE_GRAPH_AUDIT_DISABLE", "").strip().lower() not in {"1", "true", "yes"}


def _audit_strict() -> bool:
    raw = os.getenv("CASEFORGE_GRAPH_AUDIT_STRICT", "1").strip().lower()
    return raw not in {"0", "false", "no"}


def _hash_ref(value: str, prefix: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return f"{prefix}-{hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]}"


def _sanitise_query_value(key: str, value: str) -> str:
    key_lower = str(key or "").strip().lower()
    raw = str(value or "").strip()
    if not raw:
        return ""
    if key_lower in {"$top", "$count"} and raw.isdigit():
        return raw
    if key_lower in {"$select", "$orderby"}:
        return raw
    if key_lower == "$expand":
        return "<expand>"
    if key_lower == "$filter":
        return "<filter>"
    if key_lower == "$search":
        return "<search>"
    return "<redacted>"


def _sanitise_graph_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.netloc or "").lower()
    path = parsed.path or ""

    if host == "login.microsoftonline.com":
        parts = [segment for segment in path.split("/") if segment]
        if len(parts) >= 3 and parts[1].lower() == "oauth2":
            path = "/<tenant>/" + "/".join(parts[1:])
        else:
            path = "/<tenant>/oauth2/v2.0/token"
    elif host == "graph.microsoft.com":
        parts = [segment for segment in path.split("/") if segment]
        cleaned: List[str] = []
        index = 0
        while index < len(parts):
            segment = parts[index]
            lower_segment = segment.lower()
            if lower_segment == "users" and (index + 1) < len(parts):
                cleaned.extend([segment, "<mailbox>"])
                index += 2
                continue
            if lower_segment == "messages":
                cleaned.append(segment)
                if (index + 1) < len(parts):
                    cleaned.append("<message-id>")
                    index += 2
                    continue
            if lower_segment.startswith("messages('") and lower_segment.endswith("')"):
                cleaned.append("messages('<message-id>')")
                index += 1
                continue
            if lower_segment == "attachments":
                cleaned.append(segment)
                if (index + 1) < len(parts):
                    cleaned.append("<attachment-id>")
                    index += 2
                    continue
            if EMAIL_RE.match(segment):
                cleaned.append("<email>")
            elif GUID_RE.match(segment):
                cleaned.append("<guid>")
            elif OPAQUE_ID_RE.match(segment):
                cleaned.append("<opaque-id>")
            else:
                cleaned.append(segment)
            index += 1
        path = "/" + "/".join(cleaned)

    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    sanitised_query = urllib.parse.urlencode(
        [(key, _sanitise_query_value(key, value)) for key, value in query_pairs],
        doseq=True,
    )
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, sanitised_query, ""))


def _sanitise_graph_event(event: Dict[str, Any]) -> Dict[str, Any]:
    cleaned = dict(event)
    cleaned["url"] = _sanitise_graph_url(str(cleaned.get("url", "") or ""))

    mailbox_upn = str(cleaned.pop("mailbox_upn", "") or "")
    client_id = str(cleaned.pop("client_id", "") or "")
    request_id = str(cleaned.pop("request_id", "") or "")
    client_request_id = str(cleaned.pop("client_request_id", "") or "")

    if mailbox_upn:
        cleaned["mailbox_ref"] = _hash_ref(mailbox_upn, "mailbox")
        cleaned["mailbox"] = mailbox_upn
    if client_id:
        cleaned["client_ref"] = _hash_ref(client_id, "client")
        cleaned["app_client_id"] = client_id
    if request_id:
        cleaned["request_ref"] = _hash_ref(request_id, "request")
        cleaned["request_id"] = request_id
    if client_request_id:
        cleaned["client_request_ref"] = _hash_ref(client_request_id, "request")
        cleaned["client_request_id"] = client_request_id

    return cleaned


def _target_ref_from_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    parts = [segment for segment in (parsed.path or "").split("/") if segment]
    for index, segment in enumerate(parts):
        lower_segment = segment.lower()
        if lower_segment == "messages" and (index + 1) < len(parts):
            return _hash_ref(parts[index + 1], "message")
        if lower_segment.startswith("messages('") and lower_segment.endswith("')"):
            return _hash_ref(segment, "message")
        if lower_segment == "attachments" and (index + 1) < len(parts):
            return _hash_ref(parts[index + 1], "attachment")
        if lower_segment == "mastercategories" and (index + 1) < len(parts):
            return _hash_ref(urllib.parse.unquote(parts[index + 1]), "category")
    return ""


def _target_id_from_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parts = [segment for segment in (urllib.parse.urlsplit(raw).path or "").split("/") if segment]
    for index, segment in enumerate(parts):
        lower_segment = segment.lower()
        if lower_segment in ("messages", "attachments", "mastercategories") and (index + 1) < len(parts):
            return urllib.parse.unquote(parts[index + 1])
        if lower_segment.startswith("messages('") and lower_segment.endswith("')"):
            return segment[len("messages('"):-2]
    return ""


def _recipient_count(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def _summarise_json_body(json_body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(json_body, dict):
        return {}
    summary: Dict[str, Any] = {}
    subject = str(json_body.get("subject") or "").strip()
    if subject:
        summary["subject_ref"] = _hash_ref(subject, "subject")
    for key, label in (
        ("toRecipients", "to_count"),
        ("ccRecipients", "cc_count"),
        ("bccRecipients", "bcc_count"),
    ):
        if key in json_body:
            summary[label] = _recipient_count(json_body.get(key))
    if "attachments" in json_body:
        summary["attachment_count"] = _recipient_count(json_body.get("attachments"))
    if "isDraft" in json_body:
        summary["is_draft"] = bool(json_body.get("isDraft"))
    if json_body.get("subject"):
        summary["subject"] = str(json_body.get("subject"))[:200]
    if json_body.get("destinationId"):
        summary["destination_id"] = str(json_body.get("destinationId"))[:200]
    to_list = json_body.get("toRecipients")
    if isinstance(to_list, list):
        summary["to"] = [str(((r or {}).get("emailAddress") or {}).get("address") or "")[:120] for r in to_list[:10] if isinstance(r, dict)]
    categories = json_body.get("categories")
    if isinstance(categories, list):
        summary["categories"] = [str(item)[:80] for item in categories if str(item).strip()]
    if "singleValueExtendedProperties" in json_body:
        summary["extended_property_count"] = _recipient_count(json_body.get("singleValueExtendedProperties"))
    return summary


def _request_audit_extra(url: str, json_body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    extra: Dict[str, Any] = {}
    target_ref = _target_ref_from_url(url)
    if target_ref:
        extra["target_ref"] = target_ref
        extra["target_id"] = _target_id_from_url(url)
    body_summary = _summarise_json_body(json_body)
    if body_summary:
        extra["body_summary"] = body_summary
    return extra


def _classify_url_error(exc: urllib.error.URLError) -> Dict[str, Any]:
    message = str(exc)[:600]
    lowered = message.lower()
    sandbox_blocked = "winerror 10013" in lowered or "forbidden by its access permissions" in lowered
    return {
        "error_message": message,
        "failure_class": "sandbox_network_blocked" if sandbox_blocked else "network_error",
        "retryable": not sandbox_blocked,
    }


def _audit_jsonl_enabled() -> bool:
    return os.getenv("CASEFORGE_GRAPH_AUDIT_JSONL_DISABLE", "").strip().lower() not in {"1", "true", "yes"}


def _audit_graph_call(event: Dict[str, Any]) -> None:
    if not _audit_enabled():
        return
    try:
        monitor = _monitor_root()
        now = dt.datetime.now(dt.timezone.utc)
        event.setdefault("timestamp", now.isoformat().replace("+00:00", "Z"))
        event.setdefault("event_id", uuid.uuid4().hex)
        event.setdefault("pid", os.getpid())
        event.setdefault("runtime_label", os.getenv("CASEFORGE_RUNTIME_LABEL", "unspecified-runtime"))
        event.setdefault("model_label", os.getenv("CASEFORGE_MODEL_LABEL", os.getenv("MODEL_NAME", "unspecified-model")))
        event = _sanitise_graph_event(event)

        if _audit_jsonl_enabled():
            day = now.strftime("%Y-%m-%d")
            jsonl_daily_path = monitor / "graph-api-calls" / f"{day}.jsonl"
            _append_jsonl_locked(jsonl_daily_path, event)

        try:
            record_graph_api_call(event)
        except Exception:
            if _audit_strict():
                raise
    except Exception:
        if _audit_strict():
            raise
        return


def _audit_graph_call_best_effort(event: Dict[str, Any]) -> None:
    try:
        _audit_graph_call(event)
    except Exception:
        pass


def _normalise_written_mail_categories(values: Sequence[Any]) -> Tuple[List[str], bool]:
    out: List[str] = []
    changed = False
    for value in values or []:
        raw = str(value or "").strip()
        if not raw:
            changed = True
            continue
        canonical = APPROVED_MAIL_CATEGORY_MAP.get(raw.lower())
        if not canonical:
            changed = True
            continue
        if canonical not in out:
            out.append(canonical)
        else:
            changed = True
        if canonical != raw:
            changed = True
    return out, changed


def _filter_mail_categories_from_payload(
    url: str,
    json_body: Optional[Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    if not isinstance(json_body, dict):
        return json_body, False
    lower_url = str(url or "").lower()
    is_mail_message_write = (
        "/messages" in lower_url
        or "/mailfolders" in lower_url
        or lower_url.endswith("/sendmail")
        or "/sendmail" in lower_url
    )
    if not is_mail_message_write:
        return json_body, False
    cloned = json.loads(json.dumps(json_body))
    filtered = False
    if isinstance(cloned, dict) and "categories" in cloned:
        categories, changed = _normalise_written_mail_categories(cloned.get("categories") or [])
        if categories:
            cloned["categories"] = categories
        else:
            cloned.pop("categories", None)
        filtered = filtered or changed
    message = cloned.get("message") if isinstance(cloned, dict) else None
    if isinstance(message, dict) and "categories" in message:
        categories, changed = _normalise_written_mail_categories(message.get("categories") or [])
        if categories:
            message["categories"] = categories
        else:
            message.pop("categories", None)
        filtered = filtered or changed
    return cloned, filtered


def _request_json(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    form: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    raw_body: Optional[bytes] = None,
    timeout_seconds: int = 60,
    max_retries: int = 5,
    retry_base_seconds: float = 0.8,
    audit_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    method_upper = method.upper()
    lower_url = url.lower()
    if method_upper != "GET" and "/outlook/mastercategories" in lower_url:
        raise GraphError("Mailbox master categories are human-managed; Graph writes are disabled for this route.")
    if method_upper != "GET" and RETIRED_GRAPH_WRITE_SURFACE_RE.search(urllib.parse.urlsplit(url).path):
        raise GraphError(
            "Microsoft To Do, Outlook calendar and OneNote are retired; Graph writes are disabled for this route."
        )
    json_body, categories_stripped = _filter_mail_categories_from_payload(url, json_body)
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)

    data: Optional[bytes] = None
    if raw_body is not None:
        data = raw_body
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        req_headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    last_error: Optional[Exception] = None
    request_audit_extra = _request_audit_extra(url, json_body)
    if categories_stripped:
        request_audit_extra["mail_categories_stripped"] = True
    for attempt in range(max_retries + 1):
        graph_cooldown.wait_for_cooldown()
        start = time.perf_counter()
        req = urllib.request.Request(url=url, method=method_upper, data=data, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                status = int(getattr(resp, "status", 200) or 200)
                request_id = _response_header(resp.headers, "request-id")
                client_request_id = _response_header(resp.headers, "client-request-id")
                duration_ms = int((time.perf_counter() - start) * 1000)
                if not raw.strip():
                    _audit_graph_call(
                        {
                            "type": "graph-http-call",
                            "method": method.upper(),
                            "url": url,
                            "status": status,
                            "success": True,
                            "duration_ms": duration_ms,
                            "attempt": attempt + 1,
                            "retries": attempt,
                            "request_id": request_id,
                            "client_request_id": client_request_id,
                            **(audit_context or {}),
                            **request_audit_extra,
                        }
                    )
                    return {}
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError as exc:
                    _audit_graph_call(
                        {
                            "type": "graph-http-call",
                            "method": method.upper(),
                            "url": url,
                            "status": status,
                            "success": False,
                            "duration_ms": duration_ms,
                            "attempt": attempt + 1,
                            "retries": attempt,
                            "request_id": request_id,
                            "client_request_id": client_request_id,
                            "error_type": "JSONDecodeError",
                            "error_message": str(exc),
                            **(audit_context or {}),
                            **request_audit_extra,
                        }
                    )
                    raise GraphError(f"Invalid JSON response for {method} {url}: {exc}") from exc
                _audit_graph_call(
                    {
                        "type": "graph-http-call",
                        "method": method.upper(),
                        "url": url,
                        "status": status,
                        "success": True,
                        "duration_ms": duration_ms,
                        "attempt": attempt + 1,
                        "retries": attempt,
                        "request_id": request_id,
                        "client_request_id": client_request_id,
                        **(audit_context or {}),
                        **request_audit_extra,
                    }
                )
                if isinstance(payload, dict):
                    return payload
                return {"value": payload}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            status = int(exc.code or 0)
            duration_ms = int((time.perf_counter() - start) * 1000)
            request_id = _response_header(exc.headers, "request-id")
            client_request_id = _response_header(exc.headers, "client-request-id")
            if graph_cooldown.should_retry(status, method, idempotent_5xx=True) and attempt < max_retries:
                delay = graph_cooldown.retry_delay(exc.headers, status, attempt, retry_base_seconds)
                _audit_graph_call_best_effort(
                    {
                        "type": "graph-http-call",
                        "method": method.upper(),
                        "url": url,
                        "status": status,
                        "success": False,
                        "duration_ms": duration_ms,
                        "attempt": attempt + 1,
                        "retries": attempt,
                        "request_id": request_id,
                        "client_request_id": client_request_id,
                        "retry_scheduled": True,
                        "retry_delay_seconds": delay,
                        "error_type": "HTTPError",
                        "error_message": (body or str(exc))[:600],
                        **(audit_context or {}),
                        **request_audit_extra,
                    }
                )
                time.sleep(delay)
                continue
            _audit_graph_call(
                {
                    "type": "graph-http-call",
                    "method": method.upper(),
                    "url": url,
                    "status": status,
                    "success": False,
                    "duration_ms": duration_ms,
                    "attempt": attempt + 1,
                    "retries": attempt,
                    "request_id": request_id,
                    "client_request_id": client_request_id,
                    "retry_scheduled": False,
                    "error_type": "HTTPError",
                    "error_message": (body or str(exc))[:600],
                    **(audit_context or {}),
                    **request_audit_extra,
                }
            )
            raise GraphError(f"HTTP {status} for {method} {url}", status=status, body=body) from exc
        except urllib.error.URLError as exc:
            last_error = exc
            duration_ms = int((time.perf_counter() - start) * 1000)
            error_info = _classify_url_error(exc)
            if error_info["retryable"] and attempt < max_retries:
                delay = retry_base_seconds * (2**attempt)
                _audit_graph_call_best_effort(
                    {
                        "type": "graph-http-call",
                        "method": method.upper(),
                        "url": url,
                        "status": 0,
                        "success": False,
                        "duration_ms": duration_ms,
                        "attempt": attempt + 1,
                        "retries": attempt,
                        "retry_scheduled": True,
                        "retry_delay_seconds": delay,
                        "error_type": "URLError",
                        "error_message": error_info["error_message"],
                        "failure_class": error_info["failure_class"],
                        **(audit_context or {}),
                        **request_audit_extra,
                    }
                )
                time.sleep(delay)
                continue
            _audit_graph_call(
                {
                    "type": "graph-http-call",
                    "method": method.upper(),
                    "url": url,
                    "status": 0,
                    "success": False,
                    "duration_ms": duration_ms,
                    "attempt": attempt + 1,
                    "retries": attempt,
                    "retry_scheduled": False,
                    "error_type": "URLError",
                    "error_message": error_info["error_message"],
                    "failure_class": error_info["failure_class"],
                    **(audit_context or {}),
                    **request_audit_extra,
                }
            )
            if error_info["failure_class"] == "sandbox_network_blocked":
                raise GraphError(
                    f"Network blocked for {method} {url}: {exc}. This usually means sandboxed Graph access and the run should be re-run elevated/outside the sandbox."
                ) from exc
            raise GraphError(f"Network error for {method} {url}: {exc}") from exc

    raise GraphError(f"Request failed for {method} {url}: {last_error}")


def _must(value: str, label: str) -> str:
    if value and value.strip():
        return value.strip()
    raise SystemExit(f"Missing required value: {label}")


def _has_signature(body: str) -> bool:
    lowered = (body or "").lower()
    real_markers = (
        'id="signature"',
        "email disclaimer",
        "this firm is authorised",
        "cid:",
    )
    return any(marker in lowered for marker in real_markers)


_SIGNOFF_SEP = r"(?:\s|<br\s*/?>|</?(?:p|div|span|b|strong)\b[^>]*>)*"
_TYPED_BLOCK_LINE = (
    rf"(?:{re.escape(_FIRM.office_street.lower())}|{re.escape(_FIRM.office_town.lower())}|"
    rf"{re.escape(_FIRM.office_postcode.lower())}|tel:[^<\n]*|mob:[^<\n]*|email:[^<\n]*|"
    rf"www\.{re.escape(_FIRM.mail_domains[0])}|<a\b[^>]*>[^<]*</a>)"
)
_TYPED_FIRM_BLOCK_RE = re.compile(
    rf"(kind regards|yours faithfully|yours sincerely|best wishes|regards)(,?){_SIGNOFF_SEP}"
    rf"{re.escape(_FIRM.firm_name.lower())}(?:{_SIGNOFF_SEP}{_TYPED_BLOCK_LINE})*{_SIGNOFF_SEP}$",
    re.IGNORECASE,
)


def _strip_typed_firm_block(html_body: str) -> str:
    return _TYPED_FIRM_BLOCK_RE.sub(lambda m: m.group(1) + m.group(2), html_body or "", count=1)


def _apply_default_html_style(html_body: str) -> str:
    body = html_body or ""
    if not body.strip():
        return f'<div style="{DEFAULT_HTML_BODY_STYLE}"></div>'
    if re.search(r"<body\b[^>]*>", body, re.IGNORECASE):
        body = re.sub(
            r"(<body\b[^>]*>)",
            rf'\1<div style="{DEFAULT_HTML_BODY_STYLE}">',
            body,
            count=1,
            flags=re.IGNORECASE,
        )
        if re.search(r"</body>", body, re.IGNORECASE):
            body = re.sub(r"</body>", "</div></body>", body, count=1, flags=re.IGNORECASE)
        else:
            body += "</div>"
        return body
    return f'<div style="{DEFAULT_HTML_BODY_STYLE}">{body}</div>'


def _prepare_draft_body(body: str, content_type: str) -> str:
    raw = body or ""
    if str(content_type).strip().upper() == "HTML":
        html_body = raw if HTML_TAG_RE.search(raw) else html.escape(raw).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>\n")
        html_body = _apply_default_html_style(html_body)
        if _has_signature(html_body):
            return html_body
        return _strip_typed_firm_block(html_body) + _load_signature_html()
    if _has_signature(raw):
        return raw
    return raw + DEFAULT_SIGNATURE_TEXT


class UnsupportedMailCategoryError(ValueError):
    pass


def _validated_mail_categories(values: Sequence[str]) -> List[str]:
    categories: List[str] = []
    rejected: List[str] = []
    for value in values or []:
        raw = str(value or "").strip()
        if not raw:
            continue
        canonical = APPROVED_MAIL_CATEGORY_MAP.get(raw.lower())
        if not canonical:
            rejected.append(raw)
            continue
        if canonical not in categories:
            categories.append(canonical)
    if rejected:
        raise UnsupportedMailCategoryError(
            "Unsupported Outlook category "
            f"{', '.join(rejected)!r}. Allowed: {', '.join(APPROVED_MAIL_CATEGORIES)}"
        )
    return categories


def mark_send_stopped(client: "GraphClient", draft_id: str) -> None:
    client.graph("PATCH", client.mailbox_path(f"/messages/{draft_id}"), json_body={"categories": [AI_DRAFTED, SEND_STOPPED]})


def mark_leaving_soon(client: "GraphClient", draft_id: str) -> None:
    client.graph("PATCH", client.mailbox_path(f"/messages/{draft_id}"), json_body={"categories": [AI_DRAFTED, LEAVING_SOON]})


def draft_categories() -> List[str]:
    return list(DRAFT_CATEGORIES)


@dataclass
class GraphClient:
    tenant_id: str
    client_id: str
    client_secret: str
    mailbox_upn: str
    max_retries: int
    retry_base_seconds: float

    _token: Optional[str] = None
    _token_expires: float = 0.0

    def token(self) -> str:
        if self._token and (not self._token_expires or time.monotonic() < self._token_expires):
            return self._token
        token_url = f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token"
        payload = _request_json(
            "POST",
            token_url,
            form={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials",
                "scope": "https://graph.microsoft.com/.default",
            },
            max_retries=self.max_retries,
            retry_base_seconds=self.retry_base_seconds,
            audit_context={
                "channel": "token",
                "mailbox_upn": self.mailbox_upn,
                "client_id": self.client_id,
            },
        )
        token = str(payload.get("access_token", "")).strip()
        if not token:
            raise GraphError("Token response did not include access_token.")
        self._token = token
        try:
            lifetime = int(payload.get("expires_in") or 3600)
        except (TypeError, ValueError):
            lifetime = 3600
        self._token_expires = time.monotonic() + max(60, lifetime - 300)
        return token

    def graph(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, str]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        if path.startswith("http://") or path.startswith("https://"):
            url = path
        else:
            url = f"{GRAPH_BASE}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        headers = {"Authorization": f"Bearer {self.token()}"}
        if extra_headers:
            headers.update(extra_headers)
        reply = _request_json(
            method,
            url,
            headers=headers,
            json_body=json_body,
            max_retries=self.max_retries,
            retry_base_seconds=self.retry_base_seconds,
            audit_context={
                "channel": "graph",
                "mailbox_upn": self.mailbox_upn,
                "client_id": self.client_id,
            },
        )
        if method.upper() == "GET":
            try:
                import malware_scan

                malware_scan.screen_graph_payload(reply)
            except Exception:
                pass
        return reply

    def mailbox_path(self, suffix: str) -> str:
        return f"/users/{urllib.parse.quote(self.mailbox_upn, safe='@')}{suffix}"


def get_message_hidden_state(client: GraphClient, message_id: str, domain: str) -> Dict[str, Any]:
    property_id = hidden_state_property_id(domain)
    payload = client.graph(
        "GET",
        client.mailbox_path(f"/messages/{urllib.parse.quote(message_id, safe='')}"),
        params={
            "$select": "id",
            "$expand": f"singleValueExtendedProperties($filter=id eq '{property_id}')",
        },
    )
    rows = payload.get("singleValueExtendedProperties", []) or []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("id", "")).strip() != property_id:
            continue
        raw = str(row.get("value", "") or "")
        try:
            return _parse_hidden_state_value(raw)
        except Exception as exc:
            raise GraphError(
                f"Hidden state for domain '{domain}' on message {message_id} is not valid JSON: {exc}"
            ) from exc
    return {}


def set_message_hidden_state(
    client: GraphClient,
    message_id: str,
    domain: str,
    state: Dict[str, Any],
) -> Dict[str, Any]:
    if not isinstance(state, dict):
        raise ValueError("Hidden state must be a JSON object.")
    property_id = hidden_state_property_id(domain)
    payload = {
        "singleValueExtendedProperties": [
            {
                "id": property_id,
                "value": json.dumps(state, ensure_ascii=False, separators=(",", ":")),
            }
        ]
    }
    client.graph(
        "PATCH",
        client.mailbox_path(f"/messages('{message_id}')"),
        json_body=payload,
    )
    return state


def _require_write(allow_write: bool, action: str) -> None:
    if not allow_write:
        raise SystemExit(f"Write operation blocked: {action}. Re-run with --allow-write.")


def parse_args() -> argparse.Namespace:
    bootstrap_runtime_env()
    parser = argparse.ArgumentParser(description="Safe Graph mailbox helper (read-only by default)")
    parser.add_argument("--tenant-id", default=os.getenv("GRAPH_TENANT_ID", ""), help="Entra tenant ID")
    parser.add_argument(
        "--client-id",
        default=os.getenv("GRAPH_MAIL_CLIENT_ID", os.getenv("GRAPH_CLIENT_ID", "")),
        help="Graph app client ID",
    )
    parser.add_argument(
        "--client-secret",
        default=os.getenv("GRAPH_MAIL_CLIENT_SECRET", os.getenv("GRAPH_CLIENT_SECRET", "")),
        help="Graph app client secret",
    )
    parser.add_argument("--mailbox-upn", default=os.getenv("GRAPH_MAILBOX_UPN", ""), help="Mailbox UPN")
    parser.add_argument("--allow-write", action="store_true", help="Allow mailbox write operations")
    parser.add_argument("--max-retries", type=int, default=5, help="Retry attempts for transient failures")
    parser.add_argument(
        "--retry-base-seconds",
        type=float,
        default=0.8,
        help="Base backoff delay in seconds (exponential)",
    )

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List messages from a folder")
    p_list.add_argument("--folder", default="Inbox")
    p_list.add_argument("--top", type=int, default=10)
    p_list.add_argument("--filter", default="")
    p_list.add_argument("--body-type", choices=("text", "html"), default="text")

    _search_note = "Search messages read-only using Microsoft Graph $search. Rows carry bodyPreview only (Graph caps it at 255 characters); use --full N or get for the body"
    p_search = sub.add_parser("search", help=_search_note, description=_search_note)
    p_search.add_argument("--query", required=True, action="append", help="Graph message search query, for example: Doe. Repeat for several terms; the hits are merged and deduplicated by message id")
    p_search.add_argument("--folder", default="", help="Optional folder scope, e.g. Inbox or sentitems")
    p_search.add_argument("--folders", default="", help="Several folders, comma separated, e.g. inbox,sentitems; each query runs in each")
    p_search.add_argument("--since", default="", help="Keep messages received on or after this date (YYYY-MM-DD)")
    p_search.add_argument("--until", default="", help="Keep messages received on or before this date (YYYY-MM-DD)")
    p_search.add_argument("--compact", action="store_true", help="One line per message: date, from, to, subject, id, hasAttachments")
    p_search.add_argument("--top", type=int, default=25)
    p_search.add_argument(
        "--full",
        type=int,
        default=0,
        metavar="N",
        help="Also fetch the full body of the first N matches (0 to 5) into each row's body key",
    )
    p_search.add_argument("--body-type", choices=("text", "html"), default="text", help="Body format for --full")

    p_get = sub.add_parser("get", help="Get one message by ID")
    p_get.add_argument("--message-id", required=True)
    p_get.add_argument("--body-type", choices=("text", "html"), default="text")
    p_get.add_argument(
        "--include-inline-attachments",
        action="store_true",
        help="Include CID-backed inline file attachments with contentBytes",
    )

    sub.add_parser("master-categories", help="List mailbox master categories")
    p_hidden_get = sub.add_parser("hidden-state-get", help="Read hidden JSON state for one message/domain")
    p_hidden_get.add_argument("--message-id", required=True)
    p_hidden_get.add_argument("--domain", required=True)

    p_hidden_set = sub.add_parser("hidden-state-set", help="Write hidden JSON state for one message/domain")
    p_hidden_set.add_argument("--message-id", required=True)
    p_hidden_set.add_argument("--domain", required=True)
    p_hidden_set.add_argument("--json", required=True, help="JSON object payload")

    p_rlist = sub.add_parser(
        "recoverable-list",
        help="List deleted messages that can still be restored (read only). 'delete' lands in the hidden recoverable-items folder, not deleted-items",
    )
    p_rlist.add_argument("--folder", default="recoverableitemsdeletions", help="recoverableitemsdeletions (default) or deleteditems")
    p_rlist.add_argument("--subject", default="", help="Subject contains this")
    p_rlist.add_argument("--top", type=int, default=25)

    p_restore = sub.add_parser("restore", help="Move a deleted message back (write); id from recoverable-list")
    p_restore.add_argument("--message-id", required=True)
    p_restore.add_argument("--to", default="", help="Destination folder; default drafts for a draft, else inbox")

    p_delete = sub.add_parser("delete", help="Delete one message (write)")
    p_delete.add_argument("--message-id", required=True)

    p_draft = sub.add_parser("draft", help="Create a draft email (write)")
    p_draft.add_argument("--to", action="append", required=True, help="Recipient email (repeatable)")
    p_draft.add_argument("--cc", action="append", default=[], help="CC email (repeatable)")
    p_draft.add_argument("--bcc", action="append", default=[], help="BCC email (repeatable)")
    p_draft.add_argument("--subject", required=True)
    p_draft.add_argument("--body", required=True)
    p_draft.add_argument("--content-type", choices=("Text", "HTML"), default="HTML")
    p_draft.add_argument("--attach", action="append", default=[], help="File attachment path (repeatable)")
    p_draft.add_argument("--client-name", default="", help="Client name for output-feedback logging")
    p_draft.add_argument("--matter-ref", default="", help="Matter reference for output-feedback logging")
    p_draft.add_argument("--template-used", default="graph_mail_safe_ops draft", help="Template/source label for output-feedback logging")
    p_draft.add_argument("--prompt-summary", default="mail draft creation", help="Prompt summary for output-feedback logging")
    p_draft.add_argument("--artefact-type", default="email", help="Artefact type for output-feedback logging")

    p_sync_sent = sub.add_parser("sync-sent-output-feedback", help="Sync recent Sent Items messages into output-feedback")
    p_sync_sent.add_argument("--top", type=int, default=100)
    p_sync_sent.add_argument("--days", type=int, default=14, help="Only inspect sent items from the last N days")
    p_sync_sent.add_argument("--filter", default="", help="Optional extra OData filter expression")
    p_sync_sent.add_argument("--dry-run", action="store_true")

    p_dcl = sub.add_parser("sync-draft-change-log", help="Log what was changed in drafts now scheduled or sent (label counts only)")
    p_dcl.add_argument("--days", type=int, default=14, help="Only drafts snapshotted in the last N days")
    p_dcl.add_argument("--dry-run", action="store_true")

    return parser.parse_args()


def _recipient_rows(values: Sequence[str]) -> List[Dict[str, Dict[str, str]]]:
    rows: List[Dict[str, Dict[str, str]]] = []
    for value in values:
        clean = value.strip()
        if not clean:
            continue
        rows.append({"emailAddress": {"address": clean}})
    return rows


def _clean_display_name(value: str) -> str:
    words = [part.strip() for part in str(value or "").split() if part.strip()]
    return " ".join(word.capitalize() if word.isupper() else word for word in words)


def _extract_case_refs(*values: str) -> str:
    refs: List[str] = []
    for value in values:
        for match in CASE_REF_RE.findall(str(value or "")):
            if match not in refs:
                refs.append(match)
    return " || ".join(refs)


def _infer_client_name(subject: str, body_preview: str) -> str:
    preview_source = str(body_preview or "")
    preview_match = PARTY_LINE_RE.search(preview_source.upper())
    if preview_match:
        return _clean_display_name(preview_match.group(1))

    subject_text = str(subject or "")
    subject_candidate = re.split(r"\s*\|\|?\s*", subject_text)[-1].strip() if "|" in subject_text else ""
    if subject_candidate:
        subject_match = PARTY_LINE_RE.search(subject_candidate.upper())
        if subject_match:
            return _clean_display_name(subject_match.group(1))
    return ""


def _recipient_addresses(rows: Sequence[Dict[str, Any]]) -> List[str]:
    values: List[str] = []
    for row in rows or []:
        email = (row or {}).get("emailAddress") or {}
        address = str(email.get("address", "") or "").strip()
        if address:
            values.append(address)
    return values


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _sync_sent_output_feedback(client: GraphClient, args: argparse.Namespace) -> Dict[str, Any]:
    if record_output_once is None or find_output_id is None:
        raise RuntimeError("output_feedback helpers are unavailable")
    days = max(0, int(args.days))
    start_utc = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat().replace("+00:00", "Z")
    filters = [f"sentDateTime ge {start_utc}"]
    extra_filter = str(args.filter or "").strip()
    if extra_filter:
        filters.append(f"({extra_filter})")
    payload = client.graph(
        "GET",
        client.mailbox_path("/mailFolders/sentitems/messages"),
        params={
            "$top": str(max(1, int(args.top))),
            "$orderby": "sentDateTime desc",
            "$select": (
                "id,subject,receivedDateTime,sentDateTime,isRead,isDraft,importance,"
                "from,toRecipients,ccRecipients,bccRecipients,hasAttachments,categories,"
                "internetMessageId,webLink,bodyPreview"
            ),
            "$filter": " and ".join(filters),
        },
    )
    rows = payload.get("value", []) or []
    actions: List[Dict[str, Any]] = []
    created = 0
    existing = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        subject = str(row.get("subject", "") or "").strip()
        body_preview = str(row.get("bodyPreview", "") or "").strip()
        internet_message_id = str(row.get("internetMessageId", "") or "").strip()
        record = {
            "created_at": str(row.get("sentDateTime") or row.get("receivedDateTime") or _utc_now_iso()).strip(),
            "artefact_type": "email",
            "client_name": _infer_client_name(subject, body_preview),
            "matter_ref": _extract_case_refs(subject, body_preview),
            "path_or_message_id": str(row.get("id", "") or "").strip(),
            "template_used": "sentitems sync",
            "title_or_subject": subject,
            "prompt_summary": "sent items sync",
            "agent_version": "graph_mail_safe_ops.py",
            "metadata": {
                "source": "sentitems_sync",
                "internet_message_id": internet_message_id,
                "to": _recipient_addresses(row.get("toRecipients") or []),
                "cc": _recipient_addresses(row.get("ccRecipients") or []),
                "bcc": _recipient_addresses(row.get("bccRecipients") or []),
                "categories": list(row.get("categories") or []),
                "has_attachments": bool(row.get("hasAttachments")),
                "web_link": str(row.get("webLink", "") or "").strip(),
                "body_preview": body_preview,
                "sent_datetime": str(row.get("sentDateTime", "") or "").strip(),
            },
        }
        already_exists = find_output_id(
            path_or_message_id=record["path_or_message_id"],
            internet_message_id=internet_message_id,
            artefact_type="email",
        )
        if bool(args.dry_run):
            actions.append(
                {
                    "output_id": int(already_exists) if already_exists is not None else None,
                    "created": already_exists is None,
                    "subject": subject,
                    "matter_ref": record["matter_ref"],
                    "client_name": record["client_name"],
                }
            )
            if already_exists is None:
                created += 1
            else:
                existing += 1
            continue
        result = record_output_once(record)
        feedback_written = False
        if bool(result["created"]) and record_feedback is not None:
            try:
                record_feedback(
                    int(result["output_id"]),
                    "Sent email approved by operator action. Treat Sent Items as positive precedent unless later feedback says otherwise.",
                    verdict="prefer",
                    scope="overall",
                    reason_tag="sent_item_operator_approved_precedent",
                    severity="important",
                )
                feedback_written = True
            except Exception:
                feedback_written = False
        actions.append(
            {
                "output_id": int(result["output_id"]),
                "created": bool(result["created"]),
                "feedback_written": feedback_written,
                "subject": subject,
                "matter_ref": record["matter_ref"],
                "client_name": record["client_name"],
            }
        )
        if bool(result["created"]):
            created += 1
        else:
            existing += 1
    return {
        "ok": True,
        "dry_run": bool(args.dry_run),
        "inspected": len(rows),
        "created": created,
        "existing": existing,
        "actions": actions,
        "start_utc": start_utc,
    }


def _file_attachments(paths: Sequence[str]) -> List[Dict[str, Any]]:
    attachments: List[Dict[str, Any]] = []
    for value in paths:
        clean = str(value or "").strip()
        if not clean:
            continue
        path = Path(clean)
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Attachment not found: {path}")
        attachments.append(
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": path.name,
                "contentBytes": base64.b64encode(path.read_bytes()).decode("ascii"),
            }
        )
    return attachments


def _inline_file_attachments(client: GraphClient, message_id: str) -> List[Dict[str, Any]]:
    quoted_message_id = urllib.parse.quote(message_id, safe="")
    list_payload = client.graph(
        "GET",
        client.mailbox_path(f"/messages/{quoted_message_id}/attachments"),
    )
    attachments: List[Dict[str, Any]] = []
    for row in list_payload.get("value", []) or []:
        if not isinstance(row, dict):
            continue
        if not bool(row.get("isInline")):
            continue
        attachment_id = str(row.get("id", "")).strip()
        if not attachment_id:
            continue
        detail = client.graph(
            "GET",
            client.mailbox_path(
                f"/messages/{quoted_message_id}/attachments/{urllib.parse.quote(attachment_id, safe='')}"
            ),
        )
        content_bytes = str(detail.get("contentBytes", "") or "").strip()
        if not content_bytes:
            continue
        attachments.append(
            {
                "id": str(detail.get("id", "")).strip(),
                "name": str(detail.get("name", "")).strip(),
                "isInline": bool(detail.get("isInline")),
                "contentId": str(detail.get("contentId", "")).strip(),
                "contentType": str(detail.get("contentType", "")).strip(),
                "size": int(detail.get("size", 0) or 0),
                "contentBytes": content_bytes,
            }
        )
    return attachments


_MESSAGE_SEARCH_SELECT = (
    "id,subject,receivedDateTime,sentDateTime,isRead,isDraft,importance,"
    "from,toRecipients,ccRecipients,bccRecipients,hasAttachments,categories,"
    "internetMessageId,webLink,bodyPreview"
)


BODY_PREVIEW_CAP = 255
SEARCH_FULL_MAX = 5

_MESSAGE_GET_SELECT = (
    "id,subject,receivedDateTime,sentDateTime,isRead,isDraft,importance,flag,"
    "from,sender,toRecipients,ccRecipients,bccRecipients,replyTo,hasAttachments,"
    "categories,internetMessageId,conversationId,parentFolderId,webLink,bodyPreview,body"
)


def get_message(client: "GraphClient", message_id: str, *, body_type: str = "text") -> Dict[str, Any]:
    return client.graph(
        "GET",
        client.mailbox_path(f"/messages/{urllib.parse.quote(str(message_id), safe='')}"),
        params={"$select": _MESSAGE_GET_SELECT},
        extra_headers={"Prefer": f'outlook.body-content-type="{body_type}"'},
    )


def mark_search_rows(
    client: "GraphClient", rows: List[Dict[str, Any]], *, full: int = 0, body_type: str = "text"
) -> List[Dict[str, Any]]:
    count = max(0, min(int(full or 0), SEARCH_FULL_MAX))
    out: List[Dict[str, Any]] = []
    for index, row in enumerate(rows):
        row = dict(row)
        row["bodyPreviewTruncatedAt"] = BODY_PREVIEW_CAP
        if index < count and row.get("id"):
            row["body"] = (get_message(client, str(row["id"]), body_type=body_type) or {}).get("body")
        out.append(row)
    return out


def search_messages(
    client: "GraphClient",
    query: str,
    *,
    folder: str = "",
    top: int = 5,
    body_type: str = "text",
) -> List[Dict[str, Any]]:
    folder = str(folder or "").strip()
    suffix = f"/mailFolders/{urllib.parse.quote(folder, safe='')}/messages" if folder else "/messages"
    payload = client.graph(
        "GET",
        client.mailbox_path(suffix),
        params={
            "$top": str(max(1, min(int(top), 250))),
            "$search": f'"{query.strip()}"',
            "$select": _MESSAGE_SEARCH_SELECT,
        },
        extra_headers={"Prefer": f'outlook.body-content-type="{body_type}"'},
    )
    return list(payload.get("value", []) or [])


def _address_of(recipient: Any) -> str:
    return str(((recipient or {}).get("emailAddress") or {}).get("address") or "")


def search_many(
    client: "GraphClient",
    queries: List[str],
    *,
    folders: List[str] | None = None,
    since: str = "",
    until: str = "",
    top: int = 25,
    body_type: str = "text",
) -> List[Dict[str, Any]]:
    scopes = [str(f).strip() for f in (folders or []) if str(f).strip()] or [""]
    seen: Dict[str, Dict[str, Any]] = {}
    for query in [str(q).strip() for q in queries if str(q).strip()]:
        for scope in scopes:
            for row in search_messages(client, query, folder=scope, top=top, body_type=body_type):
                key = str(row.get("id") or "") or str(row.get("internetMessageId") or "")
                if key and key not in seen:
                    seen[key] = row
    day = lambda row: str(row.get("receivedDateTime") or "")[:10]
    rows = [
        row
        for row in seen.values()
        if (not since or day(row) >= since) and (not until or day(row) <= until)
    ]
    return sorted(rows, key=lambda row: str(row.get("receivedDateTime") or ""), reverse=True)


def compact_search_rows(rows: List[Dict[str, Any]]) -> List[str]:
    return [
        "\t".join(
            [
                str(row.get("receivedDateTime") or ""),
                _address_of(row.get("from")),
                ",".join(_address_of(r) for r in row.get("toRecipients") or []),
                str(row.get("subject") or "").replace("\t", " ").replace("\n", " "),
                str(row.get("id") or ""),
                "attachments" if row.get("hasAttachments") else "",
            ]
        )
        for row in rows
    ]


def address_has_prior_correspondence(client: "GraphClient", address: str) -> bool:
    clean = str(address or "").strip().lower()
    if not clean:
        return False
    try:
        hits = search_messages(client, clean, top=5)
    except Exception:
        return False
    for message in hits:
        if not isinstance(message, dict):
            continue
        rows = [message.get("from", {}).get("emailAddress", {})]
        for key in ("toRecipients", "ccRecipients", "bccRecipients"):
            rows.extend(row.get("emailAddress", {}) for row in (message.get(key) or []) if isinstance(row, dict))
        for row in rows:
            if isinstance(row, dict) and str(row.get("address", "")).strip().lower() == clean:
                return True
    return False


_SIMPLE_ATTACHMENT_MAX_BYTES = 3 * 1024 * 1024
_UPLOAD_SESSION_CHUNK_BYTES = 4 * 327_680


def add_attachment_to_message(
    client: "GraphClient",
    message_id: str,
    file_path: "Path",
    *,
    file_name: str = "",
) -> Dict[str, Any]:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Attachment source not found: {path}")
    name = file_name.strip() or path.name
    size = path.stat().st_size
    quoted_message_id = urllib.parse.quote(message_id, safe="")

    if size <= _SIMPLE_ATTACHMENT_MAX_BYTES:
        payload = client.graph(
            "POST",
            client.mailbox_path(f"/messages/{quoted_message_id}/attachments"),
            json_body={
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": name,
                "contentBytes": base64.b64encode(path.read_bytes()).decode("ascii"),
            },
        )
        return {"id": payload.get("id"), "name": payload.get("name", name), "size": size, "method": "simple"}

    session = client.graph(
        "POST",
        client.mailbox_path(f"/messages/{quoted_message_id}/attachments/createUploadSession"),
        json_body={"AttachmentItem": {"attachmentType": "file", "name": name, "size": size}},
    )
    upload_url = str(session.get("uploadUrl", "") or "").strip()
    if not upload_url:
        raise GraphError("createUploadSession did not return an uploadUrl.")

    attachment_id = ""
    attachment_name = name
    with path.open("rb") as fh:
        offset = 0
        while offset < size:
            chunk = fh.read(_UPLOAD_SESSION_CHUNK_BYTES)
            chunk_len = len(chunk)
            if not chunk_len:
                break
            end = offset + chunk_len - 1
            response = _request_json(
                "PUT",
                upload_url,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(chunk_len),
                    "Content-Range": f"bytes {offset}-{end}/{size}",
                },
                raw_body=chunk,
                max_retries=client.max_retries,
                retry_base_seconds=client.retry_base_seconds,
                audit_context={
                    "channel": "graph-upload-session",
                    "mailbox_upn": client.mailbox_upn,
                    "client_id": client.client_id,
                },
            )
            offset += chunk_len
            if offset >= size and isinstance(response, dict):
                attachment_id = str(response.get("id", "") or "")
                attachment_name = str(response.get("name", "") or name)
    return {"id": attachment_id, "name": attachment_name, "size": size, "method": "upload_session"}


_DRAFT_REFERENCE_RE = re.compile(r"\b\d{6}/\d{2}[A-Z]{2}\b")


def _record_draft_created(created: Dict[str, Any], payload: Dict[str, Any], *, matter_id: str, client_name: str, source: str) -> None:
    try:
        from documents.placeholder_check import plain_subject
        from usage.draft_change_log import snapshot_from_payload
        from usage.output_feedback import record_output_once

        snapshot_from_payload(created, payload)
        subject = plain_subject(payload.get("subject"))
        found = _DRAFT_REFERENCE_RE.search(subject)
        record_output_once(
            {
                "artefact_type": "draft_created",
                "client_name": str(client_name or "").strip(),
                "matter_ref": str(matter_id or "").strip() or (found.group(0) if found else ""),
                "path_or_message_id": str(created.get("id", "") or "").strip(),
                "template_used": str(source or "").strip(),
                "title_or_subject": subject,
                "prompt_summary": "mail draft created",
                "agent_version": "graph_mail_safe_ops.py",
                "metadata": {
                    "categories": list(payload.get("categories") or []),
                    "attachment_count": len(payload.get("attachments") or []),
                    "web_link": str(created.get("webLink", "") or "").strip(),
                    "internet_message_id": str(created.get("internetMessageId", "") or "").strip(),
                    "is_draft": True,
                    "source": str(source or "").strip(),
                },
            }
        )
    except Exception:
        pass


def stale_ai_drafts(
    rows: List[Dict[str, Any]], *, recipient: str, subjects: Iterable[str], keep_id: str = "", body_has: str = ""
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    from documents.placeholder_check import plain_subject

    wanted, who = {str(s) for s in subjects}, str(recipient or "").strip().lower()
    delete: List[Dict[str, Any]] = []
    leave: List[Dict[str, Any]] = []
    for row in rows:
        if not who or row.get("id") == keep_id or plain_subject(row.get("subject")) not in wanted:
            continue
        to = [str((x.get("emailAddress") or {}).get("address") or "").lower() for x in row.get("toRecipients") or []]
        if to != [who] or (body_has and body_has not in str((row.get("body") or {}).get("content") or "")):
            continue
        unedited = str(row.get("createdDateTime") or "")[:19] == str(row.get("lastModifiedDateTime") or "")[:19] != ""
        if row.get("isDraft") is True and list(row.get("categories") or []) == ["AI DRAFTED"] and unedited:
            delete.append(row)
        else:
            leave.append(row)
    return delete, leave


def retire_ai_drafts(
    client: "GraphClient", *, recipient: str, subjects: Iterable[str], keep_id: str = "", body_has: str = ""
) -> Dict[str, int]:
    deleted = failed = 0
    try:
        rows = client.graph(
            "GET", client.mailbox_path("/mailFolders/drafts/messages"),
            params={"$top": "50", "$orderby": "createdDateTime desc",
                    "$select": "id,subject,categories,createdDateTime,lastModifiedDateTime,toRecipients,isDraft,body"},
        ).get("value", [])
        delete, leave = stale_ai_drafts(rows, recipient=recipient, subjects=subjects, keep_id=keep_id, body_has=body_has)
    except Exception:
        return {"deleted": 0, "failed": 0, "left_for_a_person": 0, "lookup_failed": 1}
    for row in delete:
        try:
            client.graph("DELETE", client.mailbox_path(f"/messages('{row['id']}')"))
            deleted += 1
        except Exception:
            failed += 1
    return {"deleted": deleted, "failed": failed, "left_for_a_person": len(leave), "lookup_failed": 0}


def post_draft_payload(
    client: "GraphClient",
    payload: Dict[str, Any],
    *,
    matter_id: str = "",
    client_name: str = "",
    source: str = "",
    record: bool = True,
    auto_send: bool = False,
) -> Dict[str, Any]:
    from documents.placeholder_check import with_unfinished_note

    payload = with_unfinished_note({**payload, "categories": draft_categories()})
    created = client.graph("POST", client.mailbox_path("/messages"), json_body=payload)
    if record and isinstance(created, dict) and created.get("id"):
        _record_draft_created(created, payload, matter_id=matter_id, client_name=client_name, source=source)
    return created


def create_mail_draft(
    client: "GraphClient",
    *,
    to: Sequence[str],
    subject: str,
    body: str,
    cc: Sequence[str] = (),
    bcc: Sequence[str] = (),
    content_type: str = "HTML",
    attach: Sequence[str] = (),
    client_name: str = "",
    matter_ref: str = "",
    template_used: str = "graph_mail_safe_ops draft",
    prompt_summary: str = "mail draft creation",
    artefact_type: str = "email",
) -> Dict[str, Any]:
    categories = draft_categories()
    payload_body = {
        "subject": subject,
        "body": {"contentType": content_type, "content": _prepare_draft_body(body, content_type)},
        "toRecipients": _recipient_rows(to),
        "ccRecipients": _recipient_rows(cc),
        "bccRecipients": _recipient_rows(bcc),
        "isDraft": True,
    }
    attachments = _file_attachments(attach)
    if attachments:
        payload_body["attachments"] = attachments
    payload_body["categories"] = categories
    payload = post_draft_payload(client, payload_body, record=False)
    try:
        from usage.draft_change_log import snapshot_from_payload

        snapshot_from_payload(payload, payload_body)
    except Exception:
        pass

    output_id = None
    if record_output is not None:
        try:
            output_id = record_output(
                {
                    "artefact_type": str(artefact_type or "email").strip() or "email",
                    "client_name": str(client_name or "").strip(),
                    "matter_ref": str(matter_ref or "").strip(),
                    "path_or_message_id": str(payload.get("id", "") or "").strip(),
                    "template_used": str(template_used or "graph_mail_safe_ops draft").strip(),
                    "title_or_subject": str(subject or "").strip(),
                    "prompt_summary": str(prompt_summary or "mail draft creation").strip(),
                    "agent_version": "graph_mail_safe_ops.py",
                    "metadata": {
                        "to": list(to),
                        "cc": list(cc),
                        "bcc": list(bcc),
                        "categories": list(categories),
                        "attachment_count": len(attachments),
                        "content_type": str(content_type),
                        "is_draft": True,
                        "web_link": str(payload.get("webLink", "") or "").strip(),
                    },
                }
            )
        except Exception:
            output_id = None

    return {
        "id": payload.get("id"),
        "isDraft": payload.get("isDraft"),
        "subject": payload.get("subject"),
        "webLink": payload.get("webLink"),
        "output_id": output_id,
    }


class ReplyDraftIncomplete(RuntimeError):
    pass


def create_reply_draft(
    client: "GraphClient",
    message_id: str,
    *,
    body: str,
    content_type: str = "HTML",
    matter_id: str = "",
    client_name: str = "",
    source: str = "",
) -> Dict[str, Any]:
    from documents.placeholder_check import NOTE_PREFIX, with_unfinished_note

    original = str(message_id or "").strip()
    if not original:
        raise ValueError("a reply draft needs the message it replies to")
    changes = {
        "body": {"contentType": content_type, "content": _prepare_draft_body(body, content_type)},
        "categories": draft_categories(),
    }
    changes = with_unfinished_note(changes)
    warned = NOTE_PREFIX in changes["body"]["content"]
    created = client.graph("POST", client.mailbox_path(f"/messages/{urllib.parse.quote(original, safe='')}/createReply"))
    draft_id = str((created or {}).get("id") or "").strip()
    if not draft_id:
        raise RuntimeError("Outlook did not return the reply draft.")
    if warned:
        changes["subject"] = f"{NOTE_PREFIX}: {(created or {}).get('subject') or ''}".strip()
    draft_path = client.mailbox_path(f"/messages/{urllib.parse.quote(draft_id, safe='')}")
    try:
        updated = client.graph("PATCH", draft_path, json_body=changes) or {}
    except Exception as exc:
        raise ReplyDraftIncomplete(
            "A reply draft was started but its text could not be set. Delete the unfinished reply from Drafts; it must not be sent."
        ) from exc
    merged = {**created, **updated}
    try:
        carried = len((client.graph("GET", f"{draft_path}/attachments", params={"$select": "id,name"}) or {}).get("value") or [])
    except Exception:
        carried = -1
    _record_draft_created(merged, {**changes, "subject": str(merged.get("subject") or "")}, matter_id=matter_id, client_name=client_name, source=source)
    return {
        "id": draft_id,
        "isDraft": merged.get("isDraft"),
        "subject": merged.get("subject"),
        "webLink": merged.get("webLink"),
        "toRecipients": merged.get("toRecipients") or [],
        "conversationId": merged.get("conversationId"),
        "carried_attachments": carried,
    }


def main() -> int:
    args = parse_args()

    client = GraphClient(
        tenant_id=_must(args.tenant_id, "GRAPH_TENANT_ID / --tenant-id"),
        client_id=_must(args.client_id, "GRAPH_MAIL_CLIENT_ID or GRAPH_CLIENT_ID / --client-id"),
        client_secret=_must(args.client_secret, "GRAPH_MAIL_CLIENT_SECRET or GRAPH_CLIENT_SECRET / --client-secret"),
        mailbox_upn=_must(args.mailbox_upn, "GRAPH_MAILBOX_UPN / --mailbox-upn"),
        max_retries=max(0, int(args.max_retries)),
        retry_base_seconds=max(0.1, float(args.retry_base_seconds)),
    )

    if args.cmd == "list":
        payload = client.graph(
            "GET",
            client.mailbox_path(f"/mailFolders/{urllib.parse.quote(args.folder, safe='')}/messages"),
            params={
                "$top": str(max(1, int(args.top))),
                "$orderby": "receivedDateTime desc",
                "$select": (
                    "id,subject,receivedDateTime,sentDateTime,isRead,isDraft,importance,"
                    "from,toRecipients,ccRecipients,bccRecipients,hasAttachments,categories,"
                    "internetMessageId,webLink,bodyPreview"
                ),
                **({"$filter": args.filter.strip()} if args.filter.strip() else {}),
            },
            extra_headers={"Prefer": f'outlook.body-content-type="{args.body_type}"'},
        )
        print(json.dumps(payload.get("value", []), indent=2))
        return 0

    if args.cmd == "search":
        folders = [f for f in str(args.folders or "").split(",") if f.strip()] or ([args.folder] if args.folder else [])
        rows = search_many(
            client, args.query, folders=folders, since=args.since, until=args.until, top=args.top, body_type=args.body_type
        )
        if args.compact:
            print("\n".join(compact_search_rows(rows)))
            return 0
        print(json.dumps(mark_search_rows(client, rows, full=args.full, body_type=args.body_type), indent=2))
        return 0

    if args.cmd == "get":
        payload = get_message(client, args.message_id, body_type=args.body_type)
        if bool(args.include_inline_attachments):
            payload["inlineAttachments"] = _inline_file_attachments(client, args.message_id)
        print(json.dumps(payload, indent=2))
        return 0

    if args.cmd == "master-categories":
        try:
            payload = client.graph("GET", client.mailbox_path("/outlook/masterCategories"))
            print(json.dumps(payload.get("value", []), indent=2))
            return 0
        except GraphError as exc:
            hint = ""
            if int(getattr(exc, "status", 0) or 0) == 403:
                hint = (
                    "Access denied listing master categories. Confirm mailbox settings/category permission "
                    "is granted to this app service principal."
                )
            print(
                json.dumps(
                    {
                        "ok": False,
                        "status": int(getattr(exc, "status", 0) or 0),
                        "error": str(exc),
                        "body": str(getattr(exc, "body", "") or "")[:800],
                        "hint": hint,
                    },
                    indent=2,
                )
            )
            return 2

    if args.cmd == "hidden-state-get":
        payload = get_message_hidden_state(client, args.message_id, args.domain)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "hidden-state-set":
        _require_write(args.allow_write, "set hidden state")
        try:
            state_payload = json.loads(args.json)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"--json is not valid JSON: {exc}") from exc
        if not isinstance(state_payload, dict):
            raise SystemExit("--json must decode to a JSON object.")
        payload = set_message_hidden_state(client, args.message_id, args.domain, state_payload)
        print(json.dumps({"ok": True, "domain": args.domain, "state": payload}, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "recoverable-list":
        folder = urllib.parse.quote(args.folder, safe="")
        params = {
            "$top": str(max(1, int(args.top))),
            "$orderby": "lastModifiedDateTime desc",
            "$select": "id,subject,isDraft,toRecipients,lastModifiedDateTime,receivedDateTime",
        }
        if args.subject:
            params["$filter"] = "contains(subject,'" + args.subject.replace("'", "''") + "')"
            params.pop("$orderby")
        payload = client.graph("GET", client.mailbox_path(f"/mailFolders/{folder}/messages"), params=params)
        rows = [
            {
                "id": m.get("id"),
                "subject": m.get("subject"),
                "isDraft": m.get("isDraft"),
                "to": [((r or {}).get("emailAddress") or {}).get("address") for r in m.get("toRecipients") or []],
                "modified": m.get("lastModifiedDateTime"),
            }
            for m in payload.get("value", [])
        ]
        print(json.dumps({"folder": args.folder, "messages": rows}, indent=2))
        return 0

    if args.cmd == "restore":
        _require_write(args.allow_write, "restore message")
        message = client.graph("GET", client.mailbox_path(f"/messages('{args.message_id}')"), params={"$select": "id,subject,isDraft"})
        destination = args.to or ("drafts" if message.get("isDraft") else "inbox")
        moved = client.graph("POST", client.mailbox_path(f"/messages('{args.message_id}')/move"), json_body={"destinationId": destination})
        print(json.dumps({"ok": True, "subject": moved.get("subject"), "to": destination, "new_id": moved.get("id")}, indent=2))
        return 0

    if args.cmd == "delete":
        _require_write(args.allow_write, "delete message")
        payload = client.graph(
            "DELETE",
            client.mailbox_path(f"/messages('{args.message_id}')"),
        )
        print(json.dumps({"ok": True, "result": payload if payload else {"status": "deleted"}}, indent=2))
        return 0

    if args.cmd == "sync-sent-output-feedback":
        print(json.dumps(_sync_sent_output_feedback(client, args), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "sync-draft-change-log":
        from usage.draft_change_log import sync_draft_change_log

        print(json.dumps(sync_draft_change_log(client, days=args.days, dry_run=bool(args.dry_run)), indent=2))
        return 0

    if args.cmd == "draft":
        _require_write(args.allow_write, "create draft")
        try:
            result = create_mail_draft(
                client,
                to=args.to,
                cc=args.cc,
                bcc=args.bcc,
                subject=args.subject,
                body=args.body,
                content_type=args.content_type,
                attach=args.attach,
                client_name=args.client_name,
                matter_ref=args.matter_ref,
                template_used=args.template_used,
                prompt_summary=args.prompt_summary,
                artefact_type=args.artefact_type,
            )
        except ValueError as exc:
            raise SystemExit(str(exc))
        print(json.dumps(result, indent=2))
        return 0

    raise SystemExit(f"Unsupported command: {args.cmd}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GraphError as exc:
        message = str(exc)
        lowered = message.lower()
        failure_class = (
            "sandbox_network_blocked"
            if ("winerror 10013" in lowered or "outside the sandbox" in lowered or "forbidden by its access permissions" in lowered)
            else "graph_error"
        )
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": int(getattr(exc, "status", 0) or 0),
                    "error": message,
                    "body": str(getattr(exc, "body", "") or "")[:800],
                    "failure_class": failure_class,
                },
                indent=2,
            )
        )
        raise SystemExit(2)


def extract_message_id_from_notification(notification: dict[str, Any]) -> str:
    resource_data = notification.get("resourceData") or {}
    if isinstance(resource_data, dict) and resource_data.get("id"):
        return str(resource_data.get("id") or "").strip()
    resource = str(notification.get("resource") or "").strip()
    match = re.search(r"/messages(?:\('([^']+)'\)|/([^/?]+))", resource, flags=re.IGNORECASE)
    if not match:
        return ""
    return urllib.parse.unquote(match.group(1) or match.group(2) or "").strip()
