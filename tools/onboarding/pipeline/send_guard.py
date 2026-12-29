from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any, Callable

import ops_db

ARMING = "arming"
SENT_ITEMS_DAYS = 30
SentItems = Callable[[str], list[dict[str, Any]]]
Evidence = Callable[[str, dt.datetime], dict[str, Any]]


def _short(draft_id: str) -> str:
    text = str(draft_id or "")
    return text[-12:] if len(text) > 12 else text


def graph_sent_items(since_iso: str) -> list[dict[str, Any]]:
    from onboarding.pipeline import court_common as cc

    client = cc.mail_client()
    path = client.mailbox_path("/mailFolders/sentitems/messages")
    params = {
        "$filter": f"sentDateTime ge {since_iso}",
        "$select": "subject,toRecipients,sentDateTime,internetMessageId",
        "$orderby": "sentDateTime desc",
        "$top": "100",
    }
    data = client.graph("GET", path, params=params) or {}
    rows = data.get("value")
    if not isinstance(rows, list):
        raise ValueError("Sent Items did not answer as expected")
    return rows


_STEMS = {
    "Letter of Authority & Statement for Signature": "letter of authority & statement for signature",
    "Your Witness Statement for Signature": "witness statement for signature",
    "Your Amended Statement for Signature": "amended statement for signature",
}


def stem_of(subject: str) -> str:
    text = str(subject or "").strip()
    return _STEMS.get(text, text.lower())


