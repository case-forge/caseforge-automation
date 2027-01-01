#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, Iterable


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db
from monitoring import disk_space, model_path_checks, package_floors, same_name_matters
from mail_blocked_reasons import blocked_reason_label, unsorted_bucket, veto_kind


DEFAULT_OUT = REPO_ROOT / "telemetry" / "ops-supervisor.json"
DEFAULT_HOURS = 72
DEFAULT_STARTUP_DAYS = 7
DEFAULT_TELEMETRY_ROOT = REPO_ROOT / "telemetry"

SEVERITY_ORDER = {"green": 0, "info": 1, "amber": 2, "red": 3}

HEALTH = "health"
HOUSEKEEPING = "housekeeping"
HOUSEKEEPING_KEY_PREFIXES = (
    "allowlist",
    "clamav:",
    "clientdb:matter-live-status-coverage",
    "documents:broken-downloads",
    "graph-index:matter-folder-coverage-gap",
    "graph-index:stale-matter-folders",
    "host:pending-security-updates",
    "host:unattended-upgrades-stale",
    "hearing-calendar:review",
    "intern-qa-feedback",
    "mail-intake:blocked-backlog",
    "mail-intake:classifier-qc",
    "mail-intake:classifier-vetoes",
    "mail-intake:phase-timings",
    "mail-intake:queue-start",
    "model-paths:",
    "mail-intake:prospect-queue-unanswered",
    "model-efficiency",
    "nudges:",
    "openrouter-spend:stale",
    "openrouter-spend:unavailable",
    "repo-maintenance",
    "security-audit:",
    "vergil-guard:block-rate",
)


def alert_category(key: str) -> str:
    key = str(key or "")
    return HOUSEKEEPING if any(key.startswith(prefix) for prefix in HOUSEKEEPING_KEY_PREFIXES) else HEALTH


REPORT_OWNER_JOBS = {
    "crash-loop-guard": "maintenance-supervisor",
    "repo-maintenance": "maintenance-supervisor",
    "startup-monitor": "startup-monitor",
}


_OWNERSHIP_CACHE: dict[str, tuple[bool, str | None]] = {}


def owns_report(report_key: str) -> tuple[bool, str | None]:
    if report_key in _OWNERSHIP_CACHE:
        return _OWNERSHIP_CACHE[report_key]
    job = REPORT_OWNER_JOBS.get(report_key)
    result: tuple[bool, str | None] = (True, None)
    if job:
        try:
            import clientdb_sql

            here = clientdb_sql._this_instance_hostname()
            owner = next(
                (
                    str(row.get("active_hostname") or "")
                    for row in clientdb_sql.list_instance_control()
                    if row.get("job_name") == job
                ),
                "",
            )
            if owner:
                result = (owner.casefold() == here.casefold(), owner)
        except Exception:
            result = (True, None)
    _OWNERSHIP_CACHE[report_key] = result
    return result


def _staleness_alert_severity(report_key: str) -> tuple[str, str]:
    owned, owner = owns_report(report_key)
    if owned:
        return "amber", ""
    return "info", f" This host does not own that job ({owner} does), so its local copy is expected to be stale."
MAIL_REASON_LABELS = {
    "matter_ambiguous": "matter matching is not confident enough to act automatically",
    "email_print_not_allowed": "email-print/archive permission is not enabled for the matched matter",
    "actionable_unenrolled_matter": "actionable correspondence for a matter outside the casework folder allow-list",
    "route_uncertain": "Improve classifier: could not classify (route not decided)",
    "referralpartner_intake_route": "referrer intake needs onboarding or explicit handling",
    "matter_folder_not_found": "the matched matter folder could not be found",
}
MAIL_REASON_ACTIONS = {
    "matter_ambiguous": "Review the matter matcher and aliases, then clear or re-run the affected queue items.",
    "email_print_not_allowed": "Decide whether these matters should remain manual-review only or receive allow_email_print permission.",
    "actionable_unenrolled_matter": "Action the correspondence manually.",
    "route_uncertain": "Review examples and add deterministic routing rules only where the pattern is repeatable.",
    "referralpartner_intake_route": "Route these through new-client intake rather than treating them as filing failures.",
    "matter_folder_not_found": "Refresh the OneDrive index or repair the matter root mapping before retrying.",
}
SILENCED_MAIL_REASONS = {"email_print_not_allowed", "actionable_unenrolled_matter"}
EXPECTED_GATE_REASONS = frozenset({
    "actionable_unenrolled_matter",
    "matter_unmatched",
    "matter_ambiguous",
    "matter_low_confidence",
})
ERROR_CLASS_LABELS = {
    "graph_message_not_found": "Graph returned 404 when the classifier tried to fetch a queued mailbox message",
    "graph_fetch_failed": "Graph fetch failed before the classifier could inspect the message",
    "worker_exception": "the worker raised an uncategorised exception",
}
ERROR_CLASS_ACTIONS = {
    "graph_message_not_found": "Check whether the message was moved/deleted or whether webhook ids are expiring before classification; these jobs may need a stale-message ignore path instead of retry.",
    "graph_fetch_failed": "Check Graph auth/connectivity and worker logs before retrying failed jobs.",
    "worker_exception": "Inspect the failed job error text in the ops DB and add a safer failure class if the pattern repeats.",
}


def utc_now_z() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> dt.datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def iso_before(hours: int, *, now: dt.datetime | None = None) -> str:
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    return (current.astimezone(dt.timezone.utc) - dt.timedelta(hours=max(1, int(hours)))).isoformat().replace("+00:00", "Z")


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _safe_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _safe_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _read_json_file(path: Path) -> tuple[dict[str, Any], str]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, "missing"
    except (OSError, json.JSONDecodeError) as exc:
        return {}, str(exc)
    return _safe_dict(payload), ""


