#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextlib
import contextvars
import datetime as dt
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, NamedTuple


REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_profile
import graph_cooldown
import graph_write_audit
from env_bootstrap import agent_identity, load_repo_secrets, saved_by_label


GRAPH = "https://graph.microsoft.com/v1.0"
DEFAULT_SITE_ID = (
    "example.sharepoint.com,"
    "00000000-0000-4000-8000-000000000001,"
    "00000000-0000-4000-8000-000000000002"
)
DEFAULT_ONEDRIVE_ROOT_NAME = "OneDrive - Example Family Law LLP"
SHARED_DRIVE_PREFIXES = ("Company_Data/",)
GRAPH_FILE_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
GRAPH_FILE_BLOCKED_METHODS = {"PATCH", "DELETE"}
_SINGLE_MOVE = threading.local()
_SINGLE_DELETE = threading.local()
_MOVE_APPROVAL: contextvars.ContextVar[bool] = contextvars.ContextVar("graph_file_move_approval", default=False)
MATTER_TREE_SEGMENTS = 4


def same_matter_tree(source_relative: str, target_relative: str) -> bool:
    src = [part for part in source_relative.split("/") if part]
    dst = [part for part in target_relative.split("/") if part]
    return (
        len(src) > MATTER_TREE_SEGMENTS
        and len(dst) > MATTER_TREE_SEGMENTS
        and [x.lower() for x in src[:MATTER_TREE_SEGMENTS]] == [x.lower() for x in dst[:MATTER_TREE_SEGMENTS]]
    )
_PROFILE = firm_profile.load_profile()
OWN_BOOK_ROOT_OWNERS = {_PROFILE.worker_books[worker]: worker for worker in _PROFILE.casework_books}
OWN_BOOK_ROOT_LABELS = tuple(OWN_BOOK_ROOT_OWNERS)
LIVE_ROOT_LABELS = (
    "Clients - NMO-CAO",
    "Clients - Care-Proceedings",
    *OWN_BOOK_ROOT_LABELS,
    "Clients-Divorce-Financial",
)
GRAPH_FILES_ENV_KEYS = (
    "GRAPH_FILES_CLIENT_ID",
    "GRAPH_FILES_CLIENT_SECRET",
    "GRAPH_TENANT_ID",
    "GRAPH_MAILBOX_UPN",
)


@dataclass(frozen=True)
class GraphPath:
    original: str
    relative_path: str
    drive_kind: str


class GraphFileSafetyError(RuntimeError):
    pass


class ClientFolderExists(RuntimeError):
    pass


def bootstrap_runtime_env() -> list[str]:

    if all(os.getenv(key, "").strip() for key in GRAPH_FILES_ENV_KEYS):
        return []
    return load_repo_secrets(repo_root=REPO_ROOT, required_keys=GRAPH_FILES_ENV_KEYS)


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


def utc_now_z() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _sha(value: str) -> str:
    raw = str(value or "").strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest() if raw else ""


def _extract_root_path(url: str) -> str:
    marker = "/root:/"
    if marker not in url:
        return ""
    tail = url.split(marker, 1)[1]
    for stop in (":/content", ":/children", ":/createUploadSession", "?", "#"):
        if stop in tail:
            tail = tail.split(stop, 1)[0]
    return urllib.parse.unquote(tail).strip("/")


def _path_scope_from_path(path: str) -> str:
    if not path:
        return ""
    for label in LIVE_ROOT_LABELS:
        if f"/{label}/".lower() in f"/{path}/".lower():
            return label
    if path.startswith("Company_Data/"):
        return "Company_Data"
    return "personal"


def _path_scope_from_url(url: str) -> str:
    return _path_scope_from_path(_extract_root_path(url))


def _safe_item_name(value: str) -> str:
    name = str(value or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].strip()
    name = re.sub(r"[\x00-\x1f\x7f]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name[:160]


def _write_context_from_path(root_path: str, method: str) -> dict[str, Any]:
    if method.upper() not in GRAPH_FILE_WRITE_METHODS or not root_path:
        return {}
    parent_path, _, item_name = root_path.rstrip("/").rpartition("/")
    context = {
        "item_name": _safe_item_name(item_name),
        "parent_path_hash": _sha(parent_path),
        "parent_path": parent_path,
        "parent_scope": _path_scope_from_path(parent_path),
    }
    if method.upper() == "PUT":
        context["graph_action"] = "upload_file"
        context["item_kind"] = "file"
    return {key: value for key, value in context.items() if value}


def _clean_telemetry_context(context: dict[str, Any] | None) -> dict[str, Any]:
    if not context:
        return {}
    cleaned: dict[str, Any] = {}
    allowed = {
        "graph_action",
        "item_kind",
        "item_name",
        "parent_item_hash",
        "parent_path_hash",
        "parent_scope",
        "path_hash",
        "path_scope",
        "parent_path",
        "old_path",
        "new_path",
        "old_name",
        "reason",
        "requested_by",
        "item_id",
        "item_size",
        "item_hash",
        "bin_id",
    }
    long_keys = {"parent_path", "old_path", "new_path"}
    for key, value in context.items():
        if key not in allowed or value is None:
            continue
        text = _safe_item_name(str(value)) if key in ("item_name", "old_name") else str(value).strip()
        if text:
            cleaned[key] = text[:600] if key in long_keys else text[:160]
    return cleaned


def _redact_graph_url(url: str) -> str:
    text = str(url or "")
    text = text.replace(require_env("GRAPH_TENANT_ID"), "<tenant>") if os.environ.get("GRAPH_TENANT_ID") else text
    text = text.replace(require_env("GRAPH_MAILBOX_UPN"), "<mailbox>") if os.environ.get("GRAPH_MAILBOX_UPN") else text
    text = urllib.parse.unquote(text)
    text = re.sub(r"/users/[^/?#]+", "/users/<mailbox>", text)
    text = re.sub(r"/drives/[^/?#]+", "/drives/<drive-id>", text)
    text = re.sub(r"/items/[^/?#:]+", "/items/<item-id>", text)
    text = re.sub(r"/root:/[^?#]*", "/root:/<graph-path>", text)
    text = re.sub(r"client_secret=[^&]+", "client_secret=<redacted>", text)
    return text


_GRAPH_FILES_RETRY_STATUSES = (429, 503, 504)


MAX_RETRY_AFTER_SECONDS = 120.0


def _should_retry(status: int, method: str) -> bool:
    return status in _GRAPH_FILES_RETRY_STATUSES and not (status == 504 and str(method).upper() == "POST")


def _parse_retry_after(value: str) -> float | None:
    value = str(value or "").strip()
    if not value:
        return None
    try:
        return min(max(0.0, float(value)), MAX_RETRY_AFTER_SECONDS)
    except ValueError:
        return None


def _graph_file_event(
    *,
    url: str,
    method: str,
    status: int,
    success: bool,
    duration_ms: int = 0,
    failure_class: str = "",
    phase: str = "response",
    telemetry_context: dict[str, Any] | None = None,
    attempt: int = 1,
    retries: int = 0,
    response: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root_path = _extract_root_path(url)
    method_upper = method.upper()
    event: dict[str, Any] = {
        "type": "graph-file-http-call",
        "phase": phase,
        "method": method_upper,
        "url": _redact_graph_url(url),
        "status": int(status),
        "success": bool(success),
        "duration_ms": int(duration_ms),
        "attempt": int(attempt),
        "retries": int(retries),
        "timestamp": utc_now_z(),
        "event_id": uuid.uuid4().hex,
        "pid": os.getpid(),
        "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", ""),
        "path_scope": _path_scope_from_url(url),
        "path_hash": _sha(root_path),
        "path": root_path,
    }
    event.update(agent_identity())
    event["saved_by"] = saved_by_label()
    event.update(_write_context_from_path(root_path, method_upper))
    event.update(_clean_telemetry_context(telemetry_context))
    if failure_class:
        event["failure_class"] = failure_class
    graph_write_audit.enrich(event, url=url, method=method_upper, response=response)
    return event


def _emit_graph_file_event(event: dict[str, Any], *, require_success: bool = False) -> bool:
    recorded = False
    error: Exception | None = None
    try:
        tools_dir = Path(__file__).resolve().parent
        if str(tools_dir) not in sys.path:
            sys.path.insert(0, str(tools_dir))
        from telemetry_sqlite import record_graph_api_call

        record_graph_api_call(event)
        recorded = True
    except Exception as exc:
        error = exc
    if graph_write_audit.append_jsonl(event):
        recorded = True
    if not recorded and require_success:
        raise GraphFileSafetyError(f"Graph file write blocked because telemetry preflight failed: {error}") from error
    return recorded
import firm_pack


NMO_CAO_LABEL = "Clients - NMO-CAO"
NMO_CAO_WRITE_ALLOWED_PATH_PATTERNS = (
    re.compile(r"/attendance", re.I),
)
NMO_CAO_WRITE_ALLOWED_FILENAME_PATTERNS = (
    re.compile(r"client care letter", re.I),
)
def _nmo_cao_exempt(root_path: str) -> bool:
    if any(p.search(root_path) for p in NMO_CAO_WRITE_ALLOWED_PATH_PATTERNS):
        return True
    item_name = root_path.rstrip("/").rsplit("/", 1)[-1]
    return any(p.search(item_name) for p in NMO_CAO_WRITE_ALLOWED_FILENAME_PATTERNS)


BILLED_SEGMENT_RE = re.compile(r"(?<![a-z])billed", re.I)
POST_BILL_PREFIX = "[post-bill] "


_FILE_NAME_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{1,4}$")


def in_billed_folder(path: str) -> bool:
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p]
    if parts and _FILE_NAME_RE.search(parts[-1]):
        parts = parts[:-1]
    return any(BILLED_SEGMENT_RE.search(part) for part in parts)


def is_post_bill_name(name: str) -> bool:
    return str(name or "").lower().startswith(POST_BILL_PREFIX.strip().lower())


