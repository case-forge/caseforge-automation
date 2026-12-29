#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

import csv_safe


def default_db() -> str:
    explicit = os.getenv("CASEFORGE_TELEMETRY_DB", "").strip()
    if explicit:
        return explicit
    import ops_db

    configured = ops_db.configured_ops_db_path()
    return str(configured) if configured else ""
DEFAULT_LIMIT = 200
PURVIEW_STYLE_COLUMNS = [
    "CreationTime",
    "RecordType",
    "Workload",
    "Operation",
    "UserId",
    "ClientIP",
    "ObjectId",
    "SiteUrl",
    "SourceFileName",
    "SourceRelativeUrl",
    "DestinationFileName",
    "DestinationRelativeUrl",
    "ResultStatus",
    "RiskLevel",
    "EvidenceSource",
    "LocalEventId",
    "AuditData",
]
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
DESTRUCTIVE_METHODS = {"PATCH", "DELETE"}
DESTRUCTIVE_WORDS = ("delete", "deleted", "remove", "removed", "move", "moved", "rename", "renamed", "purge")
QUEUE_CLEANUP_COMMAND_PREFIXES = (
    "graph-webhook-relay pull-azure-queue",
    "mail-intake pull-azure-queue",
)
ROUTINE_CALENDAR_PATCH_ACTORS = {
    "hearing-calendar-lint-cron",
    "caseforge-startup",
}
ROUTINE_EMAIL_HIDDEN_STATE_ACTORS = {
    "email-print-archive-worker",
}
ROUTINE_ALERTS = {
    ("local.graph_api_calls", "caseforge-startup", "GraphPATCH", "ExchangeCalendar", "Succeeded"),
    ("local.graph_api_calls", "caseforge-startup", "GraphPATCH", "GraphSubscription", "Succeeded"),
    ("local.graph_api_calls", "hearing-calendar-lint-cron", "GraphPATCH", "ExchangeCalendar", "Succeeded"),
    ("local.runtime_activation_events", "graph-index-cron", "graph_index_refresh", "CaseForgeAutomation", "success"),
    ("local.runtime_activation_events", "prune-scratch-cron", "prune-scratch", "CaseForgeAutomation", "success"),
}


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def parse_time(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.endswith("Z"):
        return raw
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def default_since(hours: int) -> str:
    return (utc_now() - dt.timedelta(hours=max(1, hours))).isoformat(timespec="seconds").replace("+00:00", "Z")


def load_json(value: str, fallback: Any) -> Any:
    try:
        return json.loads(value or "")
    except Exception:
        return fallback


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def classify_graph_workload(call_type: str, url: str, payload: dict[str, Any]) -> str:
    lowered = str(url or "").lower()
    if call_type == "graph-file-http-call":
        scope = str(payload.get("path_scope") or "").strip()
        return f"SharePoint/OneDrive:{scope}" if scope else "SharePoint/OneDrive"
    if "login.microsoftonline.com" in lowered:
        return "MicrosoftEntraToken"
    if "/messages" in lowered or "/mailfolders" in lowered or "/outlook/" in lowered:
        return "Exchange"
    if "/events" in lowered or "/calendar" in lowered:
        return "ExchangeCalendar"
    if "/todo/" in lowered:
        return "MicrosoftToDo"
    if "/subscriptions" in lowered:
        return "GraphSubscription"
    if "/drive" in lowered or "/drives/" in lowered:
        return "SharePoint/OneDrive"
    return "MicrosoftGraph"


def classify_graph_operation(method: str, call_type: str, payload: dict[str, Any]) -> str:
    method = str(method or "").upper()
    phase = str(payload.get("phase") or "").strip()
    failure = str(payload.get("failure_class") or "").strip()
    if call_type == "graph-file-http-call":
        if phase == "blocked":
            return f"BlockedGraphFile{method}"
        if phase == "preflight":
            return f"PreflightGraphFile{method}"
        return f"GraphFile{method}"
    if failure:
        return f"Graph{method}:{failure}"
    return f"Graph{method}"


def graph_result(success: int, status: int, payload: dict[str, Any]) -> str:
    phase = str(payload.get("phase") or "")
    failure = str(payload.get("failure_class") or "")
    if phase == "blocked":
        return "Blocked"
    if int(success or 0):
        return "Succeeded"
    if failure:
        return f"Failed:{failure}"
    return f"Failed:{status}"


def _payload_body_summary(payload: dict[str, Any]) -> dict[str, Any]:
    body_summary = payload.get("body_summary")
    return body_summary if isinstance(body_summary, dict) else {}


def is_routine_calendar_patch(workload: str, runtime_label: str, result: str, payload: dict[str, Any]) -> bool:
    if workload != "ExchangeCalendar" or result != "Succeeded":
        return False
    if str(runtime_label or "") not in ROUTINE_CALENDAR_PATCH_ACTORS:
        return False
    body_summary = _payload_body_summary(payload)
    return bool(body_summary.get("subject_ref")) and set(body_summary).issubset({"subject_ref"})


def is_routine_email_hidden_state_patch(workload: str, runtime_label: str, result: str, payload: dict[str, Any]) -> bool:
    if workload != "Exchange" or result != "Succeeded":
        return False
    if str(runtime_label or "") not in ROUTINE_EMAIL_HIDDEN_STATE_ACTORS:
        return False
    body_summary = _payload_body_summary(payload)
    return int(body_summary.get("extended_property_count") or 0) > 0 and set(body_summary).issubset(
        {"extended_property_count"}
    )


def graph_risk(
    method: str,
    result: str,
    operation: str,
    *,
    workload: str = "",
    url: str = "",
    payload: dict[str, Any] | None = None,
    runtime_label: str = "",
) -> str:
    method = str(method or "").upper()
    payload = payload if isinstance(payload, dict) else {}
    text = f"{result} {operation}".lower()
    if "blocked" in text:
        return "high"
    if (
        method == "PATCH"
        and str(workload or "") == "MicrosoftToDo"
        and str(result or "") == "Succeeded"
    ):
        return "medium"
    if method == "PATCH" and (
        is_routine_calendar_patch(str(workload or ""), str(runtime_label or ""), str(result or ""), payload)
        or is_routine_email_hidden_state_patch(str(workload or ""), str(runtime_label or ""), str(result or ""), payload)
    ):
        return "medium"
    if method in DESTRUCTIVE_METHODS:
        return "high"
    if method in WRITE_METHODS:
        return "medium"
    if "failed" in text:
        return "review"
    return "low"


def metric_has_positive_destructive_action(value: Any, *, ignored_keys: set[str] | None = None) -> bool:
    ignored_keys = ignored_keys or set()
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key or "").lower()
            if key_text in ignored_keys:
                continue
            if any(word in key_text for word in DESTRUCTIVE_WORDS):
                if isinstance(item, bool):
                    if item:
                        return True
                elif isinstance(item, (int, float)):
                    if item > 0:
                        return True
                elif isinstance(item, (list, tuple, set, dict)):
                    if len(item) > 0:
                        return True
                elif str(item or "").strip():
                    return True
            if metric_has_positive_destructive_action(item, ignored_keys=ignored_keys):
                return True
    if isinstance(value, (list, tuple, set)):
        return any(metric_has_positive_destructive_action(item, ignored_keys=ignored_keys) for item in value)
    return False


