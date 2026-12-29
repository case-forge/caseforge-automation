from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Mapping

from agents import job_queue

from . import human_decision

_log = logging.getLogger(__name__)

JOB_TYPE = "mail-intake"
TABLE = "mail_decision_ledger"
OPS_CHANGE_LOG_EXCLUDED = {TABLE: "append-only decision ledger; update and delete are refused, so every change is already a row"}
KIND_DECISION = "decision"
KIND_HUMAN_RESOLVED = "human_resolved"
KIND_HUMAN_APPLIED = "human_applied"
FAILED_EVENT = "ledger_failed"
CLOSING_EVENTS = ("done", "blocked")

FAILURES = 0

COLUMNS = (
    "job_id", "version", "kind", "source_key", "recorded_utc", "decided_utc", "day",
    "graph_message_id_hash", "internet_message_id_hash", "applied_route", "route_source", "confidence",
    "model_route", "model_conf", "model_id", "model_role", "model_backend", "rules_route", "rules_reason",
    "policy_cell", "flagged", "flag_reasons", "human_route", "human_event_id", "outcome", "block_reason",
    "phase_ms_total", "actor", "note",
)

DDL = (
    f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    ledger_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    kind TEXT NOT NULL,
    source_key TEXT NOT NULL,
    recorded_utc TEXT NOT NULL,
    decided_utc TEXT NOT NULL,
    day TEXT NOT NULL,
    graph_message_id_hash TEXT NOT NULL DEFAULT '',
    internet_message_id_hash TEXT NOT NULL DEFAULT '',
    applied_route TEXT NOT NULL DEFAULT '',
    route_source TEXT NOT NULL DEFAULT '',
    confidence REAL,
    model_route TEXT NOT NULL DEFAULT '',
    model_conf REAL,
    model_id TEXT NOT NULL DEFAULT '',
    model_role TEXT NOT NULL DEFAULT '',
    model_backend TEXT NOT NULL DEFAULT '',
    rules_route TEXT NOT NULL DEFAULT '',
    rules_reason TEXT NOT NULL DEFAULT '',
    policy_cell TEXT NOT NULL DEFAULT '',
    flagged INTEGER NOT NULL DEFAULT 0,
    flag_reasons TEXT NOT NULL DEFAULT '',
    human_route TEXT NOT NULL DEFAULT '',
    human_event_id TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',
    block_reason TEXT NOT NULL DEFAULT '',
    phase_ms_total INTEGER,
    actor TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    UNIQUE (job_id, kind, source_key)
)""",
    f"CREATE INDEX IF NOT EXISTS idx_mail_decision_ledger_job ON {TABLE}(job_id, version)",
    f"CREATE INDEX IF NOT EXISTS idx_mail_decision_ledger_internet ON {TABLE}(internet_message_id_hash)",
    f"CREATE INDEX IF NOT EXISTS idx_mail_decision_ledger_day ON {TABLE}(day)",
    f"CREATE TRIGGER IF NOT EXISTS trg_mail_decision_ledger_no_update BEFORE UPDATE ON {TABLE} "
    "BEGIN SELECT RAISE(ABORT, 'mail_decision_ledger is append-only'); END",
    f"CREATE TRIGGER IF NOT EXISTS trg_mail_decision_ledger_no_delete BEFORE DELETE ON {TABLE} "
    "BEGIN SELECT RAISE(ABORT, 'mail_decision_ledger is append-only'); END",
)


def ensure_schema(conn: sqlite3.Connection) -> None:
    for statement in DDL:
        conn.execute(statement)
    have = {row[1] for row in conn.execute(f"PRAGMA table_info({TABLE})").fetchall()}
    for column in ("actor", "note"):
        if column not in have:
            conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")


def _hash(value: Any) -> str:
    raw = str(value or "").strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest() if raw else ""


def _num(value: Any) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _list(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


def row_from_classification(
    job_id: str,
    classification: Mapping[str, Any],
    *,
    status: str,
    decided_utc: str,
    source_key: str,
    phase_ms: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    routing = classification.get("routing") if isinstance(classification.get("routing"), Mapping) else {}
    message = classification.get("message") if isinstance(classification.get("message"), Mapping) else {}
    applied = routing.get("applied_route") or classification.get("deterministic") or {}
    initial = routing.get("initial_deterministic") or classification.get("deterministic") or {}
    ai = classification.get("ai") if isinstance(classification.get("ai"), Mapping) else {}
    ai_ok = bool(ai) and not ai.get("model_unavailable") and ai.get("reason") != "ai_failed"
    reasons = _list(applied.get("reasons"))
    cells = [r.split(":", 1)[1] for r in reasons if r.startswith("model_policy:")]
    human = routing.get("human_decision") if isinstance(routing.get("human_decision"), Mapping) else {}
    recommendation = classification.get("recommendation") if isinstance(classification.get("recommendation"), Mapping) else {}
    blocked = status == "blocked"
    return {
        "job_id": job_id,
        "kind": KIND_DECISION,
        "source_key": source_key,
        "decided_utc": decided_utc,
        "graph_message_id_hash": str(message.get("message_id_hash") or ""),
        "internet_message_id_hash": str(message.get("internet_message_id_hash") or ""),
        "applied_route": str(applied.get("route") or ""),
        "route_source": str(routing.get("route_source") or ""),
        "confidence": _num(applied.get("confidence")),
        "model_route": str(ai.get("route") or "") if ai_ok else "",
        "model_conf": _num(ai.get("confidence")) if ai_ok else None,
        "model_id": str(ai.get("model") or "") if ai else "",
        "model_role": str(ai.get("model_role") or "") if ai else "",
        "model_backend": str(ai.get("model_backend") or "") if ai else "",
        "rules_route": str(initial.get("route") or ""),
        "rules_reason": ",".join(_list(initial.get("reasons")))[:300],
        "policy_cell": cells[0] if cells else "",
        "flagged": 1 if routing.get("flagged") else 0,
        "flag_reasons": ",".join(_list(routing.get("flag_reasons")))[:300],
        "human_route": str(human.get("route") or ""),
        "human_event_id": str(human.get("decision_event_id") or ""),
        "outcome": status if status in CLOSING_EVENTS else str(status or ""),
        "block_reason": str(recommendation.get("manual_review_reason") or "") if blocked else "",
        "phase_ms_total": int(phase_ms["total"]) if phase_ms and str(phase_ms.get("total", "")).lstrip("-").isdigit() else None,
    }


def append(conn: sqlite3.Connection, row: Mapping[str, Any], *, recorded_utc: str = "") -> bool:
    ensure_schema(conn)
    data = {name: row.get(name) for name in COLUMNS}
    data["recorded_utc"] = recorded_utc or job_queue.utc_now_z()
    decided = str(data.get("decided_utc") or data["recorded_utc"])
    data["decided_utc"], data["day"] = decided, decided[:10]
    if conn.execute(
        f"SELECT 1 FROM {TABLE} WHERE job_id = ? AND kind = ? AND source_key = ?",
        (data["job_id"], data["kind"], data["source_key"]),
    ).fetchone():
        return False
    data["version"] = int(conn.execute(f"SELECT COALESCE(MAX(version), 0) FROM {TABLE} WHERE job_id = ?", (data["job_id"],)).fetchone()[0]) + 1
    for text_column in ("graph_message_id_hash", "internet_message_id_hash", "applied_route", "route_source", "model_route", "model_id",
                        "model_role", "model_backend", "rules_route", "rules_reason", "policy_cell", "flag_reasons", "human_route",
                        "human_event_id", "outcome", "block_reason", "source_key", "actor", "note"):
        data[text_column] = str(data.get(text_column) or "")
    data["flagged"] = int(bool(data.get("flagged")))
    names = ", ".join(COLUMNS + ("recorded_utc", "day"))
    marks = ", ".join("?" for _ in COLUMNS + ("recorded_utc", "day"))
    conn.execute(f"INSERT INTO {TABLE} ({names}) VALUES ({marks})", [data[c] for c in COLUMNS + ("recorded_utc", "day")])
    return True




def _closing_event(conn: sqlite3.Connection, job_id: str) -> tuple[str, str, dict[str, Any]]:
    row = conn.execute(
        "SELECT event_id, created_utc, payload_json FROM agent_job_events WHERE job_id = ? AND event_type IN ('done', 'blocked') "
        "ORDER BY rowid DESC LIMIT 1",
        (job_id,),
    ).fetchone()
    if row is None:
        return "", "", {}
    try:
        payload = json.loads(row[2] or "{}")
    except ValueError:
        payload = {}
    return str(row[0]), str(row[1]), payload if isinstance(payload, dict) else {}


def record_closing(conn: sqlite3.Connection, job_id: str, classification: Mapping[str, Any], status: str) -> None:
    global FAILURES
    try:
        conn.execute("SAVEPOINT ledger_write")
        try:
            event_id, created, payload = _closing_event(conn, job_id)
            if event_id:
                append(
                    conn,
                    row_from_classification(
                        job_id, classification, status=status, decided_utc=created, source_key=event_id,
                        phase_ms=payload.get("phase_ms") if isinstance(payload.get("phase_ms"), dict) else None,
                    ),
                )
            sync_human(conn, job_id)
            conn.execute("RELEASE SAVEPOINT ledger_write")
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT ledger_write")
            conn.execute("RELEASE SAVEPOINT ledger_write")
            raise
    except Exception as exc:
        FAILURES += 1
        _log.error("mail decision ledger write failed for %s: %s: %s", job_id, type(exc).__name__, exc)
        try:
            job_queue._insert_event(conn, job_id, FAILED_EVENT, "The decision ledger row could not be written", {"error": type(exc).__name__})
        except Exception:
            pass




def _latest_row(conn: sqlite3.Connection, job_id: str) -> dict[str, Any]:
    cur = conn.execute(f"SELECT * FROM {TABLE} WHERE job_id = ? ORDER BY version DESC LIMIT 1", (job_id,))
    found = cur.fetchone()
    return dict(zip([c[0] for c in cur.description], found)) if found else {}


def sync_human(conn: sqlite3.Connection, job_id: str = "") -> int:
    ensure_schema(conn)
    sql = (
        "SELECT event_id, job_id, event_type, payload_json, created_utc FROM agent_job_events "
        "WHERE event_type IN (?, ?)"
    )
    params: list[Any] = [human_decision.DECISION_EVENT, human_decision.APPLIED_EVENT]
    if job_id:
        sql += " AND job_id = ?"
        params.append(job_id)
    added = 0
    for event_id, owner, event_type, payload_json, created in conn.execute(sql + " ORDER BY rowid", params).fetchall():
        if conn.execute(f"SELECT 1 FROM {TABLE} WHERE job_id = ? AND kind IN (?, ?) AND source_key = ?", (owner, KIND_HUMAN_RESOLVED, KIND_HUMAN_APPLIED, event_id)).fetchone():
            continue
        try:
            payload = json.loads(payload_json or "{}")
        except ValueError:
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        base = _latest_row(conn, owner)
        if not base:
            hash_row = conn.execute("SELECT 1 FROM agent_jobs WHERE job_id = ?", (owner,)).fetchone()
            if not hash_row:
                continue
            base = {}
        row = {k: base.get(k) for k in COLUMNS}
        row.update(job_id=owner, source_key=event_id, decided_utc=str(created or ""))
        if event_type == human_decision.DECISION_EVENT:
            row.update(
                kind=KIND_HUMAN_RESOLVED, human_route=str(payload.get("route") or ""), human_event_id=event_id,
                actor=" ".join(str(payload.get("by") or "").split())[:80], note=" ".join(str(payload.get("note") or "").split())[:300],
            )
        else:
            row.update(
                kind=KIND_HUMAN_APPLIED,
                human_route=str(payload.get("route") or base.get("human_route") or ""),
                human_event_id=str(payload.get("decision_event_id") or ""),
                outcome=str(payload.get("outcome") or ""),
                block_reason=str(payload.get("block_reason") or ""),
            )
        if append(conn, row):
            added += 1
    return added


def sync_human_safely(*, db_path: str | Path | None = None) -> dict[str, Any]:
    global FAILURES
    try:
        with job_queue.connect(db_path) as conn:
            return {"added": sync_human(conn)}
    except Exception as exc:
        FAILURES += 1
        _log.error("mail decision ledger human sync failed: %s: %s", type(exc).__name__, exc)
        return {"error": type(exc).__name__}




def backfill(*, db_path: str | Path | None = None, apply: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {"apply": apply, "jobs_seen": 0, "decisions_to_add": 0, "decisions_added": 0, "already_present": 0,
                              "skipped_no_classification": 0, "human_rows_added": 0, "human_rows_pending": 0}
    with job_queue.connect(db_path) as conn:
        ensure_schema(conn)
        rows = conn.execute(
            "SELECT job_id, status, state_json FROM agent_jobs WHERE job_type = ? AND status IN ('done', 'blocked') ORDER BY created_utc",
            (JOB_TYPE,),
        ).fetchall()
        for job_id, status, state_json in rows:
            result["jobs_seen"] += 1
            try:
                state = json.loads(state_json or "{}")
            except ValueError:
                state = {}
            if not isinstance(state, dict) or not state.get("routing") and not state.get("deterministic"):
                result["skipped_no_classification"] += 1
                continue
            event_id, created, payload = _closing_event(conn, job_id)
            if not event_id:
                result["skipped_no_classification"] += 1
                continue
            if conn.execute(f"SELECT 1 FROM {TABLE} WHERE job_id = ? AND kind = ? AND source_key = ?", (job_id, KIND_DECISION, event_id)).fetchone():
                result["already_present"] += 1
                continue
            result["decisions_to_add"] += 1
            if apply:
                row = row_from_classification(
                    job_id, state, status=str(status), decided_utc=created, source_key=event_id,
                    phase_ms=payload.get("phase_ms") if isinstance(payload.get("phase_ms"), dict) else None,
                )
                if append(conn, row, recorded_utc=job_queue.utc_now_z()):
                    result["decisions_added"] += 1
        if apply:
            result["human_rows_added"] = sync_human(conn)
        else:
            result["human_rows_pending"] = _human_rows_pending(conn)
    return result


def _human_rows_pending(conn: sqlite3.Connection) -> int:
    count = 0
    for event_id, owner in conn.execute(
        "SELECT event_id, job_id FROM agent_job_events WHERE event_type IN (?, ?)", (human_decision.DECISION_EVENT, human_decision.APPLIED_EVENT)
    ).fetchall():
        if not conn.execute(f"SELECT 1 FROM {TABLE} WHERE job_id = ? AND source_key = ?", (owner, event_id)).fetchone():
            count += 1
    return count




def ledger_lookup(
    *, internet_message_id: str = "", graph_message_id: str = "", job_id: str = "", db_path: str | Path | None = None
) -> list[dict[str, Any]]:
    def as_hash(value: str) -> str:
        value = str(value or "").strip()
        return value.lower() if len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value) else _hash(value)

    clauses, params = [], []
    if job_id:
        clauses.append("job_id = ?")
        params.append(str(job_id))
    if internet_message_id:
        clauses.append("internet_message_id_hash = ?")
        params.append(as_hash(internet_message_id))
    if graph_message_id:
        clauses.append("graph_message_id_hash = ?")
        params.append(as_hash(graph_message_id))
    if not clauses:
        return []
    with job_queue.connect(db_path) as conn:
        ensure_schema(conn)
        cur = conn.execute(f"SELECT * FROM {TABLE} WHERE {' OR '.join(clauses)} ORDER BY decided_utc, ledger_id", params)
        names = [c[0] for c in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]


def decisions_between(day_from: str, day_to: str, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with job_queue.connect(db_path) as conn:
        ensure_schema(conn)
        cur = conn.execute(
            f"SELECT l.* FROM {TABLE} l JOIN (SELECT job_id, MAX(version) v FROM {TABLE} GROUP BY job_id) m "
            "ON m.job_id = l.job_id AND m.v = l.version WHERE l.job_id IN "
            f"(SELECT job_id FROM {TABLE} WHERE kind = ? AND day BETWEEN ? AND ?) ORDER BY l.decided_utc",
            (KIND_DECISION, day_from, day_to),
        )
        names = [c[0] for c in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]


def format_history(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "No ledger rows for that email."
    lines = []
    for row in rows:
        lines.append(
            f"v{row['version']} {row['decided_utc']} {row['kind']}: applied {row['applied_route'] or '-'} "
            f"({row['route_source'] or '-'}, conf {row['confidence'] if row['confidence'] is not None else '-'}); "
            f"model {row['model_route'] or '-'} {row['model_conf'] if row['model_conf'] is not None else '-'} by {row['model_id'] or '-'}"
            f"{' [' + row['model_backend'] + ']' if row['model_backend'] else ''}; rules {row['rules_route'] or '-'}"
            f"{' (' + row['rules_reason'] + ')' if row['rules_reason'] else ''}"
            f"{'; policy ' + row['policy_cell'] if row['policy_cell'] else ''}"
            f"{'; FLAGGED ' + row['flag_reasons'] if row['flagged'] else ''}"
            f"{'; person chose ' + row['human_route'] if row['human_route'] else ''}; "
            f"outcome {row['outcome'] or '-'}{' (' + row['block_reason'] + ')' if row['block_reason'] else ''}"
            f"{'; ' + str(row['phase_ms_total']) + ' ms' if row['phase_ms_total'] is not None else ''}"
            f" [job {row['job_id']}]"
        )
    return "\n".join(lines)