def _billed_folder_check(path: str, action: str, *, new_file: bool = False) -> None:
    parts = str(path or "").replace("\\", "/").rstrip("/").split("/")
    if new_file and is_post_bill_name(parts[-1]) and not any(BILLED_SEGMENT_RE.search(part) for part in parts[-1:]):
        return
    if in_billed_folder(path):
        raise GraphFileSafetyError(
            f"{action} is blocked: {path!r} is in a Billed folder. Only a new file whose name starts with "
            f"{POST_BILL_PREFIX.strip()!r} may be added there; nothing there is changed, moved or deleted by automation. Tell the user."
        )


def _locked_folder_check(path: str, action: str, *, new_file: bool = False) -> None:
    if not path:
        return
    _billed_folder_check(path, action, new_file=new_file)
    try:
        import folder_locks

        locked = folder_locks.blocked_by(path)
    except Exception:
        return
    if locked and not _nmo_cao_exempt(path):
        raise GraphFileSafetyError(
            f"{action} is blocked: {locked!r} is read-only. Only attendance notes and client care letters "
            "may be saved there; nothing else may be created, moved or deleted. Tell the user; only the owner can change it."
        )


def _nmo_cao_move_blocked_message(target: str) -> str:
    return (
        f"Graph file move into {NMO_CAO_LABEL} ({target!r}) is blocked: moving anything into NMO-CAO needs an "
        "owner-approved workflow (CASEFORGE_GRAPH_FILE_MOVE_APPROVED=1 for that one invocation). NMO-CAO is the firm's "
        "source of truth and is never corrected. Tell the user a person has to make this change."
    )


def _graph_file_move_approved() -> bool:
    if _MOVE_APPROVAL.get():
        return True
    return any(
        os.environ.get(name, "").strip().lower() in ("1", "true", "yes")
        for name in ("CASEFORGE_GRAPH_FILE_MOVE_APPROVED", "CASEFORGE_GRAPH_FILE_MOVE_APPROVED")
    )


@contextlib.contextmanager
def move_approved():
    token = _MOVE_APPROVAL.set(True)
    try:
        yield
    finally:
        _MOVE_APPROVAL.reset(token)


def _preflight_graph_file_call(url: str, method: str) -> None:
    method_upper = method.upper()
    if method_upper in GRAPH_FILE_WRITE_METHODS:
        root_path = _extract_root_path(url)
        try:
            new_file = method_upper == "PUT" and "conflictbehavior=fail" in urllib.parse.unquote(url).lower()
            _locked_folder_check(root_path, f"Graph file {method_upper}", new_file=new_file)
        except GraphFileSafetyError:
            _emit_graph_file_event(_graph_file_event(
                url=url, method=method_upper, status=0, success=False,
                failure_class="blocked_locked_folder", phase="blocked",
            ))
            raise
    if method_upper in GRAPH_FILE_BLOCKED_METHODS:
        owner_approved = _graph_file_move_approved()
        single_move = method_upper == "PATCH" and bool(getattr(_SINGLE_MOVE, "active", False))
        single_delete = method_upper == "DELETE" and bool(getattr(_SINGLE_DELETE, "active", False))
        approved = owner_approved or single_move or single_delete
        phase = "approved_override" if owner_approved else "logged_single_move" if single_move else "logged_single_delete"
        event = _graph_file_event(
            url=url,
            method=method_upper,
            status=0,
            success=approved,
            failure_class="" if approved else "blocked_destructive_graph_file_call",
            phase=phase if approved else "blocked",
        )
        _emit_graph_file_event(event)
        if not approved:
            raise GraphFileSafetyError(
                f"Graph file {method_upper} is blocked. OneDrive moves, renames, and deletes require an owner-approved workflow. "
                "Set CASEFORGE_GRAPH_FILE_MOVE_APPROVED=1 for this invocation once the owner has explicitly authorised it."
            )
    if method_upper in GRAPH_FILE_WRITE_METHODS:
        event = _graph_file_event(url=url, method=method_upper, status=-1, success=False, phase="preflight")
        _emit_graph_file_event(event, require_success=True)


_TOKEN_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}
_TOKEN_CACHE_LOCK = threading.Lock()
_ISSUED_TOKENS: list[str] = []
_TOKEN_EXPIRY_MARGIN_SECONDS = 300.0
_TOKEN_DEFAULT_LIFETIME_SECONDS = 3000.0


def _reset_token_cache() -> None:
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE.clear()


def token() -> str:
    bootstrap_runtime_env()
    client_id = require_env("GRAPH_FILES_CLIENT_ID")
    client_secret = require_env("GRAPH_FILES_CLIENT_SECRET")
    tenant = require_env("GRAPH_TENANT_ID")
    key = (tenant, client_id, hashlib.sha256(client_secret.encode()).hexdigest())
    with _TOKEN_CACHE_LOCK:
        cached = _TOKEN_CACHE.get(key)
        if cached and time.monotonic() < cached[1]:
            return cached[0]
        data = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": "https://graph.microsoft.com/.default",
            }
        ).encode()
        req = urllib.request.Request(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            data=data,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read())
        access_token = payload["access_token"]
        _ISSUED_TOKENS.append(access_token)
        del _ISSUED_TOKENS[:-8]
        try:
            lifetime = float(payload.get("expires_in") or _TOKEN_DEFAULT_LIFETIME_SECONDS)
        except (TypeError, ValueError):
            lifetime = _TOKEN_DEFAULT_LIFETIME_SECONDS
        ttl = lifetime - _TOKEN_EXPIRY_MARGIN_SECONDS
        if ttl > 0:
            _TOKEN_CACHE[key] = (access_token, time.monotonic() + ttl)
        return access_token


def graph_json(
    url: str,
    access_token: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    content_type: str | None = None,
    telemetry_context: dict[str, Any] | None = None,
    max_retries: int = 5,
    retry_base_seconds: float = 0.8,
) -> dict[str, Any]:
    method_upper = method.upper()
    _preflight_graph_file_call(url, method_upper)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {access_token}"}, data=body, method=method_upper)
    if body is not None:
        req.add_header("Content-Type", content_type or "application/octet-stream")
    renewed = False
    for attempt in range(max_retries + 1):
        graph_cooldown.wait_for_cooldown()
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                raw = resp.read()
                duration_ms = int((time.monotonic() - started) * 1000)
                try:
                    parsed_ok: dict[str, Any] | None = json.loads(raw) if raw else {}
                except ValueError:
                    parsed_ok = None
                _emit_graph_file_event(
                    _graph_file_event(
                        url=url,
                        method=method_upper,
                        status=int(getattr(resp, "status", 200) or 200),
                        success=True,
                        duration_ms=duration_ms,
                        telemetry_context=telemetry_context,
                        attempt=attempt + 1,
                        retries=attempt,
                        response=parsed_ok,
                    )
                )
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            status = int(exc.code or 0)
            if status == 401 and not renewed and access_token in _ISSUED_TOKENS:
                renewed = True
                _reset_token_cache()
                access_token = token()
                req.headers.pop("Authorization", None)
                req.add_header("Authorization", f"Bearer {access_token}")
                continue
            if _should_retry(status, method) and attempt < max_retries:
                retry_after = _parse_retry_after(exc.headers.get("Retry-After", "")) if exc.headers else None
                delay = retry_after if retry_after is not None else retry_base_seconds * (2**attempt)
                if status == 429:
                    graph_cooldown.record_429(delay)
                _emit_graph_file_event(
                    _graph_file_event(
                        url=url,
                        method=method_upper,
                        status=status,
                        success=False,
                        duration_ms=duration_ms,
                        failure_class="http_error",
                        telemetry_context=telemetry_context,
                        attempt=attempt + 1,
                        retries=attempt,
                    )
                )
                time.sleep(delay)
                continue
            _emit_graph_file_event(
                _graph_file_event(
                    url=url,
                    method=method_upper,
                    status=status,
                    success=False,
                    duration_ms=duration_ms,
                    failure_class="http_error",
                    telemetry_context=telemetry_context,
                    attempt=attempt + 1,
                    retries=attempt,
                )
            )
            raise
        except Exception:
            duration_ms = int((time.monotonic() - started) * 1000)
            _emit_graph_file_event(
                _graph_file_event(
                    url=url,
                    method=method_upper,
                    status=0,
                    success=False,
                    duration_ms=duration_ms,
                    failure_class="request_error",
                    telemetry_context=telemetry_context,
                    attempt=attempt + 1,
                    retries=attempt,
                )
            )
            raise


def _graph_post_json(
    url: str,
    access_token: str,
    body_dict: dict[str, Any],
    *,
    telemetry_context: dict[str, Any] | None = None,
    max_retries: int = 5,
    retry_base_seconds: float = 0.8,
) -> tuple[int, dict[str, Any]]:
    _preflight_graph_file_call(url, "POST")
    body = json.dumps(body_dict).encode()
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
        data=body,
        method="POST",
    )
    for attempt in range(max_retries + 1):
        graph_cooldown.wait_for_cooldown()
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                duration_ms = int((time.monotonic() - started) * 1000)
                try:
                    parsed_ok: dict[str, Any] | None = json.loads(raw) if raw else {}
                except ValueError:
                    parsed_ok = None
                _emit_graph_file_event(
                    _graph_file_event(
                        url=url,
                        method="POST",
                        status=int(getattr(resp, "status", 200) or 200),
                        success=True,
                        duration_ms=duration_ms,
                        telemetry_context=telemetry_context,
                        attempt=attempt + 1,
                        retries=attempt,
                        response=parsed_ok,
                    )
                )
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            status = int(exc.code or 0)
            raw = exc.read()
            parsed: dict[str, Any] = {}
            try:
                parsed = json.loads(raw)
            except Exception:
                pass
            if _should_retry(status, "POST") and attempt < max_retries:
                retry_after = _parse_retry_after(exc.headers.get("Retry-After", "")) if exc.headers else None
                delay = retry_after if retry_after is not None else retry_base_seconds * (2**attempt)
                if status == 429:
                    graph_cooldown.record_429(delay)
                _emit_graph_file_event(
                    _graph_file_event(
                        url=url,
                        method="POST",
                        status=status,
                        success=False,
                        duration_ms=duration_ms,
                        failure_class="http_error",
                        telemetry_context=telemetry_context,
                        attempt=attempt + 1,
                        retries=attempt,
                    )
                )
                time.sleep(delay)
                continue
            _emit_graph_file_event(
                _graph_file_event(
                    url=url,
                    method="POST",
                    status=status,
                    success=False,
                    duration_ms=duration_ms,
                    failure_class="http_error",
                    telemetry_context=telemetry_context,
                    attempt=attempt + 1,
                    retries=attempt,
                )
            )
            return exc.code, parsed