def _age_minutes_from_iso(value: str, *, now: dt.datetime) -> int | None:
    parsed = parse_iso(value)
    if parsed is None:
        return None
    return max(0, int((now.astimezone(dt.timezone.utc) - parsed).total_seconds() // 60))


def _file_age_minutes(path: Path, *, now: dt.datetime) -> int | None:
    try:
        mtime = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone.utc)
    except OSError:
        return None
    return max(0, int((now.astimezone(dt.timezone.utc) - mtime).total_seconds() // 60))


def _telemetry_root_for_run(db_path_arg: str | Path | None, resolved_db: Path, telemetry_root: str | Path | None) -> Path | None:
    if telemetry_root is not None:
        return Path(telemetry_root)
    if db_path_arg is None:
        return DEFAULT_TELEMETRY_ROOT
    try:
        if resolved_db.resolve() == ops_db.resolve_ops_db_path(None).resolve():
            return DEFAULT_TELEMETRY_ROOT
    except (OSError, ops_db.OpsDbNotConfiguredError):
        return None
    return None


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (table_name,)).fetchone()
    return row is not None


def _count_rows(conn: sqlite3.Connection, query: str, params: Iterable[Any] = ()) -> int:
    row = conn.execute(query, tuple(params)).fetchone()
    return _safe_int(row[0] if row else 0)


def _scalar(conn: sqlite3.Connection, query: str, params: Iterable[Any] = ()) -> Any:
    row = conn.execute(query, tuple(params)).fetchone()
    return row[0] if row else None


def _status_counts(conn: sqlite3.Connection, job_type: str, since: str) -> dict[str, int]:
    rows = conn.execute(
        """
        SELECT status, COUNT(*)
        FROM agent_jobs
        WHERE job_type = ?
          AND created_utc >= ?
        GROUP BY status
        """,
        (job_type, since),
    ).fetchall()
    return {str(row[0] or ""): _safe_int(row[1]) for row in rows}


def _latest_job_utc(conn: sqlite3.Connection, job_type: str) -> str:
    return str(
        _scalar(
            conn,
            "SELECT MAX(created_utc) FROM agent_jobs WHERE job_type = ?",
            (job_type,),
        )
        or ""
    )


def _top_manual_review_reasons(conn: sqlite3.Connection, since: str, limit: int = 8) -> list[dict[str, Any]]:
    silenced_placeholders = ",".join("?" for _ in SILENCED_MAIL_REASONS)
    silenced_filter = f"AND reason NOT IN ({silenced_placeholders})" if SILENCED_MAIL_REASONS else ""
    rows = conn.execute(
        f"""
        SELECT COALESCE(NULLIF(json_extract(state_json, '$.recommendation.manual_review_reason'), ''), '(none)') AS reason,
               COUNT(*) AS jobs,
               COUNT(DISTINCT COALESCE(NULLIF(json_extract(state_json, '$.message.message_id_hash'), ''), job_id)) AS distinct_items
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
          AND status = 'blocked'
          {silenced_filter}
        GROUP BY reason
        ORDER BY jobs DESC
        LIMIT ?
        """,
        (since, *sorted(SILENCED_MAIL_REASONS), limit),
    ).fetchall()
    return [
        {
            "reason": str(row[0] or "(none)"),
            "jobs": _safe_int(row[1]),
            "distinct_items": _safe_int(row[2]),
            "meaning": MAIL_REASON_LABELS.get(str(row[0] or ""), blocked_reason_label(row[0]) or "manual review gate"),
        }
        for row in rows
    ]


def _unsorted_bucket_counts(conn: sqlite3.Connection, since: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT COALESCE(NULLIF(json_extract(state_json, '$.routing.applied_route.route'), ''),
                        json_extract(state_json, '$.deterministic.route'), '') AS route,
               COALESCE(json_extract(state_json, '$.recommendation.manual_review_reason'), '') AS reason,
               COUNT(*) AS jobs,
               COUNT(DISTINCT COALESCE(NULLIF(json_extract(state_json, '$.message.message_id_hash'), ''), job_id)) AS distinct_items
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
          AND status = 'blocked'
        GROUP BY route, reason
        """,
        (since,),
    ).fetchall()
    buckets: dict[str, dict[str, int]] = {}
    for route, reason, jobs, distinct in rows:
        bucket = unsorted_bucket(route, reason)
        if not bucket:
            continue
        entry = buckets.setdefault(bucket, {"jobs": 0, "distinct_items": 0})
        entry["jobs"] += _safe_int(jobs)
        entry["distinct_items"] += _safe_int(distinct)
    return [
        {"bucket": bucket, **counts}
        for bucket, counts in sorted(buckets.items(), key=lambda item: (-item[1]["distinct_items"], item[0]))
    ]


PILE_HUMAN_ROUTE_REASONS = frozenset({"route_uncertain", "counsel_relationship_uncertain", "ai_junk_disputed", "ai_confidence_invalid"})
PILE_MATTER_REASONS = frozenset({
    "matter_unmatched", "matter_ambiguous", "matter_low_confidence", "matter_folder_not_found",
    "target_folder_missing", "onedrive_index_unavailable", "load_onedrive_index_failed",
})
PILE_STALE_DAYS = 30


def _blocked_pile_metrics(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> dict[str, Any]:
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    rows = conn.execute(
        """
        SELECT created_utc,
               COALESCE(NULLIF(json_extract(state_json, '$.recommendation.manual_review_reason'), ''), blocker_text, '') AS reason,
               COALESCE(NULLIF(json_extract(state_json, '$.routing.applied_route.route'), ''),
                        json_extract(state_json, '$.deterministic.route'), '') AS route
        FROM agent_jobs
        WHERE job_type = 'mail-intake' AND status = 'blocked'
        """
    ).fetchall()
    counts = {"needs_human_route": 0, "needs_matter": 0, "stale_over_30_days": 0, "other": 0}
    oldest = 0
    oldest_fresh = 0
    silenced = 0
    for created, reason, route in rows:
        try:
            made = dt.datetime.fromisoformat(str(created or "").replace("Z", "+00:00"))
            if made.tzinfo is None:
                made = made.replace(tzinfo=dt.timezone.utc)
            age = max(0, (current - made).days)
        except ValueError:
            age = PILE_STALE_DAYS + 1
        code = str(reason or "").split(";")[0].strip()
        if code in SILENCED_MAIL_REASONS:
            silenced += 1
            continue
        oldest = max(oldest, age)
        if age > PILE_STALE_DAYS:
            counts["stale_over_30_days"] += 1
            continue
        oldest_fresh = max(oldest_fresh, age)
        if str(route or "") == "Review" or code in PILE_HUMAN_ROUTE_REASONS:
            counts["needs_human_route"] += 1
        elif code in PILE_MATTER_REASONS:
            counts["needs_matter"] += 1
        else:
            counts["other"] += 1
    return {
        "total": len(rows) - silenced,
        **counts,
        "silenced_gate_jobs": silenced,
        "oldest_unresolved_age_days": oldest,
        "oldest_non_stale_age_days": oldest_fresh,
    }


def _pile_summary(pile: dict[str, Any]) -> str:
    if not _safe_int(pile.get("total")):
        return ""
    return (
        f"Whole pile: {_safe_int(pile.get('total'))} blocked: {_safe_int(pile.get('needs_human_route'))} need a human route, "
        f"{_safe_int(pile.get('needs_matter'))} need a matter, {_safe_int(pile.get('stale_over_30_days'))} are stale (over 30 days), "
        f"{_safe_int(pile.get('other'))} other; oldest unresolved is {_safe_int(pile.get('oldest_unresolved_age_days'))} days old."
    )


def _unsorted_summary(buckets: list[dict[str, Any]], limit: int = 6) -> str:
    if not buckets:
        return ""
    bits = [f"{item['bucket'].replace('Unsorted - ', '')} {item['distinct_items']}" for item in buckets[:limit]]
    return "Unsorted: " + ", ".join(bits) + "."


def _route_source_counts(conn: sqlite3.Connection, since: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT COALESCE(NULLIF(json_extract(state_json, '$.routing.route_source'), ''), '(none)') AS source,
               COUNT(*) AS jobs
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
        GROUP BY source
        ORDER BY jobs DESC
        LIMIT ?
        """,
        (since, limit),
    ).fetchall()
    return [{"route_source": str(row[0] or ""), "jobs": _safe_int(row[1])} for row in rows]


def _route_counts(conn: sqlite3.Connection, since: str, limit: int = 10) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT COALESCE(NULLIF(json_extract(state_json, '$.taxonomy.source_route'), ''), '(unknown)') AS route,
               status,
               COUNT(*) AS jobs
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
        GROUP BY route, status
        ORDER BY jobs DESC
        LIMIT ?
        """,
        (since, limit),
    ).fetchall()
    return [{"route": str(row[0] or ""), "status": str(row[1] or ""), "jobs": _safe_int(row[2])} for row in rows]


def _classify_error_text(value: str) -> str:
    text = str(value or "").lower()
    if "http 404" in text and "/messages/" in text:
        return "graph_message_not_found"
    if "http " in text and "graph.microsoft.com" in text:
        return "graph_fetch_failed"
    return "worker_exception"


def _failed_error_classes(conn: sqlite3.Connection, since: str, limit: int = 6) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT COALESCE(error_text, '')
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
          AND status = 'failed'
        """,
        (since,),
    ).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        key = _classify_error_text(str(row[0] or ""))
        counts[key] = counts.get(key, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [
        {
            "class": key,
            "jobs": count,
            "meaning": ERROR_CLASS_LABELS.get(key, "uncategorised failure"),
        }
        for key, count in ordered[:limit]
    ]


def _reconcile_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    try:
        row = conn.execute(
            "SELECT payload_json, observed_utc FROM latest_state "
            "WHERE state_kind = ? ORDER BY observed_utc DESC LIMIT 1",
            ("mail_intake_reconcile",),
        ).fetchone()
    except sqlite3.Error:
        return {}
    if not row:
        return {}
    try:
        payload = json.loads(row[0] or "{}")
    except (TypeError, ValueError):
        payload = {}
    return {"payload": payload, "observed_utc": row[1] or ""}


def _prospect_queue_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    try:
        row = conn.execute(
            "SELECT payload_json, observed_utc FROM latest_state "
            "WHERE state_kind = ? ORDER BY observed_utc DESC LIMIT 1",
            ("prospect_queue",),
        ).fetchone()
    except sqlite3.Error:
        return {}
    if not row:
        return {}
    try:
        payload = json.loads(row[0] or "{}")
    except (TypeError, ValueError):
        payload = {}
    return {"payload": payload, "observed_utc": row[1] or ""}


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value) if isinstance(value, str) and value else []
    except ValueError:
        return []
    return parsed if isinstance(parsed, list) else []


def _classifier_health_metrics(
    conn: sqlite3.Connection, since: str, *, now: dt.datetime | None = None
) -> dict[str, Any]:
    window_hours = max(1, _env_threshold("CASEFORGE_MAIL_INTAKE_AI_FAIL_WINDOW_HOURS", 6))
    window_since = iso_before(window_hours, now=now)
    rows = conn.execute(
        """
        SELECT created_utc,
               json_extract(state_json, '$.ai.model_unavailable'),
               json_extract(state_json, '$.ai.reason'),
               json_extract(state_json, '$.ai.route_unrecognised'),
               json_extract(state_json, '$.ai.timeouts'),
               json_extract(state_json, '$.ai.route'),
               json_extract(state_json, '$.ai.confidence'),
               json_extract(state_json, '$.deterministic.route'),
               json_extract(state_json, '$.deterministic.reasons')
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
          AND json_extract(state_json, '$.ai') IS NOT NULL
        """,
        (since,),
    ).fetchall()
    daily: dict[str, dict[str, Any]] = {}
    recent_jobs = recent_failed = 0
    for created, unavailable, reason, unrecognised, timeouts, ai_route, confidence, applied, reasons in rows:
        day = daily.setdefault(
            str(created or "")[:10] or "(unknown)",
            {"ai_jobs": 0, "model_failed": 0, "route_unrecognised": 0, "timeouts": 0, "vetoes": {}, "disagreements": 0},
        )
        failed = bool(unavailable) or reason == "ai_failed"
        day["ai_jobs"] += 1
        day["model_failed"] += int(failed)
        day["route_unrecognised"] += int(bool(unrecognised))
        day["timeouts"] += _safe_int(timeouts)
        veto = veto_kind(_json_list(reasons))
        if veto:
            day["vetoes"][veto] = day["vetoes"].get(veto, 0) + 1
        if not failed and ai_route not in (None, "", "Review") and _safe_float(confidence) >= 0.75 and ai_route != applied:
            day["disagreements"] += 1
        if str(created or "") >= window_since:
            recent_jobs += 1
            recent_failed += int(failed)
    return {
        "daily": dict(sorted(daily.items())),
        "window_hours": window_hours,
        "window_ai_jobs": recent_jobs,
        "window_model_failed": recent_failed,
    }


PHASE_TIMING_HOURS = 24


def _phase_timing_metrics(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> dict[str, Any]:
    since = iso_before(PHASE_TIMING_HOURS, now=now)
    try:
        rows = conn.execute(
            "SELECT e.payload_json FROM agent_job_events e JOIN agent_jobs j ON j.job_id = e.job_id "
            "WHERE e.event_type IN ('done', 'blocked') AND e.created_utc >= ? AND j.job_type = 'mail-intake' "
            "AND json_extract(e.payload_json, '$.phase_ms') IS NOT NULL",
            (since,),
        ).fetchall()
        deduped = _count_rows(
            conn,
            "SELECT COUNT(*) FROM agent_job_events e JOIN agent_jobs j ON j.job_id = e.job_id "
            "WHERE e.event_type = 'deduped_internet_message_id' AND e.created_utc >= ? AND j.job_type = 'mail-intake'",
            (since,),
        )
    except sqlite3.Error:
        return {"jobs": 0, "phases": {}, "deduped_internet_message_id": 0}
    samples: dict[str, list[int]] = {}
    jobs = 0
    for row in rows:
        try:
            phase_ms = json.loads(row[0]).get("phase_ms")
        except (TypeError, ValueError, AttributeError):
            continue
        if not isinstance(phase_ms, dict):
            continue
        jobs += 1
        for name, value in phase_ms.items():
            samples.setdefault(str(name), []).append(_safe_int(value))
    import importlib.util

    spec = importlib.util.spec_from_file_location("_mail_intake_phases", TOOLS_DIR / "mail_intake" / "phases.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("_mail_intake_phases", module)
    spec.loader.exec_module(module)
    PHASES, percentiles = module.PHASES, module.percentiles

    phases = {}
    for name in PHASES:
        if name in samples:
            p50, p95 = percentiles(samples[name])
            phases[name] = {"n": len(samples[name]), "p50_ms": p50, "p95_ms": p95}
    return {"jobs": jobs, "hours": PHASE_TIMING_HOURS, "phases": phases, "deduped_internet_message_id": deduped}


def _phase_timing_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not _safe_int(metrics.get("jobs")):
        return []
    bits = [
        f"{name} {_safe_int(v.get('p50_ms'))}/{_safe_int(v.get('p95_ms'))}"
        for name, v in _safe_dict(metrics.get("phases")).items()
    ]
    return [
        _make_alert(
            key="mail-intake:phase-timings",
            severity="info",
            title="Mail intake phase timings",
            summary=(
                f"Last {_safe_int(metrics.get('hours'))} hours over {_safe_int(metrics.get('jobs'))} jobs, "
                f"milliseconds p50/p95: {', '.join(bits)}. "
                f"{_safe_int(metrics.get('deduped_internet_message_id'))} duplicate message(s) skipped by internet id."
            ),
            next_action="None; for reading only.",
            metrics=metrics,
        )
    ]


def _model_path_alerts(
    attempts: dict[str, Any], queue: dict[str, Any], token_env: dict[str, Any]
) -> list[dict[str, Any]]:
    checks = model_path_checks
    alerts: list[dict[str, Any]] = []
    claude = _safe_dict(attempts.get("claude_attempts"))
    if _safe_int(claude.get("count")):
        alerts.append(
            _make_alert(
                key="model-paths:claude-backend",
                severity="amber",
                title="A model call used the claude backend",
                summary=(
                    f"{_safe_int(claude.get('count'))} model attempt(s) in the last {checks.WINDOW_HOURS} hours "
                    f"named the claude backend, by role: {_safe_dict(claude.get('by_role'))}. There is no such backend."
                ),
                next_action="Find the unit or script still setting CASEFORGE_MODEL_BACKEND, a role or tier override, or a fallback to claude.",
                metrics=claude,
            )
        )
    auth = _safe_dict(attempts.get("auth_errors"))
    if _safe_int(auth.get("count")):
        alerts.append(
            _make_alert(
                key="model-paths:auth-errors",
                severity="amber",
                title="Model calls failed with a login or authentication error",
                summary=(
                    f"{_safe_int(auth.get('count'))} attempt(s) in the last {checks.WINDOW_HOURS} hours, by role "
                    f"{_safe_dict(auth.get('by_role'))} and backend {_safe_dict(auth.get('by_backend'))}."
                ),
                next_action="Check that the backend's key is present and accepted (the key itself is not shown here).",
                metrics=auth,
            )
        )
    refusals = _safe_dict(attempts.get("openrouter_refusals"))
    if _safe_int(refusals.get("last_hour")) > checks.REFUSAL_PER_HOUR:
        alerts.append(
            _make_alert(
                key="model-paths:openrouter-refusals",
                severity="amber",
                title="OpenRouter is refusing calls",
                summary=(
                    f"{_safe_int(refusals.get('last_hour'))} HTTP 402/403 answers in the last hour "
                    f"(by code {_safe_dict(refusals.get('by_code'))}): out of credit, or the key is refused."
                ),
                next_action="Check the OpenRouter credit and key status.",
                metrics=refusals,
            )
        )
    via = _safe_dict(attempts.get("anthropic_direct"))
    if _safe_int(via.get("count")):
        alerts.append(
            _make_alert(
                key="model-paths:anthropic-direct",
                severity="amber",
                title="A model call went to Anthropic's own API",
                summary=(
                    f"{_safe_int(via.get('count'))} attempt(s) in the last {checks.WINDOW_HOURS} hours, by role "
                    f"{_safe_dict(via.get('by_role'))}. Unattended work on this box runs on OpenRouter under zero "
                    "retention; Anthropic's own API is for testing on a development box."
                ),
                next_action="Unset CASEFORGE_ANTHROPIC_DIRECT on this box; the same roles then run on OpenRouter.",
                metrics=via,
            )
        )
    if _safe_int(queue.get("jobs")) >= checks.QUEUE_MIN_JOBS and float(queue.get("p95_seconds") or 0.0) > checks.QUEUE_START_P95_SECONDS:
        alerts.append(
            _make_alert(
                key="mail-intake:queue-start-p95",
                severity="amber",
                title="Mail waits too long before the classifier starts it",
                summary=(
                    f"Over the last hour {_safe_int(queue.get('jobs'))} mail job(s) waited p95 "
                    f"{queue.get('p95_seconds')} s (p50 {queue.get('p50_seconds')} s) before a worker started them."
                ),
                next_action="Check the classifier unit is running and not stuck on a slow model call.",
                metrics=queue,
            )
        )
    holding = list(token_env.get("holding") or [])
    if holding:
        alerts.append(
            _make_alert(
                key="claude-token-env:present",
                severity="amber",
                title="A production unit holds the Claude Code token",
                summary=(
                    f"CLAUDE_CODE_OAUTH_TOKEN is in the environment of {len(holding)} production unit(s): "
                    f"{', '.join(holding)}. Production uses no Claude Code CLI."
                ),
                next_action="Remove CASEFORGE_LOAD_CLAUDE_CODE_OAUTH_TOKEN from the unit and restart it.",
                metrics={"holding": holding, "checked_units": _safe_int(token_env.get("checked_units"))},
            )
        )
    return alerts


def _mail_intake_metrics(conn: sqlite3.Connection, since: str, *, now: dt.datetime | None = None) -> dict[str, Any]:
    status_counts = _status_counts(conn, "mail-intake", since)
    total = sum(status_counts.values())
    blocked = _safe_int(status_counts.get("blocked"))
    done = _safe_int(status_counts.get("done"))
    failed = _safe_int(status_counts.get("failed"))
    distinct_total = _count_rows(
        conn,
        """
        SELECT COUNT(DISTINCT COALESCE(NULLIF(json_extract(state_json, '$.message.message_id_hash'), ''), job_id))
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
        """,
        (since,),
    )
    distinct_blocked = _count_rows(
        conn,
        f"""
        SELECT COUNT(DISTINCT COALESCE(NULLIF(json_extract(state_json, '$.message.message_id_hash'), ''), job_id))
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
          AND status = 'blocked'
          AND COALESCE(NULLIF(json_extract(state_json, '$.recommendation.manual_review_reason'), ''), '(none)')
              NOT IN ({",".join("?" for _ in SILENCED_MAIL_REASONS)})
        """,
        (since, *sorted(SILENCED_MAIL_REASONS)),
    )
    actionable_blocked = _count_rows(
        conn,
        f"""
        SELECT COUNT(*)
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
          AND status = 'blocked'
          AND COALESCE(NULLIF(json_extract(state_json, '$.recommendation.manual_review_reason'), ''), '(none)')
              NOT IN ({",".join("?" for _ in SILENCED_MAIL_REASONS)})
        """,
        (since, *sorted(SILENCED_MAIL_REASONS)),
    )
    silenced_blocked = _count_rows(
        conn,
        f"""
        SELECT COUNT(DISTINCT COALESCE(NULLIF(json_extract(state_json, '$.message.message_id_hash'), ''), job_id))
        FROM agent_jobs
        WHERE job_type = 'mail-intake'
          AND created_utc >= ?
          AND status = 'blocked'
          AND COALESCE(NULLIF(json_extract(state_json, '$.recommendation.manual_review_reason'), ''), '(none)')
              IN ({",".join("?" for _ in SILENCED_MAIL_REASONS)})
        """,
        (since, *sorted(SILENCED_MAIL_REASONS)),
    )
    duplicate_groups = _count_rows(
        conn,
        """
        SELECT COUNT(*)
        FROM (
            SELECT json_extract(state_json, '$.message.message_id_hash') AS message_hash,
                   COUNT(*) AS job_count
            FROM agent_jobs
            WHERE job_type = 'mail-intake'
              AND created_utc >= ?
              AND status = 'blocked'
              AND message_hash IS NOT NULL
              AND message_hash <> ''
            GROUP BY message_hash
            HAVING COUNT(*) > 1
        )
        """,
        (since,),
    )
    jobs_in_duplicate_groups = _safe_int(
        _scalar(
            conn,
            """
            SELECT COALESCE(SUM(job_count), 0)
            FROM (
                SELECT json_extract(state_json, '$.message.message_id_hash') AS message_hash,
                       COUNT(*) AS job_count
                FROM agent_jobs
                WHERE job_type = 'mail-intake'
                  AND created_utc >= ?
                  AND status = 'blocked'
                  AND message_hash IS NOT NULL
                  AND message_hash <> ''
                GROUP BY message_hash
                HAVING COUNT(*) > 1
            )
            """,
            (since,),
        )
    )
    return {
        "total_jobs": total,
        "status_counts": status_counts,
        "blocked_jobs": blocked,
        "actionable_blocked_jobs": actionable_blocked,
        "done_jobs": done,
        "failed_jobs": failed,
        "distinct_items": distinct_total,
        "distinct_blocked_items": distinct_blocked,
        "silenced_blocked_items": silenced_blocked,
        "silenced_manual_review_reasons": sorted(SILENCED_MAIL_REASONS),
        "duplicate_blocked_groups": duplicate_groups,
        "blocked_jobs_in_duplicate_groups": jobs_in_duplicate_groups,
        "blocked_ratio": (actionable_blocked / total) if total else 0.0,
        "latest_created_utc": _latest_job_utc(conn, "mail-intake"),
        "top_manual_review_reasons": _top_manual_review_reasons(conn, since),
        "failed_error_classes": _failed_error_classes(conn, since),
        "route_counts": _route_counts(conn, since),
        "unsorted_buckets": _unsorted_bucket_counts(conn, since),
        "blocked_pile": _blocked_pile_metrics(conn, now=now),
        "route_source_counts": _route_source_counts(conn, since),
        "classifier_health": _classifier_health_metrics(conn, since, now=now),
        "phase_timings": _phase_timing_metrics(conn, now=now),
        "reconcile_created_jobs": _count_rows(
            conn,
            """
            SELECT COUNT(*)
            FROM agent_jobs
            WHERE job_type = 'mail-intake'
              AND created_utc >= ?
              AND created_user = 'mail-intake-reconcile'
            """,
            (since,),
        ),
        "reconcile": _reconcile_snapshot(conn),
        "prospect_queue": _prospect_queue_snapshot(conn),
    }


def _startup_metrics(conn: sqlite3.Connection, startup_since: str, telemetry_jsonl: Path | None = None) -> dict[str, Any]:
    sqlite_count = 0
    latest = ""
    if _table_exists(conn, "runtime_activation_events"):
        sqlite_count = _count_rows(
            conn,
            """
            SELECT COUNT(*)
            FROM runtime_activation_events
            WHERE event_name IN ('startup-check', 'startup_run')
              AND timestamp >= ?
            """,
            (startup_since,),
        )
        latest = str(
            _scalar(
                conn,
                """
                SELECT MAX(timestamp)
                FROM runtime_activation_events
                WHERE event_name IN ('startup-check', 'startup_run')
                """,
            )
            or ""
        )

    scorecard_count = 0
    scorecard_latest = ""
    if _table_exists(conn, "startup_scorecards"):
        scorecard_count = _count_rows(
            conn,
            """
            SELECT COUNT(*)
            FROM startup_scorecards
            WHERE generated_at >= ?
            """,
            (startup_since,),
        )
        scorecard_latest = str(_scalar(conn, "SELECT MAX(generated_at) FROM startup_scorecards") or "")

    jsonl_count = 0
    jsonl_latest = ""
    path = telemetry_jsonl or (REPO_ROOT / "telemetry" / "runtime-activation-events.jsonl")
    if path.exists():
        try:
            for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not raw.strip():
                    continue
                try:
                    row = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if str(row.get("event_name") or row.get("event") or "") not in {"startup-check", "startup_run"}:
                    continue
                ts = str(row.get("timestamp") or row.get("timestamp_utc") or row.get("run_utc") or "")
                if ts >= startup_since:
                    jsonl_count += 1
                if ts > jsonl_latest:
                    jsonl_latest = ts
        except OSError:
            pass

    return {
        "startup_check_count": sqlite_count + scorecard_count + jsonl_count,
        "latest_startup_check_utc": max(latest, scorecard_latest, jsonl_latest),
        "sqlite_count": sqlite_count,
        "scorecard_count": scorecard_count,
        "jsonl_count": jsonl_count,
    }




def magnitude_band(value: int) -> str:
    number = _safe_int(value)
    for threshold in (1000, 500, 100, 50, 10, 1):
        if number >= threshold:
            return f"{threshold}+"
    return "0"


BACKLOG_AMBER_AT = int(os.environ.get("CASEFORGE_OPS_BACKLOG_AMBER_AT", "25"))


def backlog_severity(count: int, *, amber_at: int = BACKLOG_AMBER_AT) -> str:
    if count <= 0:
        return "green"
    return "amber" if count >= amber_at else "info"


def _make_alert(
    *,
    key: str,
    severity: str,
    title: str,
    summary: str,
    next_action: str,
    metrics: dict[str, Any] | None = None,
    kind: str = "state",
    category: str | None = None,
) -> dict[str, Any]:
    category = category or alert_category(key)
    if (kind == "backlog" or category == HOUSEKEEPING) and SEVERITY_ORDER.get(severity, 0) > SEVERITY_ORDER["amber"]:
        severity = "amber"
    return {
        "key": key,
        "kind": kind,
        "category": category,
        "severity": severity,
        "title": title,
        "summary": summary,
        "next_action": next_action,
        "metrics": metrics or {},
    }


def _env_threshold(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _env_threshold_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _telemetry_store_alerts(
    *, now: dt.datetime, db_path: str | Path | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    try:
        db_path = Path(ops_db.resolve_ops_db_path(db_path))
    except Exception:
        return [], {"available": False}
    db_bytes = db_path.stat().st_size if db_path.exists() else 0
    wal_path = Path(str(db_path) + "-wal")
    wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
    metrics: dict[str, Any] = {
        "available": True,
        "ops_db_bytes": db_bytes,
        "wal_bytes": wal_bytes,
    }

    db_amber = _env_threshold("CASEFORGE_TELEMETRY_DB_AMBER_BYTES", 2_000_000_000)
    db_red = _env_threshold("CASEFORGE_TELEMETRY_DB_RED_BYTES", 3_000_000_000)
    wal_amber = _env_threshold("CASEFORGE_TELEMETRY_WAL_AMBER_BYTES", 256_000_000)

    if db_bytes >= db_amber:
        alerts.append(
            _make_alert(
                key="telemetry:ops-db-size",
                severity="red" if db_bytes >= db_red else "amber",
                title="The operations database is oversized",
                summary=(
                    f"{db_path.name} is {db_bytes / 1_000_000_000:.2f} GB "
                    f"(amber {db_amber / 1_000_000_000:.1f} GB, red {db_red / 1_000_000_000:.1f} GB)."
                ),
                next_action=(
                    "Run python3 tools/telemetry_sqlite.py backfill-hourly --apply, then "
                    "maintenance; if still oversized plan a VACUUM INTO swap with the "
                    "worker services stopped."
                ),
                metrics={"ops_db_bytes": db_bytes},
            )
        )
    try:
        disk = disk_space.usage(db_path.parent)
        free_bytes = disk.available
        used_pct = disk.used_pct
        metrics["disk_free_bytes"] = free_bytes
        metrics["disk_used_pct"] = round(used_pct, 1)

        pct_amber = _env_threshold("CASEFORGE_DISK_AMBER_PCT", 85)
        pct_red = _env_threshold("CASEFORGE_DISK_RED_PCT", 92)
        free_amber = _env_threshold("CASEFORGE_DISK_AMBER_FREE_BYTES", 5_000_000_000)
        free_red = _env_threshold("CASEFORGE_DISK_RED_FREE_BYTES", 2_000_000_000)

        if used_pct >= pct_red or free_bytes <= free_red:
            severity = "red"
        elif used_pct >= pct_amber or free_bytes <= free_amber:
            severity = "amber"
        else:
            severity = ""
        if severity:
            alerts.append(
                _make_alert(
                    key="host:disk-space",
                    severity=severity,
                    title="Host filesystem is running out of space",
                    summary=(
                        f"{used_pct:.0f}% used, {free_bytes / 1_000_000_000:.1f} GB free "
                        f"(amber {pct_amber}% or {free_amber / 1_000_000_000:.0f} GB free, "
                        f"red {pct_red}% or {free_red / 1_000_000_000:.0f} GB free)."
                    ),
                    next_action=(
                        "Check the largest consumers: du -sh ops telemetry artifacts, "
                        "docker system df, and ~/.cache. state_snapshots retention is "
                        "report-only until opted in (see prune-state-snapshots)."
                    ),
                    metrics={
                        "disk_free_bytes": free_bytes,
                        "disk_used_pct": round(used_pct, 1),
                    },
                )
            )
    except OSError:
        metrics["disk_free_bytes"] = None

    if wal_bytes >= wal_amber:
        alerts.append(
            _make_alert(
                key="telemetry:wal-size",
                severity="amber",
                title="The operations database is not being tidied up",
                summary=f"-wal file is {wal_bytes / 1_000_000:.0f} MB (amber {wal_amber / 1_000_000:.0f} MB).",
                next_action=(
                    "Run python3 tools/telemetry_sqlite.py maintenance (wal_checkpoint TRUNCATE) "
                    "and check for long-lived readers holding the WAL open."
                ),
                metrics={"wal_bytes": wal_bytes},
            )
        )

    return alerts, metrics


def _host_resource_metrics() -> dict[str, Any]:
    metrics: dict[str, Any] = {"available": True}
    try:
        load1, load5, load15 = os.getloadavg()
        cpu_count = os.cpu_count() or 1
        metrics["load15"] = round(load15, 2)
        metrics["cpu_count"] = cpu_count
        metrics["load15_per_core"] = round(load15 / cpu_count, 2)
    except OSError:
        metrics["available"] = False

    try:
        mem_total_kb = mem_available_kb = None
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    mem_total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    mem_available_kb = int(line.split()[1])
        if mem_total_kb and mem_available_kb is not None:
            used_pct = 100.0 * (1 - mem_available_kb / mem_total_kb)
            metrics["ram_used_pct"] = round(used_pct, 1)
            metrics["ram_total_mb"] = mem_total_kb // 1024
    except OSError:
        pass
    return metrics


def _host_resource_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    alerts: list[dict[str, Any]] = []

    load_per_core = metrics.get("load15_per_core")
    if isinstance(load_per_core, (int, float)):
        cpu_amber = _env_threshold_float("CASEFORGE_CPU_LOAD_PER_CORE_AMBER", 0.85)
        cpu_red = _env_threshold_float("CASEFORGE_CPU_LOAD_PER_CORE_RED", 1.5)
        if load_per_core >= cpu_amber:
            alerts.append(
                _make_alert(
                    key="host:cpu-load",
                    severity="red" if load_per_core >= cpu_red else "amber",
                    title="Host CPU load is sustained-high",
                    summary=(
                        f"15-minute load average is {metrics.get('load15')} across "
                        f"{metrics.get('cpu_count')} core(s) ({load_per_core}/core; "
                        f"amber {cpu_amber}, red {cpu_red})."
                    ),
                    next_action="Check `top`/`htop` for the busiest process; a sustained figure "
                    "(not a single poll) means this has held for the confirm_pending window.",
                    metrics={"load15_per_core": load_per_core},
                )
            )

    ram_pct = metrics.get("ram_used_pct")
    if isinstance(ram_pct, (int, float)):
        ram_amber = _env_threshold_float("CASEFORGE_RAM_USED_PCT_AMBER", 85.0)
        ram_red = _env_threshold_float("CASEFORGE_RAM_USED_PCT_RED", 95.0)
        if ram_pct >= ram_amber:
            alerts.append(
                _make_alert(
                    key="host:ram-usage",
                    severity="red" if ram_pct >= ram_red else "amber",
                    title="Host RAM usage is high",
                    summary=(
                        f"{ram_pct}% of {metrics.get('ram_total_mb')} MB in use "
                        f"(amber {ram_amber}%, red {ram_red}%)."
                    ),
                    next_action="Check for a runaway process (`ps aux --sort=-%mem | head`); "
                    "a small box (see ram_total_mb) crosses this threshold at a much lower "
                    "absolute usage than a large one.",
                    metrics={"ram_used_pct": ram_pct},
                )
            )
    return alerts


def _security_posture_metrics(*, now: dt.datetime) -> dict[str, Any]:
    import subprocess

    metrics: dict[str, Any] = {"available": True}

    try:
        result = subprocess.run(
            ["journalctl", "-u", "ssh", "--since", "24 hours ago", "--no-pager"],
            capture_output=True, text=True, timeout=30,
        )
        failed = sum(
            1 for line in result.stdout.splitlines()
            if "Failed password" in line or "Invalid user" in line
        )
        metrics["failed_logins_24h"] = failed
    except (OSError, subprocess.SubprocessError):
        metrics["failed_logins_24h"] = None

    try:
        result = subprocess.run(
            ["apt", "list", "--upgradable"], capture_output=True, text=True, timeout=30,
        )
        pending_security = sum(1 for line in result.stdout.splitlines() if "-security" in line)
        metrics["pending_security_updates"] = pending_security
    except (OSError, subprocess.SubprocessError):
        metrics["pending_security_updates"] = None

    uu_log = Path("/var/log/unattended-upgrades/unattended-upgrades.log")
    try:
        age_hours = (now.timestamp() - uu_log.stat().st_mtime) / 3600.0
        metrics["unattended_upgrades_log_age_hours"] = round(age_hours, 1)
    except OSError:
        metrics["unattended_upgrades_log_age_hours"] = None

    return metrics


def _security_posture_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    alerts: list[dict[str, Any]] = []

    failed = metrics.get("failed_logins_24h")
    if isinstance(failed, int):
        failed_amber = _env_threshold("CASEFORGE_FAILED_LOGIN_AMBER", 3000)
        failed_red = _env_threshold("CASEFORGE_FAILED_LOGIN_RED", 10000)
        if failed >= failed_amber:
            alerts.append(
                _make_alert(
                    key="host:failed-logins",
                    severity="red" if failed >= failed_red else "amber",
                    title="Failed SSH login attempts well above normal background noise",
                    summary=(
                        f"{failed} failed SSH attempt(s) in the last 24h "
                        f"(amber {failed_amber}, red {failed_red} -- both set high on purpose, "
                        "see this check's own docstring on background bot noise)."
                    ),
                    next_action="Check `journalctl -u ssh --since '24 hours ago'` for the source "
                    "IPs and whether any attempt succeeded -- key-only auth should make every one "
                    "of these a rejection, not just a failed password.",
                    metrics={"failed_logins_24h": failed},
                )
            )

    pending = metrics.get("pending_security_updates")
    uu_age = metrics.get("unattended_upgrades_log_age_hours")
    if isinstance(pending, int):
        pending_amber = _env_threshold("CASEFORGE_PENDING_SECURITY_UPDATES_AMBER", 5)
        if pending >= pending_amber:
            alerts.append(
                _make_alert(
                    key="host:pending-security-updates",
                    severity="amber",
                    title="OS security updates are pending",
                    summary=f"{pending} package(s) upgradable from a -security pocket "
                    f"(threshold {pending_amber}).",
                    next_action="Run `unattended-upgrade --dry-run` to see what's pending, or "
                    "`apt list --upgradable` for the package list.",
                    metrics={"pending_security_updates": pending},
                )
            )
    if isinstance(uu_age, (int, float)):
        stale_hours = _env_threshold("CASEFORGE_UNATTENDED_UPGRADES_STALE_HOURS", 48)
        if uu_age >= stale_hours:
            alerts.append(
                _make_alert(
                    key="host:unattended-upgrades-stale",
                    severity="amber",
                    title="Automatic security updates have not run recently",
                    summary=f"Last run {uu_age:.1f}h ago (threshold {stale_hours}h) -- "
                    "installed does not mean running.",
                    next_action="Check `systemctl status unattended-upgrades.service` and "
                    "`/var/log/unattended-upgrades/unattended-upgrades.log` directly.",
                    metrics={"unattended_upgrades_log_age_hours": uu_age},
                )
            )
    return alerts


def _classifier_health_alerts(health: dict[str, Any]) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    if not health:
        return alerts
    jobs = _safe_int(health.get("window_ai_jobs"))
    failed = _safe_int(health.get("window_model_failed"))
    window = _safe_int(health.get("window_hours")) or 6
    if jobs >= _env_threshold("CASEFORGE_MAIL_INTAKE_AI_FAIL_MIN_JOBS", 20):
        ratio = failed / jobs
        if ratio > _env_threshold_float("CASEFORGE_MAIL_INTAKE_AI_FAIL_PCT", 5.0) / 100:
            severity = "red" if ratio >= _env_threshold_float("CASEFORGE_MAIL_INTAKE_AI_FAIL_RED_PCT", 50.0) / 100 else "amber"
            alerts.append(
                _make_alert(
                    key=f"mail-intake:classifier-model-failures:{severity}",
                    severity=severity,
                    title="The mail classifier model is failing",
                    summary=(
                        f"{failed} of {jobs} model-assisted mail-intake job(s) in the last {window}h "
                        f"({ratio * 100:.0f}%) got no answer from the classifier model after retries; "
                        "the rules route applied, so mail was not held."
                    ),
                    next_action=(
                        "Check the model backend and its provider status, then the classifier worker log "
                        "for timeouts or auth errors."
                    ),
                    metrics={"model_failed": failed, "ai_jobs": jobs, "failed_pct": round(ratio * 100, 1),
                             "window_hours": window},
                )
            )
    daily = health.get("daily") or {}
    if daily:
        today = sorted(daily)[-1]
        day = daily[today]
        vetoes = day.get("vetoes") or {}
        veto_total = sum(_safe_int(v) for v in vetoes.values())
        extras = (_safe_int(day.get("model_failed")), _safe_int(day.get("route_unrecognised")),
                  _safe_int(day.get("timeouts")), veto_total, _safe_int(day.get("disagreements")))
        if any(extras):
            bits = ", ".join(f"{name.replace('ai_', '').replace('_', ' ')}: {count}" for name, count in sorted(vetoes.items()))
            alerts.append(
                _make_alert(
                    key="mail-intake:classifier-vetoes",
                    severity="info",
                    title="Mail classifier: model failures, vetoes and disagreements today",
                    summary=(
                        f"{today}: {day.get('ai_jobs', 0)} model-assisted job(s); {extras[0]} model failure(s), "
                        f"{extras[1]} unrecognised route(s), {extras[2]} timeout(s); the rules overruled a confident "
                        f"model answer {veto_total} time(s)" + (f" ({bits})" if bits else "")
                        + f"; {extras[4]} confident model route(s) not applied."
                    ),
                    next_action="Information only. Counts per day are in the alert metrics.",
                    metrics={"daily": daily},
                )
            )
    return alerts


def _court_finder_alerts(telemetry_base: Path | None, *, now: dt.datetime) -> list[dict[str, Any]]:
    if telemetry_base is None:
        return []
    state, _err = _read_json_file(Path(telemetry_base) / "court-finder" / "health.json")
    failed, answered = parse_iso(str(state.get("last_fail_utc") or "")), parse_iso(str(state.get("last_ok_utc") or ""))
    if failed is None or (answered is not None and answered >= failed) or now - failed > dt.timedelta(days=7):
        return []
    since = f"since {answered:%d %b %H:%M} UTC" if answered else "on this box at all"
    return [_make_alert(
        key="court_finder_down",
        severity="amber",
        title="GOV.UK court finder is not answering",
        summary=f"The last call failed ({state.get('last_fail') or 'error'}) at {failed:%d %b %H:%M} UTC; no answer {since}. Court suggestions and distances fall back to the court on record.",
        next_action="Open find-court-tribunal.service.gov.uk: if it is down, wait; if its address changed, update tools/documents/court_finder.py.",
        metrics={"last_fail_utc": state.get("last_fail_utc"), "last_ok_utc": state.get("last_ok_utc")},
    )]


def _mail_qc_alerts(now: dt.datetime) -> list[dict[str, Any]]:
    try:
        from vergil import mail_qc

        if not mail_qc.data_dir().exists():
            return []
        from monitoring import classifier_qc_report

        return [_make_alert(**{**a, "kind": "state"}) for a in classifier_qc_report.alerts(now=now, generate=True)]
    except Exception:
        return []


def _mail_alerts(metrics: dict[str, Any], *, hours: int) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    alerts.extend(_classifier_health_alerts(_safe_dict(metrics.get("classifier_health"))))
    alerts.extend(_phase_timing_alerts(_safe_dict(metrics.get("phase_timings"))))

    reconcile = metrics.get("reconcile") or {}
    if reconcile:
        payload = reconcile.get("payload") or {}
        streak = _safe_int(payload.get("consecutive_queued_runs"))
        if streak >= 2:
            alerts.append(
                _make_alert(
                    key="mail-intake:reconcile-carrying-traffic",
                    severity="amber" if streak < 4 else "red",
                    title="Reconcile has queued mail on consecutive runs — webhook path suspect",
                    summary=(
                        f"The catch-up scan queued messages on {streak} consecutive "
                        f"runs (last run queued {_safe_int(payload.get('queued'))}). "
                        "The webhook path should make reconcile find nothing; a "
                        "streak means notifications are not arriving and the only "
                        "protection is a finite-window scan."
                    ),
                    next_action=(
                        "Check the Azure Function App and "
                        "idemili-mail-intake-azure-queue.service before the window is "
                        "exceeded: tunnel_health.py --check-subscriptions, then the "
                        "queue bridge's journal."
                    ),
                    metrics={
                        "consecutive_queued_runs": streak,
                        "queued_last_run": _safe_int(payload.get("queued")),
                        "observed_utc": reconcile.get("observed_utc", ""),
                    },
                )
            )
        if payload.get("window_complete") is False:
            folders = payload.get("truncated_folders") or []
            alerts.append(
                _make_alert(
                    key="mail-intake:reconcile-window-truncated",
                    severity="amber",
                    title="Mail intake catch-up scan is not covering its whole window",
                    summary=(
                        f"The last reconcile run stopped before exhausting its "
                        f"{_safe_int(payload.get('since_hours'))}-hour window "
                        f"({', '.join(str(f) for f in folders) or 'folder not recorded'}; "
                        f"{_safe_int(payload.get('scanned'))} scanned). Mail inside the "
                        "window was not examined, so an outage longer than the scan's "
                        "real reach loses messages."
                    ),
                    next_action=(
                        "Raise --top or max_messages in tools/mail_intake/core.py's "
                        "list_folder_messages, or shorten --since-hours to match the "
                        "volume. Check the webhook path too: a truncating reconcile "
                        "usually means it is carrying traffic it should not be."
                    ),
                    metrics={
                        "window_complete": False,
                        "truncated_folders": folders,
                        "scanned": _safe_int(payload.get("scanned")),
                        "since_hours": _safe_int(payload.get("since_hours")),
                        "observed_utc": reconcile.get("observed_utc", ""),
                    },
                )
            )
    prospect = metrics.get("prospect_queue") or {}
    if prospect:
        observed_utc = str(prospect.get("observed_utc") or "")
        observed_dt = parse_iso(observed_utc) if observed_utc else None
        stale_days_threshold = _env_threshold("CASEFORGE_PROSPECT_STALE_DAYS", 2)
        age_days = (
            (dt.datetime.now(dt.timezone.utc) - observed_dt).total_seconds() / 86400.0
            if observed_dt is not None
            else None
        )
        if age_days is not None and age_days > stale_days_threshold:
            alerts.append(
                _make_alert(
                    key="mail-intake:prospect-queue-stale",
                    severity="amber",
                    title="Prospect-queue sweep has gone quiet",
                    summary=(
                        f"The prospect-queue snapshot has not been refreshed in "
                        f"{age_days:.1f} day(s) (threshold {stale_days_threshold}). "
                        "Its unanswered-count/oldest-wait figures below are not "
                        "current -- do not trust them until this clears."
                    ),
                    next_action=(
                        "Check whether tools/run-prospect-queue.sh is still "
                        "running on the owning box, and whether it is writing "
                        "to the same ops DB this supervisor reads -- "
                        "a split-brain write path is the confirmed cause of at "
                        "least one real instance of this."
                    ),
                    metrics={"age_days": round(age_days, 1), "threshold_days": stale_days_threshold, "observed_utc": observed_utc},
                )
            )
            prospect = {}
    if prospect:
        payload = prospect.get("payload") or {}
        unanswered = _safe_int(payload.get("unanswered"))
        oldest_days = _safe_float(payload.get("oldest_unanswered_age_days"))
        amber_days = _env_threshold("CASEFORGE_PROSPECT_UNANSWERED_AMBER_DAYS", 3)
        if unanswered and oldest_days > amber_days:
            alerts.append(
                _make_alert(
                    key="mail-intake:prospect-queue-unanswered",
                    severity="amber",
                    title="Unanswered prospect enquiry is aging",
                    summary=(
                        f"{unanswered} prospect enquirer(s) with no matter row have "
                        f"had no outbound reply; the oldest has waited "
                        f"{oldest_days:.1f} day(s) (threshold {amber_days}). Nothing "
                        "else watches this stage of the funnel."
                    ),
                    next_action=(
                        "Run python3 tools/mail_intake/prospect_queue.py report to "
                        "see who is waiting (identity resolves live from Graph), "
                        "then draft a reply or record why none is due."
                    ),
                    metrics={
                        "unanswered": unanswered,
                        "prospects": _safe_int(payload.get("prospects")),
                        "oldest_unanswered_age_days": oldest_days,
                        "observed_utc": prospect.get("observed_utc", ""),
                    },
                )
            )
    total = _safe_int(metrics.get("total_jobs"))
    blocked = _safe_int(metrics.get("blocked_jobs"))
    actionable_blocked = _safe_int(metrics.get("actionable_blocked_jobs", blocked))
    failed = _safe_int(metrics.get("failed_jobs"))
    distinct_blocked = _safe_int(metrics.get("distinct_blocked_items"))
    blocked_ratio = _safe_float(metrics.get("blocked_ratio"))
    latest_created = str(metrics.get("latest_created_utc") or "")
    top_reasons = list(metrics.get("top_manual_review_reasons") or [])
    unsorted_buckets = list(metrics.get("unsorted_buckets") or [])


    if failed:
        error_classes = list(metrics.get("failed_error_classes") or [])
        class_bits = [
            f"{item.get('class')}: {item.get('jobs')} job(s)"
            for item in error_classes[:3]
            if item.get("class")
        ]
        first_class = str(error_classes[0].get("class") or "") if error_classes else ""
        alerts.append(
            _make_alert(
                key=(
                    f"mail-intake:failed:{failed}"
                ),
                severity="red",
                title="Mail intake has failed jobs",
                summary=(
                    f"{failed} mail-intake job(s) failed in the last {hours} hours."
                    + (f" Failure class: {', '.join(class_bits)}." if class_bits else "")
                ),
                next_action=ERROR_CLASS_ACTIONS.get(
                    first_class,
                    "Inspect failed job error text and worker logs; failed jobs are different from intentional manual-review blocks.",
                ),
                metrics={
                    "failed_jobs": failed,
                    "latest_created_utc": latest_created,
                    "failed_error_classes": error_classes,
                },
            )
        )

    gate_blocked = sum(
        _safe_int(item.get("distinct_items"))
        for item in top_reasons
        if str(item.get("reason") or "") in EXPECTED_GATE_REASONS
    )
    fault_blocked = sum(
        _safe_int(item.get("distinct_items"))
        for item in top_reasons
        if str(item.get("reason") or "") not in EXPECTED_GATE_REASONS
    )

    pile = _safe_dict(metrics.get("blocked_pile"))
    pile_total = _safe_int(pile.get("total"))
    if distinct_blocked >= 50 or (actionable_blocked >= 100 and blocked_ratio >= 0.65) or pile_total >= 50:
        reason_bits = []
        for item in top_reasons[:4]:
            reason = str(item.get("reason") or "")
            reason_bits.append(f"{reason}: {item.get('distinct_items', 0)} distinct")
        duplicate_note = ""
        duplicates = _safe_int(metrics.get("blocked_jobs_in_duplicate_groups"))
        if duplicates:
            duplicate_note = (
                f" The raw blocked-job count is inflated by webhook created/updated duplicates: "
                f"{duplicates} blocked rows are in duplicate message groups."
            )
        alerts.append(
            _make_alert(
                key=f"mail-intake:blocked-backlog:{magnitude_band(max(distinct_blocked, pile_total))}",
                severity="info",
                title="Mail intake is operating; items are held at manual-review gates",
                summary=(
                    f"{actionable_blocked} actionable blocked mail-intake job rows represent {distinct_blocked} distinct blocked item(s) "
                    f"in the last {hours} hours: {gate_blocked} awaiting a human decision "
                    f"(enrolment or unmatchable), {fault_blocked} classifier uncertainty. "
                    f"Main gates: {', '.join(reason_bits) or 'not recorded'}."
                    f"{(' ' + _unsorted_summary(unsorted_buckets)) if unsorted_buckets else ''}"
                    f"{(' ' + _pile_summary(pile)) if pile_total else ''}"
                    f"{duplicate_note}"
                ),
                next_action=_next_action_for_reasons(top_reasons),
                metrics={
                    "blocked_jobs": blocked,
                    "actionable_blocked_jobs": actionable_blocked,
                    "distinct_blocked_items": distinct_blocked,
                    "awaiting_human_decision_items": gate_blocked,
                    "classifier_uncertainty_items": fault_blocked,
                    "silenced_blocked_items": _safe_int(metrics.get("silenced_blocked_items")),
                    "silenced_manual_review_reasons": metrics.get("silenced_manual_review_reasons") or [],
                    "blocked_ratio": round(blocked_ratio, 3),
                    "top_manual_review_reasons": top_reasons[:5],
                    "unsorted_buckets": unsorted_buckets,
                    "blocked_pile": pile,
                },
            )
        )

    return alerts


def _next_action_for_reasons(reasons: list[dict[str, Any]]) -> str:
    for item in reasons:
        reason = str(item.get("reason") or "")
        if reason in MAIL_REASON_ACTIONS:
            return MAIL_REASON_ACTIONS[reason]
    return "Review the blocked queue by reason, then add rules or permissions only where the pattern is repeatable."


def _startup_alerts(metrics: dict[str, Any], *, startup_days: int) -> list[dict[str, Any]]:
    count = _safe_int(metrics.get("startup_check_count"))
    latest = str(metrics.get("latest_startup_check_utc") or "")
    if count:
        return []
    owned, owner = owns_report("startup-monitor")
    suffix = (
        ""
        if owned
        else f" This host does not own that job ({owner} does), so it is not expected to run here."
    )
    return [
        _make_alert(
            key=f"startup-monitor:no-runs:{startup_days}d:{latest or 'never'}",
            severity="red" if owned else "info",
            title="Startup monitor has no recent runs",
            summary=(
                f"No startup-check telemetry was found in the last {startup_days} day(s).{suffix}"
            ),
            next_action=(
                "Check the startup scheduler or run the startup monitor manually; daily "
                "review cannot diagnose live status if startup never runs."
                if owned
                else f"Check the startup scheduler on {owner}; nothing to do on this host."
            ),
            metrics={"latest_startup_check_utc": latest},
        )
    ]


def _hearing_calendar_metrics(*, today: dt.date | None = None) -> dict[str, Any]:
    try:
        from hearing_calendar import hearing_store

        today = today or hearing_store.london_today()
        queue = hearing_store.review_queue(today=today.isoformat())
        upcoming = hearing_store.list_hearings(today.isoformat(), (today + dt.timedelta(days=14)).isoformat())
    except Exception as exc:
        return {"available": False, "error": type(exc).__name__}
    soon_cutoff = (today + dt.timedelta(days=7)).isoformat()
    return {
        "available": True,
        "error": "",
        "needs_review": len(queue),
        "review_soon": sum(1 for row in queue if today.isoformat() <= str(row["hearing_date"]) <= soon_cutoff),
        "upcoming_14d": sum(1 for row in upcoming if row["status"] == "scheduled"),
    }


STUCK_NOTE_HOURS = 24


def _stuck_notes_metrics(conn: sqlite3.Connection, *, now: dt.datetime) -> dict[str, Any]:
    if not _table_exists(conn, "an_drafts"):
        return {"available": False}
    cutoff = iso_before(STUCK_NOTE_HOURS, now=now)
    rows = conn.execute(
        "SELECT matter_id, COALESCE(attempts, 0) FROM an_drafts WHERE status = 'pending' AND ready_utc IS NOT NULL AND created_utc < ?",
        (cutoff,),
    ).fetchall()
    by_matter: dict[str, int] = {}
    for matter_id, _attempts in rows:
        by_matter[str(matter_id)] = by_matter.get(str(matter_id), 0) + 1
    return {"available": True, "count": len(rows), "matters": len(by_matter), "by_matter": dict(sorted(by_matter.items(), key=lambda kv: -kv[1])[:10])}


def _stuck_notes_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    count = _safe_int(metrics.get("count"))
    if not metrics.get("available") or not count:
        return []
    return [
        _make_alert(
            key="attendance-notes:stuck",
            severity="amber",
            title="Attendance notes are not filing",
            summary=f"{count} queued attendance note(s) for {_safe_int(metrics.get('matters'))} matter(s) have been waiting more than {STUCK_NOTE_HOURS} hours: unfiled and unbilled.",
            next_action="On production run `cd tools && python3 -m agwu stuck`: it lists each by matter and reason. Press Try again on the client's Attendance notes tab once the reason is fixed.",
            metrics={"count": count, "matters": _safe_int(metrics.get("matters")), "by_matter": metrics.get("by_matter") or {}},
        )
    ]


def _calendar_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("skipped"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="hearing-calendar:unavailable",
                severity="info",
                title="Hearing calendar could not be read",
                summary="The supervisor could not read the hearing store, so hearing review health is unknown on this host.",
                next_action="Check caseforge-clientdb access from this host if this persists; the Calendar view in the client viewer is unaffected.",
                metrics={"error": str(metrics.get("error") or "unavailable")},
            )
        ]
    alerts: list[dict[str, Any]] = []
    soon = _safe_int(metrics.get("review_soon"))
    queue = _safe_int(metrics.get("needs_review"))
    if soon:
        alerts.append(
            _make_alert(
                key="hearing-calendar:review-soon",
                severity="amber",
                title="Hearings in the next 7 days are awaiting review",
                summary=f"{soon} hearing(s) in the next 7 days are flagged for a human check, so their date or time may be wrong.",
                next_action="Open Calendar in the client viewer, go to Needs review, and confirm, correct or dismiss them.",
                metrics={"review_soon": soon, "needs_review": queue},
            )
        )
    if queue:
        alerts.append(
            _make_alert(
                key=f"hearing-calendar:review:{magnitude_band(queue)}",
                severity=backlog_severity(queue),
                kind="backlog",
                title="Hearing calendar has items awaiting review",
                summary=f"{queue} hearing(s) are in the review queue.",
                next_action="Clear the Needs review list in the client viewer Calendar.",
                metrics={"needs_review": queue, "review_soon": soon},
            )
        )
    return alerts


DOCUMENSO_UNFILED_LISTED = 10


def _documenso_filing_metrics(db_path: Path, *, now: dt.datetime) -> dict[str, Any]:
    try:
        from agents import documenso_filing_check

        return documenso_filing_check.reconcile(db_path=db_path, now=now)
    except Exception as exc:
        return {"available": False, "skipped": False, "error": type(exc).__name__, "unfiled": []}


def _documenso_filing_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("skipped"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="documenso-filing:unavailable",
                severity="amber",
                title="Signed Documenso papers could not be checked for filing",
                summary="The supervisor could not read the job queue, so it does not know whether every signed document was filed.",
                next_action="Run python3 tools/agents/documenso_filing_check.py with DOCUMENSO_API_ENABLED=1 and check the ops DB.",
                metrics={"error": str(metrics.get("error") or "unavailable")},
            )
        ]
    alerts: list[dict[str, Any]] = []
    unfiled = list(metrics.get("unfiled") or [])
    if unfiled:
        listed = ", ".join(
            f"document {row.get('document_id') or row.get('envelope_id') or '?'} (matter {row.get('matter') or 'none'}, {row.get('reason')})"
            for row in unfiled[:DOCUMENSO_UNFILED_LISTED]
        )
        more = len(unfiled) - DOCUMENSO_UNFILED_LISTED
        alerts.append(
            _make_alert(
                key=f"documenso-filing:unfiled:{magnitude_band(len(unfiled))}",
                severity="amber",
                title="Signed Documenso papers have not been filed",
                summary=f"{len(unfiled)} signed Documenso document(s) are not filed: {listed}" + (f", and {more} more." if more > 0 else "."),
                next_action=(
                    "List them with python3 tools/agents/documenso_filing_check.py; for a blocked job see "
                    "python3 tools/run_agent.py list --status blocked, for no_job check the Signing Complete email reached mail intake."
                ),
                metrics={
                    "unfiled": len(unfiled),
                    "jobs": _safe_int(metrics.get("jobs")),
                    "filed": _safe_int(metrics.get("filed")),
                    "in_hand": _safe_int(metrics.get("in_hand")),
                },
            )
        )
    if metrics.get("listing_error"):
        alerts.append(
            _make_alert(
                key="documenso-filing:listing-unavailable",
                severity="amber",
                title="The Documenso listing could not be read for the filing cross-check",
                summary="The filing jobs were checked, but Documenso's own list of completed documents could not be read to catch a missed completion email.",
                next_action="Check Documenso is up and the API token is valid.",
                metrics={"error": str(metrics.get("listing_error"))},
            )
        )
    elif metrics.get("listing_scope"):
        alerts.append(
            _make_alert(
                key="documenso-filing:listing-scope",
                severity="amber",
                title="The Documenso API token cannot see every signed document",
                summary=(
                    f"Documenso's listing shows {_safe_int(metrics.get('listing_completed'))} completed document(s) against "
                    f"{_safe_int(metrics.get('jobs'))} completion job(s), so a missed completion email cannot be caught from it."
                ),
                next_action="Give the Documenso API token the team that holds the firm's envelopes, or list them with a team token.",
                metrics={"listing_completed": _safe_int(metrics.get("listing_completed")), "jobs": _safe_int(metrics.get("jobs"))},
            )
        )
    return alerts


def _documenso_smtp_key_metrics() -> dict[str, Any]:
    try:
        from agents import documenso_smtp_key_check

        return documenso_smtp_key_check.check()
    except Exception as exc:
        return {"available": False, "skipped": False, "error": type(exc).__name__, "differing": []}


def _documenso_smtp_key_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("skipped"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="documenso-smtp-key:unavailable",
                severity="amber",
                title="The Resend key copies could not be compared",
                summary="The supervisor could not read the Key Vault copies of the Resend key, so it does not know whether Documenso can send mail.",
                next_action="Run python3 tools/agents/documenso_smtp_key_check.py with DOCUMENSO_API_ENABLED=1 and check Key Vault access.",
                metrics={"error": str(metrics.get("error") or "unavailable")},
            )
        ]
    differing = list(metrics.get("differing") or [])
    if not differing:
        return []
    return [
        _make_alert(
            key="documenso-smtp-key:drift",
            severity="amber",
            title="A stored copy of the Resend key is out of date",
            summary=(
                "These Key Vault secrets do not hold the live Resend key (resend-api-key): "
                + ", ".join(differing)
                + ". Documenso cannot send its Signing Complete email while its copy is stale."
            ),
            next_action="Copy resend-api-key into the named secret, patch Documenso's on-disk env file, and recreate the Documenso container (the Documenso deploy guide, SMTP section).",
            metrics={"differing": len(differing)},
        )
    ]


def _signin_watch_metrics() -> dict[str, Any]:
    try:
        from monitoring import signin_watch

        return signin_watch.status()
    except Exception as exc:
        return {"skipped": False, "available": False, "error": type(exc).__name__, "pending": [], "user": ""}


def _signin_watch_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("skipped"):
        return []
    alerts: list[dict[str, Any]] = []
    user = str(metrics.get("user") or "the watched account")
    if not metrics.get("available"):
        alerts.append(
            _make_alert(
                key="signin-watch:unavailable",
                severity="amber",
                title="The sign-in watcher has not completed a search recently",
                summary=f"New sign-ins to {user} are not being checked: the watcher has not read the audit log for {metrics.get('hours_since_ok') or 'many'} hours.",
                next_action="Run python3 tools/monitoring/signin_watch.py run on the production box and read its error.",
                metrics={"error": str(metrics.get("error") or "unavailable")},
            )
        )
    for kind, noun in (("device", "device"), ("network", "network")):
        items = [p for p in metrics.get("pending") or [] if p.get("kind") == kind]
        if not items:
            continue
        lines = []
        for item in items[:5]:
            shown = item.get("label") or item.get("key")
            lines.append(f"{shown} (first seen {str(item.get('first_seen') or '')[:16].replace('T', ' ')} UTC)" + (f" [{item['key']}]" if item.get("label") else ""))
        summary = f"New {noun} signed in to {user}: " + "; ".join(lines) + ("; and more" if len(items) > 5 else "") + "."
        if kind == "device":
            summary += " A plain Windows laptop with Chrome carries no device id, so a new laptop of that kind shows as a new network, not a new device."
        alerts.append(
            _make_alert(
                key=f"signin-watch:new-{noun}",
                severity="amber",
                title=f"A new {noun} signed in to {user}",
                summary=summary,
                next_action="If it is expected, run python3 tools/monitoring/signin_watch.py ack --all. If not, change the password and revoke the account's sessions.",
                metrics={"pending": len(items)},
            )
        )
    return alerts


def _clamav_metrics() -> dict[str, Any]:
    try:
        from monitoring import clamav_status

        return clamav_status.status()
    except Exception as exc:
        return {"skipped": False, "answering": False, "error": type(exc).__name__}


def _clamav_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("skipped"):
        return []
    alerts: list[dict[str, Any]] = []
    if not metrics.get("answering"):
        alerts.append(
            _make_alert(
                key="clamav:not-answering",
                severity="amber",
                title="ClamAV is not answering, so downloads are not being scanned",
                summary="Files downloaded from Microsoft 365 are being used without a virus scan. Nothing is held up: casework and Case flow carry on.",
                next_action="On the production box run systemctl status clamav-daemon and read its log (/var/log/clamav/clamav.log); re-run the clamav Ansible role if it is not running.",
                metrics={"error": str(metrics.get("error") or "")},
            )
        )
    age = metrics.get("signature_age_days")
    if metrics.get("answering") and isinstance(age, int) and age >= 3:
        alerts.append(
            _make_alert(
                key="clamav:signatures-old",
                severity="amber",
                title=f"ClamAV's virus signatures are {age} days old",
                summary="The updater (clamav-freshclam) has not fetched new signatures, so newer malware would not be recognised. Scanning carries on with the old ones.",
                next_action="On the production box run systemctl status clamav-freshclam and journalctl -u clamav-freshclam -n 30.",
                metrics={"days": age},
            )
        )
    if int(metrics.get("unscanned") or 0) >= 3 or metrics.get("breaker_open"):
        alerts.append(
            _make_alert(
                key="clamav:unscanned",
                severity="amber",
                title="ClamAV has been skipping files",
                summary=(
                    f"{int(metrics.get('unscanned') or 0)} downloads in the last day were used without being scanned because ClamAV timed out or failed"
                    + (", and it is being skipped for a few minutes now" if metrics.get("breaker_open") else "")
                    + ". Nothing is held up."
                ),
                next_action="Read telemetry/malware-scan.jsonl on the production box (rows with status unscanned); check clamd's memory (systemctl status clamav-daemon).",
                metrics={"unscanned": int(metrics.get("unscanned") or 0)},
            )
        )
    if int(metrics.get("oversize_archives") or 0):
        n = int(metrics["oversize_archives"])
        alerts.append(
            _make_alert(
                key="clamav:oversize-archive",
                severity="amber",
                title=f"{n} archive{'s' if n != 1 else ''} too large to scan {'were' if n != 1 else 'was'} used this week",
                summary=f"{n} zip or other archive over the 500 MB scan limit was downloaded and used without a virus scan. A client-supplied archive is where malware would arrive.",
                next_action="Open telemetry/malware-scan.jsonl on the production box (rows with archive true) to see which; scan the file by hand if it is a client's.",
                metrics={"archives": n},
            )
        )
    hits = list(metrics.get("hits") or [])
    if hits:
        sigs = ", ".join(sorted({str(h.get("signature")) for h in hits})[:3])
        alerts.append(
            _make_alert(
                key="clamav-hit:found",
                severity="red",
                title=f"ClamAV flagged {len(hits)} downloaded file{'s' if len(hits) != 1 else ''} this week (not blocked)",
                summary=f"Signature: {sigs}. Alert only: the file was used as normal, and the owner was paged at the time. It may be a false positive.",
                next_action="Read telemetry/malware-scan.jsonl on the production box for the file name; if it came from a client, tell the owner before anyone opens the original.",
                metrics={"hits": len(hits)},
            )
        )
    return alerts


DOCUMENSO_FLAG_UNITS = ("ndichie-hub-api", "idemili-mail-intake-classifier", "ikenga-casework-scans")
DOCUMENSO_FLAG_ONESHOT_UNITS = frozenset({"ikenga-casework-scans"})


def _read_process_environ(pid: int) -> dict[str, str]:
    raw = Path(f"/proc/{pid}/environ").read_bytes()
    env: dict[str, str] = {}
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep:
            env[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return env


def _documenso_flag_metrics(*, read_env: Any = None) -> dict[str, Any]:
    import shutil

    if shutil.which("systemctl") is None:
        return {"available": False, "units": {}}
    reader = read_env or _read_process_environ
    units: dict[str, str] = {}
    for unit in DOCUMENSO_FLAG_UNITS:
        try:
            done = subprocess.run(
                ["systemctl", "show", "-p", "MainPID", "--value", f"{unit}.service"],
                capture_output=True, text=True, timeout=5, check=True,
            )
            pid_text = done.stdout.strip()
            pid = int(pid_text) if pid_text else 0
            if pid <= 0:
                units[unit] = "idle" if unit in DOCUMENSO_FLAG_ONESHOT_UNITS else "stopped"
                continue
            env = reader(pid)
            units[unit] = "on" if env.get("DOCUMENSO_API_ENABLED") == "1" else "off"
        except (OSError, subprocess.SubprocessError, ValueError):
            units[unit] = "unreadable"
    return {"available": True, "units": units}


def _documenso_flag_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    units = dict(metrics.get("units") or {})
    if not metrics.get("available") or not ({"on", "off"} & set(units.values())):
        return []
    alerts: list[dict[str, Any]] = []
    for unit, state in units.items():
        if state not in ("off", "stopped"):
            continue
        alerts.append(
            _make_alert(
                key=f"documenso-flag:{unit}:{state}",
                severity="amber",
                title=f"{unit} is not set up to use Documenso",
                summary=(
                    f"The {unit} service is {state if state == 'stopped' else 'running without the Documenso switch'}, "
                    "so signing requests through it will be refused."
                ),
                next_action="Wait for the restart to finish, then press again; if it persists check the 10-caseforge-documenso.conf drop-in",
                metrics={"unit": unit, "state": state},
            )
        )
    return alerts


def _worktree_janitor_metrics(*, repo: Path | None = None) -> dict[str, Any]:
    import json as _json
    import sys as _sys

    root = repo or Path(__file__).resolve().parents[2]
    script = root / "tools" / "maintenance" / "worktree_janitor.py"
    if not script.exists() or not (root / ".git").exists():
        return {"available": False}
    try:
        done = subprocess.run(
            [_sys.executable, str(script), "--json", "--repo", str(root)],
            capture_output=True, text=True, timeout=120, check=True,
        )
        data = _json.loads(done.stdout.strip().splitlines()[-1])
        return {"available": True, "remove": int(data["remove"]), "stale": int(data["stale"])}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        return {"available": False}


def _worktree_janitor_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    remove, stale = int(metrics.get("remove", 0)), int(metrics.get("stale", 0))
    if remove <= 0 and stale <= 0:
        return []
    return [
        _make_alert(
            key="worktree-janitor",
            severity="amber",
            title="Old git worktrees can be cleared",
            summary=f"{remove} worktrees have landed work and can be removed; {stale} have sat idle for a week or more.",
            next_action="Run tools/maintenance/worktree_janitor.py to see the verdicts, then --apply for the removable ones",
            metrics={"remove": remove, "stale": stale},
        )
    ]


def _ops_change_log_metrics(conn: sqlite3.Connection) -> dict[str, Any]:
    try:
        if not _table_exists(conn, "ops_schema_meta"):
            return {"available": False}
        table = _table_exists(conn, ops_db.CHANGE_LOG_TABLE)
        triggers = _count_rows(
            conn,
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger' AND name LIKE ?",
            (ops_db.CHANGE_LOG_TABLE + "_%",),
        )
        return {"available": True, "table": bool(table), "triggers": int(triggers)}
    except sqlite3.Error:
        return {"available": False}


def _ops_change_log_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    table, triggers = bool(metrics.get("table")), int(metrics.get("triggers", 0))
    if table and triggers > 0:
        return []
    what = "its table is missing" if not table else "its capture triggers are missing"
    return [
        _make_alert(
            key="ops-change-log:not-installed",
            severity="amber",
            title="Ops database change log is not installed",
            summary=f"Edits to the ops database are not being recorded: {what}. ops_db reports a failed install on stderr only.",
            next_action="Open the ops database through tools/ops_db.py (ensure_change_log) and read stderr for why the install fails, e.g. a read-only file",
            metrics={"table": table, "triggers": triggers},
        )
    ]


def _tunnel_health_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    path = telemetry_root / "tunnel-health.json"
    payload, error = _read_json_file(path)
    timestamp = str(payload.get("timestamp_utc") or payload.get("generated_at") or "")
    age_minutes = _age_minutes_from_iso(timestamp, now=now)
    if age_minutes is None:
        age_minutes = _file_age_minutes(path, now=now)
    checks = [item for item in list(payload.get("checks") or []) if isinstance(item, dict)]
    counts = _safe_dict(payload.get("counts"))
    return {
        "available": bool(payload) and not error,
        "error": error,
        "timestamp_utc": timestamp,
        "age_minutes": age_minutes,
        "overall": str(payload.get("overall") or ""),
        "red": _safe_int(counts.get("red")),
        "amber": _safe_int(counts.get("amber")),
        "green": _safe_int(counts.get("green")),
        "problem_checks": [
            {
                "name": str(item.get("name") or ""),
                "status": str(item.get("status") or ""),
                "required": bool(item.get("required")),
            }
            for item in checks
            if str(item.get("status") or "") in {"red", "amber"}
        ][:8],
    }


def _tunnel_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return [
            _make_alert(
                key="tunnel-health:missing",
                severity="amber",
                title="Tunnel health has no latest report",
                summary="No latest tunnel/service health report is available for the supervisor.",
                next_action="Run the tunnel health check and confirm the service/tunnel monitor cron is installed.",
                metrics={"error": str(metrics.get("error") or "missing")},
            )
        ]
    age = metrics.get("age_minutes")
    if isinstance(age, int) and age > _env_threshold("CASEFORGE_TUNNEL_HEALTH_STALE_AMBER_MINUTES", 200):
        severity, note = _staleness_alert_severity("tunnel-health")
        return [
            _make_alert(
                key="tunnel-health:stale",
                severity=severity,
                title="Tunnel health report is stale",
                summary=f"The latest tunnel/service health report is {age} minute(s) old.{note}",
                next_action="Check the maintenance supervisor cron wrapper.",
                metrics={"age_minutes": age, "timestamp_utc": metrics.get("timestamp_utc")},
            )
        ]
    overall = str(metrics.get("overall") or "").lower()
    if overall not in {"red", "amber"}:
        return []
    problem_bits = [
        f"{item.get('name')}={item.get('status')}"
        for item in list(metrics.get("problem_checks") or [])[:5]
        if item.get("name")
    ]
    return [
        _make_alert(
            key=f"tunnel-health:{overall}:red={magnitude_band(metrics.get('red'))}:amber={magnitude_band(metrics.get('amber'))}",
            severity="red" if overall == "red" else "amber",
            title="Runtime tunnel/service health has warnings",
            summary=(
                f"Tunnel/service health is {overall}; red={metrics.get('red')}, amber={metrics.get('amber')}."
                + (f" Affected checks: {', '.join(problem_bits)}." if problem_bits else "")
            ),
            next_action="Check the affected service/tunnel units and local listener health before relying on webhooks or caseforge-chat access.",
            metrics={
                "overall": overall,
                "red": _safe_int(metrics.get("red")),
                "amber": _safe_int(metrics.get("amber")),
                "problem_checks": list(metrics.get("problem_checks") or [])[:5],
            },
        )
    ]


def _backup_run_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    path = telemetry_root / "restic-last-run.json"
    if not path.exists():
        return {"available": False, "never_existed": True}
    payload, error = _read_json_file(path)
    timestamp = str(payload.get("timestamp_utc") or "")
    age_minutes = _age_minutes_from_iso(timestamp, now=now)
    if age_minutes is None:
        age_minutes = _file_age_minutes(path, now=now)
    return {
        "available": bool(payload) and not error,
        "error": error,
        "timestamp_utc": timestamp,
        "age_minutes": age_minutes,
        "result": str(payload.get("result") or ""),
        "exit_status": str(payload.get("exit_status") or ""),
    }


def _backup_run_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("never_existed"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="backup-restic:unreadable",
                severity="amber",
                title="Restic backup record is unreadable",
                summary="The restic backup writes a record after every run; it cannot be read.",
                next_action="Check telemetry/restic-last-run.json and the caseforge-restic-backup unit.",
                metrics={"error": str(metrics.get("error") or "")},
            )
        ]
    result = str(metrics.get("result") or "")
    exit_status = str(metrics.get("exit_status") or "")
    if result and result != "success":
        severity = "amber" if exit_status == "3" else "red"
        return [
            _make_alert(
                key="backup-restic:failed",
                severity=severity,
                title="The restic backup failed",
                summary=f"The last restic run ended {result} (exit status {exit_status or 'unknown'}) at {metrics.get('timestamp_utc')}.",
                next_action="Read telemetry/restic-backup.log; check the repository is initialised and the pCloud remote's token is valid.",
                metrics={"result": result, "exit_status": exit_status},
            )
        ]
    age = metrics.get("age_minutes")
    if isinstance(age, int) and age > _env_threshold("CASEFORGE_RESTIC_BACKUP_STALE_MINUTES", 30 * 60):
        return [
            _make_alert(
                key="backup-restic:stale",
                severity="red",
                title="The restic backup has not run for over 30 hours",
                summary=f"The last restic run was {age} minute(s) ago; the timer runs daily.",
                next_action="Check systemctl status caseforge-restic-backup.timer and the unit's journal.",
                metrics={"age_minutes": age, "timestamp_utc": metrics.get("timestamp_utc")},
            )
        ]
    return []


def _restore_drill_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    path = telemetry_root / "restore-drill.json"
    if not path.exists():
        return {"available": False, "never_existed": True}
    payload, error = _read_json_file(path)
    timestamp = str(payload.get("timestamp_utc") or "")
    return {
        "available": bool(payload) and not error,
        "timestamp_utc": timestamp,
        "age_days": (lambda m: None if m is None else m // (24 * 60))(_age_minutes_from_iso(timestamp, now=now)),
    }


def _restore_drill_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("never_existed"):
        return []
    age = metrics.get("age_days")
    if age is None or age > _env_threshold("CASEFORGE_RESTORE_DRILL_STALE_DAYS", 35):
        return [
            _make_alert(
                key="backup-restore-drill:stale",
                severity="red",
                title="No restore drill in over 35 days",
                summary="A backup that has not been restored is a belief, not a backup. The monthly drill has not passed recently.",
                next_action="Follow docs/runbooks/host-loss.md, section Monthly restore drill.",
                metrics={"age_days": age, "timestamp_utc": metrics.get("timestamp_utc")},
            )
        ]
    return []


def _crash_loop_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    path = telemetry_root / "crash-loop-guard.json"
    payload, error = _read_json_file(path)
    timestamp = str(payload.get("timestamp_utc") or "")
    age_minutes = _age_minutes_from_iso(timestamp, now=now)
    if age_minutes is None:
        age_minutes = _file_age_minutes(path, now=now)
    findings = [item for item in list(payload.get("findings") or []) if isinstance(item, dict)]
    return {
        "available": bool(payload) and not error,
        "error": error,
        "timestamp_utc": timestamp,
        "age_minutes": age_minutes,
        "units_scanned": _safe_int(payload.get("units_scanned")),
        "overall": str(payload.get("overall") or ""),
        "findings": findings[:10],
    }


def _crash_loop_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return [
            _make_alert(
                key="crash-loop-guard:missing",
                severity="amber",
                title="Crash-loop guard has no latest report",
                summary="No latest crash-loop-guard report is available for the supervisor.",
                next_action="Run tools/monitoring/crash_loop_guard.py or check its cron wrapper before assuming no service is flapping.",
                metrics={"error": str(metrics.get("error") or "missing")},
            )
        ]
    age = metrics.get("age_minutes")
    if isinstance(age, int) and age > _env_threshold("CASEFORGE_CRASH_LOOP_STALE_AMBER_MINUTES", 200):
        severity, note = _staleness_alert_severity("crash-loop-guard")
        return [
            _make_alert(
                key="crash-loop-guard:stale",
                severity=severity,
                title="Crash-loop guard report is stale",
                summary=f"The latest crash-loop-guard report is {age} minute(s) old.{note}",
                next_action="Check the health-supervisor cron wrapper.",
                metrics={"age_minutes": age, "timestamp_utc": metrics.get("timestamp_utc")},
            )
        ]
    findings = list(metrics.get("findings") or [])
    if not findings:
        return []
    loop_findings = [f for f in findings if f.get("reason") in ("restart_delta", "absolute_first_seen")]
    failed_findings = [f for f in findings if f.get("reason") == "failed_state"]

    def _bits(items: list[dict[str, Any]]) -> str:
        return "; ".join(
            f"{item.get('scope')}:{item.get('unit')} (NRestarts={item.get('nrestarts')}, +{item.get('restart_delta')})"
            for item in items[:5]
        )

    alerts: list[dict[str, Any]] = []
    if loop_findings:
        alerts.append(
            _make_alert(
                key="crash-loop-guard:findings:" + ":".join(sorted(f"{i.get('scope')}:{i.get('unit')}" for i in loop_findings)),
                severity="red",
                title="A systemd service is stuck in a restart crash loop",
                summary=f"{len(loop_findings)} service unit(s) show a runaway restart pattern: " + _bits(loop_findings) + ".",
                next_action=(
                    "Check `systemctl status <unit>` / `journalctl -u <unit>` for the underlying failure "
                    "(e.g. a port conflict with another instance of the same service) and stop or fix it; "
                    "run tools/monitoring/crash_loop_guard.py --auto-stop to have unambiguous runaways stopped automatically."
                ),
                metrics={"findings": loop_findings},
            )
        )
    if failed_findings:
        alerts.append(
            _make_alert(
                key="crash-loop-guard:failed:" + ":".join(sorted(f"{i.get('scope')}:{i.get('unit')}" for i in failed_findings)),
                severity="amber",
                title="A systemd service failed and is not running",
                summary=f"{len(failed_findings)} service unit(s) ran and failed, with no restart in progress: " + _bits(failed_findings) + ".",
                next_action="Check `systemctl status <unit>` / `journalctl -u <unit>` for the underlying failure; it will stay failed until its next timer fire or a manual `systemctl restart`.",
                metrics={"findings": failed_findings},
            )
        )
    return alerts


def _openrouter_spend_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    state_path = telemetry_root / "openrouter-spend.json"
    if not state_path.exists():
        return {"available": False, "never_existed": True}
    try:
        from monitoring import openrouter_spend

        state = openrouter_spend.refresh_if_stale(state_path)
    except Exception:
        return {"available": False, "never_existed": False}

    fetched_at = str(state.get("fetched_at") or "")
    age_minutes = _age_minutes_from_iso(fetched_at, now=now) if fetched_at else None

    last_error = str(state.get("last_error") or "")
    last_error_at = str(state.get("last_error_at") or "")
    error_is_latest = False
    if last_error_at:
        error_dt = parse_iso(last_error_at)
        fetched_dt = parse_iso(fetched_at) if fetched_at else None
        if error_dt is not None and (fetched_dt is None or error_dt > fetched_dt):
            error_is_latest = True

    total_credits = state.get("total_credits")
    total_usage = state.get("total_usage")
    credits_remaining = None
    if total_credits is not None and total_usage is not None:
        try:
            credits_remaining = float(total_credits) - float(total_usage)
        except (TypeError, ValueError):
            credits_remaining = None

    spent_last_24h = state.get("spent_last_24h")
    try:
        spent_last_24h = float(spent_last_24h) if spent_last_24h is not None else None
    except (TypeError, ValueError):
        spent_last_24h = None

    def _num_or_none(value: Any) -> float | None:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    return {
        "available": True,
        "never_existed": False,
        "fetched_at": fetched_at,
        "age_minutes": age_minutes,
        "spent_last_24h": spent_last_24h,
        "credits_remaining": credits_remaining,
        "key_limit": _num_or_none(state.get("key_limit")),
        "key_limit_remaining": _num_or_none(state.get("key_limit_remaining")),
        "last_error": last_error,
        "last_error_at": last_error_at,
        "error_is_latest": error_is_latest,
    }


def _openrouter_spend_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("never_existed"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="openrouter-spend:unavailable",
                severity="amber",
                title="OpenRouter spend state is stale/failing",
                summary="The OpenRouter spend module could not be read or refreshed on this host.",
                next_action=(
                    "Run python3 tools/monitoring/openrouter_spend.py --force and check "
                    "OPENROUTER_API_KEY, then re-run the supervisor."
                ),
            )
        ]

    age_minutes = metrics.get("age_minutes")
    stale = age_minutes is None or (isinstance(age_minutes, int) and age_minutes > 48 * 60) or metrics.get(
        "error_is_latest"
    )
    if stale:
        detail = (
            f"the last successful fetch was {age_minutes} minute(s) ago"
            if isinstance(age_minutes, int)
            else "no successful fetch is recorded"
        )
        if metrics.get("error_is_latest"):
            detail += f"; the latest attempt failed ({metrics.get('last_error') or 'unknown error'})"
        return [
            _make_alert(
                key="openrouter-spend:stale",
                severity="amber",
                title="OpenRouter spend state is stale/failing",
                summary=f"OpenRouter spend tracking is stale or failing: {detail}.",
                next_action=(
                    "Check OPENROUTER_API_KEY on this host and run "
                    "python3 tools/monitoring/openrouter_spend.py --force."
                ),
                metrics={"age_minutes": age_minutes, "last_error": metrics.get("last_error")},
            )
        ]

    alerts: list[dict[str, Any]] = []
    spend_threshold = _env_threshold_float("CASEFORGE_OPENROUTER_DAILY_SPEND_ALERT_USD", 1.00)
    spent = metrics.get("spent_last_24h")
    if isinstance(spent, (int, float)) and spent > spend_threshold:
        alerts.append(
            _make_alert(
                key="openrouter-spend:daily-threshold",
                severity="amber",
                title="OpenRouter daily spend above threshold",
                summary=f"OpenRouter spend over the last ~24h is ${spent:.2f} (threshold ${spend_threshold:.2f}).",
                next_action="Review OpenRouter usage/model routing if the increase is unexpected.",
                metrics={"spent_last_24h": spent, "threshold_usd": spend_threshold},
            )
        )

    credits_floor = _env_threshold_float("CASEFORGE_OPENROUTER_CREDITS_FLOOR_USD", 2.00)
    remaining = metrics.get("credits_remaining")
    if isinstance(remaining, (int, float)) and remaining < credits_floor:
        alerts.append(
            _make_alert(
                key="openrouter-spend:credits-low",
                severity="amber",
                title="OpenRouter credits running low",
                summary=f"OpenRouter remaining credits are ${remaining:.2f} (floor ${credits_floor:.2f}).",
                next_action="Top up the OpenRouter account before automated calls start failing.",
                metrics={"credits_remaining": remaining, "floor_usd": credits_floor},
            )
        )

    key_limit = metrics.get("key_limit")
    limit_remaining = metrics.get("key_limit_remaining")
    if isinstance(limit_remaining, (int, float)) and isinstance(key_limit, (int, float)) and key_limit > 0:
        floor_pct = _env_threshold_float("CASEFORGE_OPENROUTER_LIMIT_REMAINING_FLOOR_PCT", 0.20)
        limit_floor = key_limit * floor_pct
        if limit_remaining < limit_floor:
            exhausted = limit_remaining <= 0
            alerts.append(
                _make_alert(
                    key="openrouter-spend:key-limit-low",
                    severity="red" if exhausted else "amber",
                    title=(
                        "OpenRouter key spend cap exhausted" if exhausted
                        else "OpenRouter key spend cap nearly exhausted"
                    ),
                    summary=(
                        f"This key's configured spend cap has ${limit_remaining:.2f} left "
                        f"of a ${key_limit:.2f} cap -- not the account balance, which is "
                        "separate, auto-tops-up on its own whenever it drops below its own "
                        "floor, and can look healthy while this is nearly gone: this cap is "
                        "the only real ceiling. "
                        + (
                            "AN drafting and other model calls on this key are failing "
                            "right now, with OpenRouter's own \"add more credits\" message, "
                            "which is misleading: the account balance is not the constraint, "
                            "this cap is."
                            if exhausted
                            else
                            "Once this reaches zero, AN drafting and other model calls "
                            "on this key will start failing with OpenRouter's own \"add more "
                            "credits\" message, which is misleading: the account balance is "
                            "not the constraint, this cap is."
                        )
                    ),
                    next_action=(
                        "This is the owner's spend cap to raise or leave as-is, not something "
                        "to fix in code -- flag it to him with the current limit_remaining "
                        "figure. Do not top up the account balance in response to this; that "
                        "does not touch the cap."
                    ),
                    metrics={
                        "key_limit": key_limit,
                        "key_limit_remaining": limit_remaining,
                        "floor_pct": floor_pct,
                        "floor_usd": limit_floor,
                    },
                )
            )
    return alerts


LIVE_STATUS_GRACE_DAYS = 2


def _matter_live_status_coverage_metrics(*, now: dt.datetime, recent_days: int = 30) -> dict[str, Any]:
    try:
        import clientdb_sql
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    cutoff = (now.astimezone(dt.timezone.utc) - dt.timedelta(days=max(1, int(recent_days)))).isoformat().replace("+00:00", "Z")
    try:
        with clientdb_sql.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM matters WHERE created_utc > ?", (cutoff,))
            recent_matters = int((cursor.fetchone() or [0])[0] or 0)
            cursor.execute(
                """
                SELECT COUNT(*) FROM matters m
                WHERE m.created_utc > ?
                  AND EXISTS (SELECT 1 FROM matter_live_status ls WHERE ls.matter_id = m.matter_id)
                """,
                (cutoff,),
            )
            recent_with_status = int((cursor.fetchone() or [0])[0] or 0)
            grace_cutoff = (
                (now.astimezone(dt.timezone.utc) - dt.timedelta(days=LIVE_STATUS_GRACE_DAYS)).isoformat().replace("+00:00", "Z")
            )
            cursor.execute(
                """
                SELECT COUNT(*) FROM matters m
                WHERE m.created_utc > ? AND m.created_utc < ?
                  AND NOT EXISTS (SELECT 1 FROM matter_live_status ls WHERE ls.matter_id = m.matter_id)
                """,
                (cutoff, grace_cutoff),
            )
            missing_after_grace = int((cursor.fetchone() or [0])[0] or 0)
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    return {
        "available": True,
        "recent_days": int(recent_days),
        "recent_matters": recent_matters,
        "recent_with_status": recent_with_status,
        "missing_after_grace": missing_after_grace,
    }


def _matter_live_status_coverage_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    recent_matters = metrics.get("recent_matters") or 0
    if not recent_matters:
        return []
    recent_with_status = metrics.get("recent_with_status") or 0
    coverage_pct = 100.0 * recent_with_status / recent_matters
    red_threshold = _env_threshold_float("CASEFORGE_CLIENTDB_LIVE_STATUS_COVERAGE_RED_PCT", 20.0)
    amber_threshold = _env_threshold_float("CASEFORGE_CLIENTDB_LIVE_STATUS_COVERAGE_AMBER_PCT", 60.0)
    if coverage_pct >= amber_threshold:
        return []
    severity = "red" if coverage_pct < red_threshold else "amber"
    recent_days = metrics.get("recent_days")
    missing_after_grace = metrics.get("missing_after_grace")
    writer_failing = missing_after_grace is None or missing_after_grace > 0
    return [
        _make_alert(
            key="clientdb:matter-live-status-coverage",
            severity=severity,
            category=HEALTH if writer_failing else HOUSEKEEPING,
            title="Recently opened matters are missing their live-status records",
            summary=(
                f"Only {recent_with_status}/{recent_matters} matters opened in the last "
                f"{recent_days} days ({coverage_pct:.1f}%) have a matter_live_status row -- "
                "CaseForge Monitor's obligation-aging board treats this table as truth."
            ),
            next_action=(
                "Check that clientdb_sql.upsert_matter_live_status can insert a new row on Postgres "
                "(its NOT NULL columns need values) and read the stderr of the intake-time seed, "
                "which swallows the error."
            ),
            metrics={
                "recent_matters": recent_matters,
                "recent_with_status": recent_with_status,
                "missing_after_grace": missing_after_grace,
                "coverage_pct": round(coverage_pct, 1),
                "recent_days": recent_days,
            },
        )
    ]


def _order_tag_gap_metrics() -> dict[str, Any]:
    try:
        import order_type_tags

        return {"available": True, **order_type_tags.find_gaps()}
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}


def _order_tag_gap_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    ids = [int(i) for i in metrics.get("matter_ids") or []]
    if not ids:
        return []
    return [
        _make_alert(
            key=f"clientdb:order-tag-gap:{','.join(str(i) for i in ids[:30])}",
            severity="red", category=HEALTH,
            title="referrer matters have order wording but no order tags and no review",
            summary=f"{len(ids)} matter(s) older than a day: " + ", ".join(str(i) for i in ids[:30]) + ".",
            next_action="Run order_type_tags.py --backfill (dry run first, then --apply): it records the orders and flags what the readers did not agree on.",
            metrics={"gaps": len(ids), "matter_ids": ids[:30]},
        )
    ]


def _duplicate_company_reference_metrics() -> dict[str, Any]:
    try:
        import clientdb_sql
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    holders: dict[str, set[int]] = {}
    try:
        with clientdb_sql.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT matter_id, upper(trim(company_reference)) FROM matters "
                "WHERE company_reference IS NOT NULL AND trim(company_reference) <> ''"
            )
            rows = list(cursor.fetchall())
            cursor.execute(
                "SELECT matter_id, upper(trim(ref_value_normalised)) FROM matter_references "
                "WHERE ref_type IN ('company_ref', 'company') AND ref_value_normalised IS NOT NULL "
                "AND trim(ref_value_normalised) <> ''"
            )
            rows.extend(cursor.fetchall())
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    for matter_id, ref in rows:
        if matter_id is None or not ref:
            continue
        holders.setdefault(str(ref), set()).add(int(matter_id))
    groups = sorted(sorted(mids) for mids in holders.values() if len(mids) > 1)
    return {"available": True, "duplicate_references": len(groups), "matter_groups": groups}


