
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.server
import json
import math
import os
import secrets
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from env_bootstrap import load_repo_secrets
from graph_mail_safe_ops import GraphClient, GraphError, _must
from webhook_redaction import client_state_matches, redact_client_state, redact_secret_url
from mail_attachments import make_mail_client


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8789
DEFAULT_PATH = "/mail"
DEFAULT_MAX_BODY_BYTES = 64 * 1024
JOB_TYPE = "mail-intake"
JOB_SCHEMA = "caseforge.mail-intake.webhook-job.v1"
AZURE_QUEUE_SCHEMA = "caseforge.azure-mail-intake-webhook.v1"

EDGE_VALIDATED_SOURCES = frozenset({"azure-function-graph-webhook"})

DEFAULT_MAX_DEQUEUE_COUNT = 50


@dataclass(frozen=True)
class ReceiverConfig:
    expected_path: str
    client_state: str
    db_path: str = ""
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES


@dataclass
class ReceiverState:
    accepted: int = 0
    queued: int = 0
    duplicates: int = 0
    rejected: int = 0
    ignored: int = 0
    jobs: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class WebhookResponse:
    status: int
    body: bytes = b""
    content_type: str = "text/plain"


@dataclass(frozen=True)
class AuxiliaryReceiver:
    name: str
    config: Any
    state: Any
    handler: Callable[[str, str, Mapping[str, str], bytes, Any, Any], Any]


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def utc_now_z() -> str:
    return utc_now().isoformat().replace("+00:00", "Z")


def generate_client_state() -> str:
    return secrets.token_urlsafe(48)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def subscription_expiration(hours: int) -> str:
    expires = utc_now() + dt.timedelta(hours=max(1, min(int(hours or 48), 70)))
    return expires.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _folder_literal(folder: str) -> str:
    return str(folder or "").replace("'", "''")


def _folders_from_args(args: argparse.Namespace) -> list[str]:
    raw = getattr(args, "folders", None)
    if raw is None:
        raw = getattr(args, "folder", None)
    values: list[str]
    if isinstance(raw, (list, tuple)):
        values = [str(item or "") for item in raw]
    elif raw:
        values = [str(raw)]
    else:
        values = ["Inbox,SentItems"]
    folders: list[str] = []
    for value in values:
        for part in value.split(","):
            folder = part.strip()
            if folder and folder not in folders:
                folders.append(folder)
    return folders or ["Inbox", "SentItems"]


def _normalise_path(path: str) -> str:
    path = str(path or "").strip()
    if not path:
        return DEFAULT_PATH
    if path.startswith("http://") or path.startswith("https://"):
        parsed = urllib.parse.urlparse(path)
        return parsed.path or "/"
    if not path.startswith("/"):
        path = f"/{path}"
    return urllib.parse.urlparse(path).path or "/"


def resolve_expected_path(path: str = "", notification_url: str = "") -> str:
    if path:
        return _normalise_path(path)
    if notification_url:
        return _normalise_path(notification_url)
    env_url = os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_URL", "").strip()
    if env_url:
        return _normalise_path(env_url)
    return DEFAULT_PATH


def _header(headers: Mapping[str, str], name: str) -> str:
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return str(value or "")
    return ""


def _is_json_content_type(value: str) -> bool:
    main = str(value or "").split(";", 1)[0].strip().lower()
    return main == "application/json" or main.endswith("+json")


def _json_response(status: int, payload: dict[str, Any]) -> WebhookResponse:
    return WebhookResponse(
        status=status,
        body=json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        content_type="application/json",
    )




def extract_message_id_from_notification(notification: dict[str, Any]) -> str:
    resource_data = notification.get("resourceData") or {}
    if isinstance(resource_data, dict) and resource_data.get("id"):
        return str(resource_data.get("id") or "").strip()
    resource = str(notification.get("resource") or "").strip()
    match = urllib.parse.unquote(resource)
    marker = "/messages/"
    lower = match.lower()
    if marker in lower:
        return match[lower.rfind(marker) + len(marker) :].split("?", 1)[0].strip()
    marker_call = "/messages('"
    if marker_call in lower:
        start = lower.rfind(marker_call) + len(marker_call)
        end = match.find("')", start)
        if end >= 0:
            return match[start:end].strip()
    return ""


def _notification_sequence(notification: dict[str, Any]) -> str:
    for key in ("sequenceNumber", "sequence", "notificationSequenceNumber"):
        value = str(notification.get(key) or "").strip()
        if value:
            return value
    return ""


def _resource_data_id(notification: dict[str, Any]) -> str:
    resource_data = notification.get("resourceData") or {}
    if isinstance(resource_data, dict):
        return str(resource_data.get("id") or "").strip()
    return ""


def _idempotency_key(notification: dict[str, Any], message_id: str) -> str:
    return f"mail-intake-message:{sha256_hex(message_id)}"


def _calendar_finder_enqueue_enabled() -> bool:
    return str(os.getenv("CASEFORGE_MAIL_INTAKE_ENQUEUE_CALENDAR_FINDER", "1") or "").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _enqueue_calendar_finder_job(
    notification: dict[str, Any],
    message_id: str,
    *,
    db_path: str = "",
) -> None:
    if not _calendar_finder_enqueue_enabled():
        return
    try:
        from agents import job_queue

        idem = f"graph-calendar-webhook:{sha256_hex(message_id)}"
        job_queue.enqueue_job(
            "graph-calendar-webhook",
            {
                "schema": "caseforge.graph-webhook-relay-job.v1",
                "source": "mail-intake-fanout",
                "workflow": "calendar",
                "item_id": message_id,
                "resource": str(notification.get("resource") or ""),
                "change_type": str(notification.get("changeType") or ""),
                "queued_utc": utc_now_z(),
            },
            created_user="mail-intake-fanout",
            idempotency_key=idem,
            db_path=db_path or None,
        )
    except Exception as exc:
        record_runtime(
            "mail-intake calendar-finder fan-out failed",
            ["agents.job_queue"],
            [],
            {"error_type": type(exc).__name__},
        )


def enqueue_notification(notification: dict[str, Any], config: ReceiverConfig) -> dict[str, Any]:
    from agents import job_queue

    message_id = extract_message_id_from_notification(notification)
    if not message_id:
        return {"created": False, "ignored": True, "reason": "missing_message_id"}

    subscription_id = str(notification.get("subscriptionId") or "")
    change_type = str(notification.get("changeType") or "")
    resource = str(notification.get("resource") or "")
    sequence_number = _notification_sequence(notification)
    idempotency_key = _idempotency_key(notification, message_id)
    payload = {
        "schema": JOB_SCHEMA,
        "source": "graph-mail-intake-webhook",
        "message_id": message_id,
        "resource": resource,
        "change_type": change_type,
        "subscription_id_hash": sha256_hex(subscription_id) if subscription_id else "",
        "sequence_number": sequence_number,
        "resource_data_id": _resource_data_id(notification),
        "idempotency_key": idempotency_key,
        "queued_utc": utc_now_z(),
    }
    job, created = job_queue.enqueue_job(
        JOB_TYPE,
        payload,
        created_user="graph-mail-intake-webhook",
        idempotency_key=idempotency_key,
        db_path=config.db_path or None,
    )
    _enqueue_calendar_finder_job(notification, message_id, db_path=config.db_path or "")
    return {
        "created": created,
        "ignored": False,
        "job_id": str(job.get("job_id") or ""),
        "message_id": message_id,
        "idempotency_key": idempotency_key,
    }