def graph_bytes(
    url: str,
    access_token: str,
    *,
    max_retries: int = 5,
    retry_base_seconds: float = 0.8,
    headers: dict[str, str] | None = None,
) -> bytes:
    raw = _fetch_graph_bytes(url, access_token, max_retries=max_retries, retry_base_seconds=retry_base_seconds, headers=headers)
    if not any(str(k).lower() == "range" for k in (headers or {})):
        try:
            import malware_scan

            name = urllib.parse.unquote(urllib.parse.urlsplit(url).path).removesuffix(":/content").rsplit("/", 1)[-1]
            malware_scan.ensure_clean(raw, name)
        except Exception:
            pass
    return raw


def _fetch_graph_bytes(
    url: str,
    access_token: str,
    *,
    max_retries: int = 5,
    retry_base_seconds: float = 0.8,
    headers: dict[str, str] | None = None,
) -> bytes:
    _preflight_graph_file_call(url, "GET")
    req = urllib.request.Request(url, headers={**(headers or {}), "Authorization": f"Bearer {access_token}"})
    for attempt in range(max_retries + 1):
        graph_cooldown.wait_for_cooldown()
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                raw = resp.read()
                duration_ms = int((time.monotonic() - started) * 1000)
                _emit_graph_file_event(
                    _graph_file_event(
                        url=url,
                        method="GET",
                        status=int(getattr(resp, "status", 200) or 200),
                        success=True,
                        duration_ms=duration_ms,
                        attempt=attempt + 1,
                        retries=attempt,
                    )
                )
                return raw
        except urllib.error.HTTPError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            status = int(exc.code or 0)
            if _should_retry(status, "GET") and attempt < max_retries:
                retry_after = _parse_retry_after(exc.headers.get("Retry-After", "")) if exc.headers else None
                delay = retry_after if retry_after is not None else retry_base_seconds * (2**attempt)
                if status == 429:
                    graph_cooldown.record_429(delay)
                _emit_graph_file_event(
                    _graph_file_event(
                        url=url,
                        method="GET",
                        status=status,
                        success=False,
                        duration_ms=duration_ms,
                        failure_class="http_error",
                        attempt=attempt + 1,
                        retries=attempt,
                    )
                )
                time.sleep(delay)
                continue
            _emit_graph_file_event(
                _graph_file_event(
                    url=url,
                    method="GET",
                    status=status,
                    success=False,
                    duration_ms=duration_ms,
                    failure_class="http_error",
                    attempt=attempt + 1,
                    retries=attempt,
                )
            )
            raise
        except Exception:
            duration_ms = int((time.monotonic() - started) * 1000)
            _emit_graph_file_event(
                _graph_file_event(
                    url=url,
                    method="GET",
                    status=0,
                    success=False,
                    duration_ms=duration_ms,
                    failure_class="request_error",
                    attempt=attempt + 1,
                    retries=attempt,
                )
            )
            raise


_DRIVE_IDS: dict[str, str] = {}
_DRIVE_IDS_LOCK = threading.Lock()


def _drive_id_once(url: str, access_token: str) -> str:
    with _DRIVE_IDS_LOCK:
        if url in _DRIVE_IDS:
            return _DRIVE_IDS[url]
    drive_id = str(graph_json(url, access_token)["id"])
    with _DRIVE_IDS_LOCK:
        _DRIVE_IDS[url] = drive_id
    return drive_id


def personal_drive_id(access_token: str) -> str:
    bootstrap_runtime_env()
    upn = require_env("GRAPH_MAILBOX_UPN")
    return _drive_id_once(f"{GRAPH}/users/{urllib.parse.quote(upn, safe='@')}/drive", access_token)


def shared_drive_id(access_token: str) -> str:
    site_id = os.environ.get("SHAREPOINT_CLIENT_FILES_SITE_ID", DEFAULT_SITE_ID).strip() or DEFAULT_SITE_ID
    return _drive_id_once(f"{GRAPH}/sites/{site_id}/drive", access_token)


_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_ENCODED_SEPARATOR_RE = re.compile(r"%(?:2e|2f|5c)", re.I)
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _onedrive_root_name() -> str:
    return os.environ.get("CASEFORGE_ONEDRIVE_ROOT_NAME", DEFAULT_ONEDRIVE_ROOT_NAME).strip() or DEFAULT_ONEDRIVE_ROOT_NAME


def _check_segment(part: str, path: str) -> None:
    if part.strip(".") == "" or _CONTROL_CHARS_RE.search(part) or _ENCODED_SEPARATOR_RE.search(part):
        raise ValueError(f"Unsafe OneDrive path segment {part!r} in {path!r}")


def safe_child_name(name: str) -> str:
    text = str(name or "").strip()
    if not text or "/" in text or "\\" in text or text.lower() == _onedrive_root_name().lower():
        raise ValueError(f"Unsafe OneDrive name {text!r}")
    _check_segment(text, text)
    return text


def join_child(parent: str, name: str) -> str:
    return f"{str(parent).rstrip('/')}/{safe_child_name(name)}"


def normalise_onedrive_path(path: str) -> GraphPath:
    original = path or ""
    cleaned = original.strip().strip('"').strip("'")
    cleaned = cleaned.replace("\\", "/")

    root_name = _onedrive_root_name()
    parts = [part for part in cleaned.split("/") if part]
    absolute = cleaned.startswith(("/", "~")) or bool(_WINDOWS_DRIVE_RE.match(cleaned))
    root_indexes = [i for i, part in enumerate(parts) if part.lower() == root_name.lower()]
    if root_indexes and (absolute or root_indexes[0] == 0):
        parts = parts[root_indexes[0] + 1 :]
    if any(part.lower() == root_name.lower() for part in parts):
        raise ValueError(f"OneDrive root name inside a path: {original!r}")
    for part in parts:
        _check_segment(part, original)
    cleaned = "/".join(parts)

    relative = cleaned.strip("/")
    drive_kind = "shared" if any(
        relative == prefix.rstrip("/") or relative.startswith(prefix) for prefix in SHARED_DRIVE_PREFIXES
    ) else "personal"
    return GraphPath(original=original, relative_path=relative, drive_kind=drive_kind)


def drive_id_for(path: GraphPath, access_token: str) -> str:
    return shared_drive_id(access_token) if path.drive_kind == "shared" else personal_drive_id(access_token)


def item_url(drive_id: str, relative_path: str) -> str:
    for part in relative_path.split("/"):
        if part:
            _check_segment(part, relative_path)
    encoded = urllib.parse.quote(relative_path.strip("/"), safe="/")
    return f"{GRAPH}/drives/{drive_id}/root:/{encoded}"


def metadata(path: str, access_token: str | None = None) -> dict[str, Any]:
    access_token = access_token or token()
    graph_path = normalise_onedrive_path(path)
    drive_id = drive_id_for(graph_path, access_token)
    payload = graph_json(item_url(drive_id, graph_path.relative_path), access_token)
    payload["_caseforge_graph_path"] = graph_path.__dict__
    payload["_caseforge_drive_id"] = drive_id
    return payload


def list_children(path: str, access_token: str | None = None) -> dict[str, Any]:
    access_token = access_token or token()
    graph_path = normalise_onedrive_path(path)
    drive_id = drive_id_for(graph_path, access_token)
    url = item_url(drive_id, graph_path.relative_path) + ":/children?$top=999"
    items: list[dict[str, Any]] = []
    while url:
        payload = graph_json(url, access_token)
        items.extend(payload.get("value", []))
        url = str(payload.get("@odata.nextLink") or "")
    return {
        "path": graph_path.__dict__,
        "drive_id": drive_id,
        "value": items,
    }


def list_child_folder_names(path: str, access_token: str | None = None) -> list[str]:
    listing = list_children(path, access_token)
    raw_items = listing.get("value", []) if isinstance(listing, dict) else []
    return sorted(str(it.get("name")) for it in raw_items if it.get("folder") and it.get("name"))


def search_in_folder(path: str, query: str, access_token: str | None = None) -> list[dict[str, Any]]:
    access_token = access_token or token()
    graph_path = normalise_onedrive_path(path)
    drive_id = drive_id_for(graph_path, access_token)
    escaped_query = query.replace("'", "''")
    encoded_query = urllib.parse.quote(escaped_query, safe="")
    url = item_url(drive_id, graph_path.relative_path) + f":/search(q='{encoded_query}')?$top=999"
    items: list[dict[str, Any]] = []
    while url:
        payload = graph_json(url, access_token)
        items.extend(payload.get("value", []))
        url = str(payload.get("@odata.nextLink") or "")
    return items


def download(path: str, output: Path, access_token: str | None = None) -> dict[str, Any]:
    access_token = access_token or token()
    graph_path = normalise_onedrive_path(path)
    drive_id = drive_id_for(graph_path, access_token)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(graph_bytes(item_url(drive_id, graph_path.relative_path) + ":/content", access_token))
    return {"path": graph_path.__dict__, "drive_id": drive_id, "output": str(output), "bytes": output.stat().st_size}


def create_link(
    path: str,
    *,
    link_type: str = "view",
    scope: str = "organization",
    access_token: str | None = None,
) -> dict[str, Any]:
    access_token = access_token or token()
    item = metadata(path, access_token)
    drive_id = item["_caseforge_drive_id"]
    item_id = item["id"]
    resp = create_link_by_ids(drive_id, item_id, link_type=link_type, scope=scope, access_token=access_token, item_name=path)
    return {"path": item.get("_caseforge_graph_path"), "webUrl": resp.get("webUrl", "")}


