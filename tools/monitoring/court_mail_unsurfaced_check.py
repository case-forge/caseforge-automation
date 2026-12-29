#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

SCHEMA = "caseforge.court-mail-unsurfaced.v1"
DAYS = 7
MIN_AGE_HOURS = 12
ALWAYS_URGENT_KINDS = frozenset({"complaint", "settlement", "counsel_accepted", "counsel_rejected", "court_order", "court_rejected"})
NOT_RECORDED = "not_recorded"
PAPERS_WAITING = "papers_waiting"


def opened_hashes(conn: sqlite3.Connection, since: dt.datetime) -> set[str]:
    from mail_intake import opened

    return opened.opened_hashes(conn, since)


def _parse(value: Any) -> dt.datetime | None:
    try:
        when = dt.datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def _is_court(domain: str) -> bool:
    from email_sorter_common import COURT_DOMAINS, any_domain_match

    domain = str(domain or "").strip().lower()
    return bool(domain) and any_domain_match([f"sender@{domain}"], COURT_DOMAINS)


def _names_court_paper(name: str) -> bool:
    from agents import court_attachment_rules

    return court_attachment_rules.names_court_paper(name)


def item_shown(item: dict[str, Any] | None) -> bool:
    if not item:
        return False
    if str(item.get("status") or "") == "done":
        return True
    return str(item.get("kind") or "") in ALWAYS_URGENT_KINDS or str(item.get("importance") or "") == "high"


def scan(
    classifications: Iterable[dict[str, Any]],
    *,
    triggers: dict[str, dict[str, Any]],
    items: dict[str, dict[str, Any]],
    manual_events: dict[str, list[str]],
    attachment_names: Callable[[str], list[str] | None],
    now: dt.datetime,
    days: int = DAYS,
    min_age_hours: float = MIN_AGE_HOURS,
    is_court: Callable[[str], bool] | None = None,
    names_court_paper: Callable[[str], bool] | None = None,
    items_by_message: dict[str, dict[str, Any]] | None = None,
    opened: set[str] | None = None,
) -> dict[str, Any]:
    items_by_message = items_by_message or {}
    opened = opened or set()
    is_court = is_court or _is_court
    names_court_paper = names_court_paper or _names_court_paper
    since = now - dt.timedelta(days=max(1, int(days)))
    newest_wanted = now - dt.timedelta(hours=max(0.0, float(min_age_hours)))
    latest: dict[str, dict[str, Any]] = {}
    for row in classifications:
        message = row.get("message") or {}
        key = str(message.get("message_id_hash") or "")
        if key and str(row.get("classified_utc") or "") >= str((latest.get(key) or {}).get("classified_utc") or ""):
            latest[key] = row
    court = 0
    captures_missing = 0
    findings: list[dict[str, Any]] = []
    for key, row in latest.items():
        message = row.get("message") or {}
        received = _parse(message.get("received_utc"))
        if received is None or not (since <= received <= newest_wanted):
            continue
        if not is_court(str(message.get("sender_domain") or "")):
            continue
        if (row.get("automatic_reply") or {}).get("reasons"):
            continue
        court += 1
        if key in opened:
            continue
        matter = row.get("matter") or {}
        matter_id = str(matter.get("matter_id") or "") if matter.get("matched") else ""
        if matter_id.startswith("onedrive:"):
            matter_id = ""
        trigger = triggers.get(key)
        recorded_flag = row.get("pipeline_trigger") or {}
        has_trigger = trigger is not None or bool(recorded_flag.get("recorded")) or recorded_flag.get("reason") == "already_recorded"
        task_id = str((row.get("email_task_triage") or {}).get("task_id") or "")
        item = (items.get(task_id[2:]) if task_id.startswith("a:") else None) or items_by_message.get(key)
        surfaced = row.get("review_surface") or {}
        has_item = item is not None or bool(surfaced.get("raised")) or surfaced.get("reason") == "already_urgent"
        if not has_trigger and not has_item:
            findings.append({"state": NOT_RECORDED, "matter_id": matter_id, "received_utc": str(message.get("received_utc") or "")})
            continue
        if not message.get("has_attachments"):
            continue
        names = attachment_names(key)
        if names is None:
            captures_missing += 1
            continue
        if not any(names_court_paper(name) for name in names):
            continue
        used = bool((trigger or {}).get("consumed_utc"))
        shown = item_shown(item) or bool(surfaced.get("raised")) or surfaced.get("reason") == "already_urgent"
        acted = any((_parse(stamp) or since) > received for stamp in manual_events.get(matter_id, [])) if matter_id else False
        if not (used or shown or acted):
            findings.append({"state": PAPERS_WAITING, "matter_id": matter_id, "received_utc": str(message.get("received_utc") or "")})
    findings.sort(key=lambda f: f["received_utc"])
    return {
        "schema": SCHEMA,
        "available": True,
        "computed_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "days": int(days),
        "min_age_hours": float(min_age_hours),
        "court_emails": court,
        "captures_missing": captures_missing,
        "findings": findings,
        "summary": {state: _group([f for f in findings if f["state"] == state]) for state in (PAPERS_WAITING, NOT_RECORDED)},
    }