def azure_queue_envelope(content: Any) -> tuple[dict[str, Any], bool]:
    if isinstance(content, bytes):
        text = content.decode("utf-8", errors="replace")
    else:
        text = str(content or "")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return {}, False
    if not isinstance(payload, dict):
        return {}, False

    edge_validated = str(payload.get("source") or "").strip() in EDGE_VALIDATED_SOURCES

    notification = payload.get("notification")
    if isinstance(notification, dict):
        return dict(notification), edge_validated

    values = payload.get("value")
    if isinstance(values, list) and len(values) == 1 and isinstance(values[0], dict):
        return dict(values[0]), edge_validated

    if payload.get("resource") or payload.get("resourceData"):
        return dict(payload), edge_validated

    return {}, False


def azure_queue_content_to_notification(content: Any) -> dict[str, Any]:
    return azure_queue_envelope(content)[0]


def _load_queue_client_class() -> Any:
    try:
        from azure.storage.queue import QueueClient
    except ModuleNotFoundError as exc:
        raise SystemExit(
            "Missing azure-storage-queue. Install requirements.txt before running Azure queue bridge commands."
        ) from exc
    return QueueClient


def _env_seconds(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return default


AZURE_QUEUE_ACK_SECONDS = 60


def _make_azure_queue_client(args: argparse.Namespace) -> Any:
    connection_string = str(
        getattr(args, "azure_queue_connection_string", "")
        or os.getenv("CASEFORGE_MAIL_INTAKE_AZURE_QUEUE_CONNECTION_STRING", "")
        or os.getenv("AzureWebJobsStorage", "")
        or os.getenv("AZURE_STORAGE_CONNECTION_STRING", "")
    ).strip()
    if not connection_string:
        raise SystemExit(
            "Missing Azure Queue connection string. Set CASEFORGE_MAIL_INTAKE_AZURE_QUEUE_CONNECTION_STRING."
        )
    queue_name = str(
        getattr(args, "azure_queue_name", "")
        or os.getenv("CASEFORGE_MAIL_INTAKE_AZURE_QUEUE_NAME", "")
        or os.getenv("CASEFORGE_WEBHOOK_QUEUE_NAME", "")
    ).strip()
    if not queue_name:
        raise SystemExit("Missing Azure Queue name. Set CASEFORGE_MAIL_INTAKE_AZURE_QUEUE_NAME.")
    QueueClient = _load_queue_client_class()
    return QueueClient.from_connection_string(
        connection_string,
        queue_name,
        connection_timeout=_env_seconds("CASEFORGE_MAIL_INTAKE_AZURE_CONNECT_TIMEOUT", 20),
        read_timeout=_env_seconds("CASEFORGE_MAIL_INTAKE_AZURE_READ_TIMEOUT", 60),
    )


DEAD_LETTER_NAME = "mail-intake-dead-letter.jsonl"


def dead_letter_path() -> Path:
    root = os.getenv("CASEFORGE_TELEMETRY_ROOT", "").strip()
    return (Path(root) if root else REPO_ROOT / "telemetry") / DEAD_LETTER_NAME


def dead_letter_notification(message: Any, dequeue_count: int, last_error: str = "") -> None:
    notification, _ = azure_queue_envelope(getattr(message, "content", ""))
    record = {
        "dead_lettered_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dequeue_count": dequeue_count,
        "last_error_type": last_error,
        "notification": redact_client_state(notification) if notification else {},
    }
    path = dead_letter_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


def pull_azure_queue_once(args: argparse.Namespace, queue_client: Any = None) -> dict[str, Any]:
    owns_client = queue_client is None
    if queue_client is None:
        queue_client = _make_azure_queue_client(args)
    db_path = str(getattr(args, "db_path", "") or "")
    batch_size = max(1, min(int(getattr(args, "batch_size", 16) or 16), 32))
    visibility_timeout = max(1, int(getattr(args, "visibility_timeout", 60) or 60))
    max_dequeue = getattr(args, "max_dequeue", None)
    if max_dequeue is None:
        max_dequeue = _env_seconds(
            "CASEFORGE_MAIL_INTAKE_AZURE_MAX_DEQUEUE", DEFAULT_MAX_DEQUEUE_COUNT
        )
    max_dequeue = max(0, int(max_dequeue or 0))
    delete_invalid = bool(getattr(args, "delete_invalid", False))
    delete_after_enqueue = not bool(getattr(args, "no_delete", False))
    expected_state = str(
        getattr(args, "client_state", "") or os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE", "")
    ).strip()

    config = ReceiverConfig(expected_path=DEFAULT_PATH, client_state=expected_state, db_path=db_path)
    result: dict[str, Any] = {
        "received": 0,
        "queued": 0,
        "duplicates": 0,
        "ignored": 0,
        "rejected": 0,
        "deleted": 0,
        "poisoned": 0,
        "errors": 0,
        "jobs": [],
    }

    try:
        messages = queue_client.receive_messages(
            messages_per_page=batch_size,
            visibility_timeout=visibility_timeout,
        )
        for message in messages:
            result["received"] += 1

            dequeue_count = int(getattr(message, "dequeue_count", 0) or 0)
            if max_dequeue and delete_after_enqueue and dequeue_count > max_dequeue:
                try:
                    dead_letter_notification(message, dequeue_count, result.get("last_error", ""))
                except OSError:
                    result["errors"] += 1
                    continue
                queue_client.delete_message(message)
                result["poisoned"] += 1
                result["deleted"] += 1
                continue

            notification, edge_validated = azure_queue_envelope(
                getattr(message, "content", "")
            )
            if not notification:
                result["ignored"] += 1
                if delete_invalid and delete_after_enqueue:
                    queue_client.delete_message(message)
                    result["deleted"] += 1
                continue

            client_state = str(notification.get("clientState") or "").strip()
            if not edge_validated and not client_state_matches(client_state, expected_state, where="mail intake queue"):
                result["rejected"] += 1
                if delete_invalid and delete_after_enqueue:
                    queue_client.delete_message(message)
                    result["deleted"] += 1
                continue

            try:
                enqueue_result = enqueue_notification(notification, config)
            except Exception as exc:
                result["errors"] += 1
                result["last_error"] = type(exc).__name__
                continue

            if "updated" in str(notification.get("changeType") or "").lower():
                from mail_intake import opened

                opened.note_update(notification, args, db_path=config.db_path or None)
            if enqueue_result.get("ignored"):
                result["ignored"] += 1
            elif enqueue_result.get("created"):
                result["queued"] += 1
            else:
                result["duplicates"] += 1
            result["jobs"].append(
                {
                    "created": bool(enqueue_result.get("created")),
                    "message_id": str(enqueue_result.get("message_id") or ""),
                    "job_id": str(enqueue_result.get("job_id") or ""),
                }
            )

            if delete_after_enqueue:
                queue_client.delete_message(message)
                result["deleted"] += 1
    finally:
        if owns_client:
            close = getattr(queue_client, "close", None)
            if callable(close):
                close()

    record_runtime(
        "mail-intake pull-azure-queue",
        ["Azure Queue", "tools/mail_intake"],
        ["ops/caseforge-ops.sqlite3"],
        {key: value for key, value in result.items() if key != "jobs"},
    )
    return result


def run_azure_queue_loop(args: argparse.Namespace) -> dict[str, Any]:
    max_batches = max(0, int(getattr(args, "max_batches", 0) or 0))
    poll_seconds = max(1.0, float(getattr(args, "poll_seconds", 5.0) or 5.0))
    totals = {
        "batches": 0,
        "received": 0,
        "queued": 0,
        "duplicates": 0,
        "ignored": 0,
        "rejected": 0,
        "deleted": 0,
        "poisoned": 0,
        "errors": 0,
    }
    queue_client = _make_azure_queue_client(args)
    last_ack = 0.0
    try:
        while True:
            batch = pull_azure_queue_once(args, queue_client=queue_client)
            totals["batches"] += 1

            now_monotonic = time.monotonic()
            if now_monotonic - last_ack >= AZURE_QUEUE_ACK_SECONDS:
                last_ack = now_monotonic
                try:
                    from monitoring import healthchecks_ping

                    base = os.environ.get("CASEFORGE_HEALTHCHECKS_PING_BASE", "").strip().rstrip("/")
                    if base:
                        broken = int(batch.get("errors") or 0) > 0 and not (
                            int(batch.get("queued") or 0) + int(batch.get("duplicates") or 0)
                        )
                        healthchecks_ping.ping(
                            base,
                            "mail-intake-azure-queue",
                            fail=broken,
                            message="enqueue failing" if broken else "alive",
                        )
                except Exception:
                    pass
            for key in ("received", "queued", "duplicates", "ignored", "rejected", "deleted", "poisoned", "errors"):
                totals[key] += int(batch.get(key) or 0)
            if max_batches and totals["batches"] >= max_batches:
                return totals
            if int(batch.get("received") or 0) == 0:
                time.sleep(poll_seconds)
    finally:
        close = getattr(queue_client, "close", None)
        if callable(close):
            close()


def handle_webhook_request(
    method: str,
    raw_path: str,
    headers: Mapping[str, str],
    body: bytes,
    config: ReceiverConfig,
    state: ReceiverState | None = None,
) -> WebhookResponse:
    state = state or ReceiverState()
    parsed = urllib.parse.urlparse(raw_path)
    if parsed.path != config.expected_path:
        return WebhookResponse(404, b"")

    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    validation_token = str((query.get("validationToken") or [""])[0])
    method = str(method or "").upper()
    if validation_token and method in {"GET", "POST"}:
        return WebhookResponse(200, validation_token.encode("utf-8"), "text/plain")

    if method == "GET":
        return WebhookResponse(204, b"")
    if method != "POST":
        return WebhookResponse(405, b"")

    if len(body or b"") > max(1, int(config.max_body_bytes or DEFAULT_MAX_BODY_BYTES)):
        state.rejected += 1
        return WebhookResponse(413, b"")
    if not _is_json_content_type(_header(headers, "Content-Type")):
        state.rejected += 1
        return WebhookResponse(415, b"")
    try:
        payload = json.loads((body or b"").decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        state.rejected += 1
        return WebhookResponse(400, b"")
    if not isinstance(payload, dict) or "value" not in payload or not isinstance(payload.get("value"), list):
        state.rejected += 1
        return WebhookResponse(400, b"")

    expected_state = str(config.client_state or "").strip()
    accepted_items: list[dict[str, Any]] = []
    for notification in payload.get("value") or []:
        if not isinstance(notification, dict):
            state.ignored += 1
            continue
        client_state = str(notification.get("clientState") or "").strip()
        if not client_state_matches(client_state, expected_state, where="mail intake receiver"):
            state.rejected += 1
            continue
        result = enqueue_notification(notification, config)
        if result.get("ignored"):
            state.ignored += 1
            continue
        state.accepted += 1
        if result.get("created"):
            state.queued += 1
        else:
            state.duplicates += 1
        accepted_items.append(
            {
                "created": bool(result.get("created")),
                "job_id": str(result.get("job_id") or ""),
                "message_id": str(result.get("message_id") or ""),
            }
        )
        state.jobs.append(accepted_items[-1])

    return _json_response(
        202,
        {
            "accepted": len(accepted_items),
            "queued": sum(1 for item in accepted_items if item["created"]),
            "duplicates": sum(1 for item in accepted_items if not item["created"]),
            "ignored": state.ignored,
            "rejected": state.rejected,
            "jobs": accepted_items,
        },
    )


def _make_config(args: argparse.Namespace) -> ReceiverConfig:
    client_state = str(
        getattr(args, "client_state", "")
        or os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE", "")
    ).strip()
    if not client_state:
        raise SystemExit("Missing client state. Set --client-state or CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE.")
    expected_path = resolve_expected_path(
        str(getattr(args, "path", "") or ""),
        str(getattr(args, "notification_url", "") or ""),
    )
    return ReceiverConfig(
        expected_path=expected_path,
        client_state=client_state,
        db_path=str(getattr(args, "db_path", "") or ""),
        max_body_bytes=max(1, int(getattr(args, "max_body_bytes", DEFAULT_MAX_BODY_BYTES) or DEFAULT_MAX_BODY_BYTES)),
    )


def build_auxiliary_receivers(base_config: ReceiverConfig) -> list[AuxiliaryReceiver]:
    return []


def dispatch_webhook_request(
    method: str,
    raw_path: str,
    headers: Mapping[str, str],
    body: bytes,
    primary_config: ReceiverConfig,
    primary_state: ReceiverState,
    auxiliary_receivers: Sequence[AuxiliaryReceiver] = (),
) -> WebhookResponse:
    request_path = urllib.parse.urlparse(raw_path).path
    if request_path == primary_config.expected_path:
        return handle_webhook_request(method, raw_path, headers, body, primary_config, primary_state)

    for receiver in auxiliary_receivers:
        if request_path == str(getattr(receiver.config, "expected_path", "")):
            return receiver.handler(method, raw_path, headers, body, receiver.config, receiver.state)

    return WebhookResponse(404, b"")


def _auxiliary_status(receivers: Sequence[AuxiliaryReceiver]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for receiver in receivers:
        state = receiver.state
        rows.append(
            {
                "name": receiver.name,
                "accepted": int(getattr(state, "accepted", 0)),
                "queued": int(getattr(state, "queued", 0)),
                "duplicates": int(getattr(state, "duplicates", 0)),
                "rejected": int(getattr(state, "rejected", 0)),
                "ignored": int(getattr(state, "ignored", 0)),
            }
        )
    return rows


def run_webhook_server(args: argparse.Namespace) -> dict[str, Any]:
    config = _make_config(args)
    auxiliary_receivers = build_auxiliary_receivers(config)
    state = ReceiverState()
    max_requests = max(0, int(getattr(args, "max_requests", 0) or 0))

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "CaseForgeMailIntakeWebhook/1.0"

        def log_message(self, fmt: str, *values: object) -> None:
            if bool(getattr(args, "verbose", False)):
                super().log_message(fmt, *values)

        def _read_body(self) -> bytes:
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                length = 0
            if length <= 0:
                return b""
            if length > config.max_body_bytes:
                return self.rfile.read(config.max_body_bytes + 1)
            return self.rfile.read(length)

        def _send_response(self, response: WebhookResponse) -> None:
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(response.body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if response.body:
                self.wfile.write(response.body)

        def _handle(self, method: str) -> None:
            response = dispatch_webhook_request(
                method,
                self.path,
                self.headers,
                self._read_body(),
                config,
                state,
                auxiliary_receivers,
            )
            self._send_response(response)
            handled = int(getattr(self.server, "handled_requests", 0)) + 1
            setattr(self.server, "handled_requests", handled)
            if max_requests and handled >= max_requests:
                setattr(self.server, "should_stop", True)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    host = str(getattr(args, "host", DEFAULT_HOST) or DEFAULT_HOST)
    port = int(getattr(args, "port", DEFAULT_PORT) or DEFAULT_PORT)
    server = http.server.ThreadingHTTPServer((host, port), Handler)
    server.timeout = 1.0
    server.should_stop = False
    server.handled_requests = 0
    try:
        while not getattr(server, "should_stop", False):
            server.handle_request()
    finally:
        server.server_close()
    result = {
        "accepted": state.accepted,
        "queued": state.queued,
        "duplicates": state.duplicates,
        "rejected": state.rejected,
        "ignored": state.ignored,
        "path": config.expected_path,
        "auxiliary_routes": _auxiliary_status(auxiliary_receivers),
        "db_path": config.db_path or str(REPO_ROOT / "ops" / "caseforge-ops.sqlite3"),
    }
    record_runtime("mail-intake webhook-server", ["tools/mail_intake"], ["ops/caseforge-ops.sqlite3"], result)
    return result


def list_subscriptions(client: GraphClient) -> list[dict[str, Any]]:
    payload = client.graph("GET", "/subscriptions")
    return [row for row in payload.get("value", []) or [] if isinstance(row, dict)]


def ensure_subscription(args: argparse.Namespace) -> dict[str, Any]:
    notification_url = str(
        getattr(args, "notification_url", "") or os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_URL", "")
    ).strip()
    if not notification_url:
        raise SystemExit("Missing webhook URL. Set --notification-url or CASEFORGE_MAIL_INTAKE_WEBHOOK_URL.")
    client_state = str(
        getattr(args, "client_state", "") or os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE", "")
    ).strip()
    if not client_state:
        raise SystemExit("Missing client state. Set --client-state or CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE.")

    folders = _folders_from_args(args)
    mailbox = _must(getattr(args, "mailbox_upn", "") or os.getenv("GRAPH_MAILBOX_UPN", ""), "GRAPH_MAILBOX_UPN")
    expiration = subscription_expiration(int(getattr(args, "renew_hours", 48) or 48))
    dry_run = bool(getattr(args, "dry_run", False))
    if dry_run:
        created = []
        for folder in folders:
            body = {
                "changeType": "created,updated",
                "notificationUrl": notification_url,
                "resource": f"users/{mailbox}/mailFolders('{_folder_literal(folder)}')/messages",
                "expirationDateTime": expiration,
                "clientState": client_state,
            }
            created.append({"folder": folder, "dry_run": True, **redact_client_state(body)})
        result = {
            "resources": [row["resource"] for row in created],
            "created": created,
            "renewed": [],
            "skipped": [],
            "other_same_resource": [],
        }
        record_runtime("mail-intake renew-subscriptions dry-run", ["tools/mail_intake"], [], result)
        return result

    client = make_mail_client(args)
    existing = list_subscriptions(client)
    renewed: list[dict[str, Any]] = []
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    deleted: list[dict[str, Any]] = []
    other_same_resource: list[dict[str, Any]] = []
    unrenewable: list[dict[str, Any]] = []
    create_failed: list[dict[str, Any]] = []
    resources: list[str] = []
    for folder in folders:
        resource = f"users/{mailbox}/mailFolders('{_folder_literal(folder)}')/messages"
        resources.append(resource)
        match = next(
            (
                row
                for row in existing
                if str(row.get("resource") or "").lower() == resource.lower()
                and str(row.get("notificationUrl") or "") == notification_url
            ),
            None,
        )
        if match:
            sub_id = str(match.get("id") or "")
            if bool(getattr(args, "force_recreate", False)):
                client.graph("DELETE", f"/subscriptions/{urllib.parse.quote(sub_id, safe='')}")
                deleted.append({"id": sub_id, "resource": resource, "folder": folder})
                match = None
            else:
                raw_exp = str(match.get("expirationDateTime") or "")
                try:
                    current_exp = dt.datetime.fromisoformat(raw_exp.replace("Z", "+00:00"))
                except ValueError:
                    current_exp = utc_now()
                if current_exp - utc_now() <= dt.timedelta(hours=int(getattr(args, "renew_before_hours", 24) or 24)):
                    try:
                        renewed.append(
                            redact_client_state(
                                client.graph(
                                    "PATCH",
                                    f"/subscriptions/{urllib.parse.quote(sub_id, safe='')}",
                                    json_body={"expirationDateTime": expiration},
                                )
                            )
                        )
                    except GraphError as exc:
                        if getattr(exc, "status", None) not in (400, 404):
                            raise
                        unrenewable.append(
                            {
                                "id": sub_id,
                                "resource": resource,
                                "folder": folder,
                                "status": getattr(exc, "status", None),
                                "action": "recreating",
                            }
                        )
                        match = None
                else:
                    skipped.append({"id": sub_id, "resource": resource, "folder": folder, "expirationDateTime": raw_exp})

        if not match:
            body = {
                "changeType": "created,updated",
                "notificationUrl": notification_url,
                "resource": resource,
                "expirationDateTime": expiration,
                "clientState": client_state,
            }
            try:
                created.append(redact_client_state(client.graph("POST", "/subscriptions", json_body=body)))
            except GraphError as exc:
                create_failed.append(
                    {
                        "resource": resource,
                        "folder": folder,
                        "status": getattr(exc, "status", None),
                    }
                )
                print(
                    f"[mail-intake] subscription CREATE failed for {folder}: "
                    f"HTTP {getattr(exc, 'status', '?')}. Continuing to the next folder; "
                    f"the run will still end non-zero.",
                    file=sys.stderr,
                )

        other_same_resource.extend(
            {
                "id": str(row.get("id") or ""),
                "resource": resource,
                "folder": folder,
                "notificationUrl": redact_secret_url(str(row.get("notificationUrl") or "")),
                "expirationDateTime": str(row.get("expirationDateTime") or ""),
            }
            for row in existing
            if str(row.get("resource") or "").lower() == resource.lower()
            and str(row.get("notificationUrl") or "") != notification_url
        )
    result = {
        "resources": resources,
        "deleted": deleted,
        "created": created,
        "renewed": renewed,
        "skipped": skipped,
        "unrenewable": unrenewable,
        "create_failed": create_failed,
        "other_same_resource": other_same_resource,
    }
    record_runtime("mail-intake renew-subscriptions", ["tools/mail_intake"], [], result)
    if create_failed:
        raise SystemExit(
            "mail-intake renew-subscriptions: "
            + ", ".join(
                f"{row['folder']} create failed (HTTP {row['status']})" for row in create_failed
            )
        )
    return result


DEFAULT_RECONCILE_SINCE_HOURS = 24 * 7
RECONCILE_SOURCE = "mail-intake-reconcile"


def _next_queued_streak(prev_streak: int, queued: int, dry_run: bool) -> int:
    if dry_run:
        return int(prev_streak)
    return int(prev_streak) + 1 if queued else 0


DEFAULT_LIST_SELECT = "id,subject,receivedDateTime,from,sender,hasAttachments,webLink,internetMessageId"


def list_folder_messages(
    client: GraphClient,
    folder: str,
    since: dt.datetime,
    top: int,
    *,
    max_messages: int = 5000,
    select: str = DEFAULT_LIST_SELECT,
) -> tuple[list[dict[str, Any]], bool]:
    resource = f"/mailFolders('{_folder_literal(folder)}')/messages"
    url: str | None = client.mailbox_path(resource)
    params: dict[str, str] | None = {
        "$top": str(max(1, min(int(top or 250), 1000))),
        "$orderby": "receivedDateTime desc",
        "$filter": f"receivedDateTime ge {since.isoformat().replace('+00:00', 'Z')}",
        "$select": select or DEFAULT_LIST_SELECT,
    }
    out: list[dict[str, Any]] = []
    while url:
        payload = client.graph("GET", url, params=params)
        params = None
        out.extend(r for r in (payload.get("value") or []) if isinstance(r, dict))
        url = payload.get("@odata.nextLink")
        if url and len(out) >= max_messages:
            return out[:max_messages], True
    return out, False


RECONCILE_STATE_KEY = "mail_intake_reconcile.window"
DEFAULT_RECONCILE_OVERLAP_HOURS = 2
DEFAULT_RECONCILE_FULL_EVERY_HOURS = 24
RECONCILE_FULL_SWEEP_UTC_HOURS = (2, 3, 4)
RECONCILE_FULL_SWEEP_OVERDUE_HOURS = 36


def _reconcile_window(
    now: dt.datetime,
    since_hours: int,
    state: dict[str, Any],
    *,
    incremental: bool,
    overlap_hours: int = DEFAULT_RECONCILE_OVERLAP_HOURS,
    full_every_hours: int = DEFAULT_RECONCILE_FULL_EVERY_HOURS,
) -> tuple[dt.datetime, str]:
    full_since = (now - dt.timedelta(hours=since_hours)).replace(microsecond=0)
    if not incremental:
        return full_since, "full"
    watermark = _parse_state_time(state.get("watermark_utc"))
    last_full = _parse_state_time(state.get("last_full_utc"))
    if watermark is None or last_full is None or watermark < full_since:
        return full_since, "full"
    since_last_full = (now - last_full).total_seconds() / 3600
    if since_last_full >= RECONCILE_FULL_SWEEP_OVERDUE_HOURS or (
        since_last_full >= full_every_hours and now.hour in RECONCILE_FULL_SWEEP_UTC_HOURS
    ):
        return full_since, "full"
    start = max(watermark - dt.timedelta(hours=max(0, overlap_hours)), full_since)
    return start.replace(microsecond=0), "incremental"


def _parse_state_time(value: Any) -> dt.datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _load_reconcile_state(db_path: str) -> dict[str, Any]:
    try:
        import ops_db

        state = ops_db.get_meta(RECONCILE_STATE_KEY, {}, db_path=db_path or None)
    except Exception:
        return {}
    return state if isinstance(state, dict) else {}


def _save_reconcile_state(db_path: str, state: dict[str, Any]) -> None:
    try:
        import ops_db

        ops_db.set_meta(RECONCILE_STATE_KEY, state, db_path=db_path or None)
    except Exception:
        pass


def _existing_idempotency_keys(keys: Sequence[str], db_path: str) -> set[str]:
    from agents import job_queue

    found: set[str] = set()
    wanted = list(dict.fromkeys(k for k in keys if k))
    if not wanted:
        return found
    with job_queue.connect(db_path or None) as conn:
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT idempotency_key FROM agent_jobs WHERE idempotency_key IN ({marks})", chunk
            ):
                found.add(str(row[0]))
    return found


def reconcile(args: argparse.Namespace) -> dict[str, Any]:
    from agents import job_queue

    client = make_mail_client(args)
    db_path = str(getattr(args, "db_path", "") or "")
    dry_run = bool(getattr(args, "dry_run", False))
    since_hours = max(
        1, int(getattr(args, "since_hours", DEFAULT_RECONCILE_SINCE_HOURS) or DEFAULT_RECONCILE_SINCE_HOURS)
    )
    run_started = utc_now()
    incremental = bool(getattr(args, "incremental", False))
    state = _load_reconcile_state(db_path) if incremental else {}
    since, mode = _reconcile_window(
        run_started,
        since_hours,
        state,
        incremental=incremental,
        overlap_hours=int(getattr(args, "overlap_hours", DEFAULT_RECONCILE_OVERLAP_HOURS)),
        full_every_hours=int(getattr(args, "full_every_hours", DEFAULT_RECONCILE_FULL_EVERY_HOURS)),
    )
    window_hours = max(1, math.ceil((run_started - since).total_seconds() / 3600))
    top = max(1, int(getattr(args, "top", 250) or 250))
    folders = _folders_from_args(args)

    scanned_by_folder: dict[str, int] = {}
    truncated_folders: list[str] = []
    seen_message_ids: set[str] = set()
    queued: list[dict[str, Any]] = []

    candidates: list[tuple[str, dict[str, Any], str, str]] = []
    for folder in folders:
        messages, truncated = list_folder_messages(client, folder, since, top)
        scanned_by_folder[folder] = len(messages)
        if truncated:
            truncated_folders.append(folder)
        for message in messages:
            message_id = str(message.get("id") or "").strip()
            if not message_id or message_id in seen_message_ids:
                continue
            seen_message_ids.add(message_id)
            candidates.append((folder, message, message_id, _idempotency_key({}, message_id)))

    existing = _existing_idempotency_keys([c[3] for c in candidates], db_path)
    duplicates = sum(1 for c in candidates if c[3] in existing)
    from . import dedupe

    digests = [dedupe.id_hash(c[1]) for c in candidates if c[3] not in existing]
    already_seen = dedupe.seen_hashes(digests, db_path=db_path or None) if any(digests) else set()
    deduped_internet = 0

    for folder, message, message_id, idempotency_key in candidates:
        if idempotency_key in existing:
            continue
        digest = dedupe.id_hash(message)
        if digest and digest in already_seen:
            deduped_internet += 1
            continue
        if dry_run:
            queued.append(
                {
                    "dry_run": True,
                    "folder": folder,
                    "message_id_hash": sha256_hex(message_id),
                    "receivedDateTime": str(message.get("receivedDateTime") or ""),
                }
            )
            continue

        payload = {
            "schema": JOB_SCHEMA,
            "source": RECONCILE_SOURCE,
            "message_id": message_id,
            "resource": f"mailFolders('{folder}')/messages/{message_id}",
            "change_type": "",
            "subscription_id_hash": "",
            "sequence_number": "",
            "resource_data_id": "",
            "idempotency_key": idempotency_key,
            "folder": folder,
            "received_utc": str(message.get("receivedDateTime") or ""),
            "queued_utc": utc_now_z(),
        }
        job, created = job_queue.enqueue_job(
            JOB_TYPE,
            payload,
            created_user=RECONCILE_SOURCE,
            idempotency_key=idempotency_key,
            db_path=db_path or None,
        )
        if created:
            queued.append(
                {
                    "job_id": str(job.get("job_id") or ""),
                    "folder": folder,
                    "message_id_hash": sha256_hex(message_id),
                }
            )
        else:
            duplicates += 1

    if incremental and not dry_run and not truncated_folders:
        stamp = run_started.isoformat().replace("+00:00", "Z")
        _save_reconcile_state(
            db_path,
            {
                "watermark_utc": stamp,
                "last_full_utc": stamp if mode == "full" else state.get("last_full_utc", ""),
            },
        )

    result = {
        "dry_run": dry_run,
        "mode": mode,
        "since_hours": window_hours,
        "since": since.isoformat().replace("+00:00", "Z"),
        "folders": folders,
        "scanned": sum(scanned_by_folder.values()),
        "scanned_by_folder": scanned_by_folder,
        "window_complete": not truncated_folders,
        "truncated_folders": truncated_folders,
        "queued": len(queued),
        "duplicates": duplicates,
        "deduped_internet_message_id": deduped_internet,
        "jobs": queued,
    }
    record_runtime(
        "mail-intake reconcile",
        ["tools/mail_intake"],
        [] if dry_run else ["ops/caseforge-ops.sqlite3"],
        {key: value for key, value in result.items() if key != "jobs"},
    )

    try:
        from telemetry_sqlite import get_latest_state, record_state_snapshot

        prev_streak = 0
        try:
            prev = get_latest_state("mail_intake_reconcile")
            if prev.get("found") and isinstance(prev.get("payload"), dict):
                prev_streak = int(prev["payload"].get("consecutive_queued_runs") or 0)
        except Exception:
            prev_streak = 0
        streak = _next_queued_streak(prev_streak, result["queued"], dry_run)

        record_state_snapshot(
            "mail_intake_reconcile",
            "tools/mail_intake reconcile",
            {
                "window_complete": result["window_complete"],
                "truncated_folders": result["truncated_folders"],
                "since_hours": result["since_hours"],
                "mode": result["mode"],
                "scanned": result["scanned"],
                "scanned_by_folder": result["scanned_by_folder"],
                "queued": result["queued"],
                "consecutive_queued_runs": streak,
                "dry_run": dry_run,
            },
        )
    except Exception:
        pass
    return result


def queue_status(args: argparse.Namespace) -> dict[str, Any]:
    from agents import job_queue

    db_path = str(getattr(args, "db_path", "") or "") or None
    limit = max(1, min(int(getattr(args, "limit", 10) or 10), 100))
    with job_queue.connect(db_path) as conn:
        counts = {
            str(row["status"]): int(row["count"])
            for row in conn.execute(
                "SELECT status, COUNT(*) AS count FROM agent_jobs WHERE job_type = ? GROUP BY status",
                (JOB_TYPE,),
            ).fetchall()
        }
        rows = conn.execute(
            """
            SELECT job_id, status, payload_json, created_utc, updated_utc, idempotency_key
            FROM agent_jobs
            WHERE job_type = ?
            ORDER BY created_utc DESC
            LIMIT ?
            """,
            (JOB_TYPE, limit),
        ).fetchall()
    latest = []
    for row in rows:
        payload = job_queue.json_loads(str(row["payload_json"]), {})
        latest.append(
            {
                "job_id": str(row["job_id"]),
                "status": str(row["status"]),
                "created_utc": str(row["created_utc"]),
                "updated_utc": str(row["updated_utc"]),
                "message_id": str(payload.get("message_id") or ""),
                "change_type": str(payload.get("change_type") or ""),
                "resource": str(payload.get("resource") or ""),
                "subscription_id_hash": str(payload.get("subscription_id_hash") or ""),
                "idempotency_key": str(row["idempotency_key"] or ""),
            }
        )
    result = {"job_type": JOB_TYPE, "counts": counts, "latest": latest}
    record_runtime("mail-intake queue-status", ["ops/caseforge-ops.sqlite3"], [], {"rows": len(latest), **counts})
    return result


def record_runtime(command: str, files_read: Sequence[str], files_written: Sequence[str], metrics: dict[str, Any]) -> None:
    try:
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": utc_now_z(),
                "event_name": "mail_intake",
                "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", ""),
                "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                "command": command,
                "files_read": list(files_read),
                "files_written": list(files_written),
                "metrics": metrics,
            }
        )
    except Exception:
        pass


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "")
    if not raw:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def default_escalation_model() -> str:
    named = os.getenv("CASEFORGE_MAIL_INTAKE_ESCALATION_MODEL", "").strip()
    if named:
        return named
    if _env_bool("CASEFORGE_MAIL_INTAKE_ESCALATE", False):
        import model_backend

        return model_backend.model_for_role(model_backend.ROLE_MAIL_ESCALATION)
    return ""


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _add_graph_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tenant-id", default=os.getenv("GRAPH_TENANT_ID", ""))
    parser.add_argument("--client-id", default="")
    parser.add_argument("--client-secret", default="")
    parser.add_argument("--mailbox-upn", default=os.getenv("GRAPH_MAILBOX_UPN", ""))
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--retry-base-seconds", type=float, default=0.8)