def _duplicate_company_reference_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    groups = [list(g) for g in metrics.get("matter_groups") or [] if len(g) > 1]
    if not groups:
        return []
    shape = ",".join("+".join(str(mid) for mid in g) for g in groups)
    return [
        _make_alert(
            key=f"clientdb:duplicate-company-reference:{shape}",
            severity="amber",
            title="A company reference is held by more than one matter",
            summary=(
                f"{len(groups)} company reference(s) shared between matters: "
                + "; ".join("matters " + " and ".join(str(mid) for mid in g) for g in groups)
                + "."
            ),
            next_action=(
                "Decide from the notice of acting or court papers which matter rightly holds each "
                "reference, then correct the other with matter_gap_proposals.py's "
                "replace_company_reference (logged and revertible). issue."
            ),
            metrics={"duplicate_references": len(groups), "matter_groups": groups},
        )
    ]


_MATTER_FOLDER_COVERAGE_GAP_CACHE_HOURS_DEFAULT = 1.0


def _matter_folder_coverage_gap_cache_path(telemetry_root: Path | None) -> Path | None:
    if telemetry_root is None:
        return None
    return Path(telemetry_root) / "matter-folder-coverage-gap-cache.json"


def _matter_folder_coverage_gap_metrics(
    *, now: dt.datetime, telemetry_root: Path | None = None,
) -> dict[str, Any]:
    cache_path = _matter_folder_coverage_gap_cache_path(telemetry_root)
    if cache_path is not None:
        cached, _err = _read_json_file(cache_path)
        computed_at = str(cached.get("computed_at") or "")
        age_minutes = _age_minutes_from_iso(computed_at, now=now)
        ttl_minutes = _env_threshold_float(
            "CASEFORGE_MATTER_FOLDER_COVERAGE_GAP_CACHE_HOURS",
            _MATTER_FOLDER_COVERAGE_GAP_CACHE_HOURS_DEFAULT,
        ) * 60
        if cached.get("available") and age_minutes is not None and age_minutes < ttl_minutes:
            result = dict(cached)
            result["cache_age_minutes"] = age_minutes
            result["from_cache"] = True
            return result

    result = _scan_matter_folder_coverage_gap()
    if cache_path is not None and result.get("available"):
        try:
            to_write = dict(result)
            to_write["computed_at"] = now.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            from atomic_json import atomic_write_json
            atomic_write_json(cache_path, to_write)
        except OSError:
            pass
    result["from_cache"] = False
    return result


