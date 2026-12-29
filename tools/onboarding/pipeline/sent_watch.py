from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Callable

import ops_db

CLASS_AMENDED_STATEMENT = "amended-statement-for-signature"
CLASS_STATEMENT_TO_CLIENT = "statement-to-client"
STATEMENT_SUBJECTS = (
    "Letter of Authority & Statement for Signature",
    "Your Witness Statement for Signature",
    "Your Amended Statement for Signature",
)
CLASS_NEW_CLIENT_PACK = "new-client-pack"
NEW_CLIENT_PACK_SUBJECTS = (
    "New Client Form & Letter of Authority for Signature & Approval",
    "New Client Form, Letter of Authority & Opponent Info Form for Signature & Approval",
    "New Client Form, Letter of Authority & Legal Aid Info Form for Signature & Approval",
    "New Client Form, Letter of Authority, Opponent Info Form & Legal Aid Info Form for Signature & Approval",
)
PENDING_PREFIX = "pending:"


def is_pending(matter_id: Any) -> bool:
    return str(matter_id or "").startswith(PENDING_PREFIX)


SEND_WINDOW_MINUTES = 15
DRAFT, SENT, STOPPED = "draft", "sent", "stopped"
GATE_STATUS_WORDS = {"counting": "leaving soon", "sending": "leaving soon", "sent": "left", "cancelled": "cancelled", "failed": "cancelled"}
_HOOKS = {"amend": "onboarding.pipeline.step_amend"}
_COLUMNS = (
    "watch_id, matter_id, step, round, class, draft_id, internet_message_id, subject, recipients, web_link, "
    "auto_send, created_utc, sent_utc, status, stopped_reason, armed_utc, sends_at, arm_note"
)


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS pipeline_sent_watch (watch_id INTEGER PRIMARY KEY AUTOINCREMENT, matter_id TEXT NOT NULL, "
        "step TEXT NOT NULL, round INTEGER NOT NULL DEFAULT 0, class TEXT NOT NULL DEFAULT '', draft_id TEXT NOT NULL, "
        "internet_message_id TEXT NOT NULL DEFAULT '', subject TEXT NOT NULL DEFAULT '', recipients TEXT NOT NULL DEFAULT '[]', "
        "web_link TEXT NOT NULL DEFAULT '', auto_send INTEGER NOT NULL DEFAULT 0, created_utc TEXT NOT NULL, sent_utc TEXT, "
        "status TEXT NOT NULL DEFAULT 'draft', stopped_reason TEXT NOT NULL DEFAULT '', armed_utc TEXT, sends_at TEXT, arm_note TEXT NOT NULL DEFAULT '')"
    )
    for col, defn in (("armed_utc", "TEXT"), ("sends_at", "TEXT"), ("arm_note", "TEXT NOT NULL DEFAULT ''")):
        ops_db._add_column_if_missing(conn, "pipeline_sent_watch", col, defn)


def round_of(draft_id: str, *, db_path: str | Path | None = None) -> int:
    try:
        with ops_db.connect(db_path) as conn:
            row = conn.execute("SELECT round FROM pipeline_sent_watch WHERE draft_id = ? ORDER BY watch_id DESC LIMIT 1", (str(draft_id),)).fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def short_id(draft_id: str) -> str:
    text = str(draft_id or "")
    return text[-12:] if len(text) > 12 else text


def _row(r: tuple) -> dict[str, Any]:
    keys = [k.strip() for k in _COLUMNS.split(",")]
    out = dict(zip(keys, r))
    try:
        out["recipients"] = json.loads(out["recipients"] or "[]")
    except ValueError:
        out["recipients"] = []
    out["auto_send"] = bool(out["auto_send"])
    return out


