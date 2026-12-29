#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from agents import documenso_envelopes as denv
import ops_db
from london_time import parse_utc as _parse_utc

JOB_TYPE = "documenso-document-completed"

LOOKBACK_DAYS_ENV = "CASEFORGE_DOCUMENSO_FILING_LOOKBACK_DAYS"
GRACE_MINUTES_ENV = "CASEFORGE_DOCUMENSO_FILING_GRACE_MINUTES"
DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_GRACE_MINUTES = 120

IGNORED_TEST_IDS = frozenset({"test-webhook-pipeline-verification", "test-123"})

FILED = frozenset({"done"})
IN_HAND = frozenset({"queued", "running", "waiting_approval"})
UNFILED = frozenset({"blocked", "failed"})
_RANK = {"done": 0, "running": 1, "queued": 2, "waiting_approval": 3, "blocked": 4, "failed": 5, "cancelled": 6}


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, "").strip() or default))
    except ValueError:
        return default


def filing_jobs(db_path: str | Path | None = None) -> dict[str, dict[str, str]]:
    path = ops_db.resolve_ops_db_path(db_path)
    if not Path(path).exists():
        raise FileNotFoundError("ops DB missing")
    conn = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True, timeout=30)
    try:
        rows = conn.execute(
            "SELECT status, payload_json, matter_id, blocker_text, created_utc FROM agent_jobs WHERE job_type = ?",
            (JOB_TYPE,),
        ).fetchall()
    finally:
        conn.close()
    best: dict[str, dict[str, str]] = {}
    for status, payload_json, matter_id, blocker_text, created_utc in rows:
        try:
            payload = json.loads(payload_json or "{}")
        except ValueError:
            continue
        if not isinstance(payload, Mapping):
            continue
        document_id = str(payload.get("document_id") or "").strip()
        matter = str(payload.get("external_id") or "").strip() or str(matter_id or "").strip()
        if not document_id or document_id in IGNORED_TEST_IDS or matter in IGNORED_TEST_IDS:
            continue
        job = {
            "status": str(status or ""),
            "matter": matter,
            "reason": str(blocker_text or "").strip(),
            "created_utc": str(created_utc or ""),
        }
        current = best.get(document_id)
        if current is None or _RANK.get(job["status"], 9) < _RANK.get(current["status"], 9):
            if current is not None:
                job["created_utc"] = min(job["created_utc"], current["created_utc"])
            best[document_id] = job
        elif job["created_utc"] and job["created_utc"] < current["created_utc"]:
            current["created_utc"] = job["created_utc"]
    return best