def _scan_matter_folder_coverage_gap() -> dict[str, Any]:
    try:
        import graph_index
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    roots: list[tuple[str, str]] = [(graph_index.LIVE_BASE, name) for name in graph_index.ROOTS]
    roots += [(base, name) for name, base in graph_index.EXTRA_ROOTS.items()]

    try:
        with ops_db.connect() as conn:
            covered = {
                str(row[0] or "").strip().rstrip("/").lower()
                for row in conn.execute("SELECT folder_path FROM matter_onedrive_roots").fetchall()
                if row[0]
            }

            def is_covered(path: str) -> bool:
                p = str(path or "").strip().rstrip("/").lower()
                return any(p == c or p.startswith(c + "/") for c in covered)

            def folders_by_parent(parent_item_id: str) -> list[tuple[str, str, int]]:
                rows = conn.execute(
                    "SELECT item_id, path, COALESCE(size_bytes, 0) FROM onedrive_items "
                    "WHERE parent_item_id = ? AND item_type = 'folder' AND deleted_at_utc IS NULL",
                    (parent_item_id,),
                ).fetchall()
                return [(str(r[0]), str(r[1]), int(r[2] or 0)) for r in rows]

            per_root_gap: dict[str, int] = {}
            for base, root_name in roots:
                root_path = f"{base}/{root_name}"
                root_row = conn.execute(
                    "SELECT item_id FROM onedrive_items WHERE path = ? COLLATE NOCASE AND item_type = 'folder' "
                    "AND deleted_at_utc IS NULL LIMIT 1",
                    (root_path,),
                ).fetchone()
                if not root_row:
                    continue
                gap_bytes = 0
                for _child_id, child_path, child_size in folders_by_parent(str(root_row[0])):
                    grandchildren = folders_by_parent(_child_id)
                    targets = grandchildren or [(_child_id, child_path, child_size)]
                    for _t_id, target_path, target_size in targets:
                        if is_covered(target_path):
                            continue
                        gap_bytes += target_size
                if gap_bytes > 0:
                    per_root_gap[root_name] = gap_bytes
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    return {
        "available": True,
        "roots_scanned": len(roots),
        "total_uncovered_bytes": sum(per_root_gap.values()),
        "per_root_uncovered_bytes": per_root_gap,
    }


