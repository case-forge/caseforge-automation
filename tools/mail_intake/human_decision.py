from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

_TOOLS = Path(__file__).resolve().parents[1]
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from agents import job_queue
from mail_blocked_reasons import blocked_reason_label, unsorted_bucket

JOB_TYPE = "mail-intake"
DECISION_EVENT = "human_resolved"
APPLIED_EVENT = "human_resolved_applied"
REDRIVEN_EVENT = "human_resolved_redriven"
COUNTER_KEY = "mail-intake:classifier-qc-resolutions-unapplied"
MAX_REDRIVES_PER_DECISION = 3
ENABLE_ENV = "CASEFORGE_MAIL_HUMAN_REDRIVE"
PENDING_AMBER_MINUTES = 30

OUTCOME_APPLIED = "applied"
OUTCOME_APPLIED_BLOCKED = "applied_blocked"
OUTCOME_NOT_APPLIED = "not_applied"

NOT_APPLIED_PLAIN = {
    "chosen_other": "A person chose Other and typed where it goes, so nothing was moved; a person moves the email.",
    "route_not_recognised": "The route that was chosen is not one the pipeline knows, so nothing was applied.",
    "job_already_finished": "The email had already been dealt with before the choice was made, so it was not filed again.",
    "job_cancelled": "The email's job was cancelled, so nothing was applied.",
    "job_failed": "The email's job kept failing, so the chosen route could not be applied.",
    "message_not_found": "The email could not be found any more (it was probably moved), so nothing was applied.",
}


@dataclass(frozen=True)
class Decision:
    job_id: str
    event_id: str
    route: str
    no_clean_answer: bool
    classifier_route: str
    route_source: str
    created_utc: str
    applied: bool
    outcome: str
    plain: str

    @property
    def has_route(self) -> bool:
        return bool(self.route) and not self.no_clean_answer


def enabled() -> bool:
    return str(os.environ.get(ENABLE_ENV, "1")).strip().lower() not in {"0", "false", "no", "off"}


def resolve_route(raw: Any) -> str:
    from . import classifier

    text = " ".join(str(raw or "").split()).casefold()
    if not text or text == "review":
        return ""
    from . import destinations

    chosen = destinations.route_for_destination(text)
    if chosen:
        return "" if chosen == "Review" else chosen
    for known in classifier.ROUTES:
        if known.casefold() == text:
            return known
    return ""