def record_draft(
    matter_id: str,
    step: str,
    round_no: int,
    draft_id: str,
    internet_message_id: str,
    subject: str,
    recipients: list[str],
    *,
    class_: str = "",
    web_link: str = "",
    auto_send: bool = False,
    db_path: str | Path | None = None,
) -> int:
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        cur = conn.execute(
            "INSERT INTO pipeline_sent_watch (matter_id, step, round, class, draft_id, internet_message_id, subject, recipients, "
            "web_link, auto_send, created_utc, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft')",
            (
                str(matter_id), str(step), int(round_no or 0), str(class_ or ""), str(draft_id), str(internet_message_id or "").strip(),
                str(subject or "")[:300], json.dumps([str(r) for r in recipients or []]), str(web_link or ""), 1 if auto_send else 0,
                ops_db.utc_now_z(),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def open_rows(*, auto_send_only: bool = False, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    sql = f"SELECT {_COLUMNS} FROM pipeline_sent_watch WHERE status = 'draft'" + (" AND auto_send = 1" if auto_send_only else "") + " ORDER BY watch_id"
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        return [_row(r) for r in conn.execute(sql).fetchall()]


def mark_sent(
    internet_message_id: str, sent_utc: str, *, message: dict[str, Any] | None = None, db_path: str | Path | None = None
) -> list[dict[str, Any]]:
    wanted = str(internet_message_id or "").strip()
    if not wanted:
        return []
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        rows = [_row(r) for r in conn.execute(f"SELECT {_COLUMNS} FROM pipeline_sent_watch WHERE status = 'draft' AND internet_message_id = ?", (wanted,)).fetchall()]
        for row in rows:
            conn.execute("UPDATE pipeline_sent_watch SET status = 'sent', sent_utc = ? WHERE watch_id = ?", (str(sent_utc or ""), row["watch_id"]))
        conn.commit()
    for row in rows:
        row.update(status=SENT, sent_utc=str(sent_utc or ""))
        try:
            from onboarding.pipeline import provenance

            provenance.record_from_watch(row, message, db_path=db_path)
        except Exception:
            pass
        module = _HOOKS.get(row["step"])
        if module:
            try:
                import importlib

                getattr(importlib.import_module(module), "on_sent")(row, db_path=db_path)
            except Exception:
                pass
    return rows


def statement_to_client_ok(subject: str, recipients: list[str], attachment_names: list[str], body_html: str, signing_url: str) -> bool:
    names = [str(n).lower() for n in attachment_names or []]
    return (
        str(subject or "") in STATEMENT_SUBJECTS
        and len([r for r in recipients or [] if str(r).strip()]) == 1
        and len(names) == 2
        and sum(n.endswith(".docx") for n in names) == 1
        and sum(n.endswith(".pdf") for n in names) == 1
        and bool(signing_url)
        and str(signing_url) in str(body_html or "")
    )


def record_armed(draft_id: str, *, sends_at: str = "", note: str = "", db_path: str | Path | None = None) -> int:
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        cur = conn.execute("UPDATE pipeline_sent_watch SET armed_utc = ?, sends_at = ?, arm_note = ? WHERE draft_id = ?", (ops_db.utc_now_z(), str(sends_at or ""), str(note or "")[:300], str(draft_id)))
        conn.commit()
        return int(cur.rowcount)


def record_arm_refused(draft_id: str, reason: str, *, db_path: str | Path | None = None) -> int:
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        cur = conn.execute("UPDATE pipeline_sent_watch SET arm_note = ? WHERE draft_id = ?", ("not armed: " + str(reason or "")[:280], str(draft_id)))
        conn.commit()
        return int(cur.rowcount)


def mark_stopped(draft_id: str, reason: str, *, db_path: str | Path | None = None) -> int:
    with ops_db.connect(db_path) as conn:
        ensure_table(conn)
        cur = conn.execute("UPDATE pipeline_sent_watch SET status = 'stopped', stopped_reason = ? WHERE status = 'draft' AND draft_id = ?", (str(reason or "")[:300], str(draft_id)))
        conn.commit()
        return int(cur.rowcount)


def _log_stopped(row: dict[str, Any], db_path: str | Path | None) -> None:
    try:
        from onboarding import pipeline as pl

        pl.log_event(str(row.get("matter_id") or ""), str(row.get("step") or "email"), "info",
                     "Auto-send stopped: the draft was still in Drafts after its countdown, so SEND STOPPED was put on it. It will not send.",
                     "Case flow", pl.get_mode(db_path=db_path), db_path=db_path)
    except Exception:
        pass


def _parse(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def graph_draft_exists(draft_id: str) -> bool:
    from onboarding.pipeline import court_common as cc

    client = cc.mail_client()
    try:
        got = client.graph("GET", client.mailbox_path(f"/messages/{draft_id}"), params={"$select": "id,isDraft"})
    except Exception as exc:
        if "404" in str(exc) or "ErrorItemNotFound" in str(exc):
            return False
        raise
    return bool(got and got.get("isDraft"))


def graph_set_stopped(draft_id: str) -> None:
    from graph_mail_safe_ops import mark_send_stopped
    from onboarding.pipeline import court_common as cc

    mark_send_stopped(cc.mail_client(), draft_id)


def sweep_stale(
    now: dt.datetime,
    grace_minutes: int = 2,
    *,
    lookup: Callable[[str], bool] | None = None,
    stopper: Callable[[str], None] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, int]:
    lookup = lookup or graph_draft_exists
    stopper = stopper or graph_set_stopped
    cutoff = now.astimezone(dt.timezone.utc) - dt.timedelta(minutes=SEND_WINDOW_MINUTES + int(grace_minutes))
    out = {"checked": 0, "stopped": 0, "failed": 0}
    for row in open_rows(auto_send_only=True, db_path=db_path):
        try:
            if not row.get("armed_utc"):
                continue
            if _parse(row.get("armed_utc") or row["created_utc"]) > cutoff:
                continue
            if row.get("sends_at") and _parse(row["sends_at"]) + dt.timedelta(minutes=int(grace_minutes)) > now.astimezone(dt.timezone.utc):
                continue
            out["checked"] += 1
            if not lookup(row["draft_id"]):
                continue
            stopper(row["draft_id"])
            mark_stopped(row["draft_id"], "still in Drafts after the send window: stopped by the backup sweep", db_path=db_path)
            _log_stopped(row, db_path)
            out["stopped"] += 1
        except Exception:
            out["failed"] += 1
    return out