IN_SCOPE_BOOKS = ("Clients - NMO-CAO", "Clients-Robin", "Clients - Jordan", "Clients - CU", "Clients - Sam")


def in_scope_book_names() -> list[str]:
    raw = os.environ.get("CASEFORGE_MATTER_FOLDER_SCOPE_BOOKS", "")
    return [name.strip() for name in raw.split(",") if name.strip()] or list(IN_SCOPE_BOOKS)


def _in_scope_books() -> set[str]:
    return {name.casefold() for name in in_scope_book_names()}


def _matter_folder_coverage_gap_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    all_roots = metrics.get("per_root_uncovered_bytes")
    if isinstance(all_roots, dict):
        scope = _in_scope_books()
        per_root = {k: v for k, v in all_roots.items() if str(k).strip().casefold() in scope}
        total_bytes = sum(per_root.values())
        out_of_scope_bytes = sum(v for k, v in all_roots.items() if k not in per_root)
    else:
        per_root = {}
        total_bytes = metrics.get("total_uncovered_bytes") or 0
        out_of_scope_bytes = 0
    total_gb = total_bytes / 1e9
    amber_at = _env_threshold_float("CASEFORGE_MATTER_FOLDER_COVERAGE_GAP_AMBER_GB", 2.0)
    if total_gb < amber_at:
        return []
    severity = "amber"
    worst_root_count = sum(1 for v in per_root.values() if v > 0)
    return [
        _make_alert(
            key="graph-index:matter-folder-coverage-gap",
            severity=severity,
            title="Some indexed folders are not linked to a matter",
            summary=(
                f"~{total_gb:.1f}GB across {worst_root_count} in-scope book(s) has no "
                "matter_onedrive_roots row -- invisible to content-RAG, agwu lookup, "
                "and folder-permission logic."
            ),
            next_action=(
                "Run tools/rag/seed_extra_matter_roots.py --dry-run for buckets with no "
                "caseforge-clientdb matter, or check graph_index.py's SQL reconciliation for "
                "family-law roots (NMO-CAO/Care-Proceedings/staff folders) -- see "
                "per_root_uncovered_gb below for which root(s)."
            ),
            metrics={
                "total_uncovered_gb": round(total_gb, 1),
                "out_of_scope_uncovered_gb": round(out_of_scope_bytes / 1e9, 1),
                "roots_with_gap": worst_root_count,
                "roots_scanned": metrics.get("roots_scanned"),
                "per_root_uncovered_gb": {k: round(v / 1e9, 1) for k, v in per_root.items()},
            },
        )
    ]


BROKEN_DOWNLOADS_REPORT = "broken-downloads.json"
BROKEN_DOWNLOADS_STALE_HOURS = 36
BROKEN_DOWNLOADS_TITLE_IDS = 12


def _broken_downloads_metrics(telemetry_root: Path | None, *, now: dt.datetime) -> dict[str, Any]:
    if telemetry_root is None:
        return {"available": False, "never_existed": True, "skipped": True}
    path = Path(telemetry_root) / BROKEN_DOWNLOADS_REPORT
    if not path.exists():
        return {"available": False, "never_existed": True}
    report, error = _read_json_file(path)
    if error or not report.get("available"):
        return {"available": False, "error": error or str(report.get("error") or "report says unavailable")}
    age_minutes = _age_minutes_from_iso(str(report.get("computed_at") or ""), now=now)
    return {
        "available": True,
        "age_hours": None if age_minutes is None else round(age_minutes / 60, 1),
        "window_days": report.get("window_days"),
        "checked": _safe_int(report.get("checked")),
        "unchecked": _safe_int(report.get("unchecked")),
        "broken_count": _safe_int(report.get("broken_count")),
        "unmatched_count": _safe_int(report.get("unmatched_count")),
        "matter_ids": [str(m) for m in (report.get("matter_ids") or [])],
        "by_reason": _safe_dict(report.get("by_reason")),
        "truncated": bool(report.get("truncated")),
    }


def _broken_downloads_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("never_existed") or metrics.get("skipped"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="documents:broken-downloads-unavailable",
                severity="amber",
                title="The broken-downloads check could not produce a report",
                summary=f"The nightly check's report is unreadable or says it failed: {metrics.get('error')}.",
                next_action="Run tools/monitoring/broken_downloads_check.py --dry-run on the box and read its error.",
            )
        ]
    alerts: list[dict[str, Any]] = []
    age_hours = metrics.get("age_hours")
    if age_hours is None or age_hours > BROKEN_DOWNLOADS_STALE_HOURS:
        alerts.append(
            _make_alert(
                key="documents:broken-downloads-stale",
                severity="amber",
                title="The broken-downloads check has not run recently",
                summary=f"Its report is {'of unknown age' if age_hours is None else f'{age_hours:.0f} hours old'}; it should refresh nightly.",
                next_action="Check systemctl status caseforge-broken-downloads.timer and journalctl -u caseforge-broken-downloads.service.",
            )
        )
    count = metrics.get("broken_count") or 0
    if count:
        ids = metrics.get("matter_ids") or []
        shown = ids[:BROKEN_DOWNLOADS_TITLE_IDS]
        more = len(ids) - len(shown)
        where = ", ".join(shown) + (f" and {more} more" if more > 0 else "")
        unmatched = metrics.get("unmatched_count") or 0
        if unmatched:
            where = (where + "; " if where else "") + f"{unmatched} with no matter"
        window = metrics.get("window_days")
        reasons = ", ".join(f"{k} {v}" for k, v in sorted((metrics.get("by_reason") or {}).items()))
        alerts.append(
            _make_alert(
                key="documents:broken-downloads",
                severity="amber",
                title=f"{count} empty or broken document(s) filed in the last {window} days: matters {where}",
                summary=(
                    f"{count} PDF or Word file(s) under 2 KB in the in-scope books are empty or not a valid file ({reasons})."
                    + (" Some candidates were not checked this run." if metrics.get("truncated") or metrics.get("unchecked") else "")
                ),
                next_action=(
                    "Open each matter named in the title and re-file the document. "
                    "The report is telemetry/broken-downloads.json (counts and matter ids only)."
                ),
                metrics={k: metrics.get(k) for k in ("broken_count", "unmatched_count", "matter_ids", "by_reason", "window_days")},
            )
        )
    return alerts


COURT_WS_REPORT = "court-ws-signature.json"
COURT_WS_STALE_MINUTES = 40


def _court_ws_signature_metrics(telemetry_root: Path | None, *, now: dt.datetime) -> dict[str, Any]:
    if telemetry_root is None:
        return {"available": False, "never_existed": True, "skipped": True}
    path = Path(telemetry_root) / COURT_WS_REPORT
    if not path.exists():
        return {"available": False, "never_existed": True}
    report, error = _read_json_file(path)
    if error or not report.get("available"):
        return {"available": False, "error": error or str(report.get("error") or "report says unavailable")}
    age_minutes = _age_minutes_from_iso(str(report.get("computed_at") or ""), now=now)
    return {
        "available": True,
        "age_minutes": age_minutes,
        "court_messages": _safe_int(report.get("court_messages")),
        "statements_checked": _safe_int(report.get("statements_checked")),
        "unverifiable": _safe_int(report.get("unverifiable")),
        "fetch_failures": _safe_int(report.get("fetch_failures")),
        "open": [f for f in (report.get("open") or []) if isinstance(f, dict)],
    }


