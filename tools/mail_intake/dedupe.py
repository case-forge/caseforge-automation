from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path
from typing import Any, Iterable

from agents import job_queue

JOB_TYPE = "mail-intake"
SEEN_EVENT = "internet_message_id_seen"
DEDUPED_EVENT = "deduped_internet_message_id"
WINDOW_DAYS = 14


def id_hash(message: dict[str, Any]) -> str:
    raw = str((message or {}).get("internetMessageId") or "").strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest() if raw else ""


def _cutoff() -> str:
    return job_queue._iso_z_ago(dt.timedelta(days=WINDOW_DAYS))


def find_original(conn: Any, digest: str, *, exclude_job_id: str = "") -> str:
    if not digest:
        return ""
    row = conn.execute(
        "SELECT e.job_id FROM agent_job_events e JOIN agent_jobs j ON j.job_id = e.job_id "
        "WHERE e.event_type = ? AND e.created_utc >= ? AND j.job_type = ? "
        "AND j.status NOT IN ('failed', 'cancelled') AND e.job_id <> ? "
        "AND json_extract(e.payload_json, '$.hash') = ? ORDER BY e.created_utc LIMIT 1",
        (SEEN_EVENT, _cutoff(), JOB_TYPE, exclude_job_id, digest),
    ).fetchone()
    return str(row["job_id"]) if row else ""


def seen_hashes(digests: Iterable[str], *, db_path: str | Path | None = None) -> set[str]:
    wanted = sorted({d for d in digests if d})
    found: set[str] = set()
    with job_queue.connect(db_path) as conn:
        for start in range(0, len(wanted), 200):
            chunk = wanted[start : start + 200]
            marks = ", ".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT DISTINCT json_extract(e.payload_json, '$.hash') AS h FROM agent_job_events e "
                "JOIN agent_jobs j ON j.job_id = e.job_id WHERE e.event_type = ? AND e.created_utc >= ? "
                f"AND j.job_type = ? AND j.status NOT IN ('failed', 'cancelled') "
                f"AND json_extract(e.payload_json, '$.hash') IN ({marks})",
                (SEEN_EVENT, _cutoff(), JOB_TYPE, *chunk),
            ).fetchall()
            found.update(str(r["h"]) for r in rows)
    return found


def check(job_id: str, message: dict[str, Any], *, db_path: str | Path | None = None) -> str:
    digest = id_hash(message)
    if not digest:
        return ""
    try:
        with job_queue.connect(db_path) as conn:
            original = find_original(conn, digest, exclude_job_id=job_id)
            if original:
                return original
            mine = conn.execute(
                "SELECT 1 FROM agent_job_events WHERE job_id = ? AND event_type = ? LIMIT 1", (job_id, SEEN_EVENT)
            ).fetchone()
            if mine is None:
                job_queue._insert_event(conn, job_id, SEEN_EVENT, "", {"hash": digest})
                conn.commit()
    except Exception:
        return ""
    return ""
