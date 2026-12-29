#!/usr/bin/env python3

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db
from agents import auto_draft_hold
from onboarding.pipeline import step_ref

DEFAULT_DB_PATH = ops_db.DEFAULT_OPS_DB_PATH
LEGACY_DB_PATH = REPO_ROOT / "telemetry" / "agent-jobs.sqlite3"
VALID_STATUSES = {
    "queued",
    "running",
    "blocked",
    "waiting_approval",
    "done",
    "failed",
    "cancelled",
}


CCL_ONLY_THROUGH_CASEFLOW = (
    f"Client care letters are made only by Caseflow (the client viewer's Case Flow tab, {step_ref('ccl')}) "
    "or, when one is asked for, by `python3 tools/onboarding/pipeline/make_ccl.py`, which runs "
    "that same step. The client-care-letter job queue is retired."
)

LOA_ONLY_THROUGH_CASEFLOW = (
    f"The Letter of Authority comes only from Case Flow {step_ref('email')} "
    "(tools/onboarding/pipeline/step_email.py), which puts it in a Documenso envelope "
    "(nobody is emailed). "
    "The onboarding-loa job queue is retired."
)

RETIRED_JOB_TYPES: dict[str, str] = {
    "client-care-letter": CCL_ONLY_THROUGH_CASEFLOW,
    "client-care-letter-finalise": CCL_ONLY_THROUGH_CASEFLOW,
    "onboarding-loa": LOA_ONLY_THROUGH_CASEFLOW,
}


LEASE_MINUTES = 360
JOB_TYPE_LEASE_MINUTES: dict[str, int] = {"mail-intake": 10, "email-print-archive": 10}
HEARTBEAT_SECONDS = 60.0
MAX_LEASE_ATTEMPTS = 5
RETENTION_DAYS = 30
_PURGE_INTERVAL_SECONDS = 3600
_last_purge_monotonic: float | None = None


_HELD: contextvars.ContextVar[dict[str, tuple[str, int]]] = contextvars.ContextVar("agent_job_claims", default={})


def fence_of(job: dict[str, Any]) -> tuple[str, int] | None:
    return (str(job["locked_by"]), int(job.get("attempts") or 0)) if job.get("locked_by") else None


@contextlib.contextmanager
def holding(job: dict[str, Any]) -> Iterator[None]:
    fence = fence_of(job)
    token = _HELD.set({**_HELD.get(), str(job["job_id"]): fence} if fence else dict(_HELD.get()))
    try:
        yield
    finally:
        _HELD.reset(token)


class StaleLeaseError(RuntimeError):
    pass


class RetiredJobTypeError(ValueError):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def utc_now_z() -> str:
    return _now().isoformat().replace("+00:00", "Z")


def resolve_db_path(path: str | Path | None = None) -> Path:
    if path:
        return Path(path)
    env_path = os.getenv("CASEFORGE_AGENT_JOBS_DB", "").strip()
    if env_path:
        return Path(env_path)
    return ops_db.resolve_ops_db_path()


def json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def json_loads(text: str, fallback: Any) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return fallback


_SCHEMA_READY: set[str] = set()


def _connect_raw(path: str | Path | None = None) -> sqlite3.Connection:
    db_path = resolve_db_path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    ready_key = str(db_path)
    already_ready = ready_key in _SCHEMA_READY and db_path.exists()
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    ops_db.apply_connection_pragmas(conn)
    if not already_ready:
        ops_db.ensure_schema(conn)
        ensure_schema(conn)
        conn.commit()
    ops_db.label_connection(conn)
    if not already_ready:
        if path is None and not os.getenv("CASEFORGE_AGENT_JOBS_DB", "").strip():
            ops_db.migrate_legacy_tables(
                ("agent_jobs", "agent_job_events", "agent_job_artifacts"),
                LEGACY_DB_PATH,
                db_path=db_path,
                meta_key="legacy:agent_jobs:v1",
            )
        _SCHEMA_READY.add(ready_key)
    return conn


