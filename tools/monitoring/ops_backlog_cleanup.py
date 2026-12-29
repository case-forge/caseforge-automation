#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from agents import job_queue
from telemetry_sqlite import record_runtime_event, utc_now_z


MAIL_JOB_TYPE = "mail-intake"
ACTIVE_STATUSES = {"queued", "running", "blocked", "done", "failed"}
WORKER_PID_RE = re.compile(r"^mail-intake-classifier-(\d+)$")


@dataclass
class CleanupPlan:
    since_utc: str
    stale_running_cutoff_utc: str
    stale_graph_404_job_ids: list[str] = field(default_factory=list)
    duplicate_blocked_job_ids: list[str] = field(default_factory=list)
    duplicate_queued_job_ids: list[str] = field(default_factory=list)
    stale_running_job_ids: list[str] = field(default_factory=list)

    def metrics(self) -> dict[str, Any]:
        return {
            "since_utc": self.since_utc,
            "stale_running_cutoff_utc": self.stale_running_cutoff_utc,
            "stale_graph_404_jobs": len(self.stale_graph_404_job_ids),
            "duplicate_blocked_jobs": len(self.duplicate_blocked_job_ids),
            "duplicate_queued_jobs": len(self.duplicate_queued_job_ids),
            "stale_running_jobs": len(self.stale_running_job_ids),
        }


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso_before(hours: int, *, now: dt.datetime | None = None) -> str:
    current = now or _utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    return (current.astimezone(dt.timezone.utc) - dt.timedelta(hours=max(1, int(hours)))).isoformat().replace(
        "+00:00", "Z"
    )


def _iso_before_minutes(minutes: int, *, now: dt.datetime | None = None) -> str:
    current = now or _utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    return (
        current.astimezone(dt.timezone.utc) - dt.timedelta(minutes=max(1, int(minutes)))
    ).isoformat().replace("+00:00", "Z")


def _json_loads(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text or "{}")
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _message_key(row: sqlite3.Row) -> str:
    state = _json_loads(str(row["state_json"] or "{}"))
    message = state.get("message") if isinstance(state.get("message"), dict) else {}
    key = str(message.get("message_id_hash") or "").strip()
    if key:
        return key
    payload = _json_loads(str(row["payload_json"] or "{}"))
    message_id = str(payload.get("message_id") or "").strip()
    return hashlib.sha256(message_id.encode("utf-8")).hexdigest() if message_id else ""


def _is_graph_404(error_text: str) -> bool:
    text = str(error_text or "").lower()
    return "http 404" in text and "/messages/" in text and "graph.microsoft.com" in text


def _worker_lock_is_inactive(locked_by: str) -> bool:
    match = WORKER_PID_RE.match(str(locked_by or ""))
    if not match:
        return True
    pid = int(match.group(1))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _sort_key(row: sqlite3.Row | dict[str, Any]) -> tuple[str, str, str]:
    return (str(row["updated_utc"] or ""), str(row["created_utc"] or ""), str(row["job_id"] or ""))


def build_cleanup_plan(
    *,
    db_path: str | Path | None = None,
    hours: int = 72,
    stale_running_minutes: int = 60,
    now: dt.datetime | None = None,
) -> CleanupPlan:
    since = _iso_before(hours, now=now)
    stale_cutoff = _iso_before_minutes(stale_running_minutes, now=now)
    plan = CleanupPlan(since_utc=since, stale_running_cutoff_utc=stale_cutoff)

    with job_queue.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM agent_jobs
            WHERE job_type = ?
              AND created_utc >= ?
              AND status IN ('queued', 'running', 'blocked', 'done', 'failed')
            """,
            (MAIL_JOB_TYPE, since),
        ).fetchall()
        groups: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            key = _message_key(row)
            if key:
                groups.setdefault(key, []).append(row)

        for items in groups.values():
            queued = [row for row in items if row["status"] == "queued"]
            blocked = [row for row in items if row["status"] == "blocked"]
            already_live = [row for row in items if row["status"] in {"running", "blocked", "done"}]

            if queued and already_live:
                plan.duplicate_queued_job_ids.extend(str(row["job_id"]) for row in queued)
            elif len(queued) > 1:
                keep = min(queued, key=lambda row: (str(row["created_utc"] or ""), str(row["job_id"] or "")))
                plan.duplicate_queued_job_ids.extend(str(row["job_id"]) for row in queued if row["job_id"] != keep["job_id"])

            if len(blocked) > 1:
                keep = max(blocked, key=_sort_key)
                plan.duplicate_blocked_job_ids.extend(
                    str(row["job_id"]) for row in blocked if row["job_id"] != keep["job_id"]
                )

        failed_rows = conn.execute(
            """
            SELECT job_id, error_text
            FROM agent_jobs
            WHERE job_type = ?
              AND status = 'failed'
              AND created_utc >= ?
            """,
            (MAIL_JOB_TYPE, since),
        ).fetchall()
        plan.stale_graph_404_job_ids = [str(row["job_id"]) for row in failed_rows if _is_graph_404(str(row["error_text"] or ""))]

        running_rows = conn.execute(
            """
            SELECT job_id, locked_by
            FROM agent_jobs
            WHERE job_type = ?
              AND status = 'running'
              AND COALESCE(NULLIF(locked_utc, ''), created_utc) < ?
            """,
            (MAIL_JOB_TYPE, stale_cutoff),
        ).fetchall()
        plan.stale_running_job_ids = [
            str(row["job_id"]) for row in running_rows if _worker_lock_is_inactive(str(row["locked_by"] or ""))
        ]

    plan.duplicate_queued_job_ids = sorted(set(plan.duplicate_queued_job_ids))
    plan.duplicate_blocked_job_ids = sorted(set(plan.duplicate_blocked_job_ids))
    plan.stale_graph_404_job_ids = sorted(set(plan.stale_graph_404_job_ids))
    plan.stale_running_job_ids = sorted(set(plan.stale_running_job_ids))
    return plan


def _insert_event(conn: sqlite3.Connection, job_id: str, event_type: str, message: str, now: str) -> None:
    conn.execute(
        """
        INSERT INTO agent_job_events (event_id, job_id, event_type, message, payload_json, created_utc)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (str(uuid.uuid4()), job_id, event_type, message, "{}", now),
    )


