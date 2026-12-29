from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import ops_db
from agents import job_queue
from billing import billing_store
from email_sorter_common import automatic_reply_reasons

JOB_TYPE = "mail-intake"
KIND = "court_reply"
BILLED_CATEGORY = "routine_letter_in"
CLEANUP_BY = "Automatic reply cleanup"
DEFAULT_BILLING_DAYS = 30
FOUND, GONE, FAILED = "found", "gone", "check_failed"
_SUMMARIES = {
    "automatic_reply": "Set aside: this was an automatic reply, not the court's reply. Nothing was deleted.",
    "message_gone": "Set aside: the email this reply pointed to is no longer in the mailbox. Nothing was deleted.",
}


def _status(exc: Exception) -> int:
    return int(getattr(exc, "status", 0) or 0)


def load_message(client: Any, message_id: str, internet_message_id: str = "") -> tuple[str, dict[str, Any]]:
    from .classifier import fetch_message

    try:
        return FOUND, fetch_message(client, message_id)
    except Exception as exc:
        if _status(exc) != 404:
            return FAILED, {}
    imid = str(internet_message_id or "").strip()
    if not imid:
        return GONE, {}
    try:
        rows = client.graph(
            "GET",
            client.mailbox_path("/messages"),
            params={"$filter": f"internetMessageId eq '{imid.replace(chr(39), chr(39) * 2)}'", "$select": "id"},
        )
        found = [str(r.get("id") or "") for r in (rows or {}).get("value", []) if isinstance(r, dict) and r.get("id")]
        if not found:
            return GONE, {}
        return FOUND, fetch_message(client, found[0])
    except Exception:
        return FAILED, {}


def review_triggers(client: Any, *, apply: bool = False, db_path: str | Path | None = None) -> dict[str, Any]:
    with ops_db.connect(db_path) as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT trigger_id, matter_id, message_id, internet_message_id, received_utc FROM pipeline_triggers "
                "WHERE kind = ? AND consumed_utc IS NULL ORDER BY received_utc, trigger_id",
                (KIND,),
            ).fetchall()
        ]
    out: list[dict[str, Any]] = []
    for row in rows:
        state, message = load_message(client, str(row["message_id"]), str(row.get("internet_message_id") or ""))
        reasons = automatic_reply_reasons(message) if state == FOUND else []
        verdict = "automatic_reply" if reasons else ("message_gone" if state == GONE else ("check_failed" if state == FAILED else "kept"))
        item = {
            "trigger_id": int(row["trigger_id"]),
            "matter_id": str(row["matter_id"]),
            "received_utc": str(row.get("received_utc") or ""),
            "verdict": verdict,
            "reasons": reasons,
            "set_aside": False,
        }
        if apply and verdict in _SUMMARIES:
            with ops_db.connect(db_path) as conn:
                if ops_db.void_pipeline_trigger(conn, item["trigger_id"], verdict):
                    ops_db.log_pipeline_event(
                        conn,
                        matter_id=item["matter_id"],
                        step=KIND,
                        status="info",
                        summary=_SUMMARIES[verdict],
                        by=CLEANUP_BY,
                        mode="manual",
                        instance=f"{KIND}:{item['trigger_id']}",
                    )
                    item["set_aside"] = True
                conn.commit()
        out.append(item)
    return {
        "checked": len(out),
        "automatic_reply": sum(1 for i in out if i["verdict"] == "automatic_reply"),
        "message_gone": sum(1 for i in out if i["verdict"] == "message_gone"),
        "check_failed": sum(1 for i in out if i["verdict"] == "check_failed"),
        "kept": sum(1 for i in out if i["verdict"] == "kept"),
        "set_aside": sum(1 for i in out if i["set_aside"]),
        "triggers": [i for i in out if i["verdict"] != "kept"],
    }


def billed_automatic_replies(
    client: Any, *, days: int = DEFAULT_BILLING_DAYS, db_path: str | Path | None = None, now: dt.datetime | None = None
) -> dict[str, Any]:
    from . import worker_mail

    since = ((now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(days=max(1, int(days)))).isoformat().replace("+00:00", "Z")
    columns = ("item_id", "matter_id", "item_date", "description", "net_amount", "work_id")
    with billing_store.connect(db_path) as conn:
        billed = {
            str(row["work_id"]): row
            for row in (
                billing_store.as_dict(r, columns)
                for r in conn.execute(
                    "SELECT item_id, matter_id, item_date, description, net_amount, work_id FROM matter_billing_items "
                    "WHERE category = ? AND work_id LIKE 'email:%' AND removed_utc IS NULL",
                    (BILLED_CATEGORY,),
                ).fetchall()
            )
        }
    with job_queue.connect(db_path) as conn:
        jobs = conn.execute(
            "SELECT state_json, payload_json FROM agent_jobs WHERE job_type = ? AND created_utc >= ? ORDER BY created_utc",
            (JOB_TYPE, since),
        ).fetchall() if billed else []
    items: list[dict[str, Any]] = []
    unchecked = 0
    for job in jobs:
        state = job_queue.json_loads(str(job["state_json"] or "{}"), {})
        summary = state.get("message") or {}
        keys = ["email:" + str(summary.get(name) or "")[:24] for name in ("internet_message_id_hash", "message_id_hash") if summary.get(name)]
        row = next((billed[k] for k in keys if k in billed), None)
        if row is None:
            continue
        reasons = list((state.get("automatic_reply") or {}).get("reasons") or [])
        if not reasons and worker_mail._automatic_reply(state):
            reasons = ["subject_auto_reply"]
        if not reasons:
            message_id = str(job_queue.json_loads(str(job["payload_json"] or "{}"), {}).get("message_id") or "")
            found, message = load_message(client, message_id) if message_id else (FAILED, {})
            if found != FOUND:
                unchecked += 1
                continue
            reasons = automatic_reply_reasons(message)
        if reasons:
            billed.pop(str(row["work_id"]), None)
            items.append({key: row[key] for key in ("item_id", "matter_id", "item_date", "description", "net_amount")} | {"reasons": reasons})
    return {"days": int(days), "billed_for_automatic_reply": len(items), "could_not_check": unchecked, "items": items}


def cleanup(client: Any, *, apply: bool = False, days: int = DEFAULT_BILLING_DAYS, db_path: str | Path | None = None) -> dict[str, Any]:
    return {
        "mode": "apply" if apply else "dry-run",
        "court_reply_triggers": review_triggers(client, apply=apply, db_path=db_path),
        "billing": billed_automatic_replies(client, days=days, db_path=db_path),
    }