def create_link_by_ids(
    drive_id: str,
    item_id: str,
    *,
    link_type: str = "view",
    scope: str = "organization",
    access_token: str | None = None,
    item_name: str = "",
) -> dict[str, Any]:
    access_token = access_token or token()
    url = f"{GRAPH}/drives/{drive_id}/items/{item_id}/createLink"
    status, resp = _graph_post_json(
        url,
        access_token,
        {"type": link_type, "scope": scope},
        telemetry_context={"graph_action": "create_link", "item_kind": "file", "item_name": item_name},
    )
    if status not in (200, 201):
        raise RuntimeError(f"Graph createLink failed ({status}): {resp.get('error', {}).get('message', resp)}")
    return {"webUrl": resp.get("link", {}).get("webUrl", "")}


def short_link_for_item(item: dict[str, Any], *, access_token: str | None = None) -> str:
    drive_id = str((item.get("parentReference") or {}).get("driveId") or "")
    item_id = str(item.get("id") or "")
    if drive_id and item_id:
        try:
            resolved = create_link_by_ids(
                drive_id, item_id, access_token=access_token, item_name=str(item.get("name") or "")
            ).get("webUrl")
            if resolved:
                return str(resolved)
        except Exception:
            pass
    return str(item.get("webUrl") or "")


def short_link_for_path(path: str, *, access_token: str | None = None) -> str:
    if not path:
        return ""
    try:
        return str(create_link(path, access_token=access_token).get("webUrl") or "")
    except Exception:
        return ""


def convert_to_pdf(path: str, output: Path, access_token: str | None = None) -> dict[str, Any]:
    access_token = access_token or token()
    graph_path = normalise_onedrive_path(path)
    drive_id = drive_id_for(graph_path, access_token)
    output.parent.mkdir(parents=True, exist_ok=True)
    url = item_url(drive_id, graph_path.relative_path) + ":/content?format=pdf"
    output.write_bytes(graph_bytes(url, access_token))
    return {"path": graph_path.__dict__, "drive_id": drive_id, "output": str(output), "bytes": output.stat().st_size}


def _content_url(drive_id: str, relative_path: str, conflict_behavior: str) -> str:
    url = item_url(drive_id, relative_path) + ":/content"
    behavior = (conflict_behavior or "replace").strip().lower()
    if behavior and behavior != "replace":
        url += f"?@microsoft.graph.conflictBehavior={urllib.parse.quote(behavior)}"
    return url


SIMPLE_UPLOAD_MAX_BYTES = 4 * 1024 * 1024
LARGE_UPLOAD_CHUNK_BYTES = 10 * 1024 * 1024


class GraphUploadError(urllib.error.HTTPError, RuntimeError):

    def __init__(self, url: str, code: int, message: str) -> None:
        super().__init__(url, int(code or 0), message, None, None)


_CHUNK_RETRY_STATUSES = frozenset({408, 429})


def _create_upload_session(drive_id: str, relative_path: str, conflict_behavior: str, access_token: str) -> str:
    url = item_url(drive_id, relative_path) + ":/createUploadSession"
    status, resp = _graph_post_json(
        url,
        access_token,
        {"item": {"@microsoft.graph.conflictBehavior": (conflict_behavior or "replace").strip().lower()}},
        telemetry_context={
            "graph_action": "create_upload_session",
            "item_kind": "file",
            "item_name": relative_path,
            "parent_scope": _path_scope_from_path(relative_path.rpartition("/")[0]),
            "parent_path_hash": _sha(relative_path.rpartition("/")[0]),
        },
    )
    if status not in (200, 201):
        raise GraphUploadError(url, status, f"Graph createUploadSession failed ({status}): {resp.get('error', {}).get('message', resp)}")
    return resp["uploadUrl"]


def _upload_large(
    local_file: Path,
    drive_id: str,
    relative_path: str,
    conflict_behavior: str,
    access_token: str,
) -> dict[str, Any]:
    upload_url = _create_upload_session(drive_id, relative_path, conflict_behavior, access_token)
    total = local_file.stat().st_size
    result: dict[str, Any] = {}
    with local_file.open("rb") as fh:
        offset = 0
        while offset < total:
            chunk = fh.read(LARGE_UPLOAD_CHUNK_BYTES)
            chunk_len = len(chunk)
            end = offset + chunk_len - 1
            req = urllib.request.Request(
                upload_url,
                data=chunk,
                method="PUT",
                headers={
                    "Content-Length": str(chunk_len),
                    "Content-Range": f"bytes {offset}-{end}/{total}",
                },
            )
            last_exc: Exception | None = None
            for attempt in range(5):
                try:
                    with urllib.request.urlopen(req, timeout=120) as resp:
                        raw = resp.read()
                        result = json.loads(raw) if raw else {}
                    last_exc = None
                    break
                except urllib.error.HTTPError as exc:
                    code = int(exc.code or 0)
                    if 400 <= code < 500 and code not in _CHUNK_RETRY_STATUSES:
                        raise GraphUploadError(
                            item_url(drive_id, relative_path) + ":/content", code, f"Graph large-file chunk upload failed at byte {offset}: {exc}"
                        ) from exc
                    last_exc = exc
                    time.sleep(min(2 ** attempt, 20))
                except Exception as exc:
                    last_exc = exc
                    time.sleep(min(2 ** attempt, 20))
            if last_exc is not None:
                code = int(getattr(last_exc, "code", 0) or 0)
                raise GraphUploadError(
                    item_url(drive_id, relative_path) + ":/content", code, f"Graph large-file chunk upload failed at byte {offset}: {last_exc}"
                ) from last_exc
            offset += chunk_len
    _emit_graph_file_event(
        _graph_file_event(
            url=item_url(drive_id, relative_path) + ":/content", method="PUT", status=200, success=True,
            telemetry_context={"graph_action": "upload_file", "item_kind": "file", "item_name": relative_path.rsplit("/", 1)[-1]},
            response=result,
        )
    )
    return result


def upload(
    local_file: Path,
    destination: str,
    access_token: str | None = None,
    *,
    conflict_behavior: str = "fail",
) -> dict[str, Any]:
    access_token = access_token or token()
    graph_path = normalise_onedrive_path(destination)
    drive_id = drive_id_for(graph_path, access_token)
    if local_file.stat().st_size > SIMPLE_UPLOAD_MAX_BYTES:
        return _upload_large(local_file, drive_id, graph_path.relative_path, conflict_behavior, access_token)
    return graph_json(
        _content_url(drive_id, graph_path.relative_path, conflict_behavior),
        access_token,
        method="PUT",
        body=local_file.read_bytes(),
        telemetry_context={
            "graph_action": "upload_file",
            "item_kind": "file",
            "item_name": graph_path.relative_path,
            "parent_scope": _path_scope_from_path(graph_path.relative_path.rpartition("/")[0]),
            "parent_path_hash": _sha(graph_path.relative_path.rpartition("/")[0]),
        },
    )


def upload_text(
    content: str,
    destination: str,
    access_token: str | None = None,
    *,
    conflict_behavior: str = "fail",
) -> dict[str, Any]:
    access_token = access_token or token()
    graph_path = normalise_onedrive_path(destination)
    drive_id = drive_id_for(graph_path, access_token)
    return graph_json(
        _content_url(drive_id, graph_path.relative_path, conflict_behavior),
        access_token,
        method="PUT",
        body=str(content or "").encode("utf-8"),
        content_type="text/plain; charset=utf-8",
        telemetry_context={
            "graph_action": "upload_file",
            "item_kind": "file",
            "item_name": graph_path.relative_path,
            "parent_scope": _path_scope_from_path(graph_path.relative_path.rpartition("/")[0]),
            "parent_path_hash": _sha(graph_path.relative_path.rpartition("/")[0]),
        },
    )


def marked_name(name: str, marker: str, n: int = 1) -> str:
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext) > 8 or " " in ext:
        stem, ext = name, ""
    else:
        ext = "." + ext
    return f"{stem}-{marker}{'' if n <= 1 else f'-{n}'}{ext}"


def upload_never_replacing(
    local_file: Path,
    destination: str,
    access_token: str | None = None,
    *,
    marker: str,
    tries: int = 25,
) -> tuple[str, dict[str, Any]]:
    parent, _sep, name = destination.rpartition("/")
    last: urllib.error.HTTPError | None = None
    for n in range(0, tries + 1):
        candidate = destination if n == 0 else f"{parent}/{marked_name(name, marker, n)}" if parent else marked_name(name, marker, n)
        try:
            return candidate, upload(local_file, candidate, access_token, conflict_behavior="fail")
        except urllib.error.HTTPError as exc:
            if exc.code != 409:
                raise
            last = exc
    assert last is not None
    raise last


def move_item(source_path: str, target_path: str, access_token: str) -> dict[str, Any]:
    source_graph_path = normalise_onedrive_path(source_path)
    target_graph_path = normalise_onedrive_path(target_path)
    target_relative_check = target_graph_path.relative_path
    source_relative_check = source_graph_path.relative_path
    _locked_folder_check(source_relative_check, "Graph file move")
    _locked_folder_check(target_relative_check, "Graph file move")
    target_is_new_content = _path_scope_from_path(source_relative_check) != NMO_CAO_LABEL
    if (
        target_is_new_content
        and _path_scope_from_path(target_relative_check) == NMO_CAO_LABEL
        and not _graph_file_move_approved()
        and not _nmo_cao_exempt(target_relative_check)
    ):
        raise GraphFileSafetyError(_nmo_cao_move_blocked_message(target_relative_check))
    drive_id = drive_id_for(source_graph_path, access_token)
    source_meta = graph_json(item_url(drive_id, source_graph_path.relative_path), access_token)
    target_relative = target_graph_path.relative_path
    target_parent_relative, target_name = (
        target_relative.rsplit("/", 1) if "/" in target_relative else ("", target_relative)
    )
    target_parent_meta = (
        graph_json(item_url(drive_id, target_parent_relative), access_token) if target_parent_relative else {"id": None}
    )
    body = json.dumps({"parentReference": {"id": target_parent_meta["id"]}, "name": target_name}).encode("utf-8")
    _SINGLE_MOVE.active = same_matter_tree(source_relative_check, target_relative_check)
    source_parent = source_relative_check.rpartition("/")[0]
    try:
        return graph_json(
            f"{GRAPH}/drives/{drive_id}/items/{source_meta['id']}",
            access_token,
            method="PATCH",
            body=body,
            content_type="application/json",
            telemetry_context={
                "graph_action": "move" if source_parent != target_parent_relative else "rename",
                "item_kind": "folder" if "folder" in source_meta else "file",
                "old_path": source_relative_check,
                "new_path": target_relative,
                "old_name": source_relative_check.rsplit("/", 1)[-1],
                "item_name": target_name,
            },
        )
    finally:
        _SINGLE_MOVE.active = False