def apply_cleanup_plan(plan: CleanupPlan, *, db_path: str | Path | None = None) -> dict[str, Any]:
    now = utc_now_z()
    with job_queue.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for job_id in plan.stale_graph_404_job_ids:
            conn.execute(
                """
                UPDATE agent_jobs
                SET status = 'cancelled',
                    updated_utc = ?,
                    finished_utc = COALESCE(finished_utc, ?)
                WHERE job_id = ? AND status = 'failed'
                """,
                (now, now, job_id),
            )
            _insert_event(
                conn,
                job_id,
                "cancelled_stale_graph_404",
                "Cancelled stale Graph 404 mail-intake job; queued message is no longer fetchable.",
                now,
            )

        for job_id in plan.duplicate_blocked_job_ids:
            conn.execute(
                """
                UPDATE agent_jobs
                SET status = 'cancelled',
                    updated_utc = ?,
                    finished_utc = COALESCE(finished_utc, ?)
                WHERE job_id = ? AND status = 'blocked'
                """,
                (now, now, job_id),
            )
            _insert_event(
                conn,
                job_id,
                "cancelled_duplicate_blocked_message",
                "Cancelled duplicate blocked mail-intake row; another blocked row remains for the same message.",
                now,
            )

        for job_id in plan.duplicate_queued_job_ids:
            conn.execute(
                """
                UPDATE agent_jobs
                SET status = 'cancelled',
                    updated_utc = ?,
                    finished_utc = COALESCE(finished_utc, ?)
                WHERE job_id = ? AND status = 'queued'
                """,
                (now, now, job_id),
            )
            _insert_event(
                conn,
                job_id,
                "cancelled_duplicate_queued_message",
                "Cancelled duplicate queued mail-intake row; another row remains for the same message.",
                now,
            )

        for job_id in plan.stale_running_job_ids:
            conn.execute(
                """
                UPDATE agent_jobs
                SET status = 'queued',
                    updated_utc = ?,
                    locked_by = '',
                    locked_utc = ''
                WHERE job_id = ? AND status = 'running'
                """,
                (now, job_id),
            )
            _insert_event(
                conn,
                job_id,
                "requeued_stale_running",
                "Requeued stale running mail-intake job from an inactive worker lock.",
                now,
            )
        conn.commit()

    return plan.metrics()


def cleanup_backlog(
    *,
    db_path: str | Path | None = None,
    hours: int = 72,
    stale_running_minutes: int = 60,
    apply: bool = False,
    now: dt.datetime | None = None,
    record_telemetry: bool = True,
) -> dict[str, Any]:
    plan = build_cleanup_plan(
        db_path=db_path,
        hours=hours,
        stale_running_minutes=stale_running_minutes,
        now=now,
    )
    metrics = plan.metrics()
    metrics["applied"] = bool(apply)
    if apply:
        metrics = apply_cleanup_plan(plan, db_path=db_path)
        metrics["applied"] = True
        if record_telemetry:
            db = str(job_queue.resolve_db_path(db_path))
            try:
                db_rel = str(Path(db).relative_to(REPO_ROOT))
            except ValueError:
                db_rel = db
            try:
                record_runtime_event(
                    {
                        "timestamp": utc_now_z(),
                        "event_name": "ops-backlog-cleanup",
                        "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", "ops-backlog-cleanup"),
                        "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                        "command": "tools/monitoring/ops_backlog_cleanup.py --apply",
                        "files_read": [db_rel],
                        "files_written": [db_rel],
                        "metrics": metrics,
                    }
                )
            except Exception as exc:
                metrics["telemetry_error"] = str(exc)
    return metrics


