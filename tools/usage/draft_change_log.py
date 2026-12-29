#!/usr/bin/env python3
from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import re
import sqlite3
import sys
import urllib.parse
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

try:
    from usage import output_feedback as _of
except Exception:
    from tools.usage import output_feedback as _of

from london_time import london_now

SCHEDULED_PROP_ID = "SystemTime 0x3FEF"
UNCHANGED = "unchanged"
ALL_LABELS = (
    "subject_changed",
    "recipient_added",
    "recipient_removed",
    "cc_added",
    "cc_removed",
    "wording_changed",
    "attachment_added",
    "attachment_removed",
    "attachment_swapped",
    UNCHANGED,
)

_SIGNATURE_RE = re.compile(r"\n\s*kind regards\b.*\Z", re.IGNORECASE | re.DOTALL)


def html_to_text(value: str) -> str:
    text = str(value or "")
    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return html_lib.unescape(text).replace("\xa0", " ")


def normalise_body(value: str) -> str:
    text = html_to_text(value).replace("\r", "")
    text = _SIGNATURE_RE.sub("", "\n" + text)
    return re.sub(r"\s+", " ", text).strip()


def _addresses(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for item in values or []:
        if isinstance(item, dict):
            item = (item.get("emailAddress") or {}).get("address", "")
        clean = str(item or "").strip().lower()
        if clean and clean not in out:
            out.append(clean)
    return sorted(out)


def attachment_fingerprint(name: str, content_bytes: str = "", size: int = 0) -> Dict[str, Any]:
    digest, length = "", int(size or 0)
    if content_bytes:
        try:
            raw = base64.b64decode(content_bytes)
        except Exception:
            raw = str(content_bytes).encode()
        digest, length = hashlib.sha256(raw).hexdigest(), len(raw)
    return {"name": str(name or "").strip(), "size": length, "sha256": digest}


def make_record(subject: str, to: Iterable[Any], cc: Iterable[Any], body: str, attachments: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "subject": re.sub(r"\s+", " ", str(subject or "")).strip(),
        "to": _addresses(to),
        "cc": _addresses(cc),
        "body": normalise_body(body),
        "attachments": [dict(a) for a in attachments or []],
    }


def diff_draft(drafted: Dict[str, Any], final: Dict[str, Any]) -> List[str]:
    labels: List[str] = []
    if drafted.get("subject") != final.get("subject"):
        labels.append("subject_changed")
    d_to, f_to = set(drafted.get("to") or []), set(final.get("to") or [])
    d_cc, f_cc = set(drafted.get("cc") or []), set(final.get("cc") or [])
    if f_to - d_to:
        labels.append("recipient_added")
    if d_to - f_to:
        labels.append("recipient_removed")
    if f_cc - d_cc:
        labels.append("cc_added")
    if d_cc - f_cc:
        labels.append("cc_removed")
    if drafted.get("body") != final.get("body"):
        labels.append("wording_changed")
    d_att = {a["name"]: a for a in drafted.get("attachments") or []}
    f_att = {a["name"]: a for a in final.get("attachments") or []}
    if set(f_att) - set(d_att):
        labels.append("attachment_added")
    if set(d_att) - set(f_att):
        labels.append("attachment_removed")
    for name in set(d_att) & set(f_att):
        a, b = d_att[name], f_att[name]
        same = a.get("sha256") == b.get("sha256") if a.get("sha256") and b.get("sha256") else a.get("size") == b.get("size")
        if not same:
            labels.append("attachment_swapped")
            break
    return labels or [UNCHANGED]



def _connect() -> sqlite3.Connection:
    _of.ensure_database()
    conn = sqlite3.connect(_of.current_db_path(), timeout=30)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS draft_snapshots (
            message_id TEXT PRIMARY KEY,
            internet_message_id TEXT,
            created_at TEXT NOT NULL,
            record_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS draft_change_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id TEXT NOT NULL,
            state TEXT NOT NULL,
            final_hash TEXT NOT NULL,
            logged_at TEXT NOT NULL,
            labels_json TEXT NOT NULL,
            label_count INTEGER NOT NULL,
            drafted_text TEXT NOT NULL,
            final_text TEXT NOT NULL,
            UNIQUE(message_id, state, final_hash)
        );
        """
    )
    return conn


def record_draft_snapshot(message_id: str, record: Dict[str, Any], *, internet_message_id: str = "") -> bool:
    try:
        if not str(message_id or "").strip():
            return False
        with _connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO draft_snapshots (message_id, internet_message_id, created_at, record_json) VALUES (?, ?, ?, ?)",
                (str(message_id), str(internet_message_id or ""), london_now().isoformat(), json.dumps(record, ensure_ascii=False)),
            )
            return cur.rowcount > 0
    except Exception:
        return False


def snapshot_from_payload(created: Dict[str, Any], payload: Dict[str, Any]) -> bool:
    body = payload.get("body") or {}
    atts = [
        attachment_fingerprint(a.get("name", ""), a.get("contentBytes", ""))
        for a in payload.get("attachments") or []
        if isinstance(a, dict)
    ]
    record = make_record(
        payload.get("subject", ""),
        payload.get("toRecipients") or [],
        payload.get("ccRecipients") or [],
        body.get("content", "") if isinstance(body, dict) else str(body or ""),
        atts,
    )
    return record_draft_snapshot(str(created.get("id", "") or ""), record, internet_message_id=str(created.get("internetMessageId", "") or ""))


def _text_of(record: Dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, sort_keys=True)


def log_change(message_id: str, state: str, drafted: Dict[str, Any], final: Dict[str, Any]) -> Dict[str, Any]:
    labels = diff_draft(drafted, final)
    final_text = _text_of(final)
    final_hash = hashlib.sha256(final_text.encode()).hexdigest()
    with _connect() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO draft_change_log (message_id, state, final_hash, logged_at, labels_json, label_count, drafted_text, final_text)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, state, final_hash, london_now().isoformat(), json.dumps(labels), len(labels), _text_of(drafted), final_text),
        )
        return {"logged": cur.rowcount > 0, "labels": labels}


def change_log_report() -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    rows = 0
    with _connect() as conn:
        for (labels_json,) in conn.execute("SELECT labels_json FROM draft_change_log"):
            rows += 1
            for label in json.loads(labels_json):
                counts[label] = counts.get(label, 0) + 1
    return {"rows": rows, "label_counts": dict(sorted(counts.items()))}



_SELECT = "id,subject,isDraft,internetMessageId,toRecipients,ccRecipients,body,hasAttachments"


def _final_record(client: Any, message: Dict[str, Any]) -> Dict[str, Any]:
    atts: List[Dict[str, Any]] = []
    if message.get("hasAttachments"):
        quoted = urllib.parse.quote(str(message["id"]), safe="")
        listing = client.graph("GET", client.mailbox_path(f"/messages/{quoted}/attachments"))
        for a in listing.get("value", []) or []:
            if isinstance(a, dict) and not a.get("isInline"):
                atts.append(attachment_fingerprint(a.get("name", ""), a.get("contentBytes", ""), a.get("size", 0)))
    body = message.get("body") or {}
    return make_record(message.get("subject", ""), message.get("toRecipients") or [], message.get("ccRecipients") or [], body.get("content", ""), atts)


def _is_scheduled(message: Dict[str, Any]) -> bool:
    for prop in message.get("singleValueExtendedProperties") or []:
        if str(prop.get("id", "")).lower().endswith(SCHEDULED_PROP_ID.lower()) and str(prop.get("value", "")).strip():
            return True
    return False


def _fetch(client: Any, message_id: str) -> Optional[Dict[str, Any]]:
    try:
        return client.graph(
            "GET",
            client.mailbox_path(f"/messages/{urllib.parse.quote(message_id, safe='')}"),
            params={
                "$select": _SELECT,
                "$expand": f"singleValueExtendedProperties($filter=id eq '{SCHEDULED_PROP_ID}')",
            },
            extra_headers={"Prefer": 'outlook.body-content-type="html"'},
        )
    except Exception:
        return None


def _find_sent(client: Any, internet_message_id: str) -> Optional[Dict[str, Any]]:
    if not internet_message_id:
        return None
    try:
        res = client.graph(
            "GET",
            client.mailbox_path("/mailFolders/sentitems/messages"),
            params={
                "$top": "1",
                "$select": _SELECT,
                "$filter": "internetMessageId eq '" + internet_message_id.replace("'", "''") + "'",
            },
            extra_headers={"Prefer": 'outlook.body-content-type="html"'},
        )
    except Exception:
        return None
    rows = res.get("value", []) or []
    return rows[0] if rows else None


def sync_draft_change_log(client: Any, *, days: int = 14, dry_run: bool = False) -> Dict[str, Any]:
    cutoff = (london_now() - timedelta(days=max(0, int(days)))).isoformat()
    with _connect() as conn:
        snaps = conn.execute(
            "SELECT message_id, internet_message_id, record_json FROM draft_snapshots WHERE created_at >= ?", (cutoff,)
        ).fetchall()
    summary: Dict[str, Any] = {"ok": True, "dry_run": bool(dry_run), "inspected": len(snaps), "logged": 0, "already_logged": 0, "pending": 0, "label_counts": {}}
    for message_id, internet_id, record_json in snaps:
        drafted = json.loads(record_json)
        message = _fetch(client, message_id)
        state = ""
        if message is not None and message.get("isDraft"):
            state = "scheduled" if _is_scheduled(message) else ""
        elif message is not None:
            state = "sent"
        if message is None:
            message = _find_sent(client, internet_id)
            state = "sent" if message else ""
        if not state or message is None:
            summary["pending"] += 1
            continue
        final = _final_record(client, message)
        labels = diff_draft(drafted, final)
        if dry_run:
            result = {"logged": False, "labels": labels}
        else:
            result = log_change(message_id, state, drafted, final)
        if result["logged"] or dry_run:
            summary["logged"] += 1
            for label in result["labels"]:
                summary["label_counts"][label] = summary["label_counts"].get(label, 0) + 1
        else:
            summary["already_logged"] += 1
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    print(json.dumps(change_log_report(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