def _recipients_of(message: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for item in message.get("toRecipients") or []:
        address = str(((item or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
        if address:
            out.add(address)
    return out


NOT_STATEMENT_STEPS = frozenset({"court_chaser"})


def _db_reason(conn: sqlite3.Connection, row: dict[str, Any]) -> str:
    matter, subject, round_no, draft_id = row["matter_id"], row["subject"], int(row["round"] or 0), row["draft_id"]
    others = conn.execute(
        "SELECT draft_id, status, armed_utc, sends_at, sent_utc, internet_message_id, arm_note FROM pipeline_sent_watch "
        "WHERE matter_id = ? AND subject = ? AND round = ? AND draft_id <> ?",
        (matter, subject, round_no, draft_id),
    ).fetchall()
    for other_id, status, armed, sends_at, sent, message_id, note in others:
        if status == "sent":
            who = "by Auto-send" if armed else "by a person"
            return f"this email was already sent for this client at {sent or 'an unknown time'} {who} (message {message_id or _short(other_id)})"
        if status == "draft" and (armed or note == ARMING):
            when = f"sends {sends_at}" if sends_at else "being armed now"
            return f"another draft of this email is already armed ({when}; draft ending {_short(other_id)})"
    if row.get("step") in NOT_STATEMENT_STEPS:
        return ""
    signed = conn.execute(
        "SELECT created_utc FROM pipeline_events WHERE matter_id = ? AND step = 'statement' AND status = 'outside' "
        "AND summary LIKE '%signed witness statement%' ORDER BY created_utc DESC LIMIT 1",
        (matter,),
    ).fetchone()
    return f"the client has already signed the statement (filed {signed[0]})" if signed else ""


def graph_evidence(matter_id: str, since: dt.datetime) -> dict[str, Any]:
    from onboarding.pipeline import sent_evidence

    return sent_evidence.sent_evidence_checked(matter_id, since=since)


def _mailbox_reason(row: dict[str, Any], recipients: list[str], now: dt.datetime, sent_items: SentItems, evidence: Evidence) -> str:
    since = now - dt.timedelta(days=SENT_ITEMS_DAYS)
    try:
        messages = sent_items(since.strftime("%Y-%m-%dT%H:%M:%SZ"))
    except Exception as exc:
        return f"Sent Items could not be read ({type(exc).__name__}), so nothing is armed on a guess"
    wanted = {str(r).strip().lower() for r in recipients if str(r).strip()}
    for message in messages:
        if stem_of(row["subject"]) in str(message.get("subject") or "").lower() and wanted & _recipients_of(message):
            return f"Sent Items already holds this email, sent {message.get('sentDateTime') or 'at an unknown time'}"
    if str(row["matter_id"]).startswith("pending:") or row.get("step") in NOT_STATEMENT_STEPS:
        return ""
    try:
        found = evidence(str(row["matter_id"]), since)
    except Exception as exc:
        return f"Sent Items could not be matched to this client ({type(exc).__name__}), so nothing is armed on a guess"
    if not found.get("readable", False):
        return "Sent Items could not be matched to this client, so nothing is armed on a guess"
    rows = found.get("rows") or {}
    round_no = int(row["round"] or 0)
    hit = rows.get("email") if round_no == 0 else (rows.get("amend") if round_no == 1 else None)
    if hit:
        return f"Sent Items shows a statement email to this client was already sent {hit.get('sent') or 'at an unknown time'} (message {hit.get('message_id') or 'id unknown'}); it may have been written by hand"
    return ""


def already_made(matter_id: str, subject: str, round_no: int, *, db_path: str | Path | None = None) -> str:
    try:
        with ops_db.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT draft_id, status, armed_utc, sends_at, sent_utc, internet_message_id, arm_note FROM pipeline_sent_watch "
                "WHERE matter_id = ? AND subject = ? AND round = ? ORDER BY watch_id",
                (str(matter_id), str(subject), int(round_no or 0)),
            ).fetchall()
    except Exception as exc:
        return f"the record of earlier drafts could not be read ({type(exc).__name__})"
    for draft_id, status, armed, sends_at, sent, message_id, note in rows:
        if status == "sent":
            return f"this email was already sent for this client at {sent or 'an unknown time'} (message {message_id or _short(draft_id)})"
        if status == "draft" and (armed or note == ARMING):
            return f"a draft of this email is already armed (draft ending {_short(draft_id)}{', sends ' + sends_at if sends_at else ''})"
    return ""


def claim(
    draft_id: str,
    recipients: list[str],
    *,
    db_path: str | Path | None = None,
    sent_items: SentItems | None = None,
    evidence: Evidence | None = None,
    now: dt.datetime | None = None,
) -> str:
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    reader, evidence_reader = sent_items or graph_sent_items, evidence or graph_evidence
    try:
        with ops_db.connect(db_path) as conn:
            found = conn.execute("SELECT matter_id, subject, round, draft_id, step FROM pipeline_sent_watch WHERE draft_id = ?", (str(draft_id),)).fetchone()
            if not found:
                return "this draft has no record, so it cannot be checked against what was already sent"
            row = {"matter_id": found[0], "subject": found[1], "round": found[2], "draft_id": found[3], "step": found[4]}
            why = _db_reason(conn, row)
        if why:
            return why
        why = _mailbox_reason(row, recipients, now, reader, evidence_reader)
        if why:
            return why
        with ops_db.connect(db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                why = _db_reason(conn, row)
                if why:
                    conn.rollback()
                    return why
                conn.execute("UPDATE pipeline_sent_watch SET arm_note = ? WHERE draft_id = ?", (ARMING, str(draft_id)))
                conn.commit()
                return ""
            except Exception:
                conn.rollback()
                raise
    except Exception as exc:
        return f"the resend check could not run ({type(exc).__name__}), so nothing is armed"


def release(draft_id: str, *, db_path: str | Path | None = None) -> None:
    try:
        with ops_db.connect(db_path) as conn:
            conn.execute("UPDATE pipeline_sent_watch SET arm_note = '' WHERE draft_id = ? AND arm_note = ?", (str(draft_id), ARMING))
            conn.commit()
    except Exception:
        pass


def _clock(value: Any) -> str:
    text = str(value or "").strip()
    return (text[:16].replace("T", " ") + " UTC") if text else "an unknown time"


def lines(matter_id: str, subject: str, round_no: int = 0, *, manual: bool = False, db_path: str | Path | None = None) -> list[str]:
    try:
        with ops_db.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT draft_id, status, armed_utc, sends_at, sent_utc, internet_message_id, stopped_reason, arm_note FROM pipeline_sent_watch "
                "WHERE matter_id = ? AND subject = ? AND round = ? ORDER BY watch_id DESC LIMIT 8",
                (str(matter_id), str(subject), int(round_no or 0)),
            ).fetchall()
    except Exception:
        return []
    out: list[str] = []
    for draft_id, status, armed, sends_at, sent, message_id, stopped, note in rows:
        tag = f"draft {_short(draft_id)}"
        mid = f", message {message_id}" if message_id else ""
        if status == "sent" and armed:
            out.append(f"Auto-send: sent at {_clock(sent)} ({tag}{mid}).")
        elif status == "sent":
            out.append(f"Sent by a person at {_clock(sent)} ({tag}{mid}). It was not armed.")
        elif status == "stopped":
            out.append(f"Auto-send stopped: {stopped or 'the draft was changed or cancelled'} ({tag}{mid}).")
        elif armed:
            out.append(f"Auto-send: armed. It leaves at {_clock(sends_at)} unless the draft is changed first ({tag}{mid}).")
        elif note == ARMING:
            out.append(f"Auto-send: being armed now, or arming was interrupted ({tag}).")
        elif note:
            out.append(f"Not armed: {note.removeprefix('not armed: ')} ({tag}).")
        elif manual:
            out.append(f"Not armed: Case flow is on Manual for this client ({tag}). Switch it to Auto to arm it.")
        else:
            out.append(f"Auto-send: waiting to be armed ({tag}).")
    return out