def is_queue_cleanup_runtime(command: str, metrics: dict[str, Any]) -> bool:
    command_text = str(command or "").strip().lower()
    if not any(command_text.startswith(prefix) for prefix in QUEUE_CLEANUP_COMMAND_PREFIXES):
        return False
    if not isinstance(metrics, dict):
        return False
    return "deleted" in {str(key or "").lower() for key in metrics}


def runtime_risk(command: str, files_written: list[Any], metrics: dict[str, Any]) -> str:
    text = str(command or "").lower()
    if any(word in text for word in DESTRUCTIVE_WORDS):
        return "high"
    ignored_keys = {"deleted"} if is_queue_cleanup_runtime(command, metrics) else set()
    if metric_has_positive_destructive_action(metrics, ignored_keys=ignored_keys):
        return "high"
    if files_written:
        return "medium"
    return "low"


def actor(runtime_label: str, model_label: str) -> str:
    runtime = str(runtime_label or "unspecified-runtime").strip()
    model = str(model_label or "").strip()
    return f"{runtime}/{model}" if model else runtime


def graph_rows(conn: sqlite3.Connection, since: str, until: str, limit: int) -> Iterable[dict[str, str]]:
    query = """
        SELECT event_id, timestamp, call_type, method, url, status, success,
               duration_ms, attempt, retries, runtime_label, model_label, payload_json
        FROM graph_api_calls
        WHERE (? = '' OR timestamp >= ?)
          AND (? = '' OR timestamp <= ?)
        ORDER BY timestamp DESC
        LIMIT ?
    """
    for row in conn.execute(query, (since, since, until, until, limit)):
        yield graph_audit_row(row)