def _group(findings: list[dict[str, Any]]) -> dict[str, Any]:
    ids = sorted({f["matter_id"] for f in findings if f["matter_id"]}, key=lambda v: (len(v), v))
    return {"emails": len(findings), "matter_ids": ids, "on_no_matter": sum(1 for f in findings if not f["matter_id"])}


def alert_text(report: dict[str, Any]) -> str:
    parts = []
    for state, words in ((PAPERS_WAITING, "carrying an order or a notice of hearing, not yet acted on"),
                         (NOT_RECORDED, "with no court reply recorded and no bell item")):
        group = report["summary"][state]
        if not group["emails"]:
            continue
        where = []
        if group["matter_ids"]:
            where.append("matters " + ", ".join(group["matter_ids"][:25]) + (" and more" if len(group["matter_ids"]) > 25 else ""))
        if group["on_no_matter"]:
            where.append(f"{group['on_no_matter']} on no matter")
        parts.append(f"{group['emails']} {words} ({'; '.join(where)})")
    if not parts:
        return ""
    return f"Court emails nobody has seen, last {report['days']} days: " + "; ".join(parts) + ". None has been opened in the mailbox; read each one today."




def _ops_connection() -> sqlite3.Connection:
    import ops_db

    conn = sqlite3.connect(f"file:{ops_db.resolve_ops_db_path()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_classifications(conn: sqlite3.Connection, since: dt.datetime) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT a.payload_json, j.payload_json FROM agent_job_artifacts a LEFT JOIN agent_jobs j ON j.job_id = a.job_id "
        "WHERE a.artifact_type = 'mail-intake-classification' AND a.created_utc >= ?",
        (since.isoformat().replace("+00:00", "Z"),),
    )
    out = []
    for payload, job_payload in rows:
        try:
            data = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        row = data["classification"] if isinstance(data.get("classification"), dict) else data
        try:
            job = json.loads(job_payload or "{}")
        except ValueError:
            job = {}
        message_id = str((job if isinstance(job, dict) else {}).get("message_id") or "").strip()
        if message_id:
            row = {**row, "_graph_message_id": message_id}
        out.append(row)
    return out


def load_triggers(conn: sqlite3.Connection, since: dt.datetime) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT message_id, matter_id, consumed_utc FROM pipeline_triggers WHERE kind = 'court_reply' AND created_utc >= ?",
        (since.isoformat().replace("+00:00", "Z"),),
    )
    return {
        hashlib.sha256(str(row["message_id"]).encode("utf-8")).hexdigest(): {"matter_id": str(row["matter_id"]), "consumed_utc": row["consumed_utc"]}
        for row in rows
    }


def load_manual_events(conn: sqlite3.Connection, since: dt.datetime) -> dict[str, list[str]]:
    rows = conn.execute(
        "SELECT matter_id, created_utc FROM pipeline_events WHERE mode = 'manual' AND created_utc >= ?",
        (since.isoformat().replace("+00:00", "Z"),),
    )
    out: dict[str, list[str]] = {}
    for row in rows:
        out.setdefault(str(row["matter_id"]), []).append(str(row["created_utc"]))
    return out