@contextlib.contextmanager
def connect(path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = _connect_raw(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS agent_jobs (
            job_id TEXT PRIMARY KEY,
            job_type TEXT NOT NULL,
            status TEXT NOT NULL,
            matter_id TEXT,
            state_json TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_user TEXT,
            created_utc TEXT NOT NULL,
            updated_utc TEXT NOT NULL,
            started_utc TEXT,
            finished_utc TEXT,
            error_text TEXT,
            blocker_text TEXT,
            idempotency_key TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            locked_by TEXT,
            locked_utc TEXT,
            CHECK (status IN (
                'queued', 'running', 'blocked', 'waiting_approval',
                'done', 'failed', 'cancelled'
            ))
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_jobs_idempotency
            ON agent_jobs(idempotency_key)
            WHERE idempotency_key IS NOT NULL AND idempotency_key <> '';

        CREATE INDEX IF NOT EXISTS idx_agent_jobs_status_created
            ON agent_jobs(status, created_utc);

        CREATE TABLE IF NOT EXISTS agent_job_events (
            event_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            message TEXT,
            payload_json TEXT NOT NULL,
            created_utc TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES agent_jobs(job_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_agent_job_events_job_time
            ON agent_job_events(job_id, created_utc);

        CREATE INDEX IF NOT EXISTS idx_agent_job_events_type_time
            ON agent_job_events(event_type, created_utc);

        CREATE TABLE IF NOT EXISTS agent_job_artifacts (
            artifact_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            artifact_type TEXT NOT NULL,
            title TEXT,
            payload_json TEXT NOT NULL,
            created_utc TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES agent_jobs(job_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_agent_job_artifacts_job_time
            ON agent_job_artifacts(job_id, created_utc);
        """
    )
    conn.commit()


def _row_to_job(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    data["state"] = json_loads(str(data.pop("state_json", "{}")), {})
    data["payload"] = json_loads(str(data.pop("payload_json", "{}")), {})
    return data


def enqueue_job(
    job_type: str,
    payload: dict[str, Any],
    *,
    created_user: str = "",
    matter_id: str = "",
    idempotency_key: str = "",
    db_path: str | Path | None = None,
) -> tuple[dict[str, Any], bool]:
    job_type = str(job_type or "").strip()
    if not job_type:
        raise ValueError("job_type is required")
    if job_type in RETIRED_JOB_TYPES:
        raise RetiredJobTypeError(f"{job_type}: {RETIRED_JOB_TYPES[job_type]}")
    payload = dict(payload or {})
    now = utc_now_z()
    job_id = str(uuid.uuid4())
    idem = str(idempotency_key or "").strip()
    with connect(db_path) as conn:
        if idem:
            existing = conn.execute(
                "SELECT * FROM agent_jobs WHERE idempotency_key = ? LIMIT 1",
                (idem,),
            ).fetchone()
            if existing is not None:
                return _row_to_job(existing) or {}, False
        try:
            conn.execute(
                """
                INSERT INTO agent_jobs (
                    job_id, job_type, status, matter_id, state_json, payload_json,
                    created_user, created_utc, updated_utc, idempotency_key
                ) VALUES (?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    job_type,
                    str(matter_id or ""),
                    json_dumps({}),
                    json_dumps(payload),
                    str(created_user or ""),
                    now,
                    now,
                    idem,
                ),
            )
        except sqlite3.IntegrityError:
            if not idem:
                raise
            existing = conn.execute(
                "SELECT * FROM agent_jobs WHERE idempotency_key = ? LIMIT 1",
                (idem,),
            ).fetchone()
            if existing is None:
                raise
            return _row_to_job(existing) or {}, False
        _insert_event(conn, job_id, "enqueued", "Job enqueued", {"job_type": job_type})
        conn.commit()
        row = conn.execute("SELECT * FROM agent_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _row_to_job(row) or {}, True


def _insert_event(
    conn: sqlite3.Connection,
    job_id: str,
    event_type: str,
    message: str = "",
    payload: dict[str, Any] | None = None,
) -> str:
    event_id = str(uuid.uuid4())
    conn.execute(
        """
        INSERT INTO agent_job_events (
            event_id, job_id, event_type, message, payload_json, created_utc
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (event_id, job_id, str(event_type), str(message or ""), json_dumps(payload or {}), utc_now_z()),
    )
    return event_id


def record_event(
    job_id: str,
    event_type: str,
    message: str = "",
    payload: dict[str, Any] | None = None,
    *,
    db_path: str | Path | None = None,
) -> str:
    with connect(db_path) as conn:
        event_id = _insert_event(conn, job_id, event_type, message, payload)
        conn.commit()
        return event_id


def add_artifact(
    job_id: str,
    artifact_type: str,
    title: str = "",
    payload: dict[str, Any] | None = None,
    *,
    db_path: str | Path | None = None,
) -> str:
    artifact_id = str(uuid.uuid4())
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO agent_job_artifacts (
                artifact_id, job_id, artifact_type, title, payload_json, created_utc
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                artifact_id,
                job_id,
                str(artifact_type or ""),
                str(title or ""),
                json_dumps(payload or {}),
                utc_now_z(),
            ),
        )
        _insert_event(
            conn,
            job_id,
            "artifact_created",
            str(title or artifact_type or "Artifact created"),
            {"artifact_id": artifact_id, "artifact_type": artifact_type},
        )
        conn.commit()
    return artifact_id


def cancel_retired_queued_jobs(*, db_path: str | Path | None = None) -> list[dict[str, str]]:
    types = sorted(RETIRED_JOB_TYPES)
    if not types:
        return []
    marks = ", ".join("?" for _ in types)
    with connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT job_id, job_type FROM agent_jobs WHERE status = 'queued' AND job_type IN ({marks})",
            types,
        ).fetchall()
        if not rows:
            conn.commit()
            return []
        now = utc_now_z()
        reason_case = " ".join("WHEN ? THEN ?" for _ in types)
        reason_params: list[Any] = [v for t in types for v in (t, RETIRED_JOB_TYPES[t])]
        changed = conn.execute(
            f"""
            UPDATE agent_jobs
            SET status = 'cancelled',
                error_text = CASE job_type {reason_case} END,
                locked_by = NULL,
                locked_utc = NULL,
                finished_utc = COALESCE(finished_utc, ?),
                updated_utc = ?
            WHERE status = 'queued' AND job_type IN ({marks})
            RETURNING job_id, job_type
            """,
            [*reason_params, now, now, *types],
        ).fetchall()
        cancelled = []
        for row in changed:
            reason = RETIRED_JOB_TYPES[str(row["job_type"])]
            _insert_event(conn, str(row["job_id"]), "cancelled", reason)
            cancelled.append({"job_id": str(row["job_id"]), "job_type": str(row["job_type"])})
        conn.commit()
    return cancelled


_LOCK_AGE = "COALESCE(NULLIF(locked_utc, ''), started_utc, created_utc)"


def _expired_lease_clause() -> tuple[str, list[str]]:
    override = os.getenv("CASEFORGE_AGENT_JOB_LEASE_MINUTES", "").strip()
    short = {} if override else JOB_TYPE_LEASE_MINUTES
    clauses: list[str] = []
    params: list[str] = []
    for job_type, minutes in sorted(short.items()):
        clauses.append(f"(job_type = ? AND {_LOCK_AGE} < ?)")
        params += [job_type, _iso_z_ago(dt.timedelta(minutes=minutes))]
    marks = ", ".join("?" for _ in short)
    other = f"job_type NOT IN ({marks}) AND " if short else ""
    clauses.append(f"({other}{_LOCK_AGE} < ?)")
    params += list(short) + [_lease_cutoff()]
    return "status = 'running' AND (" + " OR ".join(clauses) + ")", params


def _lease_minutes() -> int:
    try:
        return max(1, int(os.getenv("CASEFORGE_AGENT_JOB_LEASE_MINUTES", "") or LEASE_MINUTES))
    except ValueError:
        return LEASE_MINUTES


def _iso_z_ago(delta: dt.timedelta) -> str:
    return (_now() - delta).isoformat().replace("+00:00", "Z")


def _lease_cutoff() -> str:
    return _iso_z_ago(dt.timedelta(minutes=_lease_minutes()))


def reclaim_expired_leases(conn: sqlite3.Connection) -> list[str]:
    now = utc_now_z()
    where, where_params = _expired_lease_clause()
    rows = conn.execute(f"SELECT job_id, attempts FROM agent_jobs WHERE {where}", where_params).fetchall()
    touched: list[str] = []
    for row in rows:
        job_id = str(row["job_id"])
        if int(row["attempts"] or 0) >= MAX_LEASE_ATTEMPTS:
            conn.execute(
                "UPDATE agent_jobs SET status = 'failed', error_text = ?, locked_by = NULL, "
                "locked_utc = NULL, finished_utc = COALESCE(finished_utc, ?), updated_utc = ? "
                "WHERE job_id = ? AND status = 'running'",
                ("Lease expired after repeated attempts; the worker never finished the job.", now, now, job_id),
            )
            _insert_event(conn, job_id, "lease_expired_failed", "Lease expired; attempts exhausted")
        else:
            conn.execute(
                "UPDATE agent_jobs SET status = 'queued', locked_by = NULL, locked_utc = NULL, "
                "updated_utc = ? WHERE job_id = ? AND status = 'running'",
                (now, job_id),
            )
            _insert_event(conn, job_id, "lease_expired_requeued", "Lease expired; requeued from a dead worker")
        touched.append(job_id)
    return touched


def reclaim_leases(*, db_path: str | Path | None = None) -> list[str]:
    with connect(db_path) as conn:
        where, params = _expired_lease_clause()
        if conn.execute(f"SELECT 1 FROM agent_jobs WHERE {where} LIMIT 1", params).fetchone() is None:
            return []
        conn.execute("BEGIN IMMEDIATE")
        touched = reclaim_expired_leases(conn)
        conn.commit()
        return touched


_FINISHED_OLD_WHERE = "status IN ('done', 'failed', 'cancelled') AND COALESCE(finished_utc, updated_utc) < ?"


def purge_finished_jobs(conn: sqlite3.Connection, *, retention_days: int = RETENTION_DAYS) -> int:
    cutoff = _iso_z_ago(dt.timedelta(days=retention_days))
    old = f"SELECT job_id FROM agent_jobs WHERE {_FINISHED_OLD_WHERE}"
    conn.execute(f"DELETE FROM agent_job_events WHERE job_id IN ({old})", (cutoff,))
    conn.execute(f"DELETE FROM agent_job_artifacts WHERE job_id IN ({old})", (cutoff,))
    cursor = conn.execute(f"DELETE FROM agent_jobs WHERE {_FINISHED_OLD_WHERE}", (cutoff,))
    return int(cursor.rowcount or 0)


def _maybe_purge(conn: sqlite3.Connection) -> None:
    global _last_purge_monotonic
    now = time.monotonic()
    if _last_purge_monotonic is not None and now - _last_purge_monotonic < _PURGE_INTERVAL_SECONDS:
        return
    _last_purge_monotonic = now
    cutoff = _iso_z_ago(dt.timedelta(days=RETENTION_DAYS))
    if conn.execute(f"SELECT 1 FROM agent_jobs WHERE {_FINISHED_OLD_WHERE} LIMIT 1", (cutoff,)).fetchone() is None:
        return
    conn.execute("BEGIN IMMEDIATE")
    purge_finished_jobs(conn)
    conn.commit()


def claim_next_job(
    *,
    job_type: str = "",
    worker_id: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    job = _claim_next_job(job_type=job_type, worker_id=worker_id, db_path=db_path)
    fence = fence_of(job) if job else None
    if fence:
        _HELD.set({**_HELD.get(), str(job["job_id"]): fence})
    return job


def _claim_next_job(
    *,
    job_type: str = "",
    worker_id: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    worker_id = str(worker_id or f"worker-{os.getpid()}")
    with connect(db_path) as conn:
        _maybe_purge(conn)
        now = utc_now_z()
        params: list[Any] = ["queued", now]
        where = "status = ? AND COALESCE(json_extract(state_json, '$.retry_after_utc'), '') <= ?"
        if job_type:
            where += " AND job_type = ?"
            params.append(job_type)
        where += auto_draft_hold.queue_exclusion_sql()
        expired_where, expired_params = _expired_lease_clause()
        expired = conn.execute(
            f"SELECT 1 FROM agent_jobs WHERE {expired_where} LIMIT 1", expired_params
        ).fetchone()
        if expired is None and conn.execute(f"SELECT 1 FROM agent_jobs WHERE {where} LIMIT 1", params).fetchone() is None:
            return None
        conn.execute("BEGIN IMMEDIATE")
        reclaim_expired_leases(conn)
        now = params[1] = utc_now_z()
        row =conn.execute(
            f"SELECT * FROM agent_jobs WHERE {where} ORDER BY created_utc, job_id LIMIT 1",
            params,
        ).fetchone()
        if row is None:
            conn.commit()
            return None
        conn.execute(
            """
            UPDATE agent_jobs
            SET status = 'running',
                attempts = attempts + 1,
                locked_by = ?,
                locked_utc = ?,
                started_utc = COALESCE(started_utc, ?),
                updated_utc = ?
            WHERE job_id = ? AND status = 'queued'
            """,
            (worker_id, now, now, now, row["job_id"]),
        )
        _insert_event(conn, row["job_id"], "claimed", "Job claimed", {"worker_id": worker_id})
        conn.commit()
        return get_job(str(row["job_id"]), db_path=db_path)


def peek_queued_jobs(
    *,
    job_type: str = "",
    limit: int = 10,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 10), 200))
    with connect(db_path) as conn:
        now = utc_now_z()
        params: list[Any] = ["queued", now]
        where = "status = ? AND COALESCE(json_extract(state_json, '$.retry_after_utc'), '') <= ?"
        if job_type:
            where += " AND job_type = ?"
            params.append(job_type)
        where += auto_draft_hold.queue_exclusion_sql()
        params.append(limit)
        rows = conn.execute(
            f"SELECT * FROM agent_jobs WHERE {where} ORDER BY created_utc, job_id LIMIT ?",
            params,
        ).fetchall()
        return [job for job in (_row_to_job(row) for row in rows) if job]


def claim_job(
    job_id: str,
    *,
    worker_id: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    worker_id = str(worker_id or f"worker-{os.getpid()}")
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        reclaim_expired_leases(conn)
        now = utc_now_z()
        cursor = conn.execute(
            """
            UPDATE agent_jobs
            SET status = 'running',
                attempts = attempts + 1,
                locked_by = ?,
                locked_utc = ?,
                started_utc = COALESCE(started_utc, ?),
                updated_utc = ?
            WHERE job_id = ? AND status = 'queued'
            """,
            (worker_id, now, now, now, str(job_id)),
        )
        if not cursor.rowcount:
            conn.commit()
            return None
        _insert_event(conn, str(job_id), "claimed", "Job claimed", {"worker_id": worker_id})
        conn.commit()
    return get_job(str(job_id), db_path=db_path)


def update_job(
    job_id: str,
    *,
    status: str | None = None,
    state: dict[str, Any] | None = None,
    matter_id: str | None = None,
    error_text: str | None = None,
    blocker_text: str | None = None,
    event_type: str = "",
    event_message: str = "",
    event_payload: dict[str, Any] | None = None,
    extra_events: Sequence[tuple[str, str, dict[str, Any]]] = (),
    fence: tuple[str, int] | None = None,
    in_transaction: Callable[[sqlite3.Connection], None] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    implicit = fence is None and _HELD.get().get(job_id) is not None
    if implicit:
        fence = _HELD.get()[job_id]
    assignments = ["updated_utc = ?"]
    values: list[Any] = [utc_now_z()]
    if status is not None:
        status = str(status)
        if status not in VALID_STATUSES:
            raise ValueError(f"invalid job status: {status}")
        assignments.append("status = ?")
        values.append(status)
        if status in {"done", "failed", "cancelled"}:
            assignments.append("finished_utc = COALESCE(finished_utc, ?)")
            values.append(utc_now_z())
        elif status == "queued":
            assignments.extend(["locked_by = NULL", "locked_utc = NULL"])
    if state is not None:
        assignments.append("state_json = ?")
        values.append(json_dumps(state))
    if matter_id is not None:
        assignments.append("matter_id = ?")
        values.append(str(matter_id or ""))
    if error_text is not None:
        assignments.append("error_text = ?")
        values.append(str(error_text or ""))
    if blocker_text is not None:
        assignments.append("blocker_text = ?")
        values.append(str(blocker_text or ""))
    values.append(job_id)
    where = "job_id = ?"
    if fence is not None:
        where += " AND status = 'running' AND locked_by = ? AND attempts = ?"
        values += [str(fence[0]), int(fence[1])]
    with connect(db_path) as conn:
        cursor = conn.execute(f"UPDATE agent_jobs SET {', '.join(assignments)} WHERE {where}", values)
        if fence is not None and not cursor.rowcount:
            current = conn.execute(
                "SELECT status, locked_by, attempts FROM agent_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if current is None:
                raise KeyError(job_id)
            _insert_event(
                conn,
                job_id,
                "stale_write_refused",
                "A worker that no longer holds this job's lease tried to write to it",
                {
                    "wanted_status": str(status or ""),
                    "fence_locked_by": str(fence[0]),
                    "fence_attempts": int(fence[1]),
                    "current_status": str(current["status"]),
                    "current_locked_by": str(current["locked_by"] or ""),
                    "current_attempts": int(current["attempts"] or 0),
                },
            )
            conn.commit()
            if implicit:
                job = get_job(job_id, db_path=db_path)
                if job is None:
                    raise KeyError(job_id)
                return job
            raise StaleLeaseError(f"{job_id}: lease no longer held by {fence[0]} (attempt {fence[1]})")
        if event_type:
            _insert_event(conn, job_id, event_type, event_message, event_payload)
        for extra_type, extra_message, extra_payload in extra_events:
            _insert_event(conn, job_id, extra_type, extra_message, extra_payload)
        if in_transaction is not None:
            in_transaction(conn)
        conn.commit()
    if status is not None and status != "running" and job_id in _HELD.get():
        _HELD.set({k: v for k, v in _HELD.get().items() if k != job_id})
    job = get_job(job_id, db_path=db_path)
    if job is None:
        raise KeyError(job_id)
    if status is not None:
        from agents import job_notices

        job_notices.sync(job, status, document_title=str((event_payload or {}).get("document_title") or ""), db_path=db_path)
    return job


TRANSIENT_RETRY_MINUTES = (2, 5, 15, 30, 60)
_TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})


def is_transient_error(exc: BaseException | str) -> bool:
    if isinstance(exc, str):
        return False
    status = getattr(exc, "status", None)
    if isinstance(status, int) and status in _TRANSIENT_HTTP_STATUSES:
        return True
    if isinstance(exc, urllib.error.HTTPError):
        return int(exc.code or 0) in _TRANSIENT_HTTP_STATUSES
    if isinstance(exc, sqlite3.OperationalError):
        text = str(exc).lower()
        return "locked" in text or "busy" in text
    return isinstance(exc, (TimeoutError, ConnectionError, urllib.error.URLError))


def requeue_transient(
    job: Mapping[str, Any],
    exc: BaseException,
    *,
    fence: tuple[str, int] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    attempts = int(job.get("attempts") or 0)
    if not is_transient_error(exc) or attempts > len(TRANSIENT_RETRY_MINUTES):
        return None
    wait = TRANSIENT_RETRY_MINUTES[max(attempts, 1) - 1]
    retry_at = (_now() + dt.timedelta(minutes=wait)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return update_job(
        str(job["job_id"]),
        status="queued",
        state={**dict(job.get("state") or {}), "retry_after_utc": retry_at},
        error_text=str(exc),
        event_type="requeued_transient",
        event_message=f"Transient error; retrying after {retry_at}: {exc}",
        fence=fence,
        db_path=db_path,
    )


def heartbeat(job_id: str, *, locked_by: str, attempts: int, db_path: str | Path | None = None) -> bool:
    with connect(db_path) as conn:
        cursor = conn.execute(
            "UPDATE agent_jobs SET locked_utc = ? WHERE job_id = ? AND status = 'running' "
            "AND locked_by = ? AND attempts = ?",
            (utc_now_z(), job_id, str(locked_by), int(attempts)),
        )
        conn.commit()
        return bool(cursor.rowcount)


class Heartbeat:

    def __init__(self, job: dict[str, Any], *, interval: float | None = None, db_path: str | Path | None = None):
        self.job_id = str(job["job_id"])
        self.locked_by = str(job.get("locked_by") or "")
        self.attempts = int(job.get("attempts") or 0)
        self.interval = float(HEARTBEAT_SECONDS if interval is None else interval)
        self.db_path = db_path
        self.lost = threading.Event()
        self.beats = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def beat(self) -> bool:
        ok = heartbeat(self.job_id, locked_by=self.locked_by, attempts=self.attempts, db_path=self.db_path)
        if ok:
            self.beats += 1
        else:
            self.lost.set()
        return ok

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                if not self.beat():
                    return
            except Exception:
                continue

    def __enter__(self) -> "Heartbeat":
        self._thread = threading.Thread(target=self._run, name=f"lease-heartbeat-{self.job_id[:8]}", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


def get_job(job_id: str, *, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM agent_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _row_to_job(row)


def get_job_by_idempotency_key(idempotency_key: str, *, db_path: str | Path | None = None) -> dict[str, Any] | None:
    idem = str(idempotency_key or "").strip()
    if not idem:
        return None
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM agent_jobs WHERE idempotency_key = ? LIMIT 1",
            (idem,),
        ).fetchone()
        return _row_to_job(row)


def list_jobs(
    *,
    status: str = "",
    limit: int = 20,
    job_types: Sequence[str] = (),
    exclude_job_types: Sequence[str] = (),
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 20), 200))
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    included = [str(item) for item in job_types if str(item)]
    if included:
        clauses.append(f"job_type IN ({','.join('?' for _ in included)})")
        params.extend(included)
    excluded = [str(item) for item in exclude_job_types if str(item)]
    if excluded:
        clauses.append(f"job_type NOT IN ({','.join('?' for _ in excluded)})")
        params.extend(excluded)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM agent_jobs{where} ORDER BY created_utc DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [_row_to_job(row) or {} for row in rows]


def list_events(job_id: str, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM agent_job_events WHERE job_id = ? ORDER BY created_utc, event_id",
            (job_id,),
        ).fetchall()
        return [
            {
                **dict(row),
                "payload": json_loads(str(row["payload_json"]), {}),
            }
            for row in rows
        ]


def list_artifacts(job_id: str, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM agent_job_artifacts WHERE job_id = ? ORDER BY created_utc, artifact_id",
            (job_id,),
        ).fetchall()
        return [
            {
                **dict(row),
                "payload": json_loads(str(row["payload_json"]), {}),
            }
            for row in rows
        ]
