#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

GRAPH = "https://graph.microsoft.com/v1.0"
POLL_SECONDS = 15
MAX_WAIT_SECONDS = 30 * 60

QUERIES: dict[str, list[str]] = {
    "exchange": ["exchangeItem", "exchangeItemGroup"],
    "files": ["sharePointFileOperation"],
    "entra": ["azureActiveDirectoryStsLogon", "azureActiveDirectory"],
}
FILE_OPERATIONS = frozenset({
    "FileUploaded", "FileModified", "FileRenamed", "FileMoved", "FileRecycled", "FileDeleted", "FileCopied", "FileRestored",
    "FolderCreated", "FolderRenamed", "FolderMoved", "FolderRecycled", "FolderDeleted", "FolderCopied", "FolderRestored",
})
SIGNIN_OPERATIONS = frozenset({"UserLoggedIn", "UserLoginFailed"})
LIBRARY_PREFIXES = ("Shared Documents/", "Documents/")

Http = Callable[[str, str, "dict[str, Any] | None", "dict[str, str]"], "tuple[int, dict[str, Any]]"]


class AuditIngestError(RuntimeError):
    pass


def _http(method: str, url: str, body: dict[str, Any] | None, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    data = None
    sent = dict(headers)
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        sent["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=sent, method=method)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {"error": exc.read().decode("utf-8", "replace")[:300]}


def _token(http: Http) -> str:
    import env_config

    secret = lambda name, env=None: env_config.get_secret(name, env_var=env).reveal()
    tenant = secret("microsoft-tenant-id", "GRAPH_TENANT_ID")
    form = urllib.parse.urlencode({
        "client_id": secret("audit-log-client-id"), "client_secret": secret("audit-log-client-secret"),
        "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials",
    }).encode("utf-8")
    request = urllib.request.Request(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", data=form, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return str(json.loads(response.read())["access_token"])
    except (urllib.error.URLError, KeyError, ValueError) as exc:
        raise AuditIngestError(f"could not get an audit token: {type(exc).__name__}") from exc


def fetch_all(token: str, start: dt.datetime, end: dt.datetime, *, http: Http = _http, sleep: Callable[[float], None] = time.sleep) -> dict[str, list[dict[str, Any]]]:
    headers = {"Authorization": f"Bearer {token}"}
    stamp = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
    pending: dict[str, str] = {}
    for name, types in QUERIES.items():
        status, body = http("POST", f"{GRAPH}/security/auditLog/queries", {
            "displayName": f"caseforge-ms-audit-ingest-{name}", "filterStartDateTime": stamp(start), "filterEndDateTime": stamp(end), "recordTypeFilters": types,
        }, headers)
        if status not in (200, 201) or "id" not in body:
            raise AuditIngestError(f"could not start the {name} audit query ({status})")
        pending[name] = str(body["id"])
    records: dict[str, list[dict[str, Any]]] = {}
    waited = 0.0
    while pending:
        sleep(POLL_SECONDS)
        waited += POLL_SECONDS
        if waited > MAX_WAIT_SECONDS:
            raise AuditIngestError(f"the audit queries were still running after {MAX_WAIT_SECONDS // 60} minutes: {sorted(pending)}")
        for name, query_id in list(pending.items()):
            status, body = http("GET", f"{GRAPH}/security/auditLog/queries/{query_id}", None, headers)
            state = body.get("status") if isinstance(body, dict) else None
            if state in ("failed", "cancelled"):
                raise AuditIngestError(f"the {name} audit query {state}")
            if state != "succeeded":
                continue
            del pending[name]
            rows: list[dict[str, Any]] = []
            url: str | None = f"{GRAPH}/security/auditLog/queries/{query_id}/records?$top=1000"
            while url:
                status, page = http("GET", url, None, headers)
                if status != 200:
                    raise AuditIngestError(f"could not read the {name} audit records ({status})")
                rows.extend(page.get("value", []))
                url = page.get("@odata.nextLink")
            records[name] = rows
    return records




def _s(value: Any, limit: int = 600) -> str:
    return "" if value is None else str(value).strip()[:limit]


def _library_relative(url: str) -> str:
    text = urllib.parse.unquote(_s(url, 1200)).strip("/")
    for prefix in LIBRARY_PREFIXES:
        if text.startswith(prefix):
            return text[len(prefix):]
    return text


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}".strip("/") if name else folder


def normalise_file(record: dict[str, Any]) -> dict[str, Any] | None:
    data = record.get("auditData") or {}
    operation = _s(record.get("operation"))
    if operation not in FILE_OPERATIONS:
        return None
    site = _s(data.get("SiteUrl"), 300)
    source_name = _s(data.get("SourceFileName"), 300)
    dest_name = _s(data.get("DestinationFileName"), 300)
    return {
        "id": _s(record.get("id"), 80), "created_utc": _s(record.get("createdDateTime"), 40)[:19] + "Z",
        "workload": "OneDrive" if "-my.sharepoint.com" in site else "SharePoint", "operation": operation,
        "user_upn": _s(record.get("userPrincipalName") or record.get("userId"), 200), "user_type": _s(record.get("userType"), 30),
        "app_id": _s(data.get("ApplicationId"), 80), "client_ip": _s(data.get("ClientIP"), 60),
        "source_path": _join(_library_relative(data.get("SourceRelativeUrl")), source_name),
        "dest_path": _join(_library_relative(data.get("DestinationRelativeUrl")), dest_name) if (data.get("DestinationRelativeUrl") or dest_name) else "",
        "source_name": source_name, "dest_name": dest_name, "site_url": site,
        "detail_json": json.dumps({"item_type": _s(data.get("ItemType"), 20), "user_agent": _s(data.get("UserAgent"), 100)}),
    }


def normalise_exchange(record: dict[str, Any]) -> dict[str, Any] | None:
    data = record.get("auditData") or {}
    operation = _s(record.get("operation"))
    if not operation:
        return None
    item = data.get("Item") or {}
    affected = data.get("AffectedItems") or []
    if not item and affected:
        item = affected[0] or {}
    folder = (item.get("ParentFolder") or {}).get("Path") or (data.get("Folder") or {}).get("Path") or ""
    dest = (data.get("DestFolder") or {}).get("Path") or ""
    return {
        "id": _s(record.get("id"), 80), "created_utc": _s(record.get("createdDateTime"), 40)[:19] + "Z",
        "workload": "Exchange", "operation": operation,
        "user_upn": _s(record.get("userPrincipalName") or record.get("userId"), 200), "user_type": _s(record.get("userType"), 30),
        "app_id": _s(data.get("ClientAppId") or data.get("AppId"), 80),
        "client_ip": _s(data.get("ClientIPAddress") or data.get("ClientIP"), 60),
        "source_path": _s(folder, 600), "dest_path": _s(dest, 600), "source_name": _s(item.get("Subject"), 300), "dest_name": "",
        "site_url": _s(data.get("MailboxOwnerUPN"), 200),
        "detail_json": json.dumps({"client_info": _s(data.get("ClientInfoString"), 80), "affected": len(affected) or (1 if item else 0)}),
    }


def normalise_admin(record: dict[str, Any]) -> dict[str, Any] | None:
    data = record.get("auditData") or {}
    operation = _s(record.get("operation"), 200)
    if not operation or operation in SIGNIN_OPERATIONS:
        return None
    actor = (data.get("Actor") or [{}])[0] if isinstance(data.get("Actor"), list) and data.get("Actor") else {}
    targets = [_s(t.get("ID"), 80) for t in (data.get("Target") or []) if isinstance(t, dict)][:3]
    return {
        "id": _s(record.get("id"), 80), "created_utc": _s(record.get("createdDateTime"), 40)[:19] + "Z",
        "workload": "Entra", "operation": operation,
        "user_upn": _s(record.get("userPrincipalName") or record.get("userId") or actor.get("ID"), 200), "user_type": _s(record.get("userType"), 30),
        "app_id": _s(data.get("ApplicationId"), 80), "client_ip": _s(data.get("ActorIpAddress"), 60),
        "source_path": "", "dest_path": "", "source_name": ", ".join(t for t in targets if t), "dest_name": "", "site_url": "",
        "detail_json": json.dumps({"result": _s(data.get("ResultStatus"), 40)}),
    }


def normalise_signin(record: dict[str, Any]) -> dict[str, Any] | None:
    data = record.get("auditData") or {}
    operation = _s(record.get("operation"))
    if operation not in SIGNIN_OPERATIONS:
        return None
    extended = {e.get("Name"): e.get("Value") for e in (data.get("ExtendedProperties") or []) if isinstance(e, dict)}
    device = {e.get("Name"): e.get("Value") for e in (data.get("DeviceProperties") or []) if isinstance(e, dict)}
    error = _s(data.get("ErrorNumber"), 20)
    return {
        "id": _s(record.get("id"), 80), "created_utc": _s(record.get("createdDateTime"), 40)[:19] + "Z",
        "user_upn": _s(record.get("userPrincipalName") or record.get("userId"), 200),
        "result": "failed" if operation == "UserLoginFailed" else ("success" if error in ("0", "") else "interrupted"), "error_code": error,
        "client_ip": _s(data.get("ActorIpAddress"), 60), "app_id": _s(data.get("ApplicationId"), 80),
        "user_agent": _s(extended.get("UserAgent"), 160), "request_type": _s(extended.get("RequestType"), 40),
        "os": _s(device.get("OS"), 40), "browser": _s(device.get("BrowserType"), 40),
    }


def normalise(records: dict[str, list[dict[str, Any]]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    signins: list[dict[str, Any]] = []
    for record in records.get("files", []):
        row = normalise_file(record)
        if row:
            events.append(row)
    for record in records.get("exchange", []):
        row = normalise_exchange(record)
        if row:
            events.append(row)
    for record in records.get("entra", []):
        sign = normalise_signin(record)
        if sign:
            signins.append(sign)
            continue
        admin = normalise_admin(record)
        if admin:
            events.append(admin)
    return events, signins



EVENT_COLUMNS = ("id", "created_utc", "workload", "operation", "user_upn", "user_type", "app_id", "client_ip",
                 "source_path", "dest_path", "source_name", "dest_name", "site_url", "detail_json")
SIGNIN_COLUMNS = ("id", "created_utc", "user_upn", "result", "error_code", "client_ip", "app_id", "user_agent", "request_type", "os", "browser")


def store(conn: Any, events: list[dict[str, Any]], signins: list[dict[str, Any]]) -> tuple[int, int]:
    def insert(table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> int:
        before = conn.total_changes
        conn.executemany(
            f"INSERT OR IGNORE INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            [tuple(row.get(c, "") for c in columns) for row in rows if row.get("id")],
        )
        return conn.total_changes - before

    added = (insert("ms_audit_events", EVENT_COLUMNS, events), insert("ms_signins", SIGNIN_COLUMNS, signins))
    conn.commit()
    return added


def ingest(hours: int = 30, *, dry_run: bool = False, http: Http = _http, now: dt.datetime | None = None, sleep: Callable[[float], None] = time.sleep, conn: Any = None) -> dict[str, int]:
    end = now or dt.datetime.now(dt.timezone.utc)
    records = fetch_all(_token(http) if http is _http else "test-token", end - dt.timedelta(hours=hours), end, http=http, sleep=sleep)
    events, signins = normalise(records)
    result = {"records": sum(len(v) for v in records.values()), "events": len(events), "signins": len(signins), "events_added": 0, "signins_added": 0}
    if dry_run:
        return result
    if conn is not None:
        result["events_added"], result["signins_added"] = store(conn, events, signins)
        return result
    import ops_db

    with ops_db.connect() as db:
        result["events_added"], result["signins_added"] = store(db, events, signins)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copy Microsoft's audit log into the ops database.")
    parser.add_argument("--hours", type=int, default=30, help="how far back to read (overlaps the last run on purpose)")
    parser.add_argument("--dry-run", action="store_true", help="read and count, store nothing")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(ingest(args.hours, dry_run=args.dry_run)))
    except AuditIngestError as exc:
        print(f"ms_audit_ingest: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