def graph_high_risk_candidate_rows(conn: sqlite3.Connection, since: str, until: str, limit: int) -> Iterable[dict[str, str]]:
    query = """
        SELECT event_id, timestamp, call_type, method, url, status, success,
               duration_ms, attempt, retries, runtime_label, model_label, payload_json
        FROM graph_api_calls
        WHERE (? = '' OR timestamp >= ?)
          AND (? = '' OR timestamp <= ?)
          AND (UPPER(method) IN ('PATCH', 'DELETE') OR payload_json LIKE '%blocked%')
        ORDER BY timestamp DESC
        LIMIT ?
    """
    for row in conn.execute(query, (since, since, until, until, limit)):
        yield graph_audit_row(row)


def graph_audit_row(row: Any) -> dict[str, str]:
    (
        event_id,
        timestamp,
        call_type,
        method,
        url,
        status,
        success,
        duration_ms,
        attempt,
        retries,
        runtime_label,
        model_label,
        payload_json,
    ) = row
    payload = load_json(payload_json, {})
    operation = classify_graph_operation(str(method or ""), str(call_type or ""), payload)
    result = graph_result(int(success or 0), int(status or 0), payload)
    workload = classify_graph_workload(str(call_type or ""), str(url or ""), payload)
    audit_data = {
        "local_table": "graph_api_calls",
        "event_id": event_id,
        "status": status,
        "success": bool(success),
        "duration_ms": duration_ms,
        "attempt": attempt,
        "retries": retries,
        "payload": payload,
    }
    return {
        "CreationTime": parse_time(str(timestamp or "")),
        "RecordType": str(call_type or "graph_api_call"),
        "Workload": workload,
        "Operation": operation,
        "UserId": actor(str(runtime_label or ""), str(model_label or "")),
        "ClientIP": "local-runtime",
        "ObjectId": str(url or ""),
        "SiteUrl": str(payload.get("path_scope") or ""),
        "SourceFileName": "",
        "SourceRelativeUrl": "",
        "DestinationFileName": "",
        "DestinationRelativeUrl": "",
        "ResultStatus": result,
        "RiskLevel": graph_risk(
            str(method or ""),
            result,
            operation,
            workload=workload,
            url=str(url or ""),
            payload=payload,
            runtime_label=str(runtime_label or ""),
        ),
        "EvidenceSource": "local.graph_api_calls",
        "LocalEventId": str(event_id or ""),
        "AuditData": compact_json(audit_data),
    }


def _audit_payload(row: dict[str, str]) -> dict[str, Any]:
    audit_data = load_json(str(row.get("AuditData") or ""), {})
    payload = audit_data.get("payload") if isinstance(audit_data, dict) else {}
    return payload if isinstance(payload, dict) else {}


def _graph_change_action(row: dict[str, str], payload: dict[str, Any]) -> str:
    method = str(payload.get("method") or "").upper()
    if not method:
        operation = str(row.get("Operation") or "").upper()
        method = next((item for item in WRITE_METHODS if operation.endswith(item)), "")
    workload = str(row.get("Workload") or "")
    url = str(row.get("ObjectId") or "").lower()
    phase = str(payload.get("phase") or "").lower()
    action_hint = str(payload.get("graph_action") or "").lower()

    if phase == "blocked":
        if workload.startswith("SharePoint/OneDrive"):
            return "Blocked file operation"
        return "Blocked Graph operation"

    if workload.startswith("SharePoint/OneDrive"):
        if method == "PUT":
            return "Uploaded file"
        if method == "POST":
            if action_hint == "create_folder":
                return "Created folder"
            return "Created OneDrive item"
        if method == "PATCH":
            return "Moved/renamed item"
        if method == "DELETE":
            return "Deleted item"

    if workload == "Exchange":
        if "/move" in url:
            return "Moved email"
        if "/messages" in url:
            if method == "POST":
                return "Created email draft"
            if method == "PATCH":
                return "Updated email metadata"
            if method == "DELETE":
                return "Deleted email"
        if "/outlook/mastercategories" in url:
            if method == "POST":
                return "Created mailbox category"
            if method == "PATCH":
                return "Updated mailbox category"
            if method == "DELETE":
                return "Deleted mailbox category"
        if method in WRITE_METHODS:
            return f"Changed Exchange item ({method})"

    return ""