def _add_classifier_args(parser: argparse.ArgumentParser) -> None:
    _add_graph_args(parser)
    parser.add_argument("--db-path", default="")
    parser.add_argument("--index-path", default=str(REPO_ROOT / "artifacts" / "onedrive-index.json"))
    parser.add_argument("--client", default="", help="Optional client/matter allow-list filter for focused debugging.")
    parser.add_argument(
        "--run-ai",
        dest="run_ai",
        action="store_true",
        default=_env_bool("CASEFORGE_MAIL_INTAKE_RUN_AI", True),
        help="Run AI-assisted routing. Enabled by default; set CASEFORGE_MAIL_INTAKE_RUN_AI=0 or pass --no-ai to disable.",
    )
    parser.add_argument("--no-ai", dest="run_ai", action="store_false", help="Disable AI-assisted routing for this run.")
    parser.add_argument("--models", default=os.getenv("CASEFORGE_MAIL_INTAKE_CLASSIFIER_MODELS", ""))
    parser.add_argument("--ai-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--escalation-model", default=default_escalation_model())
    parser.add_argument("--escalation-threshold", type=float, default=float(os.getenv("CASEFORGE_MAIL_INTAKE_ESCALATION_THRESHOLD", "0.75") or 0.75))
    parser.add_argument("--confident-enough", type=float, default=float(os.getenv("CASEFORGE_MAIL_INTAKE_CONFIDENT_ENOUGH", "0.9") or 0.9))
    parser.add_argument("--no-escalate-on-review", action="store_true", help="Do not escalate model Review answers to the configured escalation model.")
    parser.add_argument("--allow-downstream-enqueue", action="store_true", help="Queue a downstream dry-run email-print job when confidence is high.")
    parser.add_argument("--allow-email-print-write", action="store_true", help="Make downstream email-print jobs live instead of dry-run. Requires --allow-downstream-enqueue.")
    parser.add_argument("--allow-raw-capture-sync", action="store_true", help="Accepted and ignored: the OneDrive raw-intake sync it gated is gone.")
    parser.add_argument("--skip-sos-to-court-draft", action="store_true", help="Do not queue draft-only SOS-to-court filing emails.")
    parser.add_argument(
        "--manual-review-status",
        choices=("blocked", "done"),
        default="blocked",
        help="How to close low-confidence mail-intake jobs.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the CaseForge queue-only mail intake webhook.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_webhook = sub.add_parser("webhook-server", help="Receive Graph mail notifications and enqueue message IDs.")
    p_webhook.add_argument("--host", default=DEFAULT_HOST)
    p_webhook.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_webhook.add_argument("--path", default="", help="Exact accepted webhook path. Defaults to CASEFORGE_MAIL_INTAKE_WEBHOOK_URL path or /mail.")
    p_webhook.add_argument("--notification-url", default=os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_URL", ""))
    p_webhook.add_argument("--client-state", default=os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE", ""))
    p_webhook.add_argument("--max-body-bytes", type=int, default=DEFAULT_MAX_BODY_BYTES)
    p_webhook.add_argument("--db-path", default="")
    p_webhook.add_argument("--max-requests", type=int, default=0, help="Testing hook; 0 means run until stopped.")
    p_webhook.add_argument("--verbose", action="store_true")

    p_renew = sub.add_parser("renew-subscriptions", help="Create or renew Inbox and Sent Items Graph subscriptions.")
    _add_graph_args(p_renew)
    p_renew.add_argument("--notification-url", default=os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_URL", ""))
    p_renew.add_argument("--client-state", default=os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE", ""))
    p_renew.add_argument("--folder", action="append", default=[], help="Mailbox folder to watch; repeatable or comma-separated. Defaults to Inbox,SentItems.")
    p_renew.add_argument("--renew-hours", type=int, default=48)
    p_renew.add_argument("--renew-before-hours", type=int, default=24)
    p_renew.add_argument("--dry-run", action="store_true")
    p_renew.add_argument("--force-recreate", action="store_true", help="Delete and recreate the matching subscription for clientState rotation.")

    p_reconcile = sub.add_parser(
        "reconcile",
        help="Scan Inbox/SentItems for messages the webhook/Azure-queue path never enqueued and enqueue the gaps.",
    )
    _add_graph_args(p_reconcile)
    p_reconcile.add_argument("--db-path", default="")
    p_reconcile.add_argument(
        "--folder",
        action="append",
        default=[],
        help="Mailbox folder to scan; repeatable or comma-separated. Defaults to Inbox,SentItems.",
    )
    p_reconcile.add_argument(
        "--since-hours",
        type=int,
        default=DEFAULT_RECONCILE_SINCE_HOURS,
        help="Lookback window in hours. Defaults to 168 (7 days), matching the Azure Queue TTL.",
    )
    p_reconcile.add_argument("--top", type=int, default=250, help="Max messages fetched per folder.")
    p_reconcile.add_argument(
        "--incremental",
        action="store_true",
        help=(
            "Scan from the last complete scan's watermark (less --overlap-hours) instead of the whole "
            "--since-hours window; the full --since-hours sweep still runs once a day in the early hours."
        ),
    )
    p_reconcile.add_argument("--overlap-hours", type=int, default=DEFAULT_RECONCILE_OVERLAP_HOURS)
    p_reconcile.add_argument("--full-every-hours", type=int, default=DEFAULT_RECONCILE_FULL_EVERY_HOURS)
    p_reconcile.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be enqueued (and what already exists) without writing any job.",
    )

    p_status = sub.add_parser("queue-status", help="Inspect queued mail-intake jobs.")
    p_status.add_argument("--db-path", default="")
    p_status.add_argument("--limit", type=int, default=10)

    p_triage = sub.add_parser(
        "triage-report",
        help="Read-only backlog triage report (blocked-gate breakdown + email-print grant-list).",
    )
    p_triage.add_argument("--db-path", default="", help="Override ops DB path")
    p_triage.add_argument("--json", action="store_true", help="Emit JSON instead of a table")

    p_azure_once = sub.add_parser("pull-azure-queue", help="Pull one batch from the Azure webhook relay queue.")
    p_azure_once.add_argument("--azure-queue-connection-string", default="")
    p_azure_once.add_argument("--azure-queue-name", default="")
    p_azure_once.add_argument("--client-state", default=os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE", ""))
    p_azure_once.add_argument("--db-path", default="")
    p_azure_once.add_argument("--batch-size", type=int, default=16)
    p_azure_once.add_argument("--visibility-timeout", type=int, default=60)
    p_azure_once.add_argument(
        "--max-dequeue",
        type=int,
        default=None,
        help="Delete a message received more than this many times (0 disables).",
    )
    p_azure_once.add_argument("--delete-invalid", action="store_true")
    p_azure_once.add_argument("--no-delete", action="store_true", help="Do not delete Azure Queue messages after local enqueue.")

    p_azure_loop = sub.add_parser("azure-queue-loop", help="Continuously drain the Azure webhook relay queue.")
    p_azure_loop.add_argument("--azure-queue-connection-string", default="")
    p_azure_loop.add_argument("--azure-queue-name", default="")
    p_azure_loop.add_argument("--client-state", default=os.getenv("CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE", ""))
    p_azure_loop.add_argument("--db-path", default="")
    p_azure_loop.add_argument("--batch-size", type=int, default=16)
    p_azure_loop.add_argument("--visibility-timeout", type=int, default=60)
    p_azure_loop.add_argument(
        "--max-dequeue",
        type=int,
        default=None,
        help="Delete a message received more than this many times (0 disables).",
    )
    p_azure_loop.add_argument("--poll-seconds", type=float, default=5.0)
    p_azure_loop.add_argument("--max-batches", type=int, default=0)
    p_azure_loop.add_argument("--delete-invalid", action="store_true")
    p_azure_loop.add_argument("--no-delete", action="store_true", help="Do not delete Azure Queue messages after local enqueue.")

    p_classify = sub.add_parser("classify-message", help="Classify one Graph message id without claiming a queue job.")
    _add_classifier_args(p_classify)
    p_classify.add_argument("--message-id", required=True)

    sub.add_parser("replay", help="Read-only: replay one email through the classifier and say why it went where it did (replay.py).")

    p_classify_once = sub.add_parser("run-classifier-once", help="Claim and classify one queued mail-intake job.")
    _add_classifier_args(p_classify_once)
    p_classify_once.add_argument("--worker-id", default="")

    p_human = sub.add_parser(
        "human-redrive",
        help="Re-queue blocked jobs whose route a person chose (human_resolved) so the worker applies it; --dry-run reports only.",
    )
    p_human.add_argument("--db-path", default="")
    p_human.add_argument("--dry-run", action="store_true")
    p_human.add_argument("--status", action="store_true", help="Print the counts behind the supervisor counter instead.")

    p_ledger = sub.add_parser(
        "ledger",
        help="Print the decision history of one email from the permanent ledger (routes, model, outcome; no content).",
    )
    p_ledger.add_argument("--db-path", default="")
    p_ledger.add_argument("--job-id", default="")
    p_ledger.add_argument("--internet-id", default="", help="The email's RFC 5322 Message-ID (or its sha256).")
    p_ledger.add_argument("--graph-id", default="", help="The Graph message id (or its sha256).")
    p_ledger.add_argument("--json", action="store_true", help="Print the rows as JSON.")
    p_ledger_backfill = sub.add_parser(
        "ledger-backfill",
        help="Write ledger rows for every finished job still in the database; a dry run unless --apply. Idempotent.",
    )
    p_ledger_backfill.add_argument("--db-path", default="")
    p_ledger_backfill.add_argument("--apply", action="store_true")

    p_classify_loop = sub.add_parser("classifier-loop", help="Continuously classify queued mail-intake jobs.")
    _add_classifier_args(p_classify_loop)
    p_classify_loop.add_argument("--worker-id", default="")
    p_classify_loop.add_argument("--poll-seconds", type=float, default=10.0)
    p_classify_loop.add_argument("--max-jobs", type=int, default=0, help="Stop after N claimed jobs; 0 means forever.")
    p_classify_loop.add_argument(
        "--batch",
        dest="batch",
        action="store_true",
        default=_env_bool("CASEFORGE_MAIL_INTAKE_BATCH", False),
        help="Classify queued mail in shared model calls instead of one call per email.",
    )
    p_classify_loop.add_argument("--no-batch", dest="batch", action="store_false", help="Classify one email per model call.")
    p_classify_loop.add_argument(
        "--batch-size",
        type=int,
        default=_env_int("CASEFORGE_MAIL_INTAKE_BATCH_SIZE", 10),
        help="Safety valve: send as soon as this many emails are waiting.",
    )
    p_classify_loop.add_argument(
        "--batch-idle-seconds",
        type=float,
        default=_env_float("CASEFORGE_MAIL_INTAKE_BATCH_IDLE_SECONDS", 0.0),
        help="Send once no new mail has arrived for this long. 0 (default): no wait; mail peeked in the same poll still shares a call.",
    )
    p_classify_loop.add_argument(
        "--batch-max-wait-seconds",
        type=float,
        default=_env_float("CASEFORGE_MAIL_INTAKE_BATCH_MAX_WAIT_SECONDS", 600.0),
        help="Hard ceiling: nothing waits longer than this, whatever the idle window says.",
    )
    p_classify_loop.add_argument(
        "--batch-timeout-seconds",
        type=float,
        default=0.0,
        help="Model timeout for a batched call; 0 means twice --ai-timeout-seconds, floor 90s.",
    )

    p_casework = sub.add_parser(
        "worker-casework",
        help="Show or set one matter's casework switch (--matter N --set on|off|clear). Off: the matter is classified but not filed.",
    )
    p_casework.add_argument("--db-path", default="")
    p_casework.add_argument("--matter", default="", help="One matter to change instead of a worker. --set clear removes its own switch.")
    p_casework.add_argument("--set", choices=("on", "off", "clear"), default="", dest="casework_set")
    p_casework.add_argument("--by", default="", help="Who is making the change.")
    p_auto = sub.add_parser(
        "auto-reply-cleanup",
        help="List court-reply triggers that are automatic replies or whose email is gone, and letters in billed "
        "for automatic replies. Reads the mailbox, never writes to it. --apply sets those triggers aside.",
    )
    _add_graph_args(p_auto)
    p_auto.add_argument("--db-path", default="")
    p_auto.add_argument("--days", type=int, default=30, help="How far back to look for billed automatic replies.")
    p_auto.add_argument("--apply", action="store_true", help="Set the listed triggers aside. Billing is never changed.")

    sub.add_parser("generate-client-state", help="Print a strong random clientState value for operator setup.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv[:1] == ["replay"]:
        from . import replay

        return replay.main(raw_argv[1:])
    load_repo_secrets(repo_root=REPO_ROOT, required_keys=())
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "webhook-server":
        result = run_webhook_server(args)
    elif args.cmd == "renew-subscriptions":
        result = ensure_subscription(args)
    elif args.cmd == "reconcile":
        result = reconcile(args)
    elif args.cmd == "queue-status":
        result = queue_status(args)
    elif args.cmd == "triage-report":
        from . import triage_report

        forwarded: list[str] = []
        if args.db_path:
            forwarded += ["--db-path", args.db_path]
        if args.json:
            forwarded.append("--json")
        return triage_report.main(forwarded)
    elif args.cmd == "pull-azure-queue":
        result = pull_azure_queue_once(args)
    elif args.cmd == "azure-queue-loop":
        result = run_azure_queue_loop(args)
    elif args.cmd == "classify-message":
        from .classifier import classify_message_by_id

        result = classify_message_by_id(args)
    elif args.cmd == "human-redrive":
        from . import human_decision

        if args.status:
            result = human_decision.counts(db_path=args.db_path or None)
        else:
            result = human_decision.redrive(db_path=args.db_path or None, apply=not args.dry_run)
    elif args.cmd == "ledger":
        from . import ledger

        rows = ledger.ledger_lookup(
            internet_message_id=args.internet_id,
            graph_message_id=args.graph_id,
            job_id=args.job_id,
            db_path=args.db_path or None,
        )
        if args.json:
            result = {"rows": rows}
        else:
            print(ledger.format_history(rows))
            return 0 if rows else 1
    elif args.cmd == "ledger-backfill":
        from . import ledger

        result = ledger.backfill(db_path=args.db_path or None, apply=args.apply)
    elif args.cmd == "run-classifier-once":
        from .classifier import run_classifier_once

        result = run_classifier_once(args)
    elif args.cmd == "classifier-loop":
        from monitoring import healthchecks_ping

        healthchecks_ping.start_heartbeat("mail-intake-classifier")
        from .classifier import classifier_loop

        result = classifier_loop(args)
    elif args.cmd == "worker-casework":
        from . import worker_mail

        db = args.db_path or None
        if args.matter and args.casework_set:
            worker_mail.set_matter_casework(
                args.matter, None if args.casework_set == "clear" else args.casework_set == "on", args.by or "cli", db_path=db
            )
        result = {"matter": args.matter, "casework": worker_mail.casework_enabled(args.matter, db_path=db)} if args.matter else {"note": "casework is on for every matter unless the matter has its own switch off; use --matter N --set on|off|clear"}
    elif args.cmd == "auto-reply-cleanup":
        from . import auto_reply

        result = auto_reply.cleanup(make_mail_client(args), apply=bool(args.apply), days=args.days, db_path=args.db_path or None)
        record_runtime(
            "mail-intake auto-reply-cleanup",
            ["tools/mail_intake/auto_reply.py", "ops/caseforge-ops.sqlite3"],
            ["ops/caseforge-ops.sqlite3"] if args.apply else [],
            {
                "mode": result["mode"],
                "triggers_checked": result["court_reply_triggers"]["checked"],
                "triggers_set_aside": result["court_reply_triggers"]["set_aside"],
                "billed_for_automatic_reply": result["billing"]["billed_for_automatic_reply"],
            },
        )
    elif args.cmd == "generate-client-state":
        print(generate_client_state())
        return 0
    else:
        parser.error(f"unknown command: {args.cmd}")
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True))
    return 0