def reconcile(
    *,
    db_path: str | Path | None = None,
    now: dt.datetime | None = None,
    lookback_days: int | None = None,
    grace_minutes: int | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    current = now or dt.datetime.now(dt.timezone.utc)
    lookback = _env_int(LOOKBACK_DAYS_ENV, DEFAULT_LOOKBACK_DAYS) if lookback_days is None else lookback_days
    grace = _env_int(GRACE_MINUTES_ENV, DEFAULT_GRACE_MINUTES) if grace_minutes is None else grace_minutes
    result: dict[str, Any] = {
        "available": False, "skipped": False, "error": "", "lookback_days": lookback, "grace_minutes": grace,
        "jobs": 0, "filed": 0, "in_hand": 0, "too_recent": 0, "unfiled": [],
        "listing_completed": 0, "listing_scope": False, "listing_error": "",
    }
    if token is None and not denv.api_enabled():
        result.update(skipped=True, error="api_disabled")
        return result
    try:
        jobs = filing_jobs(db_path)
    except Exception as exc:
        result["error"] = type(exc).__name__
        return result
    oldest = current - dt.timedelta(days=lookback)
    newest = current - dt.timedelta(minutes=grace)

    unfiled: list[dict[str, str]] = []
    in_window: dict[str, dict[str, str]] = {}
    for document_id, job in jobs.items():
        created = _parse_utc(job["created_utc"])
        if created is not None and created < oldest:
            continue
        in_window[document_id] = job
        if job["status"] in FILED:
            result["filed"] += 1
        elif job["status"] in IN_HAND:
            result["in_hand"] += 1
        elif job["status"] in UNFILED:
            unfiled.append(
                {
                    "document_id": document_id,
                    "envelope_id": "",
                    "matter": job["matter"],
                    "reason": job["reason"] or f"job_{job['status']}",
                    "signed": job["created_utc"][:10],
                }
            )
    result["jobs"] = len(in_window)

    try:
        envelopes = denv.completed_envelopes(token=token)
    except Exception as exc:
        result["listing_error"] = type(exc).__name__
        envelopes = None
    if envelopes is not None:
        listed = 0
        for envelope in envelopes:
            completed = _parse_utc(envelope.get("completed_at", ""))
            if completed is not None and completed < oldest:
                continue
            document_id = str(envelope.get("document_id") or "")
            envelope_id = str(envelope.get("envelope_id") or "")
            matter = str(envelope.get("external_id") or "")
            if document_id in IGNORED_TEST_IDS or matter in IGNORED_TEST_IDS:
                continue
            listed += 1
            if document_id in jobs or envelope_id in jobs:
                continue
            if completed is not None and completed > newest:
                result["too_recent"] += 1
                continue
            unfiled.append(
                {
                    "document_id": document_id,
                    "envelope_id": envelope_id,
                    "matter": matter,
                    "reason": "no_job",
                    "signed": str(envelope.get("completed_at") or "")[:10],
                }
            )
        result["listing_completed"] = listed
        result["listing_scope"] = listed < len(in_window)

    unfiled.sort(key=lambda row: (row["signed"], row["document_id"], row["envelope_id"]))
    result.update(available=True, unfiled=unfiled)
    return result


def format_report(result: Mapping[str, Any]) -> str:
    if result.get("skipped"):
        return "Documenso filing check skipped: DOCUMENSO_API_ENABLED is not 1 on this box.\n"
    if not result.get("available"):
        return f"Documenso filing check unavailable ({result.get('error') or 'unknown'}); nothing was checked.\n"
    unfiled = list(result.get("unfiled") or [])
    lines = [
        f"Completion jobs in the last {result.get('lookback_days')} day(s): {result.get('jobs')}; "
        f"filed {result.get('filed')}, in hand {result.get('in_hand')}, unfiled {len(unfiled)}."
    ]
    for row in unfiled:
        lines.append(
            f"  document {row['document_id'] or row['envelope_id'] or '(none)'}  matter {row['matter'] or '(none)'}  "
            f"signed {row.get('signed') or '?'}  {row['reason']}"
        )
    if result.get("listing_error"):
        lines.append(f"Documenso listing unreadable ({result['listing_error']}): only the filing jobs were checked.")
    elif result.get("listing_scope"):
        lines.append(
            f"Documenso listing shows {result.get('listing_completed')} completed document(s) against "
            f"{result.get('jobs')} completion job(s): the API token cannot see them all, so this is not proof all were filed."
        )
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List signed Documenso documents that were not filed (read-only).")
    parser.add_argument("--db", help="ops DB path (default: the configured ops DB)")
    parser.add_argument("--lookback-days", type=int, default=None, help=f"default {DEFAULT_LOOKBACK_DAYS}, or ${LOOKBACK_DAYS_ENV}")
    parser.add_argument("--grace-minutes", type=int, default=None, help=f"default {DEFAULT_GRACE_MINUTES}, or ${GRACE_MINUTES_ENV}")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)
    result = reconcile(db_path=args.db, lookback_days=args.lookback_days, grace_minutes=args.grace_minutes)
    sys.stdout.write(json.dumps(result, indent=2) + "\n" if args.json else format_report(result))
    if not result.get("available"):
        return 2
    return 1 if result.get("unfiled") or result.get("listing_scope") or result.get("listing_error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