def _hash_ref(prefix: str, value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}-{digest}"


def _graph_change_item(row: dict[str, str], payload: dict[str, Any]) -> str:
    old_path = str(payload.get("old_path") or "").strip()
    new_path = str(payload.get("new_path") or "").strip()
    if old_path and new_path:
        return f"{old_path} -> {new_path}"
    if old_path:
        return old_path
    path = str(payload.get("path") or "").strip()
    if path:
        return path
    item_name = str(payload.get("item_name") or "").strip()
    if item_name:
        return item_name
    body_summary = payload.get("body_summary") if isinstance(payload.get("body_summary"), dict) else {}
    subject = str(body_summary.get("subject") or "").strip()
    if subject:
        return f"Email: {subject}"
    body_summary = payload.get("body_summary") if isinstance(payload.get("body_summary"), dict) else {}
    subject_ref = str(body_summary.get("subject_ref") or "").strip()
    if subject_ref:
        return f"Email subject {subject_ref}"
    target_ref = str(payload.get("target_ref") or "").strip()
    if target_ref:
        return target_ref
    if str(row.get("Workload") or "").startswith("SharePoint/OneDrive"):
        path_hash = str(payload.get("path_hash") or "").strip()
        return f"OneDrive item {path_hash[:12]}" if path_hash else "OneDrive item"
    if str(row.get("Workload") or "") == "Exchange":
        return "Email item"
    return "Graph item"


def _graph_change_location(row: dict[str, str], payload: dict[str, Any]) -> str:
    if str(row.get("Workload") or "").startswith("SharePoint/OneDrive"):
        scope = str(payload.get("path_scope") or row.get("SiteUrl") or "").strip()
        parent_path = str(payload.get("parent_path") or "").strip()
        if parent_path:
            return parent_path
        parent_hash = str(payload.get("parent_path_hash") or payload.get("parent_item_hash") or "").strip()
        if scope and parent_hash:
            return f"{scope} / parent {parent_hash[:12]}"
        return scope or "SharePoint/OneDrive"
    if str(row.get("Workload") or "") == "Exchange":
        return "Exchange mailbox"
    return str(row.get("Workload") or "")


def _graph_change_detail(payload: dict[str, Any]) -> str:
    detail: list[str] = []
    item_kind = str(payload.get("item_kind") or "").strip()
    if item_kind:
        detail.append(item_kind)
    phase = str(payload.get("phase") or "").strip()
    if phase:
        detail.append(f"phase={phase}")
    body_summary = payload.get("body_summary") if isinstance(payload.get("body_summary"), dict) else {}
    categories = body_summary.get("categories") if isinstance(body_summary, dict) else None
    if isinstance(categories, list) and categories:
        detail.append("categories=" + ",".join(str(item) for item in categories[:4]))
    if isinstance(body_summary, dict):
        for key in ("to_count", "cc_count", "bcc_count", "attachment_count"):
            if key in body_summary:
                detail.append(f"{key}={body_summary[key]}")
    return "; ".join(detail)