def _payload(text: Any) -> dict[str, Any]:
    try:
        value = json.loads(str(text or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _decisions_from_rows(rows: list[sqlite3.Row]) -> dict[str, tuple[Decision | None, int]]:
    latest: dict[str, dict[str, Any]] = {}
    applied: dict[str, dict[str, Any]] = {}
    redriven: dict[str, int] = {}
    for row in rows:
        data = _payload(row["payload_json"])
        kind = row["event_type"]
        if kind == DECISION_EVENT:
            latest[str(row["job_id"])] = {"row": row, "data": data}
        elif kind == APPLIED_EVENT:
            applied[str(data.get("decision_event_id") or "")] = data
        elif kind == REDRIVEN_EVENT:
            key = str(data.get("decision_event_id") or "")
            redriven[key] = redriven.get(key, 0) + 1
    out: dict[str, tuple[Decision | None, int]] = {}
    for job_id, item in latest.items():
        row, data = item["row"], item["data"]
        event_id = str(row["event_id"])
        record = applied.get(event_id)
        out[job_id] = (
            Decision(
                job_id=job_id,
                event_id=event_id,
                route=" ".join(str(data.get("route") or "").split()),
                no_clean_answer=bool(data.get("no_clean_answer")),
                classifier_route=str(data.get("classifier_route") or ""),
                route_source=str(data.get("route_source") or ""),
                created_utc=str(row["created_utc"] or ""),
                applied=record is not None,
                outcome=str((record or {}).get("outcome") or ""),
                plain=str((record or {}).get("plain") or ""),
            ),
            redriven.get(event_id, 0),
        )
    return out


def _event_rows(conn: sqlite3.Connection, job_id: str = "") -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    sql = (
        "SELECT rowid AS seq, event_id, job_id, event_type, payload_json, created_utc FROM agent_job_events "
        "WHERE event_type IN (?, ?, ?)"
    )
    params: list[Any] = [DECISION_EVENT, APPLIED_EVENT, REDRIVEN_EVENT]
    if job_id:
        sql += " AND job_id = ?"
        params.append(job_id)
    return conn.execute(sql + " ORDER BY rowid", params).fetchall()


def latest_decision(job_id: str, *, db_path: str | Path | None = None) -> Decision | None:
    with job_queue.connect(db_path) as conn:
        found = _decisions_from_rows(_event_rows(conn, str(job_id)))
    pair = found.get(str(job_id))
    return pair[0] if pair else None


def route_for_job(job_id: str, *, db_path: str | Path | None = None) -> tuple[str, Decision | None]:
    decision = latest_decision(job_id, db_path=db_path)
    if decision is None or not decision.has_route:
        return "", decision
    return resolve_route(decision.route), decision




def block_reason_plain(classification: Mapping[str, Any]) -> tuple[str, str]:
    rec = classification.get("recommendation") or {}
    if str(rec.get("action") or "") != "manual_review":
        return "", ""
    code = str(rec.get("manual_review_reason") or "")
    label = blocked_reason_label(code)
    if not label:
        label = code.replace("_", " ").strip() or "needs a person"
    bucket = unsorted_bucket(str((classification.get("deterministic") or {}).get("route") or ""), code)
    return code, f"{label} ({bucket})" if bucket else label


def outcome_for(classification: Mapping[str, Any], route: str) -> dict[str, Any]:
    rec = classification.get("recommendation") or {}
    if str(rec.get("processed_reason") or "") == "stale_graph_message_404":
        return {
            "outcome": OUTCOME_NOT_APPLIED,
            "route": route,
            "block_reason": "message_not_found",
            "plain": NOT_APPLIED_PLAIN["message_not_found"],
            "action": "",
        }
    code, why = block_reason_plain(classification)
    down = classification.get("downstream") or {}
    if code or why:
        plain = f"The route {route} was applied. It is still held: {why.lower()}."
        return {"outcome": OUTCOME_APPLIED_BLOCKED, "route": route, "block_reason": code, "plain": plain, "action": "manual_review"}
    action = str(rec.get("action") or "")
    held = str(down.get("reason") or "") if not down.get("enqueued") and action == "email_print_archive" else ""
    detail = {
        "email_print_archive": "queued to be filed",
        "ignore": "no action needed for that route",
        "processed_no_action": "no filing needed",
        "deferred_review": "left for the weekly review",
    }.get(action, "processed")
    if held:
        detail += f" (filing is on hold: {held.replace('_', ' ')})"
    return {"outcome": OUTCOME_APPLIED, "route": route, "block_reason": "", "plain": f"The route {route} was applied: {detail}.", "action": action}




def _now() -> str:
    return job_queue.utc_now_z()


def _close_not_applied(conn: sqlite3.Connection, decision: Decision, reason: str) -> None:
    job_queue._insert_event(
        conn,
        decision.job_id,
        APPLIED_EVENT,
        "A person's route could not be applied",
        {
            "decision_event_id": decision.event_id,
            "outcome": OUTCOME_NOT_APPLIED,
            "route": decision.route,
            "block_reason": reason,
            "plain": NOT_APPLIED_PLAIN.get(reason, reason),
        },
    )


def _requeue(conn: sqlite3.Connection, decision: Decision, attempt: int) -> bool:
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = _decisions_from_rows(_event_rows(conn, decision.job_id)).get(decision.job_id)
        if current is None or current[0] is None or current[0].event_id != decision.event_id or current[0].applied:
            conn.commit()
            return False
        cursor = conn.execute(
            """
            UPDATE agent_jobs
            SET status = 'queued', blocker_text = '', error_text = '', locked_by = NULL, locked_utc = NULL,
                finished_utc = NULL, updated_utc = ?
            WHERE job_id = ? AND status IN ('blocked', 'failed') AND job_type = ?
            """,
            (_now(), decision.job_id, JOB_TYPE),
        )
        if not cursor.rowcount:
            conn.commit()
            return False
        job_queue._insert_event(
            conn,
            decision.job_id,
            REDRIVEN_EVENT,
            "Re-queued: a person chose the route; the pipeline applies it",
            {"decision_event_id": decision.event_id, "route": decision.route, "attempt": attempt},
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise


def pending(*, db_path: str | Path | None = None) -> list[tuple[Decision, str, int]]:
    with job_queue.connect(db_path) as conn:
        found = _decisions_from_rows(_event_rows(conn))
        if not found:
            return []
        conn.row_factory = sqlite3.Row
        marks = ",".join("?" for _ in found)
        statuses = {
            str(r["job_id"]): str(r["status"])
            for r in conn.execute(f"SELECT job_id, status FROM agent_jobs WHERE job_type = ? AND job_id IN ({marks})", [JOB_TYPE, *found])
        }
    out = []
    for job_id, (decision, redrives) in found.items():
        if decision is None or decision.applied or job_id not in statuses:
            continue
        out.append((decision, statuses[job_id], redrives))
    return sorted(out, key=lambda item: (item[0].created_utc, item[0].job_id))


def redrive(*, db_path: str | Path | None = None, apply: bool = True) -> dict[str, Any]:
    result: dict[str, Any] = {"requeued": [], "waiting": 0, "closed": [], "no_route": 0, "would_requeue": []}
    for decision, status, redrives in pending(db_path=db_path):
        if not decision.has_route:
            result["no_route"] += 1
            continue
        if not resolve_route(decision.route):
            from . import destinations

            reason = "chosen_other" if destinations.route_for_destination(decision.route) == "Review" else "route_not_recognised"
        elif status in {"queued", "running", "waiting_approval"}:
            result["waiting"] += 1
            continue
        elif status == "done":
            reason = "job_already_finished"
        elif status == "cancelled":
            reason = "job_cancelled"
        elif status == "failed" and redrives >= MAX_REDRIVES_PER_DECISION:
            reason = "job_failed"
        else:
            if not apply:
                result["would_requeue"].append(decision.job_id)
            elif _requeue_one(decision, redrives + 1, db_path):
                result["requeued"].append(decision.job_id)
            continue
        if apply:
            with job_queue.connect(db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                current = _decisions_from_rows(_event_rows(conn, decision.job_id)).get(decision.job_id)
                if current and current[0] and current[0].event_id == decision.event_id and not current[0].applied:
                    _close_not_applied(conn, decision, reason)
                    result["closed"].append({"job_id": decision.job_id, "reason": reason})
                conn.commit()
        else:
            result["closed"].append({"job_id": decision.job_id, "reason": reason})
    return result


def _requeue_one(decision: Decision, attempt: int, db_path: str | Path | None) -> bool:
    with job_queue.connect(db_path) as conn:
        return _requeue(conn, decision, attempt)


_LAST_RUN = [0.0]
MIN_INTERVAL_SECONDS = 30.0


def redrive_safely(*, db_path: str | Path | None = None, throttle: bool = False) -> dict[str, Any]:
    if not enabled():
        return {"disabled": True}
    if throttle:
        now = time.monotonic()
        if now - _LAST_RUN[0] < MIN_INTERVAL_SECONDS:
            return {"skipped": "throttled"}
        _LAST_RUN[0] = now
    from . import ledger

    ledger.sync_human_safely(db_path=db_path)
    try:
        return redrive(db_path=db_path)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}




def counts(*, db_path: str | Path | None = None, now: str = "") -> dict[str, Any]:
    moment = now or _now()
    out: dict[str, Any] = {"unapplied": 0, "unapplied_oldest_minutes": 0, "applied": 0, "applied_blocked": 0, "not_applied": 0, "blocked_reasons": {}, "not_applied_reasons": {}}
    with job_queue.connect(db_path) as conn:
        found = _decisions_from_rows(_event_rows(conn))
        statuses = {str(r[0]): str(r[1]) for r in conn.execute("SELECT job_id, status FROM agent_jobs WHERE job_type = ?", (JOB_TYPE,))}
        blockers = {str(r[0]): str(r[1] or "") for r in conn.execute("SELECT job_id, blocker_text FROM agent_jobs WHERE job_type = ? AND status = 'blocked'", (JOB_TYPE,))}
    import datetime as dt

    def parse(value: str):
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    oldest = 0
    for job_id, (decision, _redrives) in found.items():
        if decision is None or job_id not in statuses or not decision.has_route:
            continue
        if not decision.applied:
            out["unapplied"] += 1
            a, b = parse(decision.created_utc), parse(moment)
            if a and b:
                oldest = max(oldest, int((b - a).total_seconds() // 60))
        elif decision.outcome == OUTCOME_APPLIED:
            out["applied"] += 1
        elif decision.outcome == OUTCOME_APPLIED_BLOCKED:
            out["applied_blocked"] += 1
            reason = blockers.get(job_id, "") or "still held"
            out["blocked_reasons"][reason] = out["blocked_reasons"].get(reason, 0) + 1
        else:
            out["not_applied"] += 1
            out["not_applied_reasons"][decision.plain] = out["not_applied_reasons"].get(decision.plain, 0) + 1
    out["unapplied_oldest_minutes"] = oldest
    return out


def qc_alert(*, db_path: str | Path | None = None, now: str = "") -> dict[str, Any] | None:
    c = counts(db_path=db_path, now=now)
    if not (c["unapplied"] or c["applied_blocked"] or c["not_applied"]):
        return None
    parts = []
    if c["unapplied"]:
        parts.append(f"{c['unapplied']} route(s) chosen by a person are waiting for the classifier to apply them (oldest {c['unapplied_oldest_minutes']} min)")
    if c["applied_blocked"]:
        why = "; ".join(f"{n} x {reason}" for reason, n in sorted(c["blocked_reasons"].items()))
        parts.append(f"{c['applied_blocked']} were applied as far as the pipeline can and are still held ({why})")
    if c["not_applied"]:
        why = "; ".join(f"{n} x {reason}" for reason, n in sorted(c["not_applied_reasons"].items()))
        parts.append(f"{c['not_applied']} could not be applied ({why})")
    amber = bool(c["not_applied"]) or c["unapplied_oldest_minutes"] > PENDING_AMBER_MINUTES
    return {
        "key": COUNTER_KEY,
        "severity": "amber" if amber else "info",
        "title": "Mail classifier: routes chosen by people",
        "summary": ". ".join(parts) + ".",
        "next_action": "Information only while they are waiting. Held ones need the thing named (a matter, a folder); not-applied ones need a look.",
        "metrics": c,
    }
