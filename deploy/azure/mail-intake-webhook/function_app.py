
from __future__ import annotations

import datetime as dt
import hmac
import json
import logging
import os
from typing import Any

import azure.functions as func
from azure.storage.queue import QueueClient


DEFAULT_MAX_BODY_BYTES = 64 * 1024
QUEUE_SCHEMA = "caseforge.azure-graph-webhook.v1"

WORKFLOW_CONFIG = {
    "mail": {
        "queue_env": ("CASEFORGE_WEBHOOK_QUEUE_NAME", "CASEFORGE_MAIL_INTAKE_AZURE_QUEUE_NAME"),
        "client_state_env": ("CASEFORGE_MAIL_INTAKE_WEBHOOK_CLIENT_STATE",),
    },
}

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


def utc_now_z() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default) or "").strip()


def _json_response(status: int, payload: dict[str, Any]) -> func.HttpResponse:
    return func.HttpResponse(
        body=json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        status_code=status,
        mimetype="application/json",
    )


def _env_first(names: tuple[str, ...]) -> str:
    for name in names:
        value = _env(name)
        if value:
            return value
    return ""


def _queue_client(workflow: str) -> QueueClient:
    config = WORKFLOW_CONFIG.get(workflow)
    if not config:
        raise RuntimeError(f"Unknown workflow: {workflow}")
    queue_name = _env_first(config["queue_env"])
    if not queue_name:
        raise RuntimeError(f"Missing queue setting for workflow: {workflow}")
    connection_string = _env("AzureWebJobsStorage")
    if not connection_string:
        raise RuntimeError("Missing AzureWebJobsStorage")
    return QueueClient.from_connection_string(connection_string, queue_name)


def _client_state(workflow: str) -> str:
    config = WORKFLOW_CONFIG.get(workflow)
    if not config:
        return ""
    return _env_first(config["client_state_env"])


def _route_allowed(route_secret: str) -> bool:
    expected = _env("CASEFORGE_WEBHOOK_ROUTE_SECRET")
    return bool(expected) and hmac.compare_digest(str(route_secret or ""), expected)


def _validated_notifications(payload: dict[str, Any], workflow: str) -> tuple[list[dict[str, Any]], int]:
    expected_state = _client_state(workflow)
    if not expected_state:
        logging.error("client state not configured for workflow %s; refusing every notification", workflow)
    accepted: list[dict[str, Any]] = []
    rejected = 0
    for item in payload.get("value") or []:
        if not isinstance(item, dict):
            rejected += 1
            continue
        client_state = str(item.get("clientState") or "").strip()
        if not expected_state or not hmac.compare_digest(client_state, expected_state):
            rejected += 1
            continue
        cleaned = dict(item)
        cleaned.pop("clientState", None)
        accepted.append(cleaned)
    return accepted, rejected


def _handle_graph_webhook(req: func.HttpRequest, workflow: str) -> func.HttpResponse:
    route_secret = str(req.route_params.get("route_secret") or "")
    if workflow not in WORKFLOW_CONFIG or not _route_allowed(route_secret):
        return func.HttpResponse(status_code=404)

    validation_token = str(req.params.get("validationToken") or "")
    if validation_token:
        return func.HttpResponse(validation_token, status_code=200, mimetype="text/plain")

    if req.method.upper() == "GET":
        return func.HttpResponse(status_code=204)
    if req.method.upper() != "POST":
        return func.HttpResponse(status_code=405)

    body = req.get_body() or b""
    max_body = max(1, int(_env("CASEFORGE_WEBHOOK_MAX_BODY_BYTES", str(DEFAULT_MAX_BODY_BYTES))))
    if len(body) > max_body:
        return func.HttpResponse(status_code=413)

    content_type = str(req.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if content_type != "application/json" and not content_type.endswith("+json"):
        return func.HttpResponse(status_code=415)

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return func.HttpResponse(status_code=400)
    if not isinstance(payload, dict) or not isinstance(payload.get("value"), list):
        return func.HttpResponse(status_code=400)

    accepted, rejected = _validated_notifications(payload, workflow)
    queue = _queue_client(workflow)
    for item in accepted:
        queue.send_message(
            json.dumps(
                {
                    "schema": QUEUE_SCHEMA,
                    "source": "azure-function-graph-webhook",
                    "workflow": workflow,
                    "queued_utc": utc_now_z(),
                    "notification": item,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
            time_to_live=-1,
        )

    return _json_response(
        202,
        {
            "accepted": len(accepted),
            "queued": len(accepted),
            "rejected": rejected,
        },
    )


@app.route(route="graph/{route_secret}/mail", methods=["GET", "POST"])
def mail(req: func.HttpRequest) -> func.HttpResponse:
    return _handle_graph_webhook(req, "mail")