def load_items(item_ids: list[str]) -> dict[str, dict[str, Any]]:
    import clientdb_sql

    found: dict[str, dict[str, Any]] = {}
    wanted = sorted(set(item_ids))
    with clientdb_sql.get_connection() as conn:
        cursor = conn.cursor()
        for start in range(0, len(wanted), 400):
            chunk = wanted[start:start + 400]
            cursor.execute(
                f"SELECT item_id, kind, importance, status FROM attention_items WHERE item_id IN ({', '.join('?' for _ in chunk)})",
                tuple(chunk),
            )
            for item_id, kind, importance, status in cursor.fetchall():
                found[str(item_id)] = {"kind": kind, "importance": importance, "status": status}
    return found


def load_items_by_message(classifications: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    import clientdb_sql

    by_bell_key: dict[str, str] = {}
    for row in classifications:
        message_id = str(row.get("_graph_message_id") or "")
        key = str((row.get("message") or {}).get("message_id_hash") or "")
        if message_id and key:
            by_bell_key[hashlib.sha1(message_id.encode("utf-8")).hexdigest()[:16]] = key
    found: dict[str, dict[str, Any]] = {}
    wanted = sorted(by_bell_key)
    with clientdb_sql.get_connection() as conn:
        cursor = conn.cursor()
        for start in range(0, len(wanted), 400):
            chunk = wanted[start:start + 400]
            cursor.execute(
                f"SELECT message_key, kind, importance, status FROM attention_items WHERE message_key IN ({', '.join('?' for _ in chunk)})",
                tuple(chunk),
            )
            for message_key, kind, importance, status in cursor.fetchall():
                found[by_bell_key[str(message_key)]] = {"kind": kind, "importance": importance, "status": status}
    return found


def capture_attachment_names(key: str) -> list[str] | None:
    from mail_intake import raw_capture

    try:
        data = json.loads((raw_capture.CAPTURE_ROOT / f"{key[:24]}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return [str(row.get("name") or "") for row in data.get("attachments") or [] if isinstance(row, dict)]


def build_report(*, now: dt.datetime, days: int, min_age_hours: float) -> dict[str, Any]:
    since = now - dt.timedelta(days=max(1, days))
    conn = _ops_connection()
    try:
        classifications = load_classifications(conn, since - dt.timedelta(days=1))
        triggers = load_triggers(conn, since - dt.timedelta(days=1))
        events = load_manual_events(conn, since)
        opened = opened_hashes(conn, since - dt.timedelta(days=1))
    finally:
        conn.close()
    item_ids = [
        str((row.get("email_task_triage") or {}).get("task_id") or "")[2:]
        for row in classifications
        if str((row.get("email_task_triage") or {}).get("task_id") or "").startswith("a:")
    ]
    return scan(
        classifications, triggers=triggers, items=load_items(item_ids), manual_events=events,
        attachment_names=capture_attachment_names, now=now, days=days, min_age_hours=min_age_hours,
        items_by_message=load_items_by_message(classifications), opened=opened,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Court emails of the last days that nobody has been shown (read-only)")
    parser.add_argument("--days", type=int, default=DAYS)
    parser.add_argument("--min-age-hours", type=float, default=MIN_AGE_HOURS)
    parser.add_argument("--dry-run", action="store_true", help="Print the report as JSON; send nothing")
    args = parser.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    try:
        report = build_report(now=now, days=max(1, args.days), min_age_hours=max(0.0, args.min_age_hours))
    except Exception as exc:
        print(f"court-mail-unsurfaced: check failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    if args.dry_run:
        print(json.dumps({**report, "would_send": alert_text(report)}, indent=2))
        return 0
    text = alert_text(report)
    outcome: dict[str, Any] = {}
    if text:
        from monitoring import telegram_secretary_alert

        outcome = telegram_secretary_alert.send_secretary_alert(text)
    summary = report["summary"]
    print(
        f"court-mail-unsurfaced: {report['court_emails']} court email(s) in {report['days']} days, "
        f"{summary[PAPERS_WAITING]['emails']} with papers waiting, {summary[NOT_RECORDED]['emails']} not recorded, "
        f"{report['captures_missing']} capture(s) missing"
        + (f"; digest line {'held' if outcome.get('held') else 'sent' if outcome.get('sent') else 'NOT sent: ' + str(outcome.get('reason'))}" if text else "")
    )
    return 1 if text and not outcome.get("sent") and outcome.get("reason") != "not_configured" else 0


if __name__ == "__main__":
    raise SystemExit(main())