def delete_item(path: str, access_token: str) -> None:
    graph_path = normalise_onedrive_path(path)
    _locked_folder_check(graph_path.relative_path, "Graph file delete")
    drive_id = drive_id_for(graph_path, access_token)
    meta = graph_json(item_url(drive_id, graph_path.relative_path), access_token)
    graph_json(
        f"{GRAPH}/drives/{drive_id}/items/{meta['id']}",
        access_token,
        method="DELETE",
        telemetry_context={
            "graph_action": "delete",
            "item_kind": "folder" if "folder" in meta else "file",
            "old_path": graph_path.relative_path,
            "item_name": graph_path.relative_path.rsplit("/", 1)[-1],
        },
    )


_PROGRAM_USERS = frozenset({"", "sharepoint app", "system account"})


LITIGATION_BOOK_LABEL = "Clients-Litigation"
_DELETABLE_BOOK_LABELS = frozenset(label.lower() for label in (*LIVE_ROOT_LABELS, LITIGATION_BOOK_LABEL))


def _live_matter_item(relative: str) -> bool:
    parts = [p for p in str(relative or "").replace("\\", "/").split("/") if p]
    return (
        len(parts) > MATTER_TREE_SEGMENTS
        and parts[0].lower() == "company_data"
        and parts[1].lower().startswith("clients live files")
        and parts[2].lower() in _DELETABLE_BOOK_LABELS
        and parts[2].lower() != NMO_CAO_LABEL.lower()
    )


STRAY_LETTER_TEXTS = frozenset({"7ca36f3776f45d37e8df5540a96f2eb00e1af718cf7d21be437b8b3ea4645745"})


def _is_stray_letter_copy(drive_id: str, relative: str, access_token: str) -> bool:
    parts = [p for p in str(relative or "").replace("\\", "/").split("/") if p]
    inside_client = (
        len(parts) > MATTER_TREE_SEGMENTS
        and parts[0].lower() == "company_data"
        and parts[1].lower().startswith("clients live files")
        and parts[2].lower() == NMO_CAO_LABEL.lower()
    )
    if not inside_client or not parts[-1].lower().endswith(".docx"):
        return False
    try:
        content = graph_bytes(item_url(drive_id, relative) + ":/content", access_token)
        with zipfile.ZipFile(io.BytesIO(content)) as letter:
            return hashlib.sha256(letter.read("word/document.xml")).hexdigest() in STRAY_LETTER_TEXTS
    except (OSError, KeyError, zipfile.BadZipFile):
        return False


def saved_by_a_program(meta: dict[str, Any]) -> bool:
    modified_by = meta.get("lastModifiedBy") or {}
    user = str((modified_by.get("user") or {}).get("displayName") or "").strip().lower()
    app = str((modified_by.get("application") or {}).get("displayName") or "").strip().lower()
    return user in _PROGRAM_USERS or user == app


def _person_edit_is_recent(meta: dict[str, Any], now: dt.datetime | None = None) -> bool:
    import own_work_window

    if saved_by_a_program(meta):
        return False
    try:
        when = dt.datetime.fromisoformat(str(meta.get("lastModifiedDateTime") or "").replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    age = (now or dt.datetime.now(dt.timezone.utc)) - when
    return age < dt.timedelta(minutes=own_work_window.OWN_WORK_WINDOW_MINUTES)


def _item_hash(meta: dict[str, Any]) -> str:
    hashes = (meta.get("file") or {}).get("hashes") or {}
    return str(hashes.get("sha1Hash") or hashes.get("quickXorHash") or "")


def delete_recoverable(path: str, access_token: str, *, reason: str, by: str, not_emailed: bool) -> dict[str, Any]:
    if not str(reason or "").strip() or not str(by or "").strip():
        raise GraphFileSafetyError("A delete says who asked (--by) and why (--reason): both are logged.")
    if not not_emailed:
        raise GraphFileSafetyError(
            "A delete needs --not-emailed: the caller states this item was never sent by email (a sent document is the firm's "
            "record of what was sent and is never deleted this way)."
        )
    graph_path = normalise_onedrive_path(path)
    relative = graph_path.relative_path
    _locked_folder_check(relative, "Graph file delete")
    if not _live_matter_item(relative) and not _is_stray_letter_copy(drive_id_for(graph_path, access_token), relative, access_token):
        raise GraphFileSafetyError(
            f"{relative!r} is not inside one client's live matter folder. Only a single item there is deleted this way; "
            "a client folder, a book, NMO-CAO or anything else stays with the owner."
        )
    drive_id = drive_id_for(graph_path, access_token)
    meta = graph_json(item_url(drive_id, relative), access_token)
    if "folder" in meta and int((meta.get("folder") or {}).get("childCount") or 0) > 0:
        raise GraphFileSafetyError("That folder has items in it. Only a file or an empty folder is deleted this way.")
    if _person_edit_is_recent(meta):
        raise GraphFileSafetyError(
            "A person saved this item within the last hour, so it is theirs to remove. Leave it and tell the owner."
        )
    name = relative.rsplit("/", 1)[-1]
    parent_name = relative.rpartition("/")[0].rsplit("/", 1)[-1]
    context = {
        "graph_action": "delete_recoverable",
        "item_kind": "folder" if "folder" in meta else "file",
        "old_path": relative,
        "item_name": name,
        "reason": reason,
        "requested_by": by,
        "item_id": meta.get("id"),
        "item_size": meta.get("size"),
        "item_hash": _item_hash(meta),
    }
    _SINGLE_DELETE.active = True
    try:
        graph_json(f"{GRAPH}/drives/{drive_id}/items/{meta['id']}", access_token, method="DELETE", telemetry_context=context)
    finally:
        _SINGLE_DELETE.active = False
    bin_id = ""
    try:
        for row in list_recycle_bin(relative, access_token, name_contains=name, location_contains=parent_name, limit=10):
            if row.get("name") == name:
                bin_id = str(row.get("id") or "")
                break
    except Exception:
        bin_id = ""
    restore = (
        f"python3 graph_files.py recycle-restore {json.dumps(path)} {bin_id}"
        if bin_id
        else f"python3 graph_files.py recycle-list {json.dumps(path)} --name {json.dumps(name)}"
    )
    return {
        "deleted": relative,
        "item_id": meta.get("id"),
        "size": meta.get("size"),
        "hash": _item_hash(meta),
        "bin_id": bin_id,
        "restore_with": restore,
    }


def _signed_sibling(target_name: str, sibling_names: Iterable[str]) -> str:
    stem = target_name.rpartition(".")[0] or target_name
    key = " ".join(stem.lower().replace("-", " ").split()[:3])
    for sibling in sibling_names:
        low = " ".join(sibling.lower().replace("-", " ").split())
        if sibling != target_name and "signed" in low and key and key in low:
            return sibling
    return ""


_OFFICE_SUFFIXES = (".docx", ".dotx", ".xlsx", ".xltx", ".pptx", ".potx")


def same_content(local: Path, downloaded: Path) -> tuple[bool, str]:
    if local.read_bytes() == downloaded.read_bytes():
        return True, "identical bytes"
    if local.suffix.lower() not in _OFFICE_SUFFIXES:
        return False, "bytes differ"
    import zipfile

    try:
        mine, theirs = zipfile.ZipFile(local), zipfile.ZipFile(downloaded)
    except zipfile.BadZipFile:
        return False, "not a readable Office file"
    with mine, theirs:
        present = set(theirs.namelist())
        for name in mine.namelist():
            if name.endswith("/") or name.endswith(".rels") or name == "[Content_Types].xml" or name.startswith("docProps/"):
                continue
            if name not in present or mine.read(name) != theirs.read(name):
                return False, f"content part {name!r} differs"
    return True, "every content part identical (SharePoint rewrites the wrapper of Office files)"


def replace_file(local_file: Path, destination: str, access_token: str | None = None, *, reason: str, by: str) -> dict[str, Any]:
    access_token = access_token or token()
    if not str(reason or "").strip() or not str(by or "").strip():
        raise GraphFileSafetyError("A replace says who asked (--by) and why (--reason): both are logged.")
    graph_path = normalise_onedrive_path(destination)
    relative = graph_path.relative_path
    _locked_folder_check(relative, "Graph file replace")
    drive_id = drive_id_for(graph_path, access_token)
    try:
        meta = graph_json(item_url(drive_id, relative), access_token)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise GraphFileSafetyError("There is nothing at that path to replace; a plain upload adds a new file.") from exc
        raise
    if "file" not in meta:
        raise GraphFileSafetyError("That path is a folder, not a file.")
    if _person_edit_is_recent(meta):
        raise GraphFileSafetyError("A person saved this file within the last hour, so it is theirs. Leave it and tell the owner.")
    parent = destination.rpartition("/")[0]
    names = [str(i.get("name") or "") for i in list_children(parent, access_token).get("value", []) if "file" in i]
    signed = _signed_sibling(relative.rsplit("/", 1)[-1], names)
    if signed:
        raise GraphFileSafetyError(
            f"{signed!r} sits beside it and looks like the signed copy. A signed copy is never swapped: add the new file "
            "beside it with --add-beside."
        )
    wanted = hashlib.sha256(local_file.read_bytes()).hexdigest()
    result = upload(local_file, destination, access_token, conflict_behavior="replace")
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        back = Path(tmp) / "check"
        download(destination, back, access_token)
        verified, how = same_content(local_file, back)
    versions = 0
    try:
        versions = len(graph_json(f"{GRAPH}/drives/{drive_id}/items/{meta['id']}/versions", access_token).get("value", []))
    except Exception:
        versions = 0
    _emit_graph_file_event(_graph_file_event(
        url=item_url(drive_id, relative), method="PUT", status=200, success=verified, phase="replace_verified",
        telemetry_context={
            "graph_action": "replace_file", "item_kind": "file", "old_path": relative,
            "item_name": relative.rsplit("/", 1)[-1], "reason": reason, "requested_by": by,
            "item_id": meta.get("id"), "item_size": local_file.stat().st_size, "item_hash": _item_hash(meta),
        },
    ))
    return {
        "replaced": relative,
        "item_id": result.get("id"),
        "bytes": local_file.stat().st_size,
        "sha256": wanted,
        "verified_by_download": verified,
        "verified_how": how,
        "versions_kept": versions,
    }


_GRAPH_BETA = "https://graph.microsoft.com/beta"


def _recycle_bin_site_id(drive_id: str, access_token: str) -> str:
    root = graph_json(f"{_GRAPH_BETA}/drives/{drive_id}/root?$select=sharepointIds", access_token)
    site_id = str((root.get("sharepointIds") or {}).get("siteId") or "")
    if not site_id:
        raise GraphFileSafetyError("The drive has no SharePoint site, so it has no recycle bin to read.")
    return site_id


def list_recycle_bin(
    path: str,
    access_token: str,
    *,
    name_contains: str = "",
    location_contains: str = "",
    limit: int = 50,
    max_pages: int = 100,
) -> list[dict[str, Any]]:
    drive_id = drive_id_for(normalise_onedrive_path(path), access_token)
    site_id = _recycle_bin_site_id(drive_id, access_token)
    url: str | None = f"{_GRAPH_BETA}/sites/{site_id}/recycleBin/items"
    want_name, want_loc = name_contains.lower(), location_contains.lower()
    found: list[dict[str, Any]] = []
    pages = 0
    while url and pages < max_pages and len(found) < limit:
        page = graph_json(url, access_token)
        pages += 1
        for item in page.get("value", []):
            name = str(item.get("name") or item.get("title") or "")
            where = str(item.get("deletedFromLocation") or "")
            if want_name and want_name not in name.lower():
                continue
            if want_loc and want_loc not in where.lower():
                continue
            found.append({
                "id": item.get("id"),
                "name": name,
                "size": item.get("size"),
                "deleted": item.get("deletedDateTime"),
                "from": where,
                "by": ((item.get("deletedBy") or {}).get("user") or {}).get("displayName"),
            })
            if len(found) >= limit:
                break
        url = page.get("@odata.nextLink")
    return found


def restore_recycle_item(path: str, bin_id: str, access_token: str) -> dict[str, Any]:
    drive_id = drive_id_for(normalise_onedrive_path(path), access_token)
    site_id = _recycle_bin_site_id(drive_id, access_token)
    match = [i for i in list_recycle_bin(path, access_token, limit=10**6) if i["id"] == bin_id]
    if not match:
        raise GraphFileSafetyError("That id is not in the recycle bin (list it again; ids are the bin's own).")
    origin = str(match[0]["from"] or "")
    marker = "Shared Documents/"
    relative = origin.split(marker, 1)[1] if marker in origin else origin
    _locked_folder_check(f"{relative}/{match[0]['name']}", "Recycle-bin restore")
    try:
        graph_json(
            f"{_GRAPH_BETA}/sites/{site_id}/recycleBin/items/restore",
            access_token,
            method="POST",
            body=json.dumps({"ids": [bin_id]}).encode("utf-8"),
            content_type="application/json",
            telemetry_context={"graph_action": "restore", "item_kind": "file", "old_path": relative, "item_name": match[0]["name"]},
        )
    except json.JSONDecodeError:
        pass
    still = [i for i in list_recycle_bin(path, access_token, name_contains=match[0]["name"], limit=10**6) if i["id"] == bin_id]
    if still:
        raise GraphFileSafetyError(
            f"{match[0]['name']} is still in the recycle bin: Graph did not restore it. If its folder was deleted too, "
            "restore that folder first (recycle-list --name <folder>), then this item."
        )
    return {"restored": match[0]["name"], "to": relative}



_STANDARD_SUBFOLDERS = [
    "Lexcel-Docs",
    "Client's-Docs",
    "Correspondence-with-Client",
    "Correspondence-with-Counsel",
    "Correspondence-with-Court",
    "Correspondence-with-LAA",
    "Correspondence-with-Other-Side",
    "Correspondence-with-Process-Server",
    "Invoices-and-Fee-Notes",
    "LAA-Billing",
    "LAA-Evidence",
    "Other-Side's-Docs",
    "Preliminary-Docs",
]


def standard_folder_key(name: str) -> str:
    key = re.sub(r"[\s\-_'\u2019]+", "", str(name or "")).lower()
    return re.sub(r"^correspondences", "correspondence", key)




class FolderKind(NamedTuple):

    kind: str = ""
    code: str = ""
    date: dt.date | None = None
    suffix: str = ""

    def __bool__(self) -> bool:
        return bool(self.kind)


_FOLDER_CODE = r"(?: (?:\((?P<pcode>[a-z]+(?: (?:nmo|oo|cao|pso|sio|fla|ca))*)\)|(?P<bcode>nmo|oo|cao|pso|sio|fla|ca)(?= |$)))?"
_FOLDER_BASES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(rf"(?:{pattern})(?= |$)"))
    for kind, pattern in (
        ("court_orders", rf"court orders{_FOLDER_CODE}"),
        ("correspondence_court", r"correspondences? with (?:the )?court|court docs and correspondences?"),
        ("correspondence_client", r"correspondences? with (?:the )?client"),
        ("correspondence_counsel", r"correspondences? with counsel"),
        ("correspondence_laa", r"correspondences? with (?:the )?laa|laa correspondences?"),
        ("correspondence_other_side", r"correspondences? with (?:the )?other side"),
        ("correspondence_process_server", r"correspondences? with (?:the )?process server"),
        ("correspondence_other", r"correspondences? with \S+"),
        ("correspondence_general", r"correspondences?"),
        ("attendance_notes", rf"attendance(?: notes?)?{_FOLDER_CODE}"),
        ("preliminary_docs", r"preliminary doc(?:ument)?s"),
        ("clients_docs", r"clients doc(?:ument)?s"),
        ("other_sides_docs", r"other sides doc(?:ument)?s"),
        ("laa_evidence", r"laa evidence"),
        ("laa_billing", r"laa billing"),
        ("case_file_summary", r"case file summar(?:y|ies)"),
        ("invoices", r"invoices? and fee notes?"),
        ("lexcel_docs", r"lexcel docs"),
    )
)
_HEARING_FOLDER_ISO = re.compile(r"(\d{4}) (\d{2}) (\d{2}) hearing(?= |$)")
_HEARING_FOLDER_UK = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})[ .]hearing(?= |$)")


