#!/usr/bin/env python3
"The primary detector for a signed Documenso document: queue its filing job from the Documenso database."

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from agents import documenso_envelopes as denv
from agents import documenso_filing_check as check
from agents import job_queue
from agents.documenso_webhook_worker import JOB_SCHEMA, JOB_TYPE, idempotency_key

SOURCE = "documenso-completion-scan"
SOURCE_DB = "documenso-db-detector"
DEFAULT_LOOKBACK_DAYS = 7
DEFAULT_DB_GRACE_MINUTES = 2
DEFAULT_GRACE_MINUTES = 15
DEFAULT_MAX_QUEUED = 10
PG_CONTAINER_ENV = "CASEFORGE_DOCUMENSO_PG_CONTAINER"
DEFAULT_PG_CONTAINER = "documenso-postgres-1"

_ENVELOPES_SQL = """
SELECT COALESCE(json_agg(t ORDER BY t.completed_at DESC), '[]'::json) FROM (
  SELECT e.id AS envelope_id, e."secondaryId" AS secondary_id, COALESCE(e."externalId", '') AS external_id,
         to_char(e."completedAt", 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS completed_at, e.title AS title,
         (SELECT COALESCE(json_agg(json_build_object('name', r.name, 'email', r.email, 'role', r.role)), '[]'::json)
            FROM "Recipient" r WHERE r."envelopeId" = e.id AND r."signingStatus" = 'SIGNED') AS signers
    FROM "Envelope" e
   WHERE e.type = 'DOCUMENT' AND e.status = 'COMPLETED' AND e."deletedAt" IS NULL
     AND e."completedAt" > (now() AT TIME ZONE 'utc') - interval '{days} days'
) t
"""

_STATUS_SQL = """
SELECT COALESCE((SELECT to_json(e.status::text) FROM "Envelope" e
                  WHERE e."secondaryId" = 'document_{number}' AND e.type = 'DOCUMENT' AND e."deletedAt" IS NULL),
                to_json('MISSING'::text))
"""


class DbUnavailable(RuntimeError):
    "The Documenso database could not be read (no Docker, no container, a psql error)."


def _psql_json(sql: str) -> Any:
    "Run one read-only SELECT that returns a single JSON value, through the Documenso Postgres container."
    container = os.getenv(PG_CONTAINER_ENV, "").strip() or DEFAULT_PG_CONTAINER
    command = [
        "docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", container,
        "psql", "-U", "documenso", "-d", "documenso", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql,
    ]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DbUnavailable(type(exc).__name__) from exc
    if done.returncode != 0:
        raise DbUnavailable("psql_failed")
    try:
        return json.loads(done.stdout.strip() or "null")
    except ValueError as exc:
        raise DbUnavailable("bad_psql_output") from exc


def db_completed_envelopes(lookback_days: int = DEFAULT_LOOKBACK_DAYS) -> list[dict[str, Any]]:
    "Completed document envelopes from the Documenso database, newest first. Read-only; raises ``DbUnavailable``."
    rows = _psql_json(_ENVELOPES_SQL.format(days=max(1, int(lookback_days))))
    if not isinstance(rows, list):
        raise DbUnavailable("bad_psql_output")
    found: list[dict[str, Any]] = []
    for row in rows:
        prefix, _, number = str(row.get("secondary_id") or "").strip().partition("_")
        found.append(
            {
                "envelope_id": str(row.get("envelope_id") or ""),
                "document_id": number if prefix == "document" and number.isdigit() else "",
                "external_id": str(row.get("external_id") or "").strip(),
                "completed_at": str(row.get("completed_at") or ""),
                "title": str(row.get("title") or ""),
                "signers": list(row.get("signers") or []),
            }
        )
    return found


def db_envelope_status(document_id: str) -> str | None:
    "The envelope's status in the Documenso database (``MISSING`` when there is no such document), or ``None``"
    if not str(document_id or "").isdigit():
        return "MISSING"
    try:
        value = _psql_json(_STATUS_SQL.format(number=int(document_id)))
    except DbUnavailable:
        return None
    return str(value) if isinstance(value, str) else None


