
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import azure.functions as func
from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import TableClient, UpdateMode
from azure.storage.queue import QueueClient

import gate

GRAPH = "https://graph.microsoft.com/v1.0"
TABLE = "sendgate"
EVENT_QUEUE = "send-gate-events"
MAX_BODY_BYTES = 64 * 1024

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)
_token: dict[str, Any] = {"value": "", "expires": 0.0}


def _env(name: str) -> str:
    return str(os.environ.get(name, "") or "").strip()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)



def _graph_token() -> str:
    if _token["value"] and time.time() < _token["expires"] - 60:
        return _token["value"]
    data = urllib.parse.urlencode({
        "client_id": _env("GRAPH_SEND_CLIENT_ID"), "client_secret": _env("GRAPH_SEND_CLIENT_SECRET"),
        "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials",
    }).encode()
    url = f"https://login.microsoftonline.com/{_env('GRAPH_TENANT_ID')}/oauth2/v2.0/token"
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=20) as resp:
        body = json.load(resp)
    _token.update(value=body["access_token"], expires=time.time() + int(body.get("expires_in", 3000)))
    return _token["value"]


def _graph(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(f"{GRAPH}{path}", data=data, method=method)
    req.add_header("Authorization", f"Bearer {_graph_token()}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def _msg_path(draft_id: str) -> str:
    return f"/users/{urllib.parse.quote(_env('GRAPH_SEND_MAILBOX_UPN'), safe='@')}/messages/{urllib.parse.quote(draft_id, safe='')}"


class GraphUnavailable(RuntimeError):

    def __init__(self, step: str) -> None:
        super().__init__(f"Graph unavailable while {step}")
        self.step = step


def _graph_step(step: str, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    try:
        return _graph(method, path, payload)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise
        raise GraphUnavailable(step) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise GraphUnavailable(step) from exc


def _fetch(draft_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    try:
        draft = _graph_step("reading the draft", "GET", _msg_path(draft_id) + "?$select=subject,body,toRecipients,ccRecipients,bccRecipients,categories,isDraft,internetMessageId")
        atts = _graph_step("reading the draft's attachments", "GET", _msg_path(draft_id) + "/attachments").get("value", [])
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return (draft, atts) if draft.get("isDraft") else None


def _graph_down(exc: GraphUnavailable) -> func.HttpResponse:
    logging.warning("send gate: %s", exc)
    return _reply(502, error="graph unavailable", step=exc.step,
                  message=f"Microsoft Graph is unavailable while {exc.step}. Nothing was armed or sent. Try again.")


def _set_categories(draft_id: str, extra: str | None) -> None:
    cats = [gate.AI_DRAFTED] + ([extra] if extra else [])
    _graph("PATCH", _msg_path(draft_id), {"categories": cats})



def _table() -> TableClient:
    client = TableClient.from_connection_string(_env("AzureWebJobsStorage"), TABLE)
    try:
        client.create_table()
    except HttpResponseError:
        pass
    return client


def _row_key(draft_id: str) -> str:
    return hashlib.sha256(draft_id.encode()).hexdigest()[:40]


def _emit(event: str, row: dict[str, Any], reason: str = "") -> None:
    try:
        message = {"event": event, "draft_id": row.get("draft_id"), "class": row.get("draft_class"),
                   "status": row.get("status"), "reason": reason, "at": _now().isoformat(),
                   "internet_message_id": row.get("internet_message_id", ""),
                   "matter_id": row.get("matter_id", ""), "sent_utc": row.get("sent_at", "")}
        queue = QueueClient.from_connection_string(_env("AzureWebJobsStorage"), EVENT_QUEUE)
        try:
            queue.create_queue()
        except ResourceExistsError:
            pass
        queue.send_message(json.dumps(message))
    except Exception:
        logging.exception("send-gate event not queued")


def _reply(code: int, **body: Any) -> func.HttpResponse:
    return func.HttpResponse(json.dumps(body), status_code=code, mimetype="application/json")


def _authenticated(req: func.HttpRequest) -> bool:
    raw = req.get_body()
    return len(raw) <= MAX_BODY_BYTES and gate.verify_signature(
        _env("SEND_GATE_ARM_KEY").encode(), raw, req.headers.get("X-Gate-Signature", ""),
        req.headers.get("X-Gate-Timestamp", ""), _now())



@app.route(route="arm", methods=["POST"])
def arm(req: func.HttpRequest) -> func.HttpResponse:
    if not _authenticated(req):
        return _reply(401, error="unauthorised")
    try:
        body = req.get_json()
        draft_id, draft_class = str(body["draft_id"]), str(body["draft_class"])
        expected = [str(a) for a in body.get("expected_recipients") or []]
    except (ValueError, KeyError, TypeError):
        return _reply(400, error="bad request")
    policy = gate.load_policy()
    rule = (policy.get("classes") or {}).get(draft_class)
    due = gate.resolve_sends_at(rule, _now(), body.get("delay_minutes")) if isinstance(rule, dict) else None
    if isinstance(rule, dict) and due is None:
        return _reply(422, error="refused", reasons=["delay outside the class limit"])
    try:
        fetched = _fetch(draft_id)
    except GraphUnavailable as exc:
        return _graph_down(exc)
    if fetched is None:
        return _reply(404, error="draft not found")
    draft, atts = fetched
    reasons = gate.check_policy(policy, draft_class, draft, atts, expected)
    if reasons:
        return _reply(422, error="refused", reasons=reasons)
    table = _table()
    try:
        existing = table.get_entity("gate", _row_key(draft_id))
        if existing.get("status") in ("counting", "sending", "sent"):
            return _reply(409, error="already armed or sent", status=existing.get("status"))
    except ResourceNotFoundError:
        pass
    key = gate.dedupe_key(draft_class, draft, body.get("round"))
    why = _claim(table, key, draft_id)
    if why:
        return _reply(422, error="refused", reasons=[why])
    now = _now()
    delay = max(1, -(-int((due - now).total_seconds()) // 60))
    row = {"PartitionKey": "gate", "RowKey": _row_key(draft_id), "draft_id": draft_id, "draft_class": draft_class,
           "armed_hash": gate.content_hash(draft, atts, _env("SEND_GATE_HMAC_KEY").encode()),
           "armed_at": now.isoformat(), "sends_at": due.astimezone(dt.timezone.utc).isoformat(),
           "status": "counting", "minutes_left": delay, "reason": "",
           "internet_message_id": str(draft.get("internetMessageId") or ""),
           "matter_id": str(body.get("matter_id") or "")[:64], "sent_at": "", "dedupe_key": key}
    table.upsert_entity(row, mode=UpdateMode.REPLACE)
    _emit("armed", row)
    return _reply(202, status="counting", sends_at=row["sends_at"])


@app.route(route="cancel", methods=["POST"])
def cancel(req: func.HttpRequest) -> func.HttpResponse:
    if not _authenticated(req):
        return _reply(401, error="unauthorised")
    try:
        draft_id = str(req.get_json()["draft_id"])
    except (ValueError, KeyError, TypeError):
        return _reply(400, error="bad request")
    table = _table()
    try:
        row = table.get_entity("gate", _row_key(draft_id))
    except ResourceNotFoundError:
        return _reply(404, error="not armed")
    if row.get("status") != "counting":
        return _reply(409, error="not counting", status=row.get("status"))
    _stop(table, row, "cancelled by caller")
    return _reply(200, status="cancelled")



def _claim(table: TableClient, key: str, draft_id: str) -> str:

    def create(k: str, d: str) -> bool:
        try:
            table.create_entity({"PartitionKey": gate.DEDUPE_PARTITION, "RowKey": k, "draft_id": d})
            return True
        except ResourceExistsError:
            return False

    def read(k: str) -> tuple[str, Any]:
        held = table.get_entity(gate.DEDUPE_PARTITION, k)
        return str(held.get("draft_id") or ""), held

    def status_of(d: str) -> str:
        try:
            return str(table.get_entity("gate", _row_key(d)).get("status") or "")
        except ResourceNotFoundError:
            return ""

    def take(k: str, d: str, held: Any) -> bool:
        held["draft_id"] = d
        try:
            table.update_entity(held, mode=UpdateMode.REPLACE, etag=held.metadata["etag"], match_condition=MatchConditions.IfNotModified)
            return True
        except HttpResponseError:
            return False

    return gate.claim_dedupe(key, draft_id, create=create, read=read, status_of=status_of, take=take)


def _stop(table: TableClient, row: dict[str, Any], reason: str) -> None:
    row.update(status="cancelled", reason=reason)
    table.update_entity(row, mode=UpdateMode.MERGE)
    try:
        _set_categories(row["draft_id"], gate.SEND_STOPPED)
    except Exception:
        logging.exception("could not mark a stopped draft")
    _emit("cancelled", row, reason)


def _send(table: TableClient, row: dict[str, Any]) -> None:
    row["status"] = "sending"
    try:
        table.update_entity(row, mode=UpdateMode.MERGE, etag=row.metadata["etag"], match_condition=MatchConditions.IfNotModified)
    except HttpResponseError:
        return
    try:
        _set_categories(row["draft_id"], gate.AUTO_SENT)
        _graph("POST", _msg_path(row["draft_id"]) + "/send")
        row.update(status="sent", reason="", sent_at=_now().isoformat())
        event = "sent"
    except Exception as exc:
        row.update(status="failed", reason=f"send failed: {type(exc).__name__}")
        event = "failed"
    table.update_entity(row, mode=UpdateMode.MERGE)
    _emit(event, row, row.get("reason", ""))


@app.timer_trigger(schedule="0 * * * * *", arg_name="timer", run_on_startup=False)
def countdown(timer: func.TimerRequest) -> None:
    table = _table()
    key = _env("SEND_GATE_HMAC_KEY").encode()
    for row in table.query_entities("PartitionKey eq 'gate' and status eq 'counting'"):
        try:
            fetched = _fetch(row["draft_id"])
            current = gate.content_hash(fetched[0], fetched[1], key) if fetched else None
            action, _minutes_left, reason = gate.tick(
                row["armed_hash"], current, dt.datetime.fromisoformat(row["sends_at"]), _now(),
                stopped=bool(fetched and gate.carries(fetched[0], gate.SEND_STOPPED)))
            if action == "cancel":
                _stop(table, row, reason)
            elif action == "send":
                _send(table, row)
        except Exception:
            logging.exception("countdown step failed; the row stays counting and is retried next minute")