def _folder_words(name: str) -> str:
    return re.sub(r"[\s\-_]+", " ", re.sub(r"['\u2019`]", "", str(name or "")).lower()).strip()


def _year_first_hearing_folder(name: str) -> FolderKind | None:
    from hearing_calendar import hearing_dates

    found = hearing_dates.year_first_start(name)
    if found is None:
        return None
    return FolderKind("hearing", "", found[0], _folder_words(found[1]))


def _multi_day_hearing_folder(name: str) -> FolderKind | None:
    from hearing_calendar import hearing_dates

    found = hearing_dates.label_start(name)
    if found is None:
        return None
    day, rest = found
    words = _folder_words(rest)
    if not re.match(r"hearing(?= |$)", words):
        return None
    return FolderKind("hearing", "", day, words[len("hearing"):].strip())


def _parse_folder_words(words: str) -> FolderKind:
    for pattern, order in ((_HEARING_FOLDER_ISO, (1, 2, 3)), (_HEARING_FOLDER_UK, (3, 2, 1))):
        found = pattern.match(words)
        if found:
            year, month, day = (int(found.group(i)) for i in order)
            try:
                date = dt.date(year + 2000 if year < 100 else year, month, day)
            except ValueError:
                return FolderKind()
            return FolderKind("hearing", "", date, words[found.end():].strip())
    words = re.sub(r"^\d{1,3}\. ?", "", words)
    for kind, pattern in _FOLDER_BASES:
        found = pattern.match(words)
        if found:
            groups = found.groupdict()
            code = (groups.get("pcode") or groups.get("bcode") or "").upper().replace(" ", "-")
            return FolderKind(kind, code, None, words[found.end():].strip())
    return FolderKind()


def folder_kind(name: str, surname: str | Iterable[str] | None = None) -> FolderKind:
    words = _folder_words(name)
    loose = _year_first_hearing_folder(name) or _multi_day_hearing_folder(name) or _parse_folder_words(words)
    if surname is None or loose.kind == "hearing":
        return loose
    wanted = [_folder_words(s) for s in ([surname] if isinstance(surname, str) else surname)]
    for mine in [w for w in wanted if w]:
        if words.endswith(" " + mine):
            found = _parse_folder_words(words[: -len(mine)].strip())
            if found and (not found.suffix or found.kind == "correspondence_other"):
                return found._replace(suffix=mine)
        dotted = re.search(r"\s(?:[^\s.]+\.)+" + re.escape(mine) + r"$", words)
        if dotted:
            found = _parse_folder_words(words[: dotted.start()].strip())
            if found and (not found.suffix or found.kind == "correspondence_other"):
                return found._replace(suffix=mine)
    return loose if loose and not loose.suffix else FolderKind()


def _one_letter_apart(a: str, b: str) -> bool:
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1 :] == short for i in range(len(long_)))


def near_surnames(surname: str, names: Iterable[str]) -> list[str]:
    mine = _folder_words(surname).upper()
    if len(mine) < 5:
        return []
    width = len(mine.split())
    found: list[str] = []
    for name in names:
        last = " ".join(_folder_words(str(name)).upper().split()[-width:])
        if len(last) >= 5 and last[0] == mine[0] and _one_letter_apart(mine, last) and last not in found:
            found.append(last)
    return found


def same_kind_folder(name: str, have: Iterable[str], surname: str | Iterable[str]) -> str:
    kind = folder_kind(name, surname).kind
    if kind in ("", "attendance_notes", "court_orders", "hearing", "correspondence_other", "correspondence_general"):
        return ""
    return next(iter(folders_of_kind(have, kind, surname)), "")


