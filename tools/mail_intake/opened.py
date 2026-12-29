
from __future__ import annotations

import datetime as dt
import hashlib
import sys
import urllib.parse
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

RETENTION_DAYS = 90
OPS_CHANGE_LOG_EXCLUDED = {"email_opened": "a record of when a person first opened an email in the mailbox (hashes and a time, pruned after 90 days), itself the record"}
SELECT = "id,isRead,isDraft,from,sender,parentFolderId"
TABLE_SQL = """
CREATE TABLE IF NOT EXISTS email_opened (
    message_hash TEXT PRIMARY KEY,
    bell_key TEXT NOT NULL,
    first_opened_utc TEXT NOT NULL,
    cleared INTEGER NOT NULL DEFAULT 0
)
"""

_client_cache: dict[str, Any] = {}
_failed_once: set[str] = set()


def message_hash(message_id: str) -> str:
    return hashlib.sha256(str(message_id or "").encode("utf-8")).hexdigest()


def bell_key(message_id: str) -> str:
    return hashlib.sha1(str(message_id or "").encode("utf-8")).hexdigest()[:16]


def _utc(now: dt.datetime | None) -> str:
    return (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def already_opened(message_id: str, *, db_path: str | None = None) -> bool:
    import ops_db

    with ops_db.connect(db_path or None) as conn:
        conn.execute(TABLE_SQL)
        return conn.execute("SELECT 1 FROM email_opened WHERE message_hash = ?", (message_hash(message_id),)).fetchone() is not None


def record_opened(message_id: str, *, db_path: str | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
    import ops_db
    from vergil import attention_store

    stamp = _utc(now)
    cutoff = _utc((now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(days=RETENTION_DAYS))
    with ops_db.connect(db_path or None) as conn:
        conn.execute(TABLE_SQL)
        conn.execute("DELETE FROM email_opened WHERE first_opened_utc < ?", (cutoff,))
        cursor = conn.execute(
            "INSERT OR IGNORE INTO email_opened (message_hash, bell_key, first_opened_utc) VALUES (?, ?, ?)",
            (message_hash(message_id), bell_key(message_id), stamp),
        )
        if cursor.rowcount == 0:
            return {"recorded": False, "cleared": 0}
    cleared = attention_store.close_opened(bell_key(message_id), now=now)
    if cleared:
        with ops_db.connect(db_path or None) as conn:
            conn.execute("UPDATE email_opened SET cleared = ? WHERE message_hash = ?", (cleared, message_hash(message_id)))
    return {"recorded": True, "cleared": cleared}


def opened_hashes(conn: Any, since: dt.datetime) -> set[str]:
    try:
        rows = conn.execute("SELECT message_hash FROM email_opened WHERE first_opened_utc >= ?", (_utc(since),)).fetchall()
    except Exception:
        return set()
    return {str(row[0]) for row in rows}


def _mail_client(args: Any) -> Any:
    from mail_intake.core import make_mail_client

    key = "client"
    if key not in _client_cache:
        _client_cache[key] = make_mail_client(args)
    return _client_cache[key]


def note_update(notification: dict[str, Any], args: Any, *, db_path: str | None = None, client: Any = None) -> dict[str, Any]:
    try:
        from email_sorter_common import is_firm_sent
        from mail_intake.core import extract_message_id_from_notification

        if "updated" not in str(notification.get("changeType") or "").lower():
            return {"checked": False, "reason": "not_updated"}
        message_id = extract_message_id_from_notification(notification)
        if not message_id:
            return {"checked": False, "reason": "no_message_id"}
        if already_opened(message_id, db_path=db_path):
            return {"checked": False, "reason": "already_opened"}
        mail = client or _mail_client(args)
        row = mail.graph(
            "GET",
            mail.mailbox_path(f"/messages/{urllib.parse.quote(message_id, safe='')}"),
            params={"$select": SELECT},
        )
        if not isinstance(row, dict) or not row.get("id"):
            return {"checked": True, "opened": False, "reason": "no_message"}
        if row.get("isDraft") or is_firm_sent(row) or not row.get("isRead"):
            return {"checked": True, "opened": False, "reason": "not_a_person_read"}
        return {"checked": True, "opened": True, **record_opened(message_id, db_path=db_path)}
    except Exception as exc:
        name = type(exc).__name__
        if name not in _failed_once:
            _failed_once.add(name)
            try:
                from mail_intake.core import record_runtime

                record_runtime("mail-intake opened check failed", ["tools/mail_intake/opened.py"], [], {"error_type": name})
            except Exception:
                pass
        return {"checked": False, "reason": "error", "error_type": name}