def graph_change_rows(conn: sqlite3.Connection, since: str, until: str, limit: int) -> list[dict[str, str]]:
    fetch_limit = max(limit * 12, 500)
    query = """
        SELECT event_id, timestamp, call_type, method, url, status, success,
               duration_ms, attempt, retries, runtime_label, model_label, payload_json
        FROM graph_api_calls
        WHERE method IN ('POST', 'PUT', 'PATCH', 'DELETE')
          AND (? = '' OR timestamp >= ?)
          AND (? = '' OR timestamp <= ?)
        ORDER BY timestamp DESC
        LIMIT ?
    """
    output: list[dict[str, str]] = []
    for db_row in conn.execute(query, (since, since, until, until, fetch_limit)):
        row = graph_audit_row(db_row)
        payload = _audit_payload(row)
        if str(payload.get("phase") or "").lower() == "preflight":
            continue
        workload = str(row.get("Workload") or "")
        if not (workload.startswith("SharePoint/OneDrive") or workload == "Exchange"):
            continue
        action = _graph_change_action(row, payload)
        if not action:
            continue
        enriched = dict(row)
        enriched.update(
            {
                "ChangeArea": "OneDrive" if workload.startswith("SharePoint/OneDrive") else "Email",
                "ChangeAction": action,
                "ChangeItem": _graph_change_item(row, payload),
                "ChangeLocation": _graph_change_location(row, payload),
                "ChangeDetail": _graph_change_detail(payload),
            }
        )
        output.append(enriched)
        if len(output) >= limit:
            break
    return output


def runtime_rows(conn: sqlite3.Connection, since: str, until: str, limit: int) -> Iterable[dict[str, str]]:
    query = """
        SELECT event_fingerprint, timestamp, event_name, runtime_label, model_label,
               command_text, files_read_json, files_written_json, sections_skipped_json, metrics_json
        FROM runtime_activation_events
        WHERE (? = '' OR timestamp >= ?)
          AND (? = '' OR timestamp <= ?)
        ORDER BY timestamp DESC
        LIMIT ?
    """
    for row in conn.execute(query, (since, since, until, until, limit)):
        (
            fingerprint,
            timestamp,
            event_name,
            runtime_label,
            model_label,
            command_text,
            files_read_json,
            files_written_json,
            sections_skipped_json,
            metrics_json,
        ) = row
        files_read = load_json(files_read_json, [])
        files_written = load_json(files_written_json, [])
        sections_skipped = load_json(sections_skipped_json, [])
        metrics = load_json(metrics_json, {})
        result = str(metrics.get("status") or metrics.get("outcome") or "Recorded")
        audit_data = {
            "local_table": "runtime_activation_events",
            "event_fingerprint": fingerprint,
            "command": command_text,
            "files_read": files_read,
            "files_written": files_written,
            "sections_skipped": sections_skipped,
            "metrics": metrics,
        }
        yield {
            "CreationTime": parse_time(str(timestamp or "")),
            "RecordType": "runtime_activation_event",
            "Workload": "CaseForgeAutomation",
            "Operation": str(event_name or ""),
            "UserId": actor(str(runtime_label or ""), str(model_label or "")),
            "ClientIP": "local-runtime",
            "ObjectId": str(command_text or ""),
            "SiteUrl": "",
            "SourceFileName": "",
            "SourceRelativeUrl": "",
            "DestinationFileName": "",
            "DestinationRelativeUrl": "",
            "ResultStatus": result,
            "RiskLevel": runtime_risk(str(command_text or ""), files_written, metrics),
            "EvidenceSource": "local.runtime_activation_events",
            "LocalEventId": str(fingerprint or ""),
            "AuditData": compact_json(audit_data),
        }


def filter_rows(rows: Iterable[dict[str, str]], risk: str, contains: str) -> list[dict[str, str]]:
    risk = str(risk or "all").lower()
    needle = str(contains or "").lower()
    output: list[dict[str, str]] = []
    for row in rows:
        if risk != "all" and str(row.get("RiskLevel", "")).lower() != risk:
            continue
        if needle and needle not in compact_json(row).lower():
            continue
        output.append(row)
    return sorted(output, key=lambda item: item.get("CreationTime", ""), reverse=True)


GRAPH_FILE_BOOKKEEPING_PHASES = frozenset({"preflight", "approved_override"})


def is_graph_file_bookkeeping_row(row: dict[str, str]) -> bool:
    if str(row.get("EvidenceSource") or "") != "local.graph_api_calls":
        return False
    if str(row.get("RecordType") or "") != "graph-file-http-call":
        return False
    return str(_audit_payload(row).get("phase") or "").lower() in GRAPH_FILE_BOOKKEEPING_PHASES


def is_routine_local_alert(row: dict[str, str]) -> bool:
    if is_graph_file_bookkeeping_row(row):
        return True
    actor_name = str(row.get("UserId") or "").split("/", 1)[0]
    key = (
        str(row.get("EvidenceSource") or ""),
        actor_name,
        str(row.get("Operation") or ""),
        str(row.get("Workload") or ""),
        str(row.get("ResultStatus") or ""),
    )
    return key in ROUTINE_ALERTS