def folders_of_kind(names: Iterable[str], kind: str, surname: str | Iterable[str] | None = None) -> list[str]:
    return [n for n in names if folder_kind(n, surname).kind == kind]


def folder_for_kind(names: Iterable[str], kind: str, surname: str, canonical: str) -> str:
    names = [str(n) for n in names]
    exact = [n for n in names if n.lower() == canonical.lower()]
    if exact:
        return exact[0]
    found = folders_of_kind(names, kind, surname)
    return found[0] if len(found) == 1 else canonical


CLIENT_FOLDER_LAYOUT_PATH = firm_pack.path("runtime-data", "client-folder-layout.json")


def counsel_folder_bases() -> tuple[str, ...]:
    bases = [base for base in _STANDARD_SUBFOLDERS if "counsel" in base.lower()]
    bases += [base.replace("Correspondence-", "Correspondences-", 1) for base in bases if base.startswith("Correspondence-")]
    try:
        layout = json.loads(CLIENT_FOLDER_LAYOUT_PATH.read_text(encoding="utf-8"))
        bases += [
            str(row).split("/")[-1].replace("-{SURNAME}", "")
            for row in layout.get("folders", [])
            if "counsel" in str(row).lower()
        ]
    except (OSError, ValueError, AttributeError):
        pass
    return tuple(dict.fromkeys(bases))


def find_counsel_folder(names: list[str], surnames: list[str]) -> str:
    mine = [s for s in surnames if str(s or "").strip()]
    exact = [n for n in names if (found := folder_kind(n, mine)).kind == "correspondence_counsel" and found.suffix] if mine else []
    if exact:
        return exact[0]
    loose = folders_of_kind(names, "correspondence_counsel")
    return loose[0] if len(loose) == 1 else ""


_ATTENDANCE_ORDER_TYPES = ("NMO", "OO", "CAO", "PSO", "SIO")
from agwu.folder_index import FOLDER_CODE_OF as _ORDER_FOLDER_CODE


def _attendance_note_folders(surname: str, order_types: list[str] | None) -> list[str]:
    if order_types is None:
        return [f"Attendance-Notes-{surname}"]
    seen: list[str] = []
    for order_type in order_types:
        code = _ORDER_FOLDER_CODE.get(str(order_type or "").strip().upper())
        if code and code not in seen:
            seen.append(code)
    return [f"Attendance-Notes-({code})-{surname}" for code in seen]


def _court_order_folders(surname: str, order_types: list[str] | None) -> list[str]:
    return [name.replace("Attendance-Notes-", "Court-Orders-", 1) for name in _attendance_note_folders(surname, order_types)]


SAME_PERSON_FIRST_NAME_SCORE = 80
_FOLDER_NAME_SUFFIX_RE = re.compile(r"\([^)]*\)|\s+-\s+.*$")


def _name_words(name: str) -> list[str]:
    return re.sub(r"[^a-z\s]", " ", _FOLDER_NAME_SUFFIX_RE.sub(" ", str(name or "")).lower()).split()


def _first_names_close(a: str, b: str) -> bool:
    if a == b:
        return True
    try:
        from rapidfuzz import fuzz

        return fuzz.ratio(a, b) >= SAME_PERSON_FIRST_NAME_SCORE
    except Exception:
        return False


def _same_person_folder(folder_name: str, client_name: str, surname: str) -> bool:
    existing, client = _name_words(folder_name), _name_words(client_name)
    if len(existing) < 2 or len(client) < 2:
        return False
    surname_words = {w for w in client[1:]} | {w for w in _name_words(surname)}
    if not (set(existing[1:]) & surname_words):
        return False
    return _first_names_close(existing[0], client[0])


def _find_existing_client_folder(
    parent_path: str, folder_name: str, surname: str, access_token: str | None = None
) -> dict[str, Any] | None:
    access_token = access_token or token()
    target_name = _normalise_folder_key(folder_name)
    try:
        listing = list_children(parent_path, access_token=access_token)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    variant_hit: dict[str, Any] | None = None
    for item in listing.get("value", []):
        if "folder" not in item:
            continue
        name = str(item.get("name") or "")
        if _normalise_folder_key(name) == target_name:
            return item
        if variant_hit is None and _same_person_folder(name, folder_name, surname):
            variant_hit = item
    return variant_hit


def _normalise_folder_key(name: str) -> str:
    return re.sub(r"[\s\-_]+", " ", str(name or "")).strip().lower()


def create_folder(parent_path: str, folder_name: str, access_token: str | None = None) -> dict[str, Any]:
    access_token = access_token or token()
    graph_path = normalise_onedrive_path(parent_path)
    _locked_folder_check(f"{graph_path.relative_path}/{folder_name}", "Graph folder create")
    drive_id = drive_id_for(graph_path, access_token)
    root_url = f"{GRAPH}/drives/{drive_id}/root" if not graph_path.relative_path.strip("/") \
        else item_url(drive_id, graph_path.relative_path)
    parent_meta = graph_json(root_url, access_token)
    parent_id = parent_meta["id"]
    url = f"{GRAPH}/drives/{drive_id}/items/{parent_id}/children"
    status, resp = _graph_post_json(
        url,
        access_token,
        {
            "name": folder_name,
            "folder": {},
            "@microsoft.graph.conflictBehavior": "fail",
        },
        telemetry_context={
            "graph_action": "create_folder",
            "item_kind": "folder",
            "item_name": folder_name,
            "parent_scope": _path_scope_from_path(graph_path.relative_path),
            "parent_path_hash": _sha(graph_path.relative_path),
        },
    )
    if status == 409:
        error_code = resp.get("error", {}).get("code", "")
        if error_code == "nameAlreadyExists":
            raise RuntimeError(f"Folder already exists: {folder_name}")
    if status not in (200, 201):
        raise RuntimeError(f"Graph folder creation failed ({status}): {resp.get('error', {}).get('message', resp)}")
    return resp