def _court_ws_signature_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("never_existed") or metrics.get("skipped"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="documents:court-ws-check-unavailable",
                severity="amber",
                title="The court-email signature check could not produce a report",
                summary=f"Its report is unreadable or says it failed: {metrics.get('error')}.",
                next_action="Run tools/monitoring/court_ws_signature_check.py --dry-run on the box and read its error.",
            )
        ]
    alerts: list[dict[str, Any]] = []
    limit = _env_threshold("CASEFORGE_COURT_WS_STALE_MINUTES", COURT_WS_STALE_MINUTES)
    age = metrics.get("age_minutes")
    if age is None or age > limit:
        alerts.append(
            _make_alert(
                key="documents:court-ws-check-stale",
                severity="amber",
                title="The court-email signature check has not run recently",
                summary=f"Its report is {'of unknown age' if age is None else f'{age} minutes old'}; it should refresh every ten minutes.",
                next_action="Check systemctl status ikenga-court-ws-check.timer and journalctl -u ikenga-court-ws-check.service.",
            )
        )
    for finding in metrics.get("open") or []:
        where = f"matter {finding.get('matter_id')}" if finding.get("matter_id") else f"a matter not matched (ref {str(finding.get('id'))[:8]})"
        alerts.append(
            _make_alert(
                key=f"documents:court-ws-unsigned:{finding.get('id')}",
                severity="red",
                title=f"An unsigned witness statement was emailed to a court: {where}",
                summary=(
                    f"The statement attached to an email sent to a court at {finding.get('sent_utc')} (UTC) is not signed "
                    f"({finding.get('reason')}), and no signed copy has been sent to that court since."
                ),
                next_action=(
                    "Send the court the signed statement now. This clears by itself once a signed copy is emailed to the same court. "
                    "If the signed copy went by post or through the portal, press Dealt with."
                ),
                metrics={"matter_id": finding.get("matter_id"), "sent_utc": finding.get("sent_utc"), "reason": finding.get("reason")},
            )
        )
    return alerts


def _package_floor_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return [
            _make_alert(
                key="packages:check-unavailable",
                severity="amber",
                title="The installed Python packages could not be compared with requirements.txt",
                summary=f"The check failed: {metrics.get('error')}.",
                next_action="Run pip3 install --dry-run -r requirements.txt on the box: it lists what is missing or too old.",
            )
        ]
    short = metrics.get("short") or []
    if not short:
        return []
    named = ", ".join(row["name"] for row in short[:6]) + (f" and {len(short) - 6} more" if len(short) > 6 else "")
    return [
        _make_alert(
            key="packages:below-requirements",
            severity="amber",
            title=f"{len(short)} Python package(s) are older than requirements.txt asks for, or missing: {named}",
            summary="; ".join(f"{row['name']} {row['installed']} (wants {row['wanted']})" for row in short),
            next_action=(
                "A deploy does not install packages. On the box run pip3 install --dry-run -r requirements.txt, read what it would change, "
                "then install and restart the Python services."
            ),
            metrics={"count": len(short), "packages": short},
        )
    ]


NUDGES_REPORT = "nudges.json"
NUDGES_STALE_HOURS = 80
_NUDGE_RULE_WORDS = {"statement_unanswered": "statement", "statement_first_overdue": "first statement", "final_hearing_bundle": "final hearing bundle", "signing_loa_ws": "signing", "signing_ccl": "CCL"}


def _nudges_metrics(telemetry_root: Path | None, *, now: dt.datetime) -> dict[str, Any]:
    if telemetry_root is None:
        return {"available": False, "never_existed": True, "skipped": True}
    path = Path(telemetry_root) / NUDGES_REPORT
    if not path.exists():
        return {"available": False, "never_existed": True}
    report, error = _read_json_file(path)
    if error or not report.get("available"):
        return {"available": False, "error": error or str(report.get("error") or "report says unavailable")}
    age_minutes = _age_minutes_from_iso(str(report.get("computed_at") or ""), now=now)
    return {
        "available": True,
        "age_hours": None if age_minutes is None else round(age_minutes / 60, 1),
        "sources_ok": _safe_dict(report.get("sources_ok")),
        "open": {str(k): _safe_int(v) for k, v in _safe_dict(report.get("open")).items()},
        "failed": _safe_int(report.get("failed")),
        "over_cap": _safe_int(report.get("over_cap")),
    }


def _nudges_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("never_existed") or metrics.get("skipped"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="nudges:unavailable", severity="amber", category=HOUSEKEEPING,
                title="The chase to-do check could not produce a report",
                summary=f"Its report is unreadable or says it failed: {metrics.get('error')}.",
                next_action="Run tools/todos/nudges.py --dry-run on the box and read its error.",
            )
        ]
    alerts: list[dict[str, Any]] = []
    age_hours = metrics.get("age_hours")
    if age_hours is None or age_hours > NUDGES_STALE_HOURS:
        alerts.append(
            _make_alert(
                key="nudges:stale", severity="amber", category=HOUSEKEEPING,
                title="The chase to-do check has not run recently",
                summary=f"Its report is {'of unknown age' if age_hours is None else f'{age_hours:.0f} hours old'}; it should refresh each weekday.",
                next_action="Check systemctl status misc-nudge-engine.timer and journalctl -u misc-nudge-engine.service.",
            )
        )
    down = sorted(name for name, good in _safe_dict(metrics.get("sources_ok")).items() if not good)
    if down or metrics.get("failed"):
        alerts.append(
            _make_alert(
                key="nudges:source-unavailable", severity="amber", category=HOUSEKEEPING,
                title="The chase to-do check could not read a source or make a to-do",
                summary=(
                    f"Sources that could not be read: {', '.join(down) or 'none'}; to-dos that failed: {metrics.get('failed') or 0}. "
                    "Nothing is closed on a source that could not be read."
                ),
                next_action="Run tools/todos/nudges.py --dry-run on the box and read what it reports.",
            )
        )
    open_by_rule = {k: v for k, v in (metrics.get("open") or {}).items() if v}
    if open_by_rule:
        total = sum(open_by_rule.values())
        parts = ", ".join(f"{_NUDGE_RULE_WORDS.get(k, k)} {v}" for k, v in sorted(open_by_rule.items()))
        alerts.append(
            _make_alert(
                key="nudges:open", severity="info", category=HOUSEKEEPING,
                title=f"{total} chase to-do(s) open: {parts}",
                summary=f"{total} matter(s) have waited too long on someone else and have a chase to-do open on the Today screen.",
                next_action="Nothing to run. The to-dos close themselves when the awaited thing arrives.",
                metrics={"open": open_by_rule},
            )
        )
    return alerts


def _graph_index_refresh_running() -> bool:
    import fcntl

    root = Path(os.environ.get("CASEFORGE_TELEMETRY_ROOT") or DEFAULT_TELEMETRY_ROOT)
    try:
        fd = os.open(root / "graph-index-refresh.lock", os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _scan_configured_roots_missing() -> dict[str, Any]:
    if _graph_index_refresh_running():
        return {"available": False, "error": "index refresh in progress"}
    try:
        import graph_index
        import graph_files
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    wanted: dict[str, str] = {}
    for name in [*graph_index.ROOTS, *graph_files.LIVE_ROOT_LABELS]:
        wanted.setdefault(f"{graph_index.LIVE_BASE}/{name}", name)
    for name, base in graph_index.EXTRA_ROOTS.items():
        wanted.setdefault(f"{base}/{name}", name)

    try:
        with ops_db.connect() as conn:
            missing: dict[str, str | None] = {}
            for path, name in wanted.items():
                present = conn.execute(
                    "SELECT 1 FROM onedrive_items WHERE path = ? COLLATE NOCASE "
                    "AND item_type = 'folder' AND deleted_at_utc IS NULL LIMIT 1",
                    (path,),
                ).fetchone()
                if present:
                    continue
                moved = conn.execute(
                    "SELECT path FROM onedrive_items WHERE name = ? COLLATE NOCASE "
                    "AND item_type = 'folder' AND deleted_at_utc IS NULL LIMIT 1",
                    (name,),
                ).fetchone()
                parent = None
                if moved and moved[0]:
                    parts = str(moved[0]).rstrip("/").split("/")
                    parent = parts[-2] if len(parts) >= 2 else None
                missing[name] = parent
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}

    if len(missing) >= len(wanted):
        return {"available": False, "error": "index holds none of the configured roots"}
    return {"available": True, "roots_checked": len(wanted), "missing": missing}


def _configured_roots_missing_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    missing = metrics.get("missing") or {}
    if not missing:
        return []
    moved = {name: parent for name, parent in missing.items() if parent}
    return [
        _make_alert(
            key="graph-index:configured-root-missing",
            severity="red",
            title="A configured live root is not at its configured path",
            summary=(
                f"{len(missing)} configured root(s) missing from the index at their "
                f"configured path; {len(moved)} still indexed under a different parent. "
                "Every pipeline hard-coding the old path fails on each run."
            ),
            next_action=(
                "Ask the owner whether the move was deliberate. If not, move the folder "
                "back by hand; if so, update the path constants (grep the root name) "
                "and graph_index.ROOTS in one change."
            ),
            metrics={
                "roots_checked": metrics.get("roots_checked"),
                "missing_roots": sorted(missing),
                "moved_to_parent": moved,
            },
        )
    ]


_STALE_MATTER_FOLDER_CACHE_HOURS_DEFAULT = 1.0


def _stale_matter_folder_cache_path(telemetry_root: Path | None) -> Path | None:
    if telemetry_root is None:
        return None
    return Path(telemetry_root) / "stale-matter-folders-cache.json"


def _stale_matter_folder_metrics(
    *, now: dt.datetime, telemetry_root: Path | None = None,
) -> dict[str, Any]:
    cache_path = _stale_matter_folder_cache_path(telemetry_root)
    if cache_path is not None:
        cached, _err = _read_json_file(cache_path)
        age_minutes = _age_minutes_from_iso(str(cached.get("computed_at") or ""), now=now)
        ttl_minutes = _env_threshold_float(
            "CASEFORGE_STALE_MATTER_FOLDER_CACHE_HOURS", _STALE_MATTER_FOLDER_CACHE_HOURS_DEFAULT
        ) * 60
        if cached.get("available") and age_minutes is not None and age_minutes < ttl_minutes:
            result = dict(cached)
            result["cache_age_minutes"] = age_minutes
            result["from_cache"] = True
            return result

    result = _scan_stale_matter_folders()
    if cache_path is not None and result.get("available"):
        try:
            to_write = dict(result)
            to_write["computed_at"] = now.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            from atomic_json import atomic_write_json
            atomic_write_json(cache_path, to_write)
        except OSError:
            pass
    result["from_cache"] = False
    return result


def _scan_stale_matter_folders() -> dict[str, Any]:
    try:
        import graph_index

        rows = graph_index._load_sql_matter_rows()
        items = ops_db.list_onedrive_folders()
        report = graph_index.stale_matter_folder_report(rows, items)
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    return {
        "available": True,
        "matters_scanned": len(rows),
        "stale_total": report["stale_total"],
        "auto_repairable": report["auto_repairable"],
        "needs_review": report["needs_review"],
        "needs_review_by_root": report["needs_review_by_root"],
    }


def _stale_matter_folder_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    needs_review = int(metrics.get("needs_review") or 0)
    amber_at = _env_threshold_float("CASEFORGE_STALE_MATTER_FOLDER_AMBER_COUNT", 1.0)
    red_at = _env_threshold_float("CASEFORGE_STALE_MATTER_FOLDER_RED_COUNT", 25.0)
    if needs_review < amber_at:
        return []
    by_root = metrics.get("needs_review_by_root") or {}
    return [
        _make_alert(
            key="graph-index:stale-matter-folders",
            severity="red" if needs_review >= red_at else "amber",
            title="Matters whose recorded folder no longer exists",
            summary=(
                f"{needs_review} active matter(s) record a folder that is not in the OneDrive index "
                "and cannot be repaired automatically, so their Statement of Service "
                "and Legal aid panels will not load."
            ),
            next_action=(
                "Run python3 tools/graph_index.py stale-folders for the matter ids, find each folder's "
                "current location, and correct matters.live_matter_folder. Check the retention rule "
                "before treating a folder in a deletion staging area as safe to lose."
            ),
            metrics={
                "needs_review": needs_review,
                "auto_repairable": int(metrics.get("auto_repairable") or 0),
                "stale_total": int(metrics.get("stale_total") or 0),
                "matters_scanned": metrics.get("matters_scanned"),
                "needs_review_by_root": dict(by_root),
            },
        )
    ]


def _intern_qa_feedback_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    path = telemetry_root / "intern-qa-feedback.jsonl"
    if not path.exists():
        return {"available": False, "never_existed": True}
    try:
        from graph_mail_safe_ops import _read_jsonl_tail

        newest = _read_jsonl_tail(path, limit=1)
        cutoff_iso = (now.astimezone(dt.timezone.utc) - dt.timedelta(hours=24)).isoformat().replace("+00:00", "Z")
        window = _read_jsonl_tail(path, since=cutoff_iso)
    except Exception:
        return {"available": False, "never_existed": False}

    feedback_24h = len(window)
    up_24h = sum(1 for row in window if row.get("verdict") == "up")
    down_24h = sum(1 for row in window if row.get("verdict") == "down")

    newest_ts = str(newest[0].get("ts") or "") if newest else ""
    newest_age_days: float | None = None
    if newest_ts:
        parsed = parse_iso(newest_ts)
        if parsed is not None:
            newest_age_days = (now.astimezone(dt.timezone.utc) - parsed).total_seconds() / 86400.0

    return {
        "available": True,
        "never_existed": False,
        "feedback_24h": feedback_24h,
        "up_24h": up_24h,
        "down_24h": down_24h,
        "has_records": bool(newest_ts),
        "newest_age_days": newest_age_days,
    }


def _intern_qa_feedback_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if metrics.get("never_existed"):
        return []
    if not metrics.get("available"):
        return [
            _make_alert(
                key="intern-qa-feedback:unavailable",
                severity="amber",
                title="Intern Q&A feedback log could not be read",
                summary="telemetry/intern-qa-feedback.jsonl exists but could not be read on this host.",
                next_action="Check the file's permissions and disk state; re-run the supervisor.",
            )
        ]

    feedback_24h = metrics.get("feedback_24h")
    down_24h = metrics.get("down_24h")
    if not (isinstance(feedback_24h, int) and isinstance(down_24h, int)):
        return []

    min_volume = _env_threshold("CASEFORGE_INTERN_FEEDBACK_MIN_VOLUME", 5)
    down_rate_threshold = _env_threshold("CASEFORGE_INTERN_FEEDBACK_DOWN_RATE_ALERT", 40)
    if feedback_24h < min_volume:
        return []
    down_rate = round(100.0 * down_24h / feedback_24h, 1)
    if down_rate <= down_rate_threshold:
        return []
    return [
        _make_alert(
            key="intern-qa-feedback:down-rate",
            severity="amber",
            title="CaseForge Intern thumbs-down rate above threshold",
            summary=(
                f"{down_24h}/{feedback_24h} feedback submissions in the last 24h were thumbs-down "
                f"({down_rate}%, threshold {down_rate_threshold}%)."
            ),
            next_action="Spot-check telemetry/intern-qa-feedback.jsonl's recent comments for a pattern.",
            metrics={"feedback_24h": feedback_24h, "down_24h": down_24h, "down_rate_pct": down_rate},
        )
    ]


def _repo_maintenance_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    specs = {
        "cleanup": telemetry_root / "repo-maintenance-cleanup.json",
        "pii": telemetry_root / "repo-maintenance-pii.json",
        "doc_discipline": telemetry_root / "repo-maintenance-discipline.json",
        "model_policy_drift": telemetry_root / "repo-maintenance-model-drift.json",
        "zero_byte": telemetry_root / "repo-maintenance-zero-byte.json",
        "agent_friction": telemetry_root / "repo-maintenance-agent-friction.json",
    }
    reports: dict[str, dict[str, Any]] = {}
    for name, path in specs.items():
        payload, error = _read_json_file(path)
        generated = str(payload.get("generated_at") or payload.get("created_utc") or payload.get("timestamp") or "")
        age = _age_minutes_from_iso(generated, now=now)
        if age is None:
            age = _file_age_minutes(path, now=now)
        reports[name] = {
            "available": bool(payload) and not error,
            "error": error,
            "generated_at": generated,
            "age_minutes": age,
            "issue_count": _safe_int(payload.get("issue_count")),
            "candidate_count": _safe_int(payload.get("candidate_count")),
            "error_count": len(list(payload.get("errors") or [])) if isinstance(payload.get("errors"), list) else 0,
        }
    return {"reports": reports}


def _repo_maintenance_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    reports = _safe_dict(metrics.get("reports"))
    missing = [name for name, report in reports.items() if isinstance(report, dict) and not report.get("available")]
    stale = [
        name
        for name, report in reports.items()
        if isinstance(report, dict) and isinstance(report.get("age_minutes"), int) and int(report["age_minutes"]) > 36 * 60
    ]
    alerts: list[dict[str, Any]] = []
    if missing or stale:
        severity, note = _staleness_alert_severity("repo-maintenance")
        alerts.append(
            _make_alert(
                key=f"repo-maintenance:freshness:{','.join(missing)}:{','.join(stale)}",
                severity=severity,
                title="Repository maintenance reports are missing or stale",
                summary=(
                    "Missing reports: "
                    + (", ".join(missing) if missing else "none")
                    + "; stale reports: "
                    + (", ".join(stale) if stale else "none")
                    + "."
                    + note
                ),
                next_action="Run the managed maintenance wrapper or check its nightly cron entry.",
                metrics={"missing": missing, "stale": stale},
            )
        )

    issue_reports = {
        name: report
        for name, report in reports.items()
        if isinstance(report, dict)
        and (_safe_int(report.get("issue_count")) or _safe_int(report.get("error_count")))
    }
    if issue_reports:
        pii_issues = _safe_int(_safe_dict(issue_reports.get("pii")).get("issue_count"))
        total_issues = sum(_safe_int(report.get("issue_count")) for report in issue_reports.values())
        severity = "amber" if pii_issues else backlog_severity(total_issues)
        bits = [
            f"{name}: issues={_safe_int(report.get('issue_count'))}, errors={_safe_int(report.get('error_count'))}"
            for name, report in issue_reports.items()
        ]
        alerts.append(
            _make_alert(
                key="repo-maintenance:findings:" + ":".join(sorted(issue_reports)),
                severity=severity,
                kind="backlog",
                title="Repository maintenance has findings",
                summary="Latest repository maintenance findings: " + "; ".join(bits) + ".",
                next_action="Review the maintenance reports before changing docs, agent instructions, or tracked files.",
                metrics={name: {"issue_count": _safe_int(report.get("issue_count")), "error_count": _safe_int(report.get("error_count"))} for name, report in issue_reports.items()},
            )
        )
    return alerts


SCHEMA_AUDIT_REPORT = "clientdb-schema-audit.json"
SCHEMA_AUDIT_LOG = "repo-maintenance.log"
SCHEMA_AUDIT_STALE_DAYS = 3
SCHEMA_AUDIT_LOG_TAIL_BYTES = 262_144


def _schema_audit_last_outcome(log_path: Path) -> str:
    try:
        with log_path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - SCHEMA_AUDIT_LOG_TAIL_BYTES))
            tail = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    outcome = ""
    for line in tail.splitlines():
        if "client DB schema audit FAILED" in line:
            outcome = "failed"
        elif "client DB schema audit complete" in line:
            outcome = "complete"
    return outcome


def _schema_audit_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    report_path = telemetry_root / SCHEMA_AUDIT_REPORT
    payload, error = _read_json_file(report_path)
    raw_findings = payload.get("findings") if payload else None
    findings = [item for item in raw_findings if isinstance(item, dict)] if isinstance(raw_findings, list) else []
    high = [str(item.get("code") or "unknown") for item in findings if str(item.get("severity")) == "high"]
    return {
        "report_present": error != "missing",
        "report_error": "" if error in ("", "missing") else "unreadable",
        "age_minutes": _file_age_minutes(report_path, now=now),
        "finding_count": len(findings),
        "high_finding_codes": sorted(set(high)),
        "last_run_outcome": _schema_audit_last_outcome(telemetry_root / SCHEMA_AUDIT_LOG),
    }


TELEGRAM_SILENT_HOURS = 6
TELEGRAM_STATE_NAME = "ops-supervisor-telegram-state.json"


def _telegram_silent_alerts(telemetry_base: Path | None, *, now: dt.datetime) -> list[dict[str, Any]]:
    if not telemetry_base:
        return []
    try:
        state = json.loads((Path(telemetry_base) / TELEGRAM_STATE_NAME).read_text(encoding="utf-8"))
        since = dt.datetime.fromisoformat(str(state.get("silent_since_utc") or "").replace("Z", "+00:00"))
    except (OSError, ValueError, AttributeError):
        return []
    if since.tzinfo is None:
        since = since.replace(tzinfo=dt.timezone.utc)
    hours = (now - since).total_seconds() / 3600
    if hours < TELEGRAM_SILENT_HOURS:
        return []
    return [
        _make_alert(
            key="telegram:paging-silent",
            severity="red",
            title="Telegram paging has not worked for hours",
            summary=f"ops_supervisor_notify could not reach Telegram for {int(hours)} h (not configured, or sends failing), so red alerts are not being texted.",
            next_action="Check the Telegram bot token and chat id in Key Vault and run tools/monitoring/ops_supervisor_notify.py by hand.",
            metrics={"silent_hours": int(hours)},
        )
    ]


