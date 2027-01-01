
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import urllib.request
from typing import Any

import azure.functions as func
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
from azure.data.tables import TableClient, UpdateMode

import canary

TABLE = "canary"
PARTITION = "canary"

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


def _env(name: str) -> str:
    return str(os.environ.get(name, "") or "").strip()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _table() -> TableClient:
    client = TableClient.from_connection_string(_env("AzureWebJobsStorage"), TABLE)
    try:
        client.create_table()
    except HttpResponseError:
        pass
    return client


def _reply(code: int, **body: Any) -> func.HttpResponse:
    return func.HttpResponse(json.dumps(body), status_code=code, mimetype="application/json")


def _row(table: TableClient, source: str) -> dict[str, Any] | None:
    try:
        return dict(table.get_entity(PARTITION, source))
    except ResourceNotFoundError:
        return None


def _send_telegram(text: str) -> bool:
    token, chat = _env("CANARY_TELEGRAM_BOT_TOKEN"), _env("CANARY_TELEGRAM_CHAT_ID")
    if not token or not chat:
        logging.error("canary alert not sent: Telegram settings are empty")
        return False
    try:
        with urllib.request.urlopen(canary.telegram_request(token, chat, text), timeout=15) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        logging.error("canary alert not sent: %s", type(exc).__name__)
        return False


def _probe(rule: dict[str, Any]) -> bool:
    url = _env(str(rule.get("probe_env", "")))
    if not url.startswith("https://"):
        return False
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "CaseForge-canary/1.0"}), timeout=10) as resp:
            return resp.status == 200
    except Exception as exc:
        logging.warning("canary probe: no answer (%s)", type(exc).__name__)
        return False


@app.route(route="beat", methods=["POST"])
def beat(req: func.HttpRequest) -> func.HttpResponse:
    raw = req.get_body()
    if len(raw) > canary.MAX_BODY_BYTES:
        return _reply(413, error="too large")
    try:
        parsed = canary.parse_beat(raw)
    except ValueError:
        return _reply(401, error="unauthorised")
    rule = (canary.load_policy().get("sources") or {}).get(parsed["source"])
    secret = _env(str(rule.get("secret_env", ""))) if isinstance(rule, dict) else ""
    if not isinstance(rule, dict) or not canary.verify_signature(
            secret.encode(), raw, req.headers.get("X-Canary-Signature", ""), req.headers.get("X-Canary-Timestamp", ""), _now()):
        return _reply(401, error="unauthorised")
    entity = {"PartitionKey": PARTITION, "RowKey": parsed["source"], **canary.record_beat(parsed, rule, _now())}
    _table().upsert_entity(entity, mode=UpdateMode.MERGE)
    return _reply(200, status="ok")


@app.timer_trigger(schedule="0 * * * * *", arg_name="timer", run_on_startup=False)
def watch(timer: func.TimerRequest) -> None:
    table = _table()
    for source, rule in (canary.load_policy().get("sources") or {}).items():
        try:
            seen = _row(table, source)
            if rule.get("probe_env") and _probe(rule):
                beat_fields = canary.record_beat({}, rule, _now())
                seen = {**(seen or {}), **beat_fields}
                table.upsert_entity({"PartitionKey": PARTITION, "RowKey": source, **beat_fields}, mode=UpdateMode.MERGE)
            row, alert = canary.step(source, rule, seen, _now())
            if alert is not None and _send_telegram(canary.format_alert(alert)):
                row["pending_alert"] = ""
            entity = {"PartitionKey": PARTITION, "RowKey": source, **{k: row.get(k, "") for k in canary.STATE_FIELDS}}
            table.upsert_entity(entity, mode=UpdateMode.MERGE)
        except Exception:
            logging.exception("canary step failed for %s; retried next minute", source)