def create_client_folder(
    parent_path: str,
    folder_name: str,
    surname: str,
    order_types: list[str] | None = None,
    access_token: str | None = None,
    use_existing: bool = False,
    folder_map: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    import folder_map as folder_map_module

    access_token = access_token or token()
    if order_types is not None and NMO_CAO_LABEL.lower() not in parent_path.lower():
        order_types = None
    surname_upper = surname.upper()
    _locked_folder_check(f"{normalise_onedrive_path(parent_path).relative_path}/{folder_name}", "Graph client folder create")

    existing = _find_existing_client_folder(parent_path, folder_name, surname_upper, access_token=access_token)
    adopted = existing is not None
    if adopted:
        exact = _normalise_folder_key(str(existing.get("name") or "")) == _normalise_folder_key(folder_name)
        if not (use_existing and exact):
            hint = (
                "Not creating a duplicate — resolve the naming conflict or use the existing folder."
                if not use_existing
                else "--use-existing only adopts a folder with exactly this name; resolve the naming conflict by hand."
            )
            raise ClientFolderExists(
                f"A folder for this client already exists: "
                f"{parent_path.rstrip('/')}/{existing.get('name')} (id={existing.get('id')}). {hint}"
            )
        root = existing
    else:
        root = create_folder(parent_path, folder_name, access_token=access_token)
    root_id: str = root["id"]
    drive_id: str = (root.get("parentReference") or {}).get("driveId") or drive_id_for(
        normalise_onedrive_path(parent_path), access_token
    )
    root_file_names: set[str] = set()
    root_folder_ids: dict[str, str] = {}
    if adopted:
        root_children = list_children(f"{parent_path.rstrip('/')}/{folder_name}", access_token=access_token)
        root_file_names = {str(i.get("name") or "").lower() for i in root_children.get("value", []) if "file" in i}
        root_folder_ids = {
            str(i.get("name") or "").lower(): str(i.get("id") or "")
            for i in root_children.get("value", [])
            if "folder" in i
        }
    upload_kwargs: dict[str, Any] = {"conflict_behavior": "fail"} if adopted else {}

    results: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    errors: list[str] = []

    def _make_subfolder(parent_id: str, name: str, label: str) -> str | None:
        url = f"{GRAPH}/drives/{drive_id}/items/{parent_id}/children"
        status, resp = _graph_post_json(
            url,
            access_token,
            {
                "name": name,
                "folder": {},
                "@microsoft.graph.conflictBehavior": "fail",
            },
            telemetry_context={
                "graph_action": "create_folder",
                "item_kind": "folder",
                "item_name": name,
                "parent_item_hash": _sha(parent_id),
            },
        )
        if status in (200, 201):
            results.append({"name": label, "id": resp.get("id"), "webUrl": resp.get("webUrl")})
            return resp.get("id")
        code = resp.get("error", {}).get("code", "")
        if status == 409 and code == "nameAlreadyExists":
            results.append({"name": label, "id": None, "webUrl": None, "note": "already exists"})
            if parent_id == root_id:
                return root_folder_ids.get(name.lower()) or None
        else:
            errors.append(f"{label}: {status} {resp.get('error', {}).get('message', '')}")
        return None

    entries = folder_map if folder_map is not None else folder_map_module.current_entries()
    kinds_there = {folder_kind(name).kind for name in root_folder_ids}
    there_keys = [standard_folder_key(name) for name in root_folder_ids]
    default_kinds = {standard_folder_key("Attendance-Notes"): "attendance_notes", standard_folder_key("Court-Orders"): "court_orders"}
    entries = [
        e for e in entries
        if not (e.get("per_order") and (default_kinds.get(standard_folder_key(e["name"])) in kinds_there
                                         or any(k.startswith(standard_folder_key(e["name"])) for k in there_keys)))
    ]
    already = {standard_folder_key(name): name for name in root_folder_ids}
    for subfolder_name in folder_map_module.folder_names(surname_upper, order_types, entries):
        if standard_folder_key(subfolder_name) in already or same_kind_folder(
            subfolder_name, root_folder_ids, [surname_upper, *near_surnames(surname_upper, root_folder_ids)]
        ):
            results.append({"name": subfolder_name, "id": None, "webUrl": None, "note": "already exists"})
            continue
        _make_subfolder(root_id, subfolder_name, subfolder_name)

    return {
        "root": {"name": folder_name, "id": root_id, "webUrl": root.get("webUrl")},
        "subfolders": results,
        "files": files,
        "errors": errors,
        "adopted": adopted,
    }


def _cmd_create_folder(args: argparse.Namespace) -> int:
    result = create_folder(args.parent_path, args.folder_name)
    print(json.dumps({"id": result.get("id"), "webUrl": result.get("webUrl"), "name": result.get("name")}, indent=2))
    return 0


def _cmd_recycle_list(args: argparse.Namespace) -> int:
    items = list_recycle_bin(args.path, token(), name_contains=args.name or "", location_contains=args.folder or "", limit=args.limit)
    print(json.dumps({"items": items}, indent=2))
    return 0


def _cmd_recycle_restore(args: argparse.Namespace) -> int:
    print(json.dumps(restore_recycle_item(args.path, args.id, token()), indent=2))
    return 0


def _cmd_move(args: argparse.Namespace) -> int:
    result = move_item(args.source, args.target, token())
    print(json.dumps({"id": result.get("id"), "name": result.get("name"), "webUrl": result.get("webUrl")}, indent=2))
    return 0


def _cmd_create_client_folder(args: argparse.Namespace) -> int:
    order_types = args.order_types or None
    result = create_client_folder(
        args.parent_path,
        args.folder_name,
        args.surname,
        order_types=order_types,
        use_existing=args.use_existing,
    )
    if result["errors"]:
        for err in result["errors"]:
            print(f"WARNING: {err}", file=sys.stderr)
    print(json.dumps({
        "root": result["root"],
        "adopted_existing": result["adopted"],
        "subfolders_created": sum(1 for s in result["subfolders"] if not s.get("note")),
        "subfolders_already_present": sum(1 for s in result["subfolders"] if s.get("note")),
        "files_created": sum(1 for f in result.get("files") or [] if not f.get("note")),
        "errors": len(result["errors"]),
    }, indent=2))
    return 1 if result["errors"] else 0


def _cmd_normalise(args: argparse.Namespace) -> int:
    print(json.dumps(normalise_onedrive_path(args.path).__dict__, indent=2))
    return 0


def _cmd_meta(args: argparse.Namespace) -> int:
    print(json.dumps(metadata(args.path), indent=2, ensure_ascii=False))
    return 0


def _cmd_create_link(args: argparse.Namespace) -> int:
    print(json.dumps(create_link(args.path, link_type=args.type, scope=args.scope), indent=2, ensure_ascii=False))
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    payload = list_children(args.path)
    rows = [
        {
            "name": item.get("name"),
            "id": item.get("id"),
            "type": "folder" if item.get("folder") else "file",
            "webUrl": item.get("webUrl"),
        }
        for item in payload["value"]
    ]
    print(json.dumps({"path": payload["path"], "items": rows}, indent=2, ensure_ascii=False))
    return 0


def _cmd_download(args: argparse.Namespace) -> int:
    print(json.dumps(download(args.path, Path(args.output)), indent=2, ensure_ascii=False))
    return 0


def _cmd_convert_to_pdf(args: argparse.Namespace) -> int:
    print(json.dumps(convert_to_pdf(args.path, Path(args.output)), indent=2, ensure_ascii=False))
    return 0


def _cmd_upload(args: argparse.Namespace) -> int:
    local = Path(args.local_file)
    if args.replace and args.add_beside:
        raise SystemExit("Choose one: --replace swaps the file, --add-beside keeps it and adds the new one next to it.")
    if args.replace:
        result = replace_file(local, args.destination, token(), reason=args.reason, by=args.by)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["verified_by_download"] else 1
    if args.add_beside:
        saved, item = upload_never_replacing(local, args.destination, token(), marker=args.marker)
        print(json.dumps({"saved_as": saved, "id": item.get("id")}, indent=2, ensure_ascii=False))
        return 0
    print(json.dumps(upload(local, args.destination), indent=2, ensure_ascii=False))
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    print(json.dumps(
        delete_recoverable(args.path, token(), reason=args.reason, by=args.by, not_emailed=args.not_emailed),
        indent=2, ensure_ascii=False,
    ))
    return 0


def _cmd_lookup(args: argparse.Namespace) -> int:
    import subprocess, sys
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "graph_index.py"), "lookup", args.name]
        + (["--folders"] if args.folders else [])
        + ["--limit", str(args.limit)],
        capture_output=False,
        timeout=120,
    )
    return result.returncode


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="CaseForge Graph file helper for OneDrive/SharePoint paths.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_norm = sub.add_parser("normalise", help="Normalise a pasted OneDrive path without calling Graph.")
    p_norm.add_argument("path")
    p_norm.set_defaults(func=_cmd_normalise)

    p_meta = sub.add_parser("meta", help="Fetch Graph metadata for a path.")
    p_meta.add_argument("path")
    p_meta.set_defaults(func=_cmd_meta)

    p_link = sub.add_parser("create-link", help="Short SharePoint share link for an existing file path.")
    p_link.add_argument("path")
    p_link.add_argument("--type", choices=("view", "edit"), default="view")
    p_link.add_argument("--scope", choices=("organization", "anonymous"), default="organization")
    p_link.set_defaults(func=_cmd_create_link)

    p_list = sub.add_parser("list", help="List children of a folder path.")
    p_list.add_argument("path")
    p_list.set_defaults(func=_cmd_list)

    p_down = sub.add_parser("download", help="Download a file path.")
    p_down.add_argument("path")
    p_down.add_argument("--output", required=True)
    p_down.set_defaults(func=_cmd_download)

    p_pdf = sub.add_parser("convert-to-pdf", help="Server-side Office->PDF conversion of a file path (Graph, no local renderer).")
    p_pdf.add_argument("path")
    p_pdf.add_argument("--output", required=True)
    p_pdf.set_defaults(func=_cmd_convert_to_pdf)

    p_up = sub.add_parser(
        "upload",
        help="Upload local bytes to a OneDrive/Graph destination path. Never replaces by default (a taken name answers 409).",
    )
    p_up.add_argument("local_file")
    p_up.add_argument("destination")
    p_up.add_argument("--replace", action="store_true", help="Swap the one existing file, verified by download-back; needs --by and --reason. Refused for a Billed or locked folder, a file a person saved in the last hour, or a signed copy beside it.")
    p_up.add_argument("--add-beside", action="store_true", help="Keep the existing file and save this one next to it as <name>-<marker>.")
    p_up.add_argument("--marker", default="v2.0", help="With --add-beside: the word added to the new file's name (default v2.0).")
    p_up.add_argument("--by", default="", help="With --replace: who asked (logged).")
    p_up.add_argument("--reason", default="", help="With --replace: why (logged).")
    p_up.set_defaults(func=_cmd_upload)

    p_del = sub.add_parser(
        "delete",
        help="Delete ONE file (or empty folder) inside one client's live matter folder to the recycle bin, logged, with the restore command. Never a purge.",
    )
    p_del.add_argument("path", help="OneDrive path of the item.")
    p_del.add_argument("--by", required=True, help="Who asked (logged).")
    p_del.add_argument("--reason", required=True, help="Why (logged).")
    p_del.add_argument("--not-emailed", action="store_true", help="You state this item was never sent by email (logged). Required.")
    p_del.set_defaults(func=_cmd_delete)

    p_cf = sub.add_parser("create-folder", help="Create a single folder under a parent path.")
    p_cf.add_argument("parent_path", help="OneDrive path of the parent folder.")
    p_cf.add_argument("folder_name", help="Name for the new folder.")
    p_cf.set_defaults(func=_cmd_create_folder)

    p_move = sub.add_parser("move", help="Move or rename one item inside a single client's matter folder (logged). Anything wider is blocked.")
    p_move.add_argument("source")
    p_move.add_argument("target")
    p_move.set_defaults(func=_cmd_move)

    p_rl = sub.add_parser("recycle-list", help="List the site's recycle bin (read only). Filter with --name and --folder; ids are the bin's own.")
    p_rl.add_argument("path", help="Any OneDrive path on the drive (picks the site), e.g. Company_Data.")
    p_rl.add_argument("--name", help="File or folder name contains this.")
    p_rl.add_argument("--folder", help="Deleted-from folder contains this.")
    p_rl.add_argument("--limit", type=int, default=50)
    p_rl.set_defaults(func=_cmd_recycle_list)

    p_rr = sub.add_parser("recycle-restore", help="Put one recycle-bin item back where it was deleted from (id from recycle-list).")
    p_rr.add_argument("path", help="Any OneDrive path on the drive, e.g. Company_Data.")
    p_rr.add_argument("id", help="The bin id from recycle-list.")
    p_rr.set_defaults(func=_cmd_recycle_restore)

    p_ccf = sub.add_parser("create-client-folder", help="Create the standard client matter folder structure.")
    p_ccf.add_argument("parent_path", help="OneDrive path of the parent (e.g. Clients - NMO-CAO).")
    p_ccf.add_argument("folder_name", help="Full client name, e.g. 'Jane Doe' — no '- referrer' or other source suffix; live matters use the plain name.")
    p_ccf.add_argument("surname", help="Client surname in capitals, used for subfolder names.")
    p_ccf.add_argument(
        "--order-types",
        nargs="+",
        metavar="TYPE",
        help="Order types sought (NMO, OO, CAO, PSO, SIO). Accepted for future use; both Attendance-NMO and Attendance-CAO folders are always created regardless.",
    )
    p_ccf.add_argument(
        "--use-existing",
        action="store_true",
        help="Add the standard structure inside a client folder that already exists (exact name match only). Only adds; existing files and folders are left alone.",
    )
    p_ccf.set_defaults(func=_cmd_create_client_folder)

    p_lookup = sub.add_parser("lookup", help="Search the local OneDrive index (run graph_index.py refresh first).")
    p_lookup.add_argument("name", help="Name or path substring to search.")
    p_lookup.add_argument("--folders", action="store_true", help="Return folders only.")
    p_lookup.add_argument("--limit", type=int, default=20, help="Max results.")
    p_lookup.set_defaults(func=_cmd_lookup)

    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
