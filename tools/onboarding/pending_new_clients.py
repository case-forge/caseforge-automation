#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Iterable, Mapping

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db

REF_PREFIX = "pending:"
STATUSES = ("pending", "creating", "created", "cancelled")
STAGES = ("folder", "pack", "done")
WORK_LEASE_SECONDS = 600
AUTO_CANCELLED_BY_PACK = "new client button (the forms pack could not be made)"

SENT, IN_DRAFTS, DRAFT_GONE, UNKNOWN = "sent", "draft", "draft_gone", "unknown"
MAIL_TTL_SECONDS = 600.0
_MAIL_CACHE: dict[int, tuple[float, str]] = {}


ALERT_MINUTES = 30
OVERDUE_MINUTES = 60


class PendingNewClientError(ValueError):
    pass


def ref(pending_id: Any) -> str:
    return f"{REF_PREFIX}{int(pending_id)}"


def parse_ref(external_id: Any) -> int | None:
    text = str(external_id or "").strip()
    if not text.startswith(REF_PREFIX):
        return None
    tail = text[len(REF_PREFIX):]
    return int(tail) if tail.isdigit() else None


def _row(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key, empty in (("extra_forms", []), ("envelope_ids", {}), ("returned", [])):
        try:
            out[key] = json.loads(out.get(key) or "")
        except ValueError:
            out[key] = empty
    return out


def record(
    *,
    first_name: str,
    last_name: str,
    email: str,
    category_key: str,
    category_label: str,
    folder_path: str,
    extra_forms: Iterable[str],
    by: str,
    request_id: str = "",
    phone: str = "",
    db_path: str | Path | None = None,
) -> int:
    who = " ".join(str(by or "").split())[:60]
    if not who:
        raise PendingNewClientError("Say who is making the client.")
    now = ops_db.utc_now_z()
    full_name = f"{first_name} {last_name}"
    with ops_db.connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO pending_new_clients (
                created_utc, created_by, first_name, last_name, full_name, email, category_key,
                category_label, folder_path, extra_forms,
                status, updated_utc, request_id, stage, working_since, phone
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, 'folder', ?, ?)
            """,
            (
                now, who, first_name, last_name, full_name, email.strip().lower(), category_key, category_label,
                folder_path, json.dumps(list(extra_forms)), now,
                str(request_id or "").strip()[:64], now, " ".join(str(phone or "").split())[:30],
            ),
        )
        if cur.rowcount == 0 and str(request_id or "").strip():
            found = conn.execute(
                "SELECT pending_id FROM pending_new_clients WHERE request_id = ?", (str(request_id).strip()[:64],)
            ).fetchone()
            if found:
                return int(found[0])
        return int(cur.lastrowid)


def attach_pack(pending_id: int, made: Mapping[str, Any], *, db_path: str | Path | None = None) -> None:
    envelopes = {"ncf-loa": made.get("envelope_id")}
    envelopes.update(dict(made.get("extra_envelopes") or {}))
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE pending_new_clients SET envelope_ids = ?, draft_id = ?, draft_web_link = ?, draft_subject = ?, updated_utc = ?, "
            "stage = 'done', working_since = '', note = '' WHERE pending_id = ?",
            (
                json.dumps({k: v for k, v in envelopes.items() if v}), str(made.get("draft_id") or ""),
                str(made.get("web_link") or ""), str(made.get("subject") or ""), ops_db.utc_now_z(), int(pending_id),
            ),
        )


def note_made(pending_id: int, key: str, value: Any, *, db_path: str | Path | None = None) -> None:
    text = str(value or "").strip()
    if not text:
        return
    with ops_db.connect(db_path) as conn:
        if key == "draft":
            conn.execute(
                "UPDATE pending_new_clients SET draft_id = ?, updated_utc = ? WHERE pending_id = ?",
                (text, ops_db.utc_now_z(), int(pending_id)),
            )
            return
        row = conn.execute("SELECT envelope_ids FROM pending_new_clients WHERE pending_id = ?", (int(pending_id),)).fetchone()
        try:
            envelopes = dict(json.loads(row[0])) if row else {}
        except (TypeError, ValueError):
            envelopes = {}
        envelopes[str(key)] = text
        conn.execute(
            "UPDATE pending_new_clients SET envelope_ids = ?, updated_utc = ? WHERE pending_id = ?",
            (json.dumps(envelopes), ops_db.utc_now_z(), int(pending_id)),
        )


def made_so_far(row: Mapping[str, Any]) -> dict[str, str]:
    out = {str(k): str(v) for k, v in dict(row.get("envelope_ids") or {}).items() if v}
    if row.get("draft_id"):
        out["draft"] = str(row["draft_id"])
    return out


def set_stage(pending_id: int, stage: str, *, db_path: str | Path | None = None) -> None:
    if stage not in STAGES:
        raise PendingNewClientError(f"Not a stage: {stage!r}.")
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE pending_new_clients SET stage = ?, updated_utc = ? WHERE pending_id = ?",
            (stage, ops_db.utc_now_z(), int(pending_id)),
        )


def _lease_cutoff() -> str:
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=WORK_LEASE_SECONDS)
    return cutoff.isoformat().replace("+00:00", "Z")


def claim_work(pending_id: int, *, db_path: str | Path | None = None) -> bool:
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE pending_new_clients SET working_since = ?, updated_utc = ? "
            "WHERE pending_id = ? AND status = 'pending' AND stage <> 'done' AND (working_since = '' OR working_since < ?)",
            (now, now, int(pending_id), _lease_cutoff()),
        )
        return cur.rowcount == 1


def stop_work(pending_id: int, note: str, *, db_path: str | Path | None = None) -> None:
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE pending_new_clients SET working_since = '', note = ?, updated_utc = ? WHERE pending_id = ?",
            (str(note)[:200], ops_db.utc_now_z(), int(pending_id)),
        )


def by_request(request_id: str, *, db_path: str | Path | None = None) -> dict[str, Any] | None:
    rid = str(request_id or "").strip()[:64]
    if not rid:
        return None
    with ops_db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM pending_new_clients WHERE request_id = ? ORDER BY pending_id DESC LIMIT 1", (rid,)
        ).fetchone()
    return _row(row) if row else None


def auto_cancelled_for(full_name: str, email: str, folder_path: str, *, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with ops_db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM pending_new_clients WHERE status = 'cancelled' AND cancelled_by = ? AND matter_id = '' "
            "AND LOWER(full_name) = LOWER(?) AND LOWER(email) = LOWER(?) AND folder_path = ? ORDER BY pending_id DESC LIMIT 1",
            (AUTO_CANCELLED_BY_PACK, full_name, email, folder_path),
        ).fetchone()
    return _row(row) if row else None


def reopen_auto_cancelled(pending_id: int, *, db_path: str | Path | None = None) -> bool:
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE pending_new_clients SET status = 'pending', stage = 'pack', cancelled_by = '', cancelled_utc = '', "
            "working_since = '', note = 'Reopened to finish: the forms pack had failed', updated_utc = ? "
            "WHERE pending_id = ? AND status = 'cancelled' AND cancelled_by = ? AND matter_id = ''",
            (now, int(pending_id), AUTO_CANCELLED_BY_PACK),
        )
        return cur.rowcount == 1


def holders_of_folder(folder_path: str, pending_id: int, *, db_path: str | Path | None = None) -> list[int]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT pending_id FROM pending_new_clients WHERE LOWER(folder_path) = LOWER(?) AND pending_id <> ? AND status <> 'cancelled'",
            (folder_path, int(pending_id)),
        ).fetchall()
    return [int(r[0]) for r in rows]


def get(pending_id: int, *, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT * FROM pending_new_clients WHERE pending_id = ?", (int(pending_id),)).fetchone()
    return _row(row) if row else None


def open_for(full_name: str, email: str, *, db_path: str | Path | None = None) -> list[int]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT pending_id FROM pending_new_clients WHERE status IN ('pending', 'creating') "
            "AND (LOWER(full_name) = LOWER(?) OR LOWER(email) = LOWER(?))",
            (full_name, email),
        ).fetchall()
    return [int(r[0]) for r in rows]


def waiting(*, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM pending_new_clients WHERE status IN ('pending', 'creating') ORDER BY pending_id DESC"
        ).fetchall()
    return [_row(r) for r in rows]


def cancel(pending_id: int, by: str, *, db_path: str | Path | None = None) -> dict[str, Any]:
    who = " ".join(str(by or "").split())[:60]
    if not who:
        raise PendingNewClientError("Say who is cancelling.")
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE pending_new_clients SET status = 'cancelled', cancelled_by = ?, cancelled_utc = ?, updated_utc = ? "
            "WHERE pending_id = ? AND status = 'pending'",
            (who, now, now, int(pending_id)),
        )
        if cur.rowcount != 1:
            raise PendingNewClientError("Only a client still waiting for their forms can be cancelled.")
    return get(pending_id, db_path=db_path) or {}


def claim_for_creation(pending_id: int, *, db_path: str | Path | None = None) -> dict[str, Any] | None:
    with ops_db.connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE pending_new_clients SET status = 'creating', updated_utc = ? WHERE pending_id = ? AND status = 'pending'",
            (ops_db.utc_now_z(), int(pending_id)),
        )
        claimed = cur.rowcount == 1
    return get(pending_id, db_path=db_path) if claimed else None


def release(pending_id: int, note: str, *, db_path: str | Path | None = None) -> None:
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE pending_new_clients SET status = 'pending', note = ?, updated_utc = ? WHERE pending_id = ? AND status = 'creating'",
            (str(note)[:200], ops_db.utc_now_z(), int(pending_id)),
        )


def record_matter(pending_id: int, matter_id: Any, *, db_path: str | Path | None = None) -> None:
    now = ops_db.utc_now_z()
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE pending_new_clients SET status = 'created', matter_id = ?, created_matter_utc = ?, note = '', updated_utc = ? "
            "WHERE pending_id = ?",
            (str(matter_id), now, now, int(pending_id)),
        )


def add_returned(pending_id: int, entry: Mapping[str, Any], *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT returned FROM pending_new_clients WHERE pending_id = ?", (int(pending_id),)).fetchone()
        try:
            items = json.loads(row[0]) if row else []
        except ValueError:
            items = []
        items = [i for i in items if str(i.get("document_id")) != str(entry.get("document_id"))]
        items.append({**dict(entry), "filed_utc": ops_db.utc_now_z()})
        conn.execute(
            "UPDATE pending_new_clients SET returned = ?, updated_utc = ? WHERE pending_id = ?",
            (json.dumps(items), ops_db.utc_now_z(), int(pending_id)),
        )
    return items


def unattached(pending_id: int, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    row = get(pending_id, db_path=db_path) or {}
    return [i for i in row.get("returned") or [] if not i.get("attached")]


def mark_attached(pending_id: int, document_id: Any, *, db_path: str | Path | None = None) -> None:
    row = get(pending_id, db_path=db_path) or {}
    items = [{**i, "attached": True} if str(i.get("document_id")) == str(document_id) else i for i in row.get("returned") or []]
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE pending_new_clients SET returned = ?, updated_utc = ? WHERE pending_id = ?",
            (json.dumps(items), ops_db.utc_now_z(), int(pending_id)),
        )




def _recipients(message: Mapping[str, Any]) -> set[str]:
    out = set()
    for field in ("toRecipients", "ccRecipients", "bccRecipients"):
        for r in message.get(field) or []:
            out.add(str(((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower())
    return out


def _same_subject(a: str, b: str) -> bool:
    def norm(s: str) -> str:
        return " ".join(str(s or "").lower().split())

    return bool(norm(a)) and norm(a) == norm(b)


def email_state(row: Mapping[str, Any], mail_client: Any) -> tuple[str, str]:
    from graph_mail_safe_ops import GraphError, search_messages

    draft_id = str(row.get("draft_id") or "")
    address = str(row.get("email") or "").strip().lower()
    subject = str(row.get("draft_subject") or "")
    if not draft_id or not address or not subject:
        return UNKNOWN, ""
    try:
        draft = mail_client.graph(
            "GET", mail_client.mailbox_path(f"/messages/{urllib.parse.quote(draft_id, safe='')}"), params={"$select": "id,isDraft"}
        )
        if (draft or {}).get("isDraft"):
            return IN_DRAFTS, ""
    except GraphError as exc:
        if getattr(exc, "status", 0) != 404:
            return UNKNOWN, ""
    except Exception:
        return UNKNOWN, ""
    try:
        found = search_messages(mail_client, address, folder="sentitems", top=25)
    except Exception:
        return UNKNOWN, ""
    sent = sorted(
        str(m.get("sentDateTime") or "")
        for m in found or []
        if _same_subject(str(m.get("subject") or ""), subject) and address in _recipients(m)
    )
    return (SENT, sent[0]) if sent else (DRAFT_GONE, "")


def record_sent(pending_id: int, sent_utc: str, *, db_path: str | Path | None = None) -> None:
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "UPDATE pending_new_clients SET email_sent_utc = ?, updated_utc = ? WHERE pending_id = ? AND email_sent_utc = ''",
            (sent_utc or ops_db.utc_now_z(), ops_db.utc_now_z(), int(pending_id)),
        )


def with_mail_state(rows: list[dict[str, Any]], mail_client: Any, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    out = []
    made: list[Any] = []

    def client() -> Any:
        if not callable(mail_client) or hasattr(mail_client, "graph"):
            return mail_client
        if not made:
            made.append(mail_client())
        return made[0]

    for row in rows:
        pid = int(row["pending_id"])
        if row.get("email_sent_utc"):
            out.append({**row, "email_state": SENT})
            continue
        hit = _MAIL_CACHE.get(pid)
        if hit and time.monotonic() - hit[0] < MAIL_TTL_SECONDS:
            out.append({**row, "email_state": hit[1]})
            continue
        current = client()
        if current is None:
            state, sent_utc = UNKNOWN, ""
        else:
            state, sent_utc = email_state(row, current)
        if state == SENT:
            record_sent(pid, sent_utc, db_path=db_path)
            row = {**row, "email_sent_utc": sent_utc}
        else:
            _MAIL_CACHE[pid] = (time.monotonic(), state)
        out.append({**row, "email_state": state})
    return out


def _mail_client() -> Any:
    try:
        from agents.onboarding_loa import graph_mail_client_from_env

        return graph_mail_client_from_env()
    except Exception:
        return None


LISTED_FIELDS = (
    "pending_id", "created_utc", "created_by", "full_name", "email", "category_label", "folder_path",
    "extra_forms", "draft_web_link", "status", "email_state", "email_sent_utc", "note", "stage", "phone",
)


def _parse_utc(value: Any) -> dt.datetime | None:
    try:
        when = dt.datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def minutes_waiting(row: Mapping[str, Any], now: dt.datetime | None = None) -> int:
    made = _parse_utc(row.get("created_utc"))
    if made is None:
        return 0
    return max(0, int(((now or dt.datetime.now(dt.timezone.utc)) - made).total_seconds() // 60))


def pack_not_sent(row: Mapping[str, Any]) -> bool:
    return row.get("email_state") != SENT or str(row.get("stage") or "done") != "done"


def is_overdue(row: Mapping[str, Any], now: dt.datetime | None = None) -> bool:
    return pack_not_sent(row) and minutes_waiting(row, now) >= OVERDUE_MINUTES


def listing(*, mail_client: Any = "env", now: dt.datetime | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    rows = with_mail_state(waiting(db_path=db_path), _mail_client if mail_client == "env" else mail_client, db_path=db_path)
    items = []
    for row in rows:
        item = {k: row.get(k) for k in LISTED_FIELDS}
        item["waiting_minutes"] = minutes_waiting(row, now)
        item["overdue"] = is_overdue(row, now)
        item["forms_back"] = sorted({str(i.get("kind") or "") for i in row.get("returned") or []} - {""})
        items.append(item)
    return {
        "items": items,
        "unsent": sum(1 for i in items if i["email_state"] != SENT),
        "overdue": sum(1 for i in items if i["overdue"]),
        "waiting": len(items),
    }


def summary(*, mail_client: Any = "env", now: dt.datetime | None = None, db_path: str | Path | None = None) -> dict[str, int]:
    out = listing(mail_client=mail_client, now=now, db_path=db_path)
    return {"unsent": out["unsent"], "overdue": out["overdue"], "waiting": out["waiting"]}