def build_redrive_plan(*, db_path: str | Path | None = None) -> dict[str, list[str]]:
    with job_queue.connect(db_path) as conn:
        try:
            allowed = {
                str(row[0])
                for row in conn.execute(
                    "SELECT matter_id FROM matter_permissions WHERE allow_email_print = 1"
                )
            }
        except sqlite3.OperationalError:
            allowed = set()
        rows = conn.execute(
            """
            SELECT job_id, matter_id, state_json, blocker_text
            FROM agent_jobs
            WHERE job_type = ? AND status = 'blocked'
            """,
            (MAIL_JOB_TYPE,),
        ).fetchall()

    ids: list[str] = []
    for row in rows:
        if not str(row["blocker_text"] or "").startswith("email_print_not_allowed"):
            continue
        mid = str(row["matter_id"] or "")
        if not mid:
            matter = _json_loads(str(row["state_json"] or "{}")).get("matter") or {}
            mid = str(matter.get("matter_id") or "")
        if mid and mid in allowed:
            ids.append(str(row["job_id"]))
    return {"email_print_now_allowed_job_ids": sorted(set(ids))}


def apply_redrive_plan(plan: dict[str, list[str]], *, db_path: str | Path | None = None) -> dict[str, Any]:
    now = utc_now_z()
    ids = list(plan.get("email_print_now_allowed_job_ids", []))
    with job_queue.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for job_id in ids:
            conn.execute(
                """
                UPDATE agent_jobs
                SET status = 'queued',
                    blocker_text = '',
                    locked_by = '',
                    locked_utc = '',
                    finished_utc = NULL,
                    updated_utc = ?
                WHERE job_id = ? AND status = 'blocked'
                """,
                (now, job_id),
            )
            _insert_event(
                conn,
                job_id,
                "redriven_email_print_granted",
                "Re-queued blocked mail-intake job: matter now has allow_email_print=1.",
                now,
            )
        conn.commit()
    return {"redriven_email_print": len(ids)}


def redrive_backlog(
    *,
    db_path: str | Path | None = None,
    apply: bool = False,
    record_telemetry: bool = True,
) -> dict[str, Any]:
    plan = build_redrive_plan(db_path=db_path)
    metrics: dict[str, Any] = {
        "email_print_now_allowed": len(plan["email_print_now_allowed_job_ids"]),
        "applied": bool(apply),
    }
    if apply:
        metrics.update(apply_redrive_plan(plan, db_path=db_path))
        metrics["applied"] = True
        if record_telemetry:
            db = str(job_queue.resolve_db_path(db_path))
            try:
                db_rel = str(Path(db).relative_to(REPO_ROOT))
            except ValueError:
                db_rel = db
            try:
                record_runtime_event(
                    {
                        "timestamp": utc_now_z(),
                        "event_name": "ops-backlog-redrive",
                        "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", "ops-backlog-redrive"),
                        "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                        "command": "tools/monitoring/ops_backlog_cleanup.py --redrive --apply",
                        "files_read": [db_rel],
                        "files_written": [db_rel],
                        "metrics": metrics,
                    }
                )
            except Exception as exc:
                metrics["telemetry_error"] = str(exc)
    return metrics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PII-safe cleanup for duplicate/stale ops backlog rows")
    parser.add_argument("--db-path", default="", help="Override ops DB path")
    parser.add_argument("--hours", type=int, default=72, help="Lookback window for failed and duplicate rows")
    parser.add_argument("--stale-running-minutes", type=int, default=60, help="Requeue inactive worker locks older than this")
    parser.add_argument("--apply", action="store_true", help="Apply changes. Without this, print a dry-run plan.")
    parser.add_argument(
        "--redrive",
        action="store_true",
        help="Re-queue blocked mail-intake jobs whose gate has since opened (email_print now granted) instead of running cleanup.",
    )
    args = parser.parse_args(argv)

    if args.redrive:
        metrics = redrive_backlog(db_path=args.db_path or None, apply=bool(args.apply))
    else:
        metrics = cleanup_backlog(
            db_path=args.db_path or None,
            hours=max(1, int(args.hours)),
            stale_running_minutes=max(1, int(args.stale_running_minutes)),
            apply=bool(args.apply),
        )
    print(json.dumps(metrics, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