def _schema_audit_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    severity, note = _staleness_alert_severity("repo-maintenance")
    alerts: list[dict[str, Any]] = []
    failed = metrics.get("last_run_outcome") == "failed"
    if failed:
        alerts.append(
            _make_alert(
                key="clientdb-schema-audit:failed",
                severity=severity,
                title="Client DB schema audit is failing",
                summary="The latest nightly run of the client DB schema audit exited non-zero, so no new report was written." + note,
                next_action="Run tools/sql/clientdb_schema_audit.py --json by hand on the owning host and read the error.",
            )
        )
    age = metrics.get("age_minutes")
    if metrics.get("report_present") and isinstance(age, int) and age > SCHEMA_AUDIT_STALE_DAYS * 24 * 60 and not failed:
        alerts.append(
            _make_alert(
                key="clientdb-schema-audit:stale",
                severity=severity,
                title="Client DB schema audit report is stale",
                summary=f"telemetry/{SCHEMA_AUDIT_REPORT} is {age // (24 * 60)} days old (limit {SCHEMA_AUDIT_STALE_DAYS})." + note,
                next_action="Check the repo-maintenance cron entry and telemetry/repo-maintenance.log.",
                metrics={"age_minutes": age},
            )
        )
    if metrics.get("report_error"):
        alerts.append(
            _make_alert(
                key="clientdb-schema-audit:unreadable",
                severity=severity,
                title="Client DB schema audit report is unreadable",
                summary=f"telemetry/{SCHEMA_AUDIT_REPORT} exists but is not valid JSON." + note,
                next_action="Re-run the audit and check disk state.",
            )
        )
    codes = list(metrics.get("high_finding_codes") or [])
    if codes:
        alerts.append(
            _make_alert(
                key="clientdb-schema-audit:drift",
                severity="amber",
                title="Client DB schema audit reports high-severity findings",
                summary=f"{len(codes)} high-severity finding code(s): {', '.join(codes)}.",
                next_action=f"Read the finding titles in telemetry/{SCHEMA_AUDIT_REPORT} and act on the recommendations.",
                metrics={"codes": codes},
            )
        )
    return alerts


LIVE_DEMO_UNITS = {"live": "caseforge-client-viewer", "demo": "caseforge-client-viewer-demo"}
LIVE_DEMO_AMBER_MINUTES = 30
LIVE_DEMO_RED_MINUTES = 24 * 60
LIVE_DEMO_STATE = "live-demo-sync.json"
LIVE_DEMO_HTTP_TIMEOUT_SECONDS = 3


def _unit_base_url(unit: str, *, units_dir: Path | None = None) -> str:
    override = os.getenv(f"CASEFORGE_OPS_{'LIVE' if unit == LIVE_DEMO_UNITS['live'] else 'DEMO'}_CRM_URL", "").strip()
    if override:
        return override.rstrip("/")
    path = (units_dir or REPO_ROOT / "deploy" / "systemd") / f"{unit}.service"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    exec_line = next((ln for ln in text.splitlines() if ln.startswith("ExecStart=")), "")
    host = re.search(r"-H ([^\s'\"]+)", exec_line)
    port = re.search(r"-p (\d+)", exec_line)
    return f"http://{host.group(1)}:{port.group(1)}" if host and port else ""


def _fetch_served_commit(base_url: str) -> str:
    if not base_url:
        return ""
    try:
        with urllib.request.urlopen(f"{base_url}/api/version", timeout=LIVE_DEMO_HTTP_TIMEOUT_SECONDS) as response:
            commit = json.loads(response.read().decode("utf-8")).get("commit")
    except (OSError, ValueError, AttributeError):
        return ""
    return commit if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) else ""