def email_path_verdict(document_id: str, *, db_path: str | Path | None = None) -> tuple[bool, str]:
    "Whether the email path may queue this document's filing job: ``(proceed, reason)``."
    status = db_envelope_status(document_id)
    if status is not None and status != "COMPLETED":
        return False, "db_not_completed"
    existing = job_queue.get_job_by_idempotency_key(idempotency_key(document_id), db_path=db_path)
    if existing and str((existing.get("payload") or {}).get("source") or "") == SOURCE_DB:
        return False, "db_detector_handled"
    return True, ""


def scan(
    *,
    apply: bool = False,
    db_path: str | Path | None = None,
    now: dt.datetime | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    grace_minutes: int | None = None,
    max_queued: int = DEFAULT_MAX_QUEUED,
    token: str | None = None,
) -> dict[str, Any]:
    "Completed documents with no filing job; with ``apply`` the job is queued for each. Never raises."
    now = now or dt.datetime.now(dt.timezone.utc)
    result: dict[str, Any] = {
        "available": True, "applied": bool(apply), "checked": 0, "has_job": 0, "too_recent": 0,
        "too_old": 0, "no_document_id": 0, "to_queue": [], "queued": [], "duplicate": 0, "error": "",
        "source": "db",
    }
    source = SOURCE_DB
    try:
        listing = db_completed_envelopes(lookback_days)
    except DbUnavailable:
        source = SOURCE
        result["source"] = "api"
        if not denv.api_enabled():
            return {**result, "available": False, "error": "documenso_api_disabled"}
        try:
            listing = denv.completed_envelopes(token=token)
        except Exception as exc:
            return {**result, "available": False, "error": type(exc).__name__}
    if grace_minutes is None:
        grace_minutes = DEFAULT_DB_GRACE_MINUTES if source == SOURCE_DB else DEFAULT_GRACE_MINUTES
    try:
        jobs = check.filing_jobs(db_path)
    except Exception as exc:
        return {**result, "available": False, "error": type(exc).__name__}
    for row in listing:
        result["checked"] += 1
        document_id = str(row.get("document_id") or "").strip()
        if not document_id:
            result["no_document_id"] += 1
            continue
        if document_id in jobs:
            result["has_job"] += 1
            continue
        completed = check._parse_utc(str(row.get("completed_at") or ""))
        if completed is None or now - completed > dt.timedelta(days=lookback_days):
            result["too_old"] += 1
            continue
        if now - completed < dt.timedelta(minutes=grace_minutes):
            result["too_recent"] += 1
            continue
        result["to_queue"].append({"document_id": document_id, "matter": str(row.get("external_id") or "")})
    for item in result["to_queue"][: max(0, max_queued)]:
        if not apply:
            continue
        key = idempotency_key(item["document_id"])
        job, created = job_queue.enqueue_job(
            JOB_TYPE,
            {
                "schema": JOB_SCHEMA, "source": source, "document_id": item["document_id"],
                "external_id": item["matter"], "idempotency_key": key,
            },
            created_user=source,
            idempotency_key=key,
            db_path=db_path,
        )
        if created:
            result["queued"].append({**item, "job_id": str(job.get("job_id") or "")})
        else:
            result["duplicate"] += 1
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="queue the jobs (default: report only)")
    parser.add_argument("--db", default=None)
    parser.add_argument("--lookback-days", type=int, default=int(os.getenv("CASEFORGE_DOCUMENSO_SCAN_LOOKBACK_DAYS", DEFAULT_LOOKBACK_DAYS)))
    parser.add_argument("--grace-minutes", type=int, default=(int(os.environ["CASEFORGE_DOCUMENSO_SCAN_GRACE_MINUTES"]) if os.getenv("CASEFORGE_DOCUMENSO_SCAN_GRACE_MINUTES") else None))
    parser.add_argument("--max-queued", type=int, default=DEFAULT_MAX_QUEUED)
    args = parser.parse_args(argv)
    report = scan(
        apply=args.apply, db_path=args.db, lookback_days=args.lookback_days,
        grace_minutes=args.grace_minutes, max_queued=args.max_queued,
    )
    print(json.dumps(report, indent=2))
    return 0 if report["available"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