def write_csv(rows: list[dict[str, str]], out: Path | None) -> None:
    handle = out.open("w", encoding="utf-8", newline="") if out else sys.stdout
    close = out is not None
    try:
        writer = csv_safe.dict_writer(handle, PURVIEW_STYLE_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    finally:
        if close:
            handle.close()


def write_jsonl(rows: list[dict[str, str]], out: Path | None) -> None:
    handle = out.open("w", encoding="utf-8") if out else sys.stdout
    close = out is not None
    try:
        for row in rows:
            handle.write(compact_json(row) + "\n")
    finally:
        if close:
            handle.close()


def write_markdown(rows: list[dict[str, str]], out: Path | None) -> None:
    columns = ["CreationTime", "Workload", "Operation", "UserId", "ObjectId", "ResultStatus", "RiskLevel"]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        cells = []
        for col in columns:
            value = str(row.get(col, "")).replace("|", "\\|").replace("\n", " ")
            if len(value) > 96:
                value = value[:93] + "..."
            cells.append(value)
        lines.append("| " + " | ".join(cells) + " |")
    text = "\n".join(lines) + "\n"
    if out:
        out.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


def write_table(rows: list[dict[str, str]], out: Path | None) -> None:
    columns = ["CreationTime", "Workload", "Operation", "UserId", "ResultStatus", "RiskLevel", "ObjectId"]
    widths = {col: min(max(len(col), *(len(str(row.get(col, ""))) for row in rows[:50])), 42) for col in columns}
    lines = []
    lines.append("  ".join(col.ljust(widths[col]) for col in columns))
    lines.append("  ".join("-" * widths[col] for col in columns))
    for row in rows:
        values = []
        for col in columns:
            value = str(row.get(col, "")).replace("\n", " ")
            if len(value) > widths[col]:
                value = value[: widths[col] - 1] + "…"
            values.append(value.ljust(widths[col]))
        lines.append("  ".join(values))
    text = "\n".join(lines) + ("\n" if lines else "")
    if out:
        out.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export local telemetry in a Purview-style audit shape.")
    parser.add_argument("--db", default="", help="SQLite telemetry DB path; default CASEFORGE_TELEMETRY_DB, else the configured ops DB.")
    parser.add_argument("--since", default="", help="UTC lower bound, for example 2026-05-20T00:00:00Z.")
    parser.add_argument("--until", default="", help="UTC upper bound.")
    parser.add_argument("--last-hours", type=int, default=24, help="Default lookback when --since is omitted.")
    parser.add_argument("--source", choices=("all", "graph", "runtime"), default="all")
    parser.add_argument("--risk", choices=("all", "high", "medium", "low", "review"), default="all")
    parser.add_argument("--contains", default="", help="Case-insensitive text filter across the exported row.")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--format", choices=("table", "csv", "jsonl", "markdown"), default="table")
    parser.add_argument("--out", default="", help="Optional output path. Parent directory is created.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    chosen = args.db or default_db()
    if not chosen:
        raise SystemExit("No telemetry DB: set CASEFORGE_TELEMETRY_DB or CASEFORGE_OPS_DB, or pass --db (the checkout's ops/ copy is never read).")
    db_path = Path(chosen)
    if not db_path.exists():
        raise SystemExit(f"Telemetry DB not found: {db_path}")
    since = parse_time(args.since) if args.since else default_since(args.last_hours)
    until = parse_time(args.until)
    limit = max(1, int(args.limit or DEFAULT_LIMIT))
    rows: list[dict[str, str]] = []
    with sqlite3.connect(str(db_path)) as conn:
        if args.source in {"all", "graph"}:
            rows.extend(graph_rows(conn, since, until, limit))
        if args.source in {"all", "runtime"}:
            rows.extend(runtime_rows(conn, since, until, limit))
    rows = filter_rows(rows, args.risk, args.contains)
    rows = rows[:limit]
    out = Path(args.out) if args.out else None
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
    if args.format == "csv":
        write_csv(rows, out)
    elif args.format == "jsonl":
        write_jsonl(rows, out)
    elif args.format == "markdown":
        write_markdown(rows, out)
    else:
        write_table(rows, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