def _live_demo_sync_metrics(
    telemetry_root: Path | None,
    *,
    now: dt.datetime,
    repo_root: Path | None = None,
    fetch: Any = None,
) -> dict[str, Any]:
    metrics: dict[str, Any] = {"available": False, "differs": False, "differing_minutes": None}
    root = Path(repo_root) if repo_root else REPO_ROOT
    git_dir = _git_output(root, "rev-parse", "--absolute-git-dir", timeout=5)
    if not git_dir or telemetry_root is None or not (Path(git_dir) / DEPLOY_MARKER_NAME).exists():
        return metrics
    getter = fetch or _fetch_served_commit
    live = getter(_unit_base_url(LIVE_DEMO_UNITS["live"], units_dir=root / "deploy" / "systemd" if repo_root else None))
    demo = getter(_unit_base_url(LIVE_DEMO_UNITS["demo"], units_dir=root / "deploy" / "systemd" if repo_root else None))
    head = _git_output(root, "rev-parse", "HEAD", timeout=5) or ""
    metrics.update({"available": True, "live": live[:8], "demo": demo[:8], "checkout": head[:8]})
    state_path = Path(telemetry_root) / LIVE_DEMO_STATE
    if not (live and demo and live != demo):
        if live and demo:
            try:
                state_path.unlink()
            except OSError:
                pass
        return metrics
    since = None
    try:
        since = parse_iso(json.loads(state_path.read_text(encoding="utf-8")).get("differing_since", ""))
    except (OSError, ValueError, AttributeError):
        since = None
    if since is None or since > now:
        since = now
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            from atomic_json import atomic_write_json
            atomic_write_json(state_path, {"differing_since": since.strftime("%Y-%m-%dT%H:%M:%SZ")})
        except OSError:
            pass
    behind = [name for name, sha in (("live", live), ("demo", demo)) if head and sha != head]
    metrics.update({"differs": True, "differing_minutes": int((now - since).total_seconds() // 60), "behind_checkout": behind})
    return metrics


def _live_demo_sync_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available") or not metrics.get("differs"):
        return []
    minutes = metrics.get("differing_minutes") or 0
    if minutes < LIVE_DEMO_AMBER_MINUTES:
        return []
    severity = "red" if minutes >= LIVE_DEMO_RED_MINUTES else "amber"
    behind = metrics.get("behind_checkout") or []
    which = " and ".join(behind) if behind else "neither (both differ from each other only)"
    return [
        _make_alert(
            key=f"deploy:live-demo-sync:{severity}",
            severity=severity,
            title="The live CRM and the demo are on different builds",
            summary=(
                f"For about {minutes // 60} h {minutes % 60} min the live CRM has served {metrics.get('live')} and the demo "
                f"{metrics.get('demo')}; the checkout is {metrics.get('checkout')}. Behind the checkout: {which}."
            ),
            next_action=(
                "Read the production deploy job's log for a failed rebuild (it prints 'kept on previous build' for a unit it "
                "did not rebuild, and DIFFERS for one that came up on the wrong commit), fix it, then run "
                "the deploy script."
            ),
            metrics={k: metrics.get(k) for k in ("live", "demo", "checkout", "differing_minutes")},
        )
    ]


DEPLOY_MARKER_NAME = "caseforge-deployed-sha"
DEPLOY_DRIFT_AMBER_HOURS = 26
DEPLOY_DRIFT_RED_HOURS = 72
DEPLOY_DRIFT_GIT_TIMEOUT_SECONDS = 20


def _git_output(repo_root: Path, *args: str, timeout: int = DEPLOY_DRIFT_GIT_TIMEOUT_SECONDS) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _deploy_drift_metrics(*, now: dt.datetime, repo_root: Path | None = None) -> dict[str, Any]:
    root = Path(repo_root) if repo_root else REPO_ROOT
    metrics: dict[str, Any] = {
        "available": False,
        "deployed_sha": "",
        "target_sha": "",
        "target_source": "",
        "in_sync": None,
        "pending_hours": None,
        "last_fetch_age_hours": None,
    }
    git_dir = _git_output(root, "rev-parse", "--absolute-git-dir", timeout=5)
    if not git_dir:
        return metrics
    marker = Path(git_dir) / DEPLOY_MARKER_NAME
    try:
        deployed = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return metrics
    if not deployed:
        return metrics
    metrics.update({"available": True, "deployed_sha": deployed})

    common_dir = _git_output(root, "rev-parse", "--path-format=absolute", "--git-common-dir", timeout=5) or git_dir
    fetch_age = _file_age_minutes(Path(common_dir) / "FETCH_HEAD", now=now)
    if fetch_age is not None:
        metrics["last_fetch_age_hours"] = round(fetch_age / 60, 1)

    target, source = "", ""
    remote = _git_output(root, "ls-remote", "origin", "refs/heads/main")
    if remote:
        target, source = remote.split()[0], "origin"
    else:
        local = _git_output(root, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main", timeout=5)
        if local:
            target, source = local, "last-fetch"
    metrics.update({"target_sha": target, "target_source": source})
    if not target:
        return metrics
    metrics["in_sync"] = target == deployed
    if metrics["in_sync"]:
        return metrics

    waiting = _git_output(root, "log", "--reverse", "--format=%ct", f"{deployed}..{target}", timeout=5)
    committed = waiting.splitlines()[0].strip() if waiting else ""
    if committed.isdigit():
        metrics["pending_hours"] = round(max(0.0, now.timestamp() - int(committed)) / 3600, 1)
    else:
        metrics["pending_hours"] = metrics["last_fetch_age_hours"]
    return metrics


def _deploy_drift_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    deployed = str(metrics.get("deployed_sha") or "")[:8]
    target = str(metrics.get("target_sha") or "")[:8]
    safe_metrics = {
        "deployed_sha": deployed,
        "target_sha": target,
        "target_source": metrics.get("target_source") or "",
        "pending_hours": metrics.get("pending_hours"),
        "last_fetch_age_hours": metrics.get("last_fetch_age_hours"),
    }
    next_action = (
        "Read the production deploy job's log (it refuses a dirty tree, a pull that is not a "
        "fast-forward, a failed secrets refresh, and it leaves the marker alone when a unit is "
        "not active after restart), fix what it names, then run tools/run-production-deploy.sh."
    )
    if not target:
        return [
            _make_alert(
                key="deploy:drift:unknown",
                severity="amber",
                title="Cannot tell whether production is on the current commit",
                summary=(
                    f"The deployed commit is {deployed}, but main could not be read from origin "
                    "and this checkout has no fetched copy of it."
                ),
                next_action="Check this box can reach the repository's origin (network, deploy key).",
                metrics=safe_metrics,
            )
        ]
    if metrics.get("in_sync"):
        fetch_age = metrics.get("last_fetch_age_hours")
        fetch_is_recent = isinstance(fetch_age, (int, float)) and fetch_age <= DEPLOY_DRIFT_AMBER_HOURS
        if metrics.get("target_source") == "origin" or fetch_is_recent:
            return []
        return [
            _make_alert(
                key="deploy:drift:unknown",
                severity="amber",
                title="Cannot tell whether production is on the current commit",
                summary=(
                    f"The deployed commit {deployed} matches the last fetched main, but origin "
                    "could not be reached and nothing has been fetched for over a day."
                ),
                next_action="Check this box can reach the repository's origin, and that the deploy job is running.",
                metrics=safe_metrics,
            )
        ]
    pending = metrics.get("pending_hours")
    if isinstance(pending, (int, float)) and pending <= DEPLOY_DRIFT_AMBER_HOURS:
        return []
    severity = "red" if isinstance(pending, (int, float)) and pending > DEPLOY_DRIFT_RED_HOURS else "amber"
    waited = f"for about {int(pending)} hours" if isinstance(pending, (int, float)) else "for an unknown time"
    stale_note = (
        " Origin could not be reached, so main is as of the last fetch."
        if metrics.get("target_source") == "last-fetch"
        else ""
    )
    return [
        _make_alert(
            key=f"deploy:drift:{severity}",
            severity=severity,
            title="Production is behind main",
            summary=(
                f"The deployed commit is {deployed} and main is {target}, which has been waiting "
                f"{waited}. The daily deploy should have taken it.{stale_note}"
            ),
            next_action=next_action,
            metrics=safe_metrics,
        )
    ]


def _hub_api_zero_result_alerts(
    telemetry_root: Path | None, *, now: dt.datetime, hours: int = 24, log_path: Path | None = None
) -> list[dict[str, Any]]:
    path = _hub_request_log_file(telemetry_root, log_path)
    if path is None or not path.is_file():
        return []
    cutoff = now - dt.timedelta(hours=hours)
    total = 0
    zero = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not row.get("result_bearing"):
                    continue
                if _safe_int(row.get("status")) != 200:
                    continue
                results = row.get("results")
                if results is None:
                    continue
                ts = parse_iso(str(row.get("ts") or ""))
                if ts is None or ts < cutoff:
                    continue
                total += 1
                if _safe_int(results) == 0:
                    zero += 1
    except OSError:
        return []

    min_sample = _env_threshold("CASEFORGE_HUB_API_ZERO_RESULT_MIN_SAMPLE", 10)
    if total < min_sample:
        return []
    ratio = zero / total
    red_at = _env_threshold("CASEFORGE_HUB_API_ZERO_RESULT_RED_PCT", 90) / 100
    amber_at = _env_threshold("CASEFORGE_HUB_API_ZERO_RESULT_AMBER_PCT", 50) / 100
    if ratio < amber_at:
        return []
    severity = "red" if ratio >= red_at else "amber"
    return [
        _make_alert(
            key=f"hub-api:zero-results:{magnitude_band(int(ratio * 100))}",
            severity=severity,
            title="Hub API is returning no matches for most searches",
            summary=(
                f"{zero} of {total} result-bearing hub API request(s) in the last "
                f"{hours}h returned zero rows ({ratio * 100:.0f}%). The service is "
                "answering, authenticating and not erroring -- it is the row count "
                "that is wrong, which is how issue stayed invisible for a week."
            ),
            next_action=(
                "Check the client database connection and the search path before "
                "assuming the queries are simply narrow: verify CASEFORGE_CLIENTDB_PG_URL "
                "is set in the running unit's environment, then run a search known "
                "to match."
            ),
            metrics={"zero_result_requests": zero, "result_bearing_requests": total,
                     "zero_result_pct": round(ratio * 100, 1), "window_hours": hours},
        )
    ]


def _hub_request_log_file(telemetry_root: Path | None, log_path: Path | None) -> Path | None:
    if log_path is not None:
        return Path(log_path)
    if telemetry_root is None:
        return None
    return Path(telemetry_root) / ops_db.HUB_REQUEST_LOG_NAME


def _hub_request_log_for_run(telemetry_root_arg: str | Path | None, telemetry_base: Path) -> Path:
    if telemetry_root_arg is None:
        found = ops_db.resolve_hub_request_log(default_root=telemetry_base)
        if found is not None:
            return found
    return Path(telemetry_base) / ops_db.HUB_REQUEST_LOG_NAME


HUB_API_UNIT_PATH = Path("/etc/systemd/system/ndichie-hub-api.service")


def _hub_api_expected_here() -> bool:
    raw = os.getenv("CASEFORGE_HUB_API_REQUEST_LOG_EXPECTED", "").strip()
    if raw in ("0", "1"):
        return raw == "1"
    try:
        return HUB_API_UNIT_PATH.is_file()
    except OSError:
        return False


def _hub_request_log_missing_alerts() -> list[dict[str, Any]]:
    if not _hub_api_expected_here():
        return []
    return [
        _make_alert(
            key="hub-api:request-log-missing",
            severity="amber",
            title="Hub API request log is missing",
            summary=(
                "No caseforge-hub-api-requests.jsonl exists in any location the hub API can "
                "write it (CASEFORGE_TELEMETRY_ROOT, luks-paths.env, the repo telemetry "
                "directory). The ask error-rate and zero-result checks read this log, "
                "so both are measuring nothing."
            ),
            next_action=(
                "Check ndichie-hub-api is running and serving requests, then where it "
                "writes its request log (CASEFORGE_TELEMETRY_ROOT in that unit's "
                "environment). If this box should not run the hub API, remove its "
                "unit or set CASEFORGE_HUB_API_REQUEST_LOG_EXPECTED=0."
            ),
        )
    ]


HUB_API_ASK_PATH_SUFFIX = "/ask"


def _hub_api_ask_error_alerts(
    telemetry_root: Path | None, *, now: dt.datetime, hours: int = 24, log_path: Path | None = None
) -> list[dict[str, Any]]:
    path = _hub_request_log_file(telemetry_root, log_path)
    if path is None:
        return []
    if not path.is_file():
        return _hub_request_log_missing_alerts()
    cutoff = now - dt.timedelta(hours=hours)
    total = 0
    failed = 0
    newest: dt.datetime | None = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not isinstance(row, dict):
                    continue
                ts = parse_iso(str(row.get("ts") or ""))
                if ts is None:
                    continue
                if newest is None or ts > newest:
                    newest = ts
                if ts < cutoff or not str(row.get("path") or "").endswith(HUB_API_ASK_PATH_SUFFIX):
                    continue
                status = _safe_int(row.get("status"))
                if 400 <= status < 500:
                    continue
                total += 1
                if status >= 500 or row.get("stream_error") is True:
                    failed += 1
    except OSError:
        return [
            _make_alert(
                key="hub-api:request-log-unavailable",
                severity="amber",
                title="Hub API request log could not be read",
                summary="telemetry/caseforge-hub-api-requests.jsonl exists but could not be read on this host.",
                next_action="Check the file's permissions and disk state; re-run the supervisor.",
            )
        ]

    alerts: list[dict[str, Any]] = []
    stale_days = _env_threshold("CASEFORGE_HUB_API_REQUEST_LOG_STALE_DAYS", 7)
    if newest is not None:
        age_days = (now - newest).total_seconds() / 86400.0
        if age_days > stale_days:
            alerts.append(
                _make_alert(
                    key="hub-api:request-log-stale",
                    severity="amber",
                    title="Hub API request log has stopped growing",
                    summary=(
                        f"The newest hub API request row is {age_days:.1f} day(s) old "
                        f"(threshold {stale_days}). The ask error-rate and zero-result "
                        "checks read this log, so both are measuring nothing."
                    ),
                    next_action=(
                        "Check ndichie-hub-api is running, then that requests reach "
                        "telemetry/caseforge-hub-api-requests.jsonl (write path, disk, "
                        "permissions, CASEFORGE_TELEMETRY_ROOT)."
                    ),
                    metrics={"newest_age_days": round(age_days, 1), "threshold_days": stale_days},
                )
            )

    min_sample = _env_threshold("CASEFORGE_HUB_API_ASK_ERROR_MIN_SAMPLE", 20)
    if total < min_sample:
        return alerts
    ratio = failed / total
    red_at = _env_threshold("CASEFORGE_HUB_API_ASK_ERROR_RED_PCT", 30) / 100
    amber_at = _env_threshold("CASEFORGE_HUB_API_ASK_ERROR_AMBER_PCT", 10) / 100
    if ratio < amber_at:
        return alerts
    severity = "red" if ratio >= red_at else "amber"
    alerts.append(
        _make_alert(
            key=f"hub-api:ask-error-rate:{severity}",
            severity=severity,
            title="Vergil answers are failing",
            summary=(
                f"{failed} of {total} ask request(s) in the last {hours}h failed "
                f"({ratio * 100:.0f}%): a 5xx, or an answer stream that ended in a "
                "backend error."
            ),
            next_action=(
                "Check telemetry/caseforge-hub-api.log for the logged exception type "
                "('vergil/ask failed: <type>'), then the Goose backend and OpenRouter "
                "availability."
            ),
            metrics={"failed_requests": failed, "ask_requests": total,
                     "failed_pct": round(ratio * 100, 1), "window_hours": hours},
        )
    )
    return alerts


def _scanned_docs_metrics(telemetry_root: Path, *, now: dt.datetime) -> dict[str, Any]:
    path = telemetry_root / "scanned-docs-monitor" / "latest.json"
    payload, error = _read_json_file(path)
    created = str(payload.get("created_utc") or payload.get("generated_at") or "")
    age = _age_minutes_from_iso(created, now=now)
    if age is None:
        age = _file_age_minutes(path, now=now)
    change_counts = _safe_dict(payload.get("change_counts"))
    return {
        "available": bool(payload) and not error,
        "error": error,
        "created_utc": created,
        "age_minutes": age,
        "item_count": _safe_int(payload.get("item_count")),
        "file_count": _safe_int(payload.get("file_count")),
        "change_count": _safe_int(payload.get("change_count")),
        "new_count": _safe_int(change_counts.get("new")),
        "modified_count": _safe_int(change_counts.get("modified")),
        "renamed_count": _safe_int(change_counts.get("renamed")),
        "calendar_candidate_count": _safe_int(payload.get("calendar_candidate_count")),
        "date_token_item_count": _safe_int(payload.get("date_token_item_count")),
    }


SECURITY_AUDIT_ROW_LIMIT = 100_000


def _security_audit_metrics(conn: sqlite3.Connection, since: str) -> dict[str, Any]:
    try:
        from usage import audit_log_export
    except Exception as exc:
        return {"available": False, "error": str(exc), "high_risk_alerts": 0}
    try:
        rows: list[dict[str, str]] = []
        graph = list(audit_log_export.graph_high_risk_candidate_rows(conn, since, "", SECURITY_AUDIT_ROW_LIMIT))
        runtime = list(audit_log_export.runtime_rows(conn, since, "", SECURITY_AUDIT_ROW_LIMIT))
        truncated = len(graph) >= SECURITY_AUDIT_ROW_LIMIT or len(runtime) >= SECURITY_AUDIT_ROW_LIMIT
        rows.extend(graph)
        rows.extend(runtime)
        high_rows = [
            row for row in audit_log_export.filter_rows(rows, "high", "")
            if not audit_log_export.is_routine_local_alert(row)
        ]
    except (sqlite3.Error, AttributeError) as exc:
        return {"available": False, "error": str(exc), "high_risk_alerts": 0}
    latest = max((str(row.get("CreationTime") or "") for row in high_rows), default="")
    operations: dict[str, int] = {}
    for row in high_rows:
        operation = str(row.get("Operation") or "unknown")
        operations[operation] = operations.get(operation, 0) + 1
    return {
        "available": True,
        "high_risk_alerts": len(high_rows),
        "latest_high_risk_utc": latest,
        "operation_counts": dict(sorted(operations.items(), key=lambda item: (-item[1], item[0]))[:8]),
        "rows_scanned": len(rows),
        "truncated": truncated,
    }


def _nmo_cao_guard_metrics(conn: sqlite3.Connection, since: str) -> dict[str, Any]:
    try:
        rows = conn.execute(
            "SELECT COUNT(*), MAX(timestamp) "
            "FROM graph_api_calls WHERE (? = '' OR timestamp >= ?) "
            "AND json_extract(payload_json, '$.failure_class') = 'blocked_locked_folder'",
            (since, since),
        ).fetchall()
    except sqlite3.Error as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    count, newest = rows[0] if rows else (0, "")
    return {"available": True, "locked_folder_writes": int(count or 0), "latest_utc": str(newest or "")}


def _nmo_cao_guard_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    locked = _safe_int(metrics.get("locked_folder_writes"))
    if locked <= 0:
        return []
    return [
        _make_alert(
            key=f"nmo-cao-guard:locked-folder-write:{magnitude_band(locked)}",
            severity="amber",
            kind="backlog",
            title="Automation tried to write into a locked folder and was blocked",
            summary=f"{locked} Graph write(s) under a folder locked against automation were refused in the supervisor window.",
            next_action="Find the caller (runtime_label on the blocked graph_api_calls rows); unlock the folder only if the owner says so.",
            metrics={"locked_folder_writes": locked, "latest_utc": str(metrics.get("latest_utc") or "")},
        )
    ]


CASEWORK_UNREADABLE_EVENT = "worker-mail-casework-unreadable"


def _casework_unreadable_metrics(conn: sqlite3.Connection, since: str) -> dict[str, Any]:
    if not _table_exists(conn, "runtime_activation_events"):
        return {"available": False, "count": 0, "latest_utc": ""}
    try:
        row = conn.execute(
            "SELECT COUNT(*), MAX(timestamp) FROM runtime_activation_events WHERE event_name = ? AND timestamp >= ?",
            (CASEWORK_UNREADABLE_EVENT, since),
        ).fetchone()
    except sqlite3.Error as exc:
        return {"available": False, "error": type(exc).__name__, "count": 0, "latest_utc": ""}
    return {"available": True, "count": int(row[0] or 0), "latest_utc": str(row[1] or "")}


def _casework_unreadable_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    count = _safe_int(metrics.get("count"))
    if not metrics.get("available") or count <= 0:
        return []
    return [
        _make_alert(
            key=f"worker-mail:casework-unreadable:{magnitude_band(count)}",
            severity="amber",
            title="Email filing held: casework switch could not be read",
            summary=f"{count} email(s) were held from filing in the supervisor window because a casework switch could not be read.",
            next_action="Check the ops database is readable; held emails are filed by a person re-running the classifier or print worker for them.",
            metrics={"count": count, "latest_utc": str(metrics.get("latest_utc") or "")},
        )
    ]


def _security_audit_alerts(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if not metrics.get("available"):
        return []
    high = _safe_int(metrics.get("high_risk_alerts"))
    if high <= 0:
        return []
    op_bits = [f"{op}: {count}" for op, count in _safe_dict(metrics.get("operation_counts")).items()]
    return [
        _make_alert(
            key=f"security-audit:high:{magnitude_band(high)}",
            severity=backlog_severity(high, amber_at=1),
            kind="backlog",
            title="High-risk local audit warnings need review",
            summary=(
                f"{high} non-routine high-risk local telemetry warning(s) were found in the supervisor window."
                + (f" Operation classes: {', '.join(op_bits)}." if op_bits else "")
            ),
            next_action="Open the caseforge-chat Audit panel or use the redacted audit export; do not expose raw secrets, raw paths, message ids, or mailbox content while reviewing.",
            metrics={
                "high_risk_alerts": high,
                "latest_high_risk_utc": str(metrics.get("latest_high_risk_utc") or ""),
                "operation_counts": _safe_dict(metrics.get("operation_counts")),
            },
        )
    ]


def _model_efficiency_alerts(*, days: int = 3) -> list[dict[str, Any]]:
    try:
        import sys

        if str(REPO_ROOT / "tools") not in sys.path:
            sys.path.insert(0, str(REPO_ROOT / "tools"))
        from model.model_advisor import analyse

        report = analyse(days=days)
    except Exception:
        return []
    advisories = report.get("advisories", [])
    if not advisories:
        return []
    candidates = int(report.get("large_short_prompt_candidates") or 0)
    large_share = int((report.get("large_share") or 0) * 100)
    return [
        _make_alert(
            key=f"model-efficiency:large-share:candidates={magnitude_band(candidates)}",
            severity="info",
            title="Model efficiency advisory",
            summary=(
                f"MODEL_LARGE is {large_share}% of model calls (last {days}d); "
                f"{candidates} short-prompt candidate(s) could use MODEL_SMALL."
            ),
            next_action=(
                "python3 tools/model/model_advisor.py --days 7  |  "
                "See skills/model-advisor/SKILL.md for classification rubric."
            ),
            metrics={
                "large_share_pct": large_share,
                "large_short_prompt_candidates": candidates,
                "advisories": advisories,
            },
        )
    ]


def _allowlist_alerts() -> list[dict[str, Any]]:
    try:
        from monitoring import settings_allowlist_monitor as sam

        result = sam.evaluate(REPO_ROOT)
    except Exception:
        return []
    alerts: list[dict[str, Any]] = []
    for f in result.get("files", []):
        sev = str(f.get("severity") or "green")
        if sev not in {"amber", "red"}:
            continue
        cats = sorted((f.get("risky") or {}).keys())
        labels = [sam.CATEGORY_LABELS.get(c, c) for c in cats]
        detail = f"; risks: {', '.join(labels)}" if labels else ""
        alerts.append(
            _make_alert(
                key=f"allowlist:{f.get('path')}:{sev}",
                severity=sev,
                title="Agent permission allowlist needs cleanup",
                summary=(
                    f"{f.get('agent')} allowlist {f.get('path')} has "
                    f"{f.get('allow_count')} entries{detail}."
                ),
                next_action=(
                    "Trim broad grants: python3 tools/monitoring/settings_allowlist_monitor.py"
                ),
                metrics={
                    "agent": f.get("agent"),
                    "path": f.get("path"),
                    "allow_count": f.get("allow_count"),
                    "risk_categories": cats,
                },
            )
        )
    return alerts


def alerts_in_category(alerts: list[dict[str, Any]], category: str) -> list[dict[str, Any]]:
    return [alert for alert in alerts if str(alert.get("category") or HEALTH) == category]


def _worst_severity(alerts: list[dict[str, Any]]) -> str:
    if not alerts:
        return "green"
    return max((str(alert.get("severity") or "info") for alert in alerts), key=lambda item: SEVERITY_ORDER.get(item, 0))


def _overall_severity(alerts: list[dict[str, Any]]) -> str:
    return _worst_severity(alerts_in_category(alerts, HEALTH))


def _housekeeping_severity(alerts: list[dict[str, Any]]) -> str:
    return _worst_severity(alerts_in_category(alerts, HOUSEKEEPING))


def _overall_summary(alerts: list[dict[str, Any]], mail_metrics: dict[str, Any], startup_metrics: dict[str, Any]) -> str:
    if not alerts:
        return "Operational supervisor found no current queue, startup, calendar, maintenance, runtime, or audit alerts."
    health = alerts_in_category(alerts, HEALTH)
    housekeeping_count = len(alerts_in_category(alerts, HOUSEKEEPING))
    red_count = sum(1 for alert in health if str(alert.get("severity")) == "red")
    amber_count = sum(1 for alert in health if str(alert.get("severity")) == "amber")
    info_count = sum(1 for alert in health if str(alert.get("severity")) == "info")
    blocked = _safe_int(mail_metrics.get("blocked_jobs"))
    distinct_blocked = _safe_int(mail_metrics.get("distinct_blocked_items"))
    startup_count = _safe_int(startup_metrics.get("startup_check_count"))
    bits = []
    if red_count:
        bits.append(f"{red_count} red")
    if amber_count:
        bits.append(f"{amber_count} amber")
    if info_count:
        bits.append(f"{info_count} info")
    if not (red_count or amber_count or info_count):
        bits.append("health clear")
    if housekeeping_count:
        bits.append(f"{housekeeping_count} housekeeping item(s) in the daily digest")
    if blocked:
        bits.append(f"mail intake {blocked} blocked rows/{distinct_blocked} distinct")
    if not startup_count and owns_report("startup-monitor")[0]:
        bits.append("startup monitor has no recent telemetry")
    return "Operational supervisor: " + "; ".join(bits) + "."


def plain_health_view(payload: dict[str, Any]) -> dict[str, Any]:
    alerts = [alert for alert in list(payload.get("alerts") or []) if isinstance(alert, dict)]
    return {
        "overall_severity": str(payload.get("overall_severity") or "unknown"),
        "alerts": [
            {"severity": str(alert.get("severity") or ""), "title": str(alert.get("title") or "")}
            for alert in alerts
        ],
        "count": len(alerts),
    }


def evaluate_supervisor(
    *,
    db_path: str | Path | None = None,
    hours: int = DEFAULT_HOURS,
    startup_days: int = DEFAULT_STARTUP_DAYS,
    now: dt.datetime | None = None,
    telemetry_jsonl: Path | None = None,
    telemetry_root: str | Path | None = None,
) -> dict[str, Any]:
    db = ops_db.resolve_ops_db_path(db_path)
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    since = iso_before(hours, now=current)
    startup_since = (current.astimezone(dt.timezone.utc) - dt.timedelta(days=max(1, int(startup_days)))).isoformat().replace("+00:00", "Z")
    telemetry_base = _telemetry_root_for_run(db_path, db, telemetry_root)
    payload: dict[str, Any] = {
        "schema": "caseforge.ops-supervisor.v2",
        "generated_at": current.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "window_hours": int(hours),
        "startup_window_days": int(startup_days),
        "db_path": str(db),
        "telemetry_root": str(telemetry_base) if telemetry_base else "",
        "overall_severity": "green",
        "summary": "Operational supervisor has not run.",
        "alerts": [],
        "metrics": {},
    }
    if not db.exists():
        payload.update(
            {
                "overall_severity": "red",
                "summary": f"Operational supervisor cannot find ops DB: {db}",
                "alerts": [
                    _make_alert(
                        key="ops-db:missing",
                        severity="red",
                        title="Operations database is missing",
                        summary="The supervisor cannot inspect background jobs because the ops DB is missing.",
                        next_action="Check CASEFORGE_OPS_DB and ops database initialisation before relying on queue automation.",
                    )
                ],
            }
        )
        return payload
    with sqlite3.connect(str(db), timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        if not _table_exists(conn, "agent_jobs"):
            payload.update(
                {
                    "overall_severity": "red",
                    "summary": "Operational supervisor cannot find the agent_jobs table.",
                    "alerts": [
                        _make_alert(
                            key="agent-jobs:missing-table",
                            severity="red",
                            title="Background job table is missing",
                            summary="The supervisor cannot inspect background job state.",
                            next_action="Run the agent queue schema initialisation before relying on background workers.",
                        )
                    ],
                }
            )
            return payload
        mail_metrics = _mail_intake_metrics(conn, since, now=current)
        model_attempts = model_path_checks.model_attempt_metrics(conn, now=current)
        queue_start = model_path_checks.queue_start_metrics(conn, now=current)
        startup = _startup_metrics(conn, startup_since, telemetry_jsonl=telemetry_jsonl)
        casework_unreadable = _casework_unreadable_metrics(conn, since)
        security_audit = _security_audit_metrics(conn, since) if telemetry_base else {"available": False, "skipped": True}
        nmo_cao_guard = _nmo_cao_guard_metrics(conn, since) if telemetry_base else {"available": False, "skipped": True}
        ops_change_log = _ops_change_log_metrics(conn)
        stuck_notes = _stuck_notes_metrics(conn, now=current)
    hearing_calendar = _hearing_calendar_metrics() if telemetry_base else {"available": False, "skipped": True}
    tunnel_health = _tunnel_health_metrics(telemetry_base, now=current) if telemetry_base else {"available": False, "skipped": True}
    repo_maintenance = _repo_maintenance_metrics(telemetry_base, now=current) if telemetry_base else {"reports": {}, "skipped": True}
    schema_audit = _schema_audit_metrics(telemetry_base, now=current) if telemetry_base else {"skipped": True}
    scanned_docs = _scanned_docs_metrics(telemetry_base, now=current) if telemetry_base else {"available": False, "skipped": True}
    crash_loop = _crash_loop_metrics(telemetry_base, now=current) if telemetry_base else {"available": False, "skipped": True}
    restore_drill = _restore_drill_metrics(telemetry_base, now=current) if telemetry_base else {"available": False, "never_existed": True}
    backup_run = _backup_run_metrics(telemetry_base, now=current) if telemetry_base else {"available": False, "never_existed": True}
    openrouter_spend = (
        _openrouter_spend_metrics(telemetry_base, now=current)
        if telemetry_base
        else {"available": False, "never_existed": True, "skipped": True}
    )
    claude_token_env = model_path_checks.claude_token_env_metrics(REPO_ROOT / "deploy" / "systemd")
    alerts = _mail_alerts(mail_metrics, hours=int(hours))
    alerts.extend(_model_path_alerts(model_attempts, queue_start, claude_token_env))
    alerts.extend(_mail_qc_alerts(current))
    alerts.extend(_court_finder_alerts(telemetry_base, now=current))
    alerts.extend(_startup_alerts(startup, startup_days=int(startup_days)))
    alerts.extend(_casework_unreadable_alerts(casework_unreadable))
    telemetry_store_alerts, telemetry_store_metrics = _telemetry_store_alerts(now=current, db_path=db)
    alerts.extend(telemetry_store_alerts)
    intern_qa_feedback = (
        _intern_qa_feedback_metrics(telemetry_base, now=current)
        if telemetry_base
        else {"available": False, "never_existed": True, "skipped": True}
    )
    host_resources = _host_resource_metrics()
    security_posture = _security_posture_metrics(now=current)
    matter_live_status_coverage = _matter_live_status_coverage_metrics(now=current)
    alerts.extend(_matter_live_status_coverage_alerts(matter_live_status_coverage))
    duplicate_company_reference = _duplicate_company_reference_metrics()
    alerts.extend(_duplicate_company_reference_alerts(duplicate_company_reference))
    same_name_matters_metrics = same_name_matters.scan()
    same_name_fields = same_name_matters.alert_fields(same_name_matters_metrics)
    if same_name_fields:
        alerts.append(_make_alert(**same_name_fields))
    order_tag_gap = _order_tag_gap_metrics()
    alerts.extend(_order_tag_gap_alerts(order_tag_gap))
    matter_folder_coverage_gap = _matter_folder_coverage_gap_metrics(now=current, telemetry_root=telemetry_base)
    alerts.extend(_matter_folder_coverage_gap_alerts(matter_folder_coverage_gap))
    configured_roots_missing = _scan_configured_roots_missing()
    alerts.extend(_configured_roots_missing_alerts(configured_roots_missing))
    stale_matter_folders = _stale_matter_folder_metrics(now=current, telemetry_root=telemetry_base)
    alerts.extend(_stale_matter_folder_alerts(stale_matter_folders))
    broken_downloads = _broken_downloads_metrics(telemetry_base, now=current)
    alerts.extend(_broken_downloads_alerts(broken_downloads))
    court_ws_signature = _court_ws_signature_metrics(telemetry_base, now=current)
    alerts.extend(_court_ws_signature_alerts(court_ws_signature))
    packages = package_floors.metrics(REPO_ROOT)
    alerts.extend(_package_floor_alerts(packages))
    nudges = _nudges_metrics(telemetry_base, now=current)
    alerts.extend(_nudges_alerts(nudges))
    deploy_drift = _deploy_drift_metrics(now=current)
    alerts.extend(_deploy_drift_alerts(deploy_drift))
    live_demo_sync = _live_demo_sync_metrics(telemetry_base, now=current)
    alerts.extend(_live_demo_sync_alerts(live_demo_sync))
    documenso_filing = _documenso_filing_metrics(db, now=current)
    alerts.extend(_documenso_filing_alerts(documenso_filing))
    alerts.extend(_documenso_smtp_key_alerts(_documenso_smtp_key_metrics()))
    alerts.extend(_signin_watch_alerts(_signin_watch_metrics()))
    alerts.extend(_clamav_alerts(_clamav_metrics()))
    alerts.extend(_documenso_flag_alerts(_documenso_flag_metrics()))
    alerts.extend(_worktree_janitor_alerts(_worktree_janitor_metrics()))
    alerts.extend(_ops_change_log_alerts(ops_change_log))
    alerts.extend(_stuck_notes_alerts(stuck_notes))
    if telemetry_base:
        alerts.extend(_allowlist_alerts())
        alerts.extend(_model_efficiency_alerts())
        alerts.extend(_calendar_alerts(hearing_calendar))
        alerts.extend(_tunnel_alerts(tunnel_health))
        alerts.extend(_backup_run_alerts(backup_run))
        alerts.extend(_restore_drill_alerts(restore_drill))
        alerts.extend(_repo_maintenance_alerts(repo_maintenance))
        alerts.extend(_schema_audit_alerts(schema_audit))
        alerts.extend(_telegram_silent_alerts(telemetry_base, now=current))
        alerts.extend(_security_audit_alerts(security_audit))
        alerts.extend(_nmo_cao_guard_alerts(nmo_cao_guard))
        alerts.extend(_crash_loop_alerts(crash_loop))
        alerts.extend(_openrouter_spend_alerts(openrouter_spend))
        alerts.extend(_intern_qa_feedback_alerts(intern_qa_feedback))
        alerts.extend(_host_resource_alerts(host_resources))
        alerts.extend(_security_posture_alerts(security_posture))
        hub_request_log = _hub_request_log_for_run(telemetry_root, telemetry_base)
        alerts.extend(_hub_api_zero_result_alerts(telemetry_base, now=current, log_path=hub_request_log))
        alerts.extend(_hub_api_ask_error_alerts(telemetry_base, now=current, log_path=hub_request_log))
    alerts = sorted(alerts, key=lambda item: (SEVERITY_ORDER.get(str(item.get("severity")), 0), str(item.get("title") or "")), reverse=True)
    severity = _overall_severity(alerts)
    payload.update(
        {
            "overall_severity": severity,
            "health_alert_count": len(alerts_in_category(alerts, HEALTH)),
            "housekeeping_severity": _housekeeping_severity(alerts),
            "housekeeping_alert_count": len(alerts_in_category(alerts, HOUSEKEEPING)),
            "summary": _overall_summary(alerts, mail_metrics, startup),
            "alerts": alerts,
            "metrics": {
                "mail_intake": mail_metrics,
                "model_paths": {"attempts": model_attempts, "queue_start": queue_start, "claude_token_env": claude_token_env},
                "startup_monitor": startup,
                "hearing_calendar": hearing_calendar,
                "attendance_notes_stuck": stuck_notes,
                "tunnel_health": tunnel_health,
                "backup_restic": backup_run,
                "restore_drill": restore_drill,
                "repo_maintenance": repo_maintenance,
                "clientdb_schema_audit": schema_audit,
                "scanned_docs": scanned_docs,
                "security_audit": security_audit,
                "nmo_cao_guard": nmo_cao_guard,
                "casework_unreadable": casework_unreadable,
                "crash_loop_guard": crash_loop,
                "openrouter_spend": openrouter_spend,
                "intern_qa_feedback": intern_qa_feedback,
                "matter_live_status_coverage": matter_live_status_coverage,
                "duplicate_company_reference": duplicate_company_reference,
                "same_name_matters": same_name_matters_metrics,
                "order_tag_gap": order_tag_gap,
                "matter_folder_coverage_gap": matter_folder_coverage_gap,
                "stale_matter_folders": stale_matter_folders,
                "broken_downloads": broken_downloads,
                "court_ws_signature": court_ws_signature,
                "packages": packages,
                "nudges": nudges,
                "deploy_drift": deploy_drift,
                "live_demo_sync": live_demo_sync,
                "documenso_filing": documenso_filing,
                "configured_roots_missing": configured_roots_missing,
                "host_resources": host_resources,
                "security_posture": security_posture,
                "telemetry_store": telemetry_store_metrics,
            },
        }
    )
    return payload


def markdown_summary(payload: dict[str, Any]) -> str:
    lines = [
        f"# Operational Supervisor - {str(payload.get('generated_at') or '')[:19].replace('T', ' ')} UTC",
        "",
        f"Severity: {payload.get('overall_severity')}",
        "",
        str(payload.get("summary") or ""),
        "",
    ]
    alerts = list(payload.get("alerts") or [])
    if not alerts:
        lines.append("No current alerts.")
        return "\n".join(lines) + "\n"
    for heading, category in (("Health", HEALTH), ("Housekeeping", HOUSEKEEPING)):
        section = alerts_in_category(alerts, category)
        lines.append(f"## {heading}")
        if not section:
            lines.extend(["None.", ""])
            continue
        for alert in section:
            lines.extend(
                [
                    f"- [{alert.get('severity')}] {alert.get('title')}",
                    f"  Summary: {alert.get('summary')}",
                    f"  Next: {alert.get('next_action')}",
                ]
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def _write_outputs(payload: dict[str, Any], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    from atomic_json import atomic_write_json

    atomic_write_json(out_path, payload)
    try:
        from telemetry_sqlite import record_runtime_event, record_state_snapshot

        record_runtime_event(
            {
                "timestamp": str(payload.get("generated_at") or utc_now_z()),
                "event_name": "ops-supervisor",
                "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", "ops-supervisor"),
                "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                "command": "tools/monitoring/ops_supervisor.py",
                "files_read": ["ops/caseforge-ops.sqlite3"],
                "files_written": [str(out_path.relative_to(REPO_ROOT)) if out_path.is_relative_to(REPO_ROOT) else str(out_path)],
                "metrics": {
                    "overall_severity": payload.get("overall_severity"),
                    "alert_count": len(payload.get("alerts") or []),
                    "window_hours": payload.get("window_hours"),
                },
            }
        )
        record_state_snapshot("ops_supervisor", str(out_path), payload, observed_utc=str(payload.get("generated_at") or ""))
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PII-safe CaseForge operational supervisor")
    parser.add_argument("--db-path", default="", help="Override ops DB path")
    parser.add_argument("--hours", type=int, default=DEFAULT_HOURS, help="Queue lookback window")
    parser.add_argument("--startup-days", type=int, default=DEFAULT_STARTUP_DAYS, help="Startup telemetry lookback window")
    parser.add_argument("--output", default=str(DEFAULT_OUT), help="JSON output path")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of Markdown")
    parser.add_argument("--no-write", action="store_true", help="Do not write telemetry output/state")
    parser.add_argument("--fail-on-alert", action="store_true", help="Exit non-zero when amber/red alerts exist")
    args = parser.parse_args(argv)

    payload = evaluate_supervisor(
        db_path=args.db_path or None,
        hours=max(1, int(args.hours)),
        startup_days=max(1, int(args.startup_days)),
    )
    if not args.no_write:
        _write_outputs(payload, Path(args.output))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(markdown_summary(payload))
    severity = str(payload.get("overall_severity") or "green")
    if args.fail_on_alert and SEVERITY_ORDER.get(severity, 0) >= SEVERITY_ORDER["amber"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
