#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

_TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

JOB_TYPE = "mail-intake"


def _normalise_reason(blocker_text: str) -> str:
    return (blocker_text or "").split(";")[0].strip() or "(empty)"


def _safe_json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text or "{}")
        return value if isinstance(value, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def collect_blocked(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT job_id, blocker_text, matter_id, created_utc, payload_json, state_json
        FROM agent_jobs
        WHERE job_type = ? AND status = 'blocked'
        """,
        (JOB_TYPE,),
    ).fetchall()
    records: list[dict[str, Any]] = []
    for job_id, blocker, matter_id, created, payload_json, state_json in rows:
        payload = _safe_json(payload_json)
        state = _safe_json(state_json)
        matter = state.get("matter") if isinstance(state.get("matter"), dict) else {}
        records.append(
            {
                "job_id": str(job_id),
                "message_id": str(payload.get("message_id") or ""),
                "reason": _normalise_reason(str(blocker or "")),
                "matter_id": str(matter_id or matter.get("matter_id") or ""),
                "root_label": str(matter.get("root_label") or ""),
                "created_utc": str(created or ""),
            }
        )
    return records


def dedupe_latest(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for rec in records:
        mid = rec["message_id"] or rec["job_id"]
        if mid not in latest or rec["created_utc"] > latest[mid]["created_utc"]:
            latest[mid] = dict(rec)
    return list(latest.values())


def load_permissions(conn: sqlite3.Connection) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        for matter_id, allow in conn.execute(
            "SELECT matter_id, allow_email_print FROM matter_permissions"
        ):
            out[str(matter_id)] = int(allow or 0)
    except sqlite3.OperationalError:
        pass
    return out


def _age_days(created_utc: str, now: dt.datetime) -> Optional[int]:
    try:
        return (now - dt.datetime.fromisoformat(created_utc.replace("Z", "")[:19])).days
    except ValueError:
        return None


def build_report(
    records: list[dict[str, Any]],
    perms: Mapping[str, int],
    *,
    now: Optional[dt.datetime] = None,
) -> dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    latest = dedupe_latest(records)

    gate: dict[str, int] = {}
    for rec in latest:
        gate[rec["reason"]] = gate.get(rec["reason"], 0) + 1

    epna = [r for r in latest if r["reason"] == "email_print_not_allowed"]
    by_matter: dict[str, dict[str, Any]] = {}
    self_clear = 0
    for r in epna:
        mid = r["matter_id"] or "(no matter_id)"
        g = by_matter.setdefault(
            mid,
            {
                "matter_id": mid,
                "root_label": r["root_label"],
                "blocked_emails": 0,
                "oldest_utc": r["created_utc"],
                "newest_utc": r["created_utc"],
                "allow_email_print": perms.get(mid, 0),
            },
        )
        g["blocked_emails"] += 1
        g["oldest_utc"] = min(g["oldest_utc"], r["created_utc"])
        g["newest_utc"] = max(g["newest_utc"], r["created_utc"])
        if perms.get(mid, 0) == 1:
            self_clear += 1

    grant_list = sorted(by_matter.values(), key=lambda g: g["blocked_emails"], reverse=True)
    for g in grant_list:
        g["status_note"] = (
            "ALREADY GRANTED (stale - re-drive to clear)"
            if g["allow_email_print"] == 1
            else "not granted"
        )

    ages = [d for d in (_age_days(r["created_utc"], now) for r in latest) if d is not None]
    ages.sort()

    return {
        "generated_utc": now.replace(microsecond=0).isoformat() + "Z",
        "total_blocked_rows": len(records),
        "distinct_messages": len(latest),
        "gate_breakdown": dict(sorted(gate.items(), key=lambda kv: kv[1], reverse=True)),
        "email_print_grant_list": grant_list,
        "email_print_summary": {
            "blocked_emails": len(epna),
            "matters": len(by_matter),
            "self_clear_now_allowed": self_clear,
        },
        "age_days": {
            "median": ages[len(ages) // 2] if ages else 0,
            "over_14d": sum(1 for a in ages if a > 14),
            "over_30d": sum(1 for a in ages if a > 30),
        },
    }


def _render_table(report: Mapping[str, Any]) -> str:
    lines = [
        f"Blocked rows: {report['total_blocked_rows']}  |  distinct emails: {report['distinct_messages']}",
        "",
        "Gate breakdown (distinct emails):",
    ]
    for reason, count in report["gate_breakdown"].items():
        lines.append(f"  {count:5d}  {reason}")
    eps = report["email_print_summary"]
    lines += [
        "",
        f"email_print grant-list — {eps['blocked_emails']} emails across {eps['matters']} matters "
        f"({eps['self_clear_now_allowed']} already self-clearable):",
        f"  {'emails':>6}  {'matter':>8}  {'allow':>5}  root_label",
    ]
    for g in report["email_print_grant_list"][:25]:
        lines.append(
            f"  {g['blocked_emails']:>6}  {g['matter_id']:>8}  {g['allow_email_print']:>5}  {g['root_label'][:40]}"
        )
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only mail-intake backlog triage report.")
    parser.add_argument("--db-path", default="", help="Override ops DB path")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of a table")
    args = parser.parse_args(argv)

    from agents import job_queue

    with job_queue.connect(args.db_path or None) as conn:
        records = collect_blocked(conn)
        perms = load_permissions(conn)
    report = build_report(records, perms)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _render_table(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
